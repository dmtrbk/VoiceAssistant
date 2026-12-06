#!/usr/bin/env python3
"""TZ8: 90д S1, paper-контур не трогаем. Сравнение Core-2 vs Port5/Port6.

Эталон = текущий paper: H1a+H1b (rolling_4320) + H2, mid-entry, TTL=2,
S1 fill_through=0.02%, maker-вход, SL taker+slip, TP maker.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from research_linear_diag_ablation_v2 import (
    Cfg,
    Trade,
    build_features,
    load_funding,
    load_ohlc,
    run,
    summarize_trades,
)
from research_linear_stress_oos_v2 import HIST, download_symbol

OUT = Path("research_linear_data/tz8_port")
BTC = "BTCUSDT"
BASE_SYMS = ["ZECUSDT", "HYPEUSDT"]
PORT5 = ["ZECUSDT", "HYPEUSDT", "AAVEUSDT", "ENAUSDT", "UNIUSDT"]
PORT6 = PORT5 + ["AVAXUSDT"]
NEW = ["UNIUSDT", "AVAXUSDT"]


def clip_to_ref(symbol: str, ref: str = "ZECUSDT") -> None:
    """Обрезать новую историю к окну уже скачанных 90д (ZEC)."""
    for tf in ("15m", "1h", "4h"):
        src = load_ohlc(ref, tf)
        lo, hi = int(src["ts"].iloc[0]), int(src["ts"].iloc[-1])
        df = load_ohlc(symbol, tf)
        df = df[(df["ts"] >= lo) & (df["ts"] <= hi)].reset_index(drop=True)
        df.to_csv(HIST / f"{symbol}_{tf}.csv", index=False)
        df.to_parquet(HIST / f"{symbol}_{tf}.parquet", index=False)
        print(f"  clip {symbol} {tf}: {len(df)} bars", flush=True)
    fund = load_funding(symbol)
    ref_f = load_funding(ref)
    if not fund.empty and not ref_f.empty:
        lo = int(ref_f["fundingRateTimestamp"].iloc[0])
        hi = int(ref_f["fundingRateTimestamp"].iloc[-1])
        fund = fund[(fund["fundingRateTimestamp"] >= lo) & (fund["fundingRateTimestamp"] <= hi)]
        fund.to_csv(HIST / f"{symbol}_funding.csv", index=False)
        fund.to_parquet(HIST / f"{symbol}_funding.parquet", index=False)
        print(f"  clip {symbol} funding: {len(fund)}", flush=True)


def paper_cfg(name: str, *, leg: float, max_pos: int, tp_r: float, h3: bool) -> Cfg:
    return Cfg(
        name=name,
        btc_filter=True,
        btc_trend_4h=True,
        entry_mode="maker",
        h1a_4h=True,
        h1b_er4h=True,
        h2_impulse=True,
        h2_min_sl_atr=1.5,
        h3_entry_near=h3,
        ttl=2,
        exit_mode="tp2_5r" if tp_r != 2.0 else "tp2r",
        tp_r=tp_r,
        fill_through_pct=0.0002,
        leg_usd=leg,
        max_pos=max_pos,
        er4h_median_mode="rolling_4320",
        paper_costs=True,
    )


def side_line(trades: list[Trade], side: str) -> str:
    tr = [t for t in trades if t.side == side]
    s = summarize_trades(tr, len(tr), len(tr))
    return f"| {side} | {len(tr)} | {s['WR']:.1%} | {s['PF']:.2f} | {s['Exp_R']:.3f} | {s['PnL']:.2f} |"


def sym_lines(trades: list[Trade], symbols: list[str]) -> list[str]:
    lines = [
        "| symbol | trades | WR | PF | Exp_R | PnL |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for sym in symbols:
        tr = [t for t in trades if t.symbol == sym]
        s = summarize_trades(tr, len(tr), len(tr))
        lines.append(
            f"| {sym} | {len(tr)} | {s['WR']:.1%} | {s['PF']:.2f} | {s['Exp_R']:.3f} | {s['PnL']:.2f} |"
        )
    return lines


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for sym in NEW:
        if not (HIST / f"{sym}_15m.parquet").exists():
            download_symbol(sym, days=100)
            clip_to_ref(sym)
        else:
            print(f"have {sym}", flush=True)

    symbols = sorted(set(PORT6 + [BTC]))
    print("features…", flush=True)
    feats: dict[str, pd.DataFrame] = {}
    funds: dict[str, pd.DataFrame] = {}
    for sym in symbols:
        feats[sym] = build_features(sym)
        funds[sym] = load_funding(sym)
        print(f"  {sym}: {len(feats[sym])} bars", flush=True)
    btc = feats[BTC]
    span_ms = int(feats["ZECUSDT"]["ts"].iloc[-1] - feats["ZECUSDT"]["ts"].iloc[0])
    span_days = span_ms / 86_400_000

    cfgs = [
        ("Base", BASE_SYMS, paper_cfg("Base", leg=40, max_pos=2, tp_r=2.5, h3=False)),
        ("Port5_25_TP25", PORT5, paper_cfg("Port5_25_TP25", leg=25, max_pos=4, tp_r=2.5, h3=False)),
        ("Port5_25_TP20", PORT5, paper_cfg("Port5_25_TP20", leg=25, max_pos=4, tp_r=2.0, h3=False)),
        ("Port5_25_H3_TP20", PORT5, paper_cfg("Port5_25_H3_TP20", leg=25, max_pos=4, tp_r=2.0, h3=True)),
        ("Port6_AVAX_TP25", PORT6, paper_cfg("Port6_AVAX_TP25", leg=25, max_pos=4, tp_r=2.5, h3=False)),
        ("Port6_AVAX_TP20", PORT6, paper_cfg("Port6_AVAX_TP20", leg=25, max_pos=4, tp_r=2.0, h3=False)),
        ("Port6_AVAX_H3_TP20", PORT6, paper_cfg("Port6_AVAX_H3_TP20", leg=25, max_pos=4, tp_r=2.0, h3=True)),
    ]

    header = (
        "| config | fills | trades/day | fill_rate | WR | PF | Exp_R | Exp_usd | PnL | MaxDD | avg_hold |"
    )
    sep = "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
    rows = [header, sep]
    detail: list[str] = [
        "# TZ8 port sweep (90d, S1, paper costs)",
        "",
        f"Окно ZEC 15m: {span_days:.1f} суток. Сигналы: H1a+H1b rolling_4320 + H2, TTL=2, BTC-фильтр.",
        "Вход maker mid (или H3 = close ∓ 0.15·ATR). SL taker+slip, TP maker, фандинг по истории.",
        "Paper-стол не менялся.",
        "",
        header,
        sep,
    ]

    for name, syms, cfg in cfgs:
        print(f"run {name}…", flush=True)
        res = run(cfg, {s: feats[s] for s in syms}, {s: funds[s] for s in syms}, btc)
        g = res["global_stats"]
        trades: list[Trade] = res["trades"]
        s = summarize_trades(trades, g.orders, g.fills)
        tpd = len(trades) / span_days if span_days else 0.0
        line = (
            f"| {name} | {g.fills} | {tpd:.2f} | {s['fill_rate']:.1%} | {s['WR']:.1%} | "
            f"{s['PF']:.2f} | {s['Exp_R']:.3f} | {s['Exp_usd']:.3f} | {s['PnL']:.2f} | "
            f"{s['MaxDD']:.2f} | {s['avg_hold_bars']:.1f} |"
        )
        rows.append(line)
        detail.append(line)
        detail.append("")
        detail.append(f"### {name}")
        detail.append("")
        detail.extend(sym_lines(trades, syms))
        detail.append("")
        detail.append("| side | trades | WR | PF | Exp_R | PnL |")
        detail.append("|---|---:|---:|---:|---:|---:|")
        detail.append(side_line(trades, "long"))
        detail.append(side_line(trades, "short"))
        detail.append("")

    text = "\n".join(detail) + "\n"
    (OUT / "tz8_port.md").write_text(text, encoding="utf-8")
    print("\n".join(rows))
    print(f"\n→ {OUT / 'tz8_port.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
