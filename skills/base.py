# skills/base.py
# Навыки подчиняются robotics_laws.py (0 > 1 > 2 > 3): хозяин и его приказы, без вреда человеку.

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

# Торговые действия (сделки, закрытия, стопы, флаги) запрещены голосом:
# только Telegram или встроенный чат, чтобы случайная речь не меняла стол.
VOICE_TRADE_BLOCK = "Торговые команды работают только в Telegram или чате."


def voice_trade_blocked(channel: str) -> bool:
    """Голос не меняет стол — действия разрешены только из текстовых каналов."""
    return str(channel or "") == "voice"


@dataclass
class RequestContext:
    """Контекст запроса, передаваемый навыкам на обработку."""
    raw_text: str
    intent: str = ""
    confidence: float = 0.0
    slots: Dict[str, Any] = field(default_factory=dict)
    session_data: Dict[str, Any] = field(default_factory=dict)
    context_state: str = ""
    speak: Optional[Callable[[str], None]] = None
    # Отложенные оповещения (таймер, исход игры): не гасить вместе с barge-in команды.
    alert_speak: Optional[Callable[[str], None]] = None
    should_sleep: bool = False
    channel: str = "voice"  # "voice" | "telegram" | "cli" | "chat"


class BaseSkill:
    """Базовый абстрактный класс для всех навыков ассистента."""

    def can_handle(self, context: RequestContext) -> bool:
        raise NotImplementedError("Каждый навык должен реализовывать метод can_handle.")

    def execute(self, context: RequestContext) -> None:
        raise NotImplementedError("Каждый навык должен реализовывать метод execute.")

    def accepts_followup(self, context: RequestContext) -> bool:
        """Короткая реплика вроде «а завтра?» или «ещё» после этого навыка."""
        return False

    def on_context_lost(self) -> None:
        """Вызывается, когда маршрутизатор переключился на другой навык."""
        return

    def on_disabled(self) -> None:
        """Навык выключили в настройках. Остановить фон (камера и т.п.), без озвучки."""
        return

    def on_enabled(self) -> None:
        """Навык включили в настройках. Возобновить фон, если нужно."""
        return
