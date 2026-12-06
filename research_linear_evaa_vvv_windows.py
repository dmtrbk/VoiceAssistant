#!/usr/bin/env python3
"""EVAA/VVV: screener passport + paper-parity window backtests (offline).

Не трогает live paper. Правила = текущий desk:
H1a + H1b rolling_4320 + H2 + btc_filter + btc_trend_4h,
mid, TTL=2, TP=2.5R, leg=$30, max_pos=2, S1 fill_through=0.02%,
paper costs + historical funding.

Окна (exit_ts, UTC date):
  W1 2026-05-28 → 2026-08-26
  W2 2026-08-26 → 2026-11-24
  W3 2026-11-24 → 2026-12-05
Прогрев: 45 суток до старта окна (фичи считаются на полной истории).
"""

from __future__ import annotations

import math
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from research_linear.bybit_public import (
    fetch_instruments_linear,
    fetch_klines,
    fetch_tickers_linear,
    fnum,
    get,
    orderbook_spread_depth,
)
from research_linear.metrics import (
    atr_pct_median,
    closes,
    corr,
    efficiency_ratio,
    hourly_returns,
    wick_share_mean,
)
from research_linear_diag_ablation_v2 import (
    Trade,
    build_features,
    load_funding,
    run,
    summarize_trades,
)
from research_linear_stress_oos_v2 import HIST, download_symbol
from research_linear_tz8_port import paper_cfg

OUT = Path("research_linear_data/evaa_vvv_windows")
PORT5 = ["ZECUSDT", "HYPEUSDT", "AAVEUSDT", "ENAUSDT", "UNIUSDT"]
CANDIDATES = ["EVAAUSDT", "VVVUSDT"]
ALL_TRADE = PORT5 + CANDIDATES
BTC = "BTCUSDT"
WARM_DAYS = 45
DOWNLOAD_DAYS = 280  # ~Apr13→Dec6 with margin

WINDOWS = [
    ("W1", "2026-05-28", "2026-08-26"),
    ("W2", "2026-08-26", "2026-11-24"),
    ("W3", "2026-11-24", "2026-12-05"),
]

HARD_MIN_USD = 10.0
HARD_SPREAD_PCT = 0.025
HARD_DEPTH_USD = 30_000.0


