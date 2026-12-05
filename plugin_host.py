# plugin_host.py
# Ассистент не импортирует торговлю сам. Плагин поднимается, только если
# в настройках включена «Торговля».
# JARVIS_MARKETS_SPEC — откуда ставить, если пакета нет в окружении:
# путь к каталогу (pip install -e) или git+https://... 

from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading

_lock = threading.Lock()
_markets = None


def _plugin_class():
    try:
        from jarvis_markets.plugin import MarketsPlugin

        return MarketsPlugin
    except ImportError:
        return None


def _entry_point_class():
    try:
        from importlib.metadata import entry_points
    except ImportError:
        return None
    try:
        found = entry_points(group="jarvis.plugins")
    except TypeError:
        found = entry_points().get("jarvis.plugins", [])
    for item in found:
        if item.name != "markets":
            continue
        try:
            return item.load()
        except Exception as exc:
            logging.error("[Плагин] entry point markets: %s", exc)
            return None
    return None


def _assistant_root() -> str:
    return os.path.dirname(os.path.abspath(__file__))


def _pin_home() -> None:
    """Журналы остаются в каталоге ассистента, даже если пакет стоит в site-packages."""
    if (os.getenv("JARVIS_HOME") or "").strip():
        return
    root = _assistant_root()
    if os.path.isfile(os.path.join(root, "assistant.py")):
        os.environ["JARVIS_HOME"] = root


def _install_markets() -> bool:
    """Ставит пакет, если его нет. По умолчанию — соседний каталог ../jarvis-markets."""
    spec = (os.getenv("JARVIS_MARKETS_SPEC") or "").strip()
    if not spec:
        sibling = os.path.abspath(os.path.join(_assistant_root(), "..", "jarvis-markets"))
        if not os.path.isfile(os.path.join(sibling, "pyproject.toml")):
            logging.error(
                "[Плагин] Нет JARVIS_MARKETS_SPEC и нет %s.",
                sibling,
            )
            return False
        spec = sibling
    logging.info("[Плагин] Устанавливаю торговлю: %s", spec)
    if spec.startswith("git+") or "://" in spec:
        cmd = [sys.executable, "-m", "pip", "install", spec]
    else:
        cmd = [sys.executable, "-m", "pip", "install", "-e", spec]
    try:
        subprocess.run(cmd, check=True, timeout=300)
    except Exception as exc:
        logging.error("[Плагин] Установка не удалась: %s", exc)
        return False
    return True


def ensure_markets():
    """Загружает jarvis_markets один раз. Ошибка импорта не роняет ассистента."""
    global _markets
    with _lock:
        if _markets is not None:
            return _markets
        _pin_home()
        plug_cls = _plugin_class() or _entry_point_class()
        if plug_cls is None and _install_markets():
            plug_cls = _plugin_class() or _entry_point_class()
        if plug_cls is None:
            logging.error("[Плагин] Торговля не загрузилась.")
            return None
        try:
            plug = plug_cls()
            plug.load()
        except Exception as exc:
            logging.error("[Плагин] Торговля не загрузилась: %s", exc)
            return None
        _markets = plug
        return plug


def trading_skills() -> list:
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return []
    plug = ensure_markets()
    if plug is None:
        return []
    return plug.skills()


def markets_skill(skill_id: str):
    """from skills import crypto_skill — тот же синглтон, что в роутере."""
    plug = ensure_markets()
    if plug is None:
        raise ImportError("Торговый плагин не загрузился")
    return plug.skill(skill_id)


def start_markets():
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return None
    plug = ensure_markets()
    if plug is None:
        return None
    try:
        plug.start_background()
    except Exception as exc:
        logging.warning("[Плагин] Фон торговли: %s", exc)
    return plug


def stop_markets() -> None:
    plug = _markets
    if plug is None:
        return
    try:
        plug.stop_background()
    except Exception as exc:
        logging.warning("[Плагин] Остановка торговли: %s", exc)


def market_dialogue(text: str):
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return None
    plug = ensure_markets()
    if plug is None:
        return None
    try:
        return plug.dialogue(text)
    except Exception as exc:
        logging.warning("[Плагин] Сводка рынков: %s", exc)
        return None


def widget_snapshot():
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return None
    plug = ensure_markets()
    if plug is None:
        return None
    try:
        return plug.widget_snapshot()
    except Exception:
        return None


def widget_rows(pnl) -> list:
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return []
    plug = ensure_markets()
    if plug is None:
        return []
    try:
        return plug.widget_rows(pnl)
    except Exception:
        return []


def widget_cache_fresh() -> bool:
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return True
    plug = ensure_markets()
    if plug is None:
        return True
    try:
        return plug.widget_cache_fresh()
    except Exception:
        return True


def widget_refresh() -> None:
    from skill_settings import is_markets_enabled

    if not is_markets_enabled():
        return
    plug = ensure_markets()
    if plug is None:
        return
    plug.widget_refresh()
