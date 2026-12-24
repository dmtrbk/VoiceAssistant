# skills/__init__.py

from .system import SystemSkill
from .security import SecuritySkill
from .ai_chat import AIChatSkill
from .local_nlu import LocalNLUSkill
from .datetime_skill import DateTimeSkill
from .xiaomi_bulb import XiaomiBulbSkill
from .audacious import AudaciousSkill
from .web_search import WebSearchSkill
from .maps_search import MapsSearchSkill
from .telegram import TelegramSkill
from .restart import RestartSkill
from .pentagon import PentagonSkill
from .weather import WeatherSkill
from .timer import TimerSkill
from .calculator import CalculatorSkill
from .jokes_facts import JokesAndFactsSkill
from .games import GamesAndRandomSkill
from .movie_skill import MovieSkill
from .music_search import MusicSearchSkill
from .assistant_settings import AssistantSettingsSkill
from .home_assistant import HomeAssistantSkill
from .image_gen import ImageGenSkill
from .wikipedia import WikipediaSkill
from .site_apps import SiteAppsSkill
from .browser_media import BrowserMediaSkill
from .linear_flags import LinearFlagsSkill
from .linear_hold import LinearHoldSkill
from .linear_follow import LinearFollowSkill

system_skill = SystemSkill()
security_skill = SecuritySkill()
ai_chat_skill = AIChatSkill()
local_nlu_skill = LocalNLUSkill()
datetime_skill = DateTimeSkill()
xiaomi_bulb_skill = XiaomiBulbSkill()
movie_skill = MovieSkill()
music_search_skill = MusicSearchSkill()
audacious_skill = AudaciousSkill()
web_search_skill = WebSearchSkill()
maps_search_skill = MapsSearchSkill()
telegram_skill = TelegramSkill()
restart_skill = RestartSkill()
pentagon_skill = PentagonSkill()
weather_skill = WeatherSkill()
timer_skill = TimerSkill()
calculator_skill = CalculatorSkill()
jokes_skill = JokesAndFactsSkill()
games_skill = GamesAndRandomSkill()
assistant_settings_skill = AssistantSettingsSkill()
home_assistant_skill = HomeAssistantSkill()
image_gen_skill = ImageGenSkill()
wikipedia_skill = WikipediaSkill()
site_apps_skill = SiteAppsSkill()
browser_media_skill = BrowserMediaSkill()
linear_flags_skill = LinearFlagsSkill()
linear_hold_skill = LinearHoldSkill()
linear_follow_skill = LinearFollowSkill()

# Приоритет: узкие навыки, затем NLU (прощание / монетка), затем Groq.
# Мелкий разговор (привет, как дела) не в NLU — его забирает Groq.
# Акции и крипта сюда не входят: их вставляет plugin_host, и только если торговля включена.
_CORE_SKILLS = [
    restart_skill,
    linear_flags_skill,
    linear_hold_skill,
    linear_follow_skill,
    assistant_settings_skill,
    pentagon_skill,
    security_skill,
    timer_skill,
    calculator_skill,
    weather_skill,
    datetime_skill,
    wikipedia_skill,  # «что такое» до поиска, системы и Groq
    games_skill,
    jokes_skill,
    image_gen_skill,  # до Groq и поиска, чтобы «нарисуй» не уходило в чат
    home_assistant_skill,
    xiaomi_bulb_skill,
    browser_media_skill,  # «останови» / «продолжи» ролика в браузере, до MPV и музыки
    movie_skill,
    music_search_skill,
    audacious_skill,
    web_search_skill,
    maps_search_skill,
    site_apps_skill,  # YouTube / TikTok и другие PWA до системы
    telegram_skill,
    system_skill,
    local_nlu_skill,
    ai_chat_skill,
]

_TRADING_ATTRS = {
    "crypto_brief_skill": "crypto_brief",
    "crypto_skill": "crypto",
    "stocks_skill": "stocks",
}


def _compose_skills() -> list:
    """Разбор крипты, крипта, акции — сразу после википедии, до игр и поиска."""
    from plugin_host import trading_skills

    extra = trading_skills()
    if not extra:
        return list(_CORE_SKILLS)
    at = _CORE_SKILLS.index(wikipedia_skill) + 1
    return _CORE_SKILLS[:at] + list(extra) + _CORE_SKILLS[at:]


class _SkillsView:
    """Список навыков на каждый проход роутера: тумблер торговли виден без перезапуска."""

    def __iter__(self):
        return iter(_compose_skills())

    def __len__(self):
        return len(_compose_skills())

    def __getitem__(self, index):
        return _compose_skills()[index]

    def __contains__(self, value):
        return value in _compose_skills()

    def index(self, value, start=0, stop=None):
        skills = _compose_skills()
        if stop is None:
            return skills.index(value, start)
        return skills.index(value, start, stop)


ALL_SKILLS = _SkillsView()


def __getattr__(name):
    skill_id = _TRADING_ATTRS.get(name)
    if skill_id is None:
        raise AttributeError(f"module 'skills' has no attribute {name!r}")
    from plugin_host import markets_skill

    return markets_skill(skill_id)