def ms(date_s: str) -> int:
    dt = datetime.strptime(date_s, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def first_15m_ts(symbol: str) -> tuple[int | None, str]:
    """Самая ранняя 15m-свеча: paginate назад от launch/now."""
    data = get(
        "/v5/market/instruments-info",
        {"category": "linear", "symbol": symbol},
    )
    rows = (data.get("result") or {}).get("list") or []
    launch = int(rows[0].get("launchTime") or 0) if rows else 0
    # идём назад пачками, пока API отдаёт
    cursor_end = int(time.time() * 1000)
    oldest: int | None = None
    for _ in range(80):
        batch = get(
            "/v5/market/kline",
            {
                "category": "linear",
                "symbol": symbol,
                "interval": "15",
                "end": cursor_end,
                "limit": 1000,
            },
        ).get("result", {}).get("list") or []
        if not batch:
            break
        batch_oldest = min(int(x[0]) for x in batch)
        oldest = batch_oldest if oldest is None else min(oldest, batch_oldest)
        if launch and batch_oldest <= launch + 15 * 60 * 1000:
            break
        if len(batch) < 1000:
            break
        cursor_end = batch_oldest - 1
        time.sleep(0.05)
    if oldest is None:
        return None, "—"
    return oldest, datetime.fromtimestamp(oldest / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def passport(symbols: list[str], days: int = 45) -> list[dict]:
    instruments = fetch_instruments_linear()
    tickers = fetch_tickers_linear()
    btc_k1h = fetch_klines("BTCUSDT", "60", days)
    btc_rets = hourly_returns(btc_k1h)
    out: list[dict] = []
    for sym in symbols:
        print(f"passport {sym}…", flush=True)
        inst = instruments.get(sym) or {}
        t = tickers.get(sym) or {}
        last = fnum(t.get("lastPrice"))
        min_usd = (inst.get("min_qty", float("nan")) * last) if last > 0 else float("nan")
        # minNotional floor
        mn = fnum(inst.get("min_notional"))
        if not math.isnan(mn) and mn > 0:
            min_usd = max(min_usd, mn) if not math.isnan(min_usd) else mn
        try:
            spread, depth = orderbook_spread_depth(sym)
        except Exception as exc:  # noqa: BLE001
            print(f"  orderbook fail: {exc}", flush=True)
            spread, depth = float("nan"), float("nan")
        k15 = fetch_klines(sym, "15", days)
        k1h = fetch_klines(sym, "60", days)
        first_ts, first_s = first_15m_ts(sym)
        rec = {
            "symbol": sym,
            "min_usd": min_usd,
            "turnover_24h": fnum(t.get("turnover24h")),
            "spread_pct": spread,
            "depth_01pct_usd": depth,
            "funding_rate": fnum(t.get("fundingRate")),
            "funding_interval_h": float(inst.get("funding_interval_h") or float("nan")),
            "atr15_pct": atr_pct_median(k15),
            "er_4h": efficiency_ratio(closes(k15), 16),
            "wick_share_15m": wick_share_mean(k15),
            "corr_btc": corr(hourly_returns(k1h), btc_rets),
            "first_15m_ts": first_ts,
            "first_15m": first_s,
            "bars_15m_metrics": len(k15),
        }
        rec["pass_hard"] = (
            (not math.isnan(rec["min_usd"]) and rec["min_usd"] <= HARD_MIN_USD)
            and (not math.isnan(rec["spread_pct"]) and rec["spread_pct"] <= HARD_SPREAD_PCT)
            and (not math.isnan(rec["depth_01pct_usd"]) and rec["depth_01pct_usd"] >= HARD_DEPTH_USD)
        )
        # fail reasons
        fails = []
        if math.isnan(rec["min_usd"]) or rec["min_usd"] > HARD_MIN_USD:
            fails.append(f"min_usd>{HARD_MIN_USD}")
        if math.isnan(rec["spread_pct"]) or rec["spread_pct"] > HARD_SPREAD_PCT:
            fails.append(f"spread>{HARD_SPREAD_PCT}%")
        if math.isnan(rec["depth_01pct_usd"]) or rec["depth_01pct_usd"] < HARD_DEPTH_USD:
            fails.append(f"depth<{HARD_DEPTH_USD/1000:.0f}k")
        rec["fail_reasons"] = ",".join(fails) if fails else ""
        out.append(rec)
        time.sleep(0.05)
    return out


def fmt_num(v: float, d: int = 4) -> str:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "—"
    return f"{v:.{d}f}"


def ensure_history(symbols: list[str]) -> None:
    HIST.mkdir(parents=True, exist_ok=True)
    for sym in symbols:
        print(f"download/refresh {sym} ({DOWNLOAD_DAYS}d)…", flush=True)
        download_symbol(sym, days=DOWNLOAD_DAYS)


def filter_trades_window(trades: list[Trade], start_ms: int, end_ms: int) -> list[Trade]:
    """exit_ts in [start, end)."""
    return [t for t in trades if start_ms <= int(t.exit_ts) < end_ms]


def slice_feats_for_run(
    feats: dict[str, pd.DataFrame],
    funds: dict[str, pd.DataFrame],
    warm_start_ms: int,
    end_ms: int,
) -> tuple[dict[str, pd.DataFrame], dict[str, pd.DataFrame]]:
    """Обрезать ряды: с warm_start до end (включительно по барам < end)."""
    f2: dict[str, pd.DataFrame] = {}
    u2: dict[str, pd.DataFrame] = {}
    for sym, df in feats.items():
        d = df[(df["ts"] >= warm_start_ms) & (df["ts"] < end_ms)].reset_index(drop=True)
        if len(d) < 100:
            continue
        f2[sym] = d
        fd = funds.get(sym)
        if fd is None or fd.empty:
            u2[sym] = fd if fd is not None else pd.DataFrame()
        else:
            u2[sym] = fd[
                (fd["fundingRateTimestamp"] >= warm_start_ms)
                & (fd["fundingRateTimestamp"] < end_ms)
            ].reset_index(drop=True)
    return f2, u2


def run_universe(
    name: str,
    syms: list[str],
    feats_all: dict[str, pd.DataFrame],
    funds_all: dict[str, pd.DataFrame],
    btc_all: pd.DataFrame,
    start_ms: int,
    end_ms: int,
) -> dict:
    warm_start = start_ms - WARM_DAYS * 86_400_000
    need = [s for s in syms if s in feats_all]
    if not need:
        return {
            "name": name,
            "symbols": syms,
            "trades": [],
            "stats": summarize_trades([], 0, 0),
            "fills": 0,
            "orders": 0,
            "span_days": (end_ms - start_ms) / 86_400_000,
            "note": "no_data",
        }
    # BTC всегда нужен
    pack = {s: feats_all[s] for s in need}
    pack[BTC] = btc_all
    funds_pack = {s: funds_all.get(s, pd.DataFrame()) for s in need}
    funds_pack[BTC] = funds_all.get(BTC, pd.DataFrame())

    f2, u2 = slice_feats_for_run(pack, funds_pack, warm_start, end_ms)
    trade_feats = {s: f2[s] for s in need if s in f2}
    if not trade_feats or BTC not in f2:
        return {
            "name": name,
            "symbols": syms,
            "trades": [],
            "stats": summarize_trades([], 0, 0),
            "fills": 0,
            "orders": 0,
            "span_days": (end_ms - start_ms) / 86_400_000,
            "note": "insufficient_after_slice",
        }
    # сколько истории до старта окна (прогрев фактически)
    first_ts = min(int(df["ts"].iloc[0]) for df in trade_feats.values())
    warm_have_d = (start_ms - first_ts) / 86_400_000
    cfg = paper_cfg(name, leg=30, max_pos=2, tp_r=2.5, h3=False)
    res = run(
        cfg,
        trade_feats,
        {s: u2.get(s, pd.DataFrame()) for s in trade_feats},
        f2[BTC],
    )
    trades_all: list[Trade] = res["trades"]
    trades = filter_trades_window(trades_all, start_ms, end_ms)
    g = res["global_stats"]
    # orders/fills в окне приближённо = число сделок (закрытых); для fill_rate используем window trades
    s = summarize_trades(trades, max(len(trades), 1), len(trades))
    if not trades:
        s = summarize_trades([], 0, 0)
    return {
        "name": name,
        "symbols": need,
        "trades": trades,
        "stats": s,
        "fills": len(trades),
        "orders": len(trades),
        "span_days": (end_ms - start_ms) / 86_400_000,
        "warm_have_d": warm_have_d,
        "note": "",
        "funding_sum": sum(t.funding for t in trades),
        "fees_sum": sum(t.fees for t in trades),
    }


def row_line(label: str, r: dict) -> str:
    s = r["stats"]
    days = r["span_days"] or 1.0
    pnl = float(s.get("PnL") or 0.0)
    return (
        f"| {label} | {r['fills']} | {r['fills']/days:.2f} | {s.get('WR', 0):.1%} | "
        f"{s.get('PF', 0):.2f} | {s.get('Exp_R', 0):.3f} | {s.get('Exp_usd', 0):.3f} | "
        f"{pnl:.2f} | {s.get('MaxDD', 0):.2f} | {pnl/days:.2f} | {r.get('funding_sum', 0):.2f} |"
    )


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    lines: list[str] = [
        "# EVAA / VVV — passport + window backtests (paper parity)",
        "",
        f"Сгенерировано: {datetime.now(timezone.utc).isoformat()}",
        "",
        "Правила: H1a+H1b rolling_4320+H2+btc_filter+btc_trend_4h, mid, TTL=2, TP=2.5R, "
        "leg=$30, max_open=2, S1 fill_through=0.02%, paper costs, historical funding.",
        "Окна по `exit_ts` [start, end). Прогрев 45д до старта (не входит в метрики окна).",
        "",
    ]

    # --- passport ---
    pass_syms = CANDIDATES + ["HYPEUSDT", "ZECUSDT"]  # refs
    passes = passport(pass_syms, days=45)
    lines += [
        "## 1. Screener passport",
        "",
        f"Жёсткий флаг бота: `min_usd ≤ ${HARD_MIN_USD:g}`, `spread_pct ≤ {HARD_SPREAD_PCT}%`, "
        f"`depth_01pct_usd ≥ ${HARD_DEPTH_USD/1000:.0f}k`.",
        "",
        "| symbol | min_usd | turnover_24h | spread_pct | depth_01pct_usd | funding_rate | "
        "funding_interval_h | atr15_pct | er_4h | wick_share_15m | corr_btc | first_15m | pass_hard | fail |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|:---:|---|",
    ]
    hard_ok: dict[str, bool] = {}
    for r in passes:
        hard_ok[r["symbol"]] = bool(r["pass_hard"])
        lines.append(
            f"| {r['symbol']} | {fmt_num(r['min_usd'], 4)} | {r['turnover_24h']/1e6:.1f}M | "
            f"{fmt_num(r['spread_pct'], 4)} | {r['depth_01pct_usd']/1e3:.1f}k | "
            f"{r['funding_rate']*100:.4f}% | {fmt_num(r['funding_interval_h'], 2)} | "
            f"{fmt_num(r['atr15_pct'], 4)} | {fmt_num(r['er_4h'], 4)} | "
            f"{fmt_num(r['wick_share_15m'], 4)} | {fmt_num(r['corr_btc'], 3)} | "
            f"{r['first_15m']} | {'YES' if r['pass_hard'] else 'NO'} | {r['fail_reasons']} |"
        )
    (OUT / "passport.json").write_text(pd.Series(passes).to_json(force_ascii=False, indent=2))
    # better json
    import json

    (OUT / "passport.json").write_text(json.dumps(passes, ensure_ascii=False, indent=2, default=str))

    # --- history ---
    need_dl = sorted(set(ALL_TRADE + [BTC]))
    ensure_history(need_dl)

    print("build features…", flush=True)
    feats: dict[str, pd.DataFrame] = {}
    funds: dict[str, pd.DataFrame] = {}
    for sym in need_dl:
        feats[sym] = build_features(sym)
        funds[sym] = load_funding(sym)
        lo = pd.to_datetime(int(feats[sym]["ts"].iloc[0]), unit="ms", utc=True)
        hi = pd.to_datetime(int(feats[sym]["ts"].iloc[-1]), unit="ms", utc=True)
        print(f"  {sym}: {len(feats[sym])}  {lo.date()}→{hi.date()}  fund={len(funds[sym])}", flush=True)

    btc = feats[BTC]
    header = (
        "| run | fills | trades/day | WR | PF | Exp_R | Exp_usd | PnL | MaxDD | PnL/day | funding |"
    )
    sep = "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"

    lines += ["", "## 2. Solo backtests by window", "", header, sep]
    solo_window_results: dict[tuple[str, str], dict] = {}

    for wname, d0, d1 in WINDOWS:
        start_ms, end_ms = ms(d0), ms(d1)
        lines.append(f"| **{wname} {d0}→{d1}** | | | | | | | | | | |")
        for sym in ALL_TRADE:
            print(f"solo {wname} {sym}…", flush=True)
            # check warm availability
            df = feats.get(sym)
            if df is None or df.empty:
                lines.append(f"| {sym} solo | 0 | — | — | — | — | — | — | — | — | — |")
                continue
            first = int(df["ts"].iloc[0])
            warm_need = start_ms - WARM_DAYS * 86_400_000
            note = ""
            if first > warm_need:
                have = (start_ms - first) / 86_400_000
                note = f" warm≈{have:.0f}d<{WARM_DAYS}"
            r = run_universe(f"{sym}_{wname}", [sym], feats, funds, btc, start_ms, end_ms)
            solo_window_results[(wname, sym)] = r
            line = row_line(f"{sym} solo{note}", r)
            lines.append(line)

    # Sum windows per symbol
    lines += ["", "### Solo sum (W1+W2+W3)", "", header, sep]
    for sym in ALL_TRADE:
        merged: list[Trade] = []
        fund = fees = 0.0
        days = 0.0
        for wname, _, _ in WINDOWS:
            r = solo_window_results.get((wname, sym))
            if not r:
                continue
            merged.extend(r["trades"])
            fund += float(r.get("funding_sum") or 0)
            fees += float(r.get("fees_sum") or 0)
            days += float(r.get("span_days") or 0)
        s = summarize_trades(merged, len(merged), len(merged)) if merged else summarize_trades([], 0, 0)
        fake = {
            "fills": len(merged),
            "span_days": days or 1.0,
            "stats": s,
            "funding_sum": fund,
        }
        lines.append(row_line(f"{sym} solo SUM", fake))

    # --- portfolio ---
    lines += ["", "## 3. Portfolio 2×$30", ""]
    cand_pass = [s for s in CANDIDATES if hard_ok.get(s)]
    # solo "не провалились": PF>=1.0 and PnL>0 on SUM, or at least not disastrous
    def solo_ok(sym: str) -> bool:
        merged = []
        for wname, _, _ in WINDOWS:
            r = solo_window_results.get((wname, sym))
            if r:
                merged.extend(r["trades"])
        if len(merged) < 5:
            return False
        s = summarize_trades(merged, len(merged), len(merged))
        return s["PnL"] > 0 and s["PF"] >= 1.05

    eligible = [s for s in cand_pass if solo_ok(s)]
    lines.append(
        f"Кандидаты hard-pass: {cand_pass or 'нет'}. "
        f"После соло-гейта (PnL>0 & PF≥1.05, ≥5 trades): {eligible or 'нет'}."
    )
    lines.append("")
    lines.append(header)
    lines.append(sep)

    port_runs: list[tuple[str, list[str]]] = [("Port5", PORT5)]
    if eligible:
        for s in eligible:
            port_runs.append((f"Port5+{s}", PORT5 + [s]))
            # replace weakest? also try replace UNI (often weakest in prior research) — only if asked variants
            port_runs.append((f"Port5-{s.replace('USDT','')}_swapUNI", [x for x in PORT5 if x != "UNIUSDT"] + [s]))
    else:
        lines.append("_Замена/добавление пропущено: EVAA/VVV не прошли hard liquidity и/или соло-гейт._")
        lines.append("")

    port_results: dict[tuple[str, str], dict] = {}
    for wname, d0, d1 in WINDOWS:
        start_ms, end_ms = ms(d0), ms(d1)
        lines.append(f"| **{wname} {d0}→{d1}** | | | | | | | | | | |")
        for pname, syms in port_runs:
            print(f"port {wname} {pname}…", flush=True)
            r = run_universe(f"{pname}_{wname}", syms, feats, funds, btc, start_ms, end_ms)
            port_results[(wname, pname)] = r
            lines.append(row_line(pname, r))

    lines += ["", "### Portfolio sum", "", header, sep]
    for pname, _ in port_runs:
        merged = []
        fund = 0.0
        days = 0.0
        for wname, _, _ in WINDOWS:
            r = port_results.get((wname, pname))
            if not r:
                continue
            merged.extend(r["trades"])
            fund += float(r.get("funding_sum") or 0)
            days += float(r.get("span_days") or 0)
        s = summarize_trades(merged, len(merged), len(merged)) if merged else summarize_trades([], 0, 0)
        lines.append(
            row_line(
                f"{pname} SUM",
                {"fills": len(merged), "span_days": days or 1.0, "stats": s, "funding_sum": fund},
            )
        )

    # verdict
    lines += [
        "",
        "## Verdict",
        "",
    ]
    for s in CANDIDATES:
        r = next(x for x in passes if x["symbol"] == s)
        lines.append(
            f"- **{s}**: hard={'PASS' if r['pass_hard'] else 'FAIL'} ({r['fail_reasons'] or 'ok'}); "
            f"depth={r['depth_01pct_usd']:.0f}$, spread={r['spread_pct']:.4f}%, "
            f"ATR15={r['atr15_pct']:.3f}%, funding={r['funding_rate']*100:.4f}% / {r['funding_interval_h']}h, "
            f"first_15m={r['first_15m']}."
        )
    lines.append("")
    lines.append("Live paper desk не менялся.")

    report = "\n".join(lines) + "\n"
    (OUT / "REPORT.md").write_text(report, encoding="utf-8")
    print(report)
    print(f"\n→ {OUT / 'REPORT.md'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
