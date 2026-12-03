"""Phase 27 (27-02, LANG-01/02) — ядро перевода делегатской анкеты: контент-адресация,
резолюция языка делегата и одна точка `tr()`, которую воронки вывода (план 27-04 — Mini App,
план 27-05 — бот) зовут над уже готовым текстом.

Зависимости: `hashlib`, `logging`, `database.db`, `i18n_ui_en`, `settings_schema`. Из
`handlers` этот модуль НЕ импортирует ничего (aiogram-free, как `services/i18n/i18n_sources.py`);
`reg_engine` тоже не импортирует и не импортируется им — перевод врезается в воронки вывода
делегатского текста, а не в ядро анкеты (27-CONTEXT.md, A-03): `reg_engine`, резолвящий
~43 шага формы, продолжает возвращать байт-в-байт то же самое при выключенном и включённом
модуле — golden-снимки (`tests/test_reg_engine_parity.py`,
`tests/test_refac_snapshot_260816.py`) эту фазу не видят вообще.

Два яруса (A-02): ярус A — рукописный английский `i18n_ui_en.UI_EN` (служебные слова, тексты
ошибок валидации — литералы, участвующие в жёстких сравнениях aiogram). Ярус B — машинный
перевод контента менеджера, лежит в `database.db.translations`, ключ — `src_hash` РЕЗУЛЬТАТА
резолюции (не ключ реестра bot_settings): городская/трековая/дефолтная лестница уже схлопнута
в одну реально показанную строку к моменту, когда до неё доходит `tr()`.
"""
import hashlib
import logging

from database import db
from domain.i18n.ui_en import UI_EN
from domain.settings.schema import get_setting_typed

logger = logging.getLogger(__name__)


def src_hash(text: str) -> str:
    """Контент-адрес строки — sha256 от текста БЕЗ обрамляющих пробелов, усечённый до 32 hex-
    символов (128 бит — коллизия при масштабе ~300 делегатских строк не рассматривается).
    Правка русского исходника (даже на один символ после strip) даёт другой хеш — старая
    строка в `translations` становится недостижимой без отдельной инвалидации (LANG-03)."""
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:32]


def tr(text, lang: str, tr_map: dict[str, str]):
    """Единая точка перевода — вызывается НАД уже резолвленным текстом (после того как
    городская/трековая/дефолтная лестница реестра отработала), не подменяет резолюцию.

    Тождественный возврат при `lang != "en"` — ЖЁСТКОЕ требование, не стилистика:
    `tests/test_miniapp_labels_drift.py` сверяет `is`-тождество объектов подписей Mini App, а
    `tests/test_reg_engine_parity.py`/`tests/test_refac_snapshot_260816.py` фиксируют русский
    текст байт-в-байт. Поэтому при любом `lang`, кроме `"en"` (включая `"ru"`, `"ask"` и
    посторонние значения — и на пустом/`None` тексте, fail-soft на любом языке), функция
    отдаёт ТОТ ЖЕ объект `text`, а не копию и не `str(text)`. `"ask"` здесь — не «язык не
    русский», а «язык ещё не выбран»: пока делегату не показали кнопки выбора, любой текст
    (в т.ч. рукописный ярус A) обязан оставаться русским, иначе `resolve_lang`-ступень 4
    («ask» до первого рендера) тихо протекает в английские подсказки при живом
    `language_code` клиента, отличном от "ru".

    Порядок резолюции при `lang == "en"`:
    1. Ярус A (`i18n_ui_en.UI_EN`) — если строка там есть, побеждает ВСЕГДА, даже если для
       неё уже есть (устаревшая или просто отличающаяся) запись в `tr_map`: ярус A рукописный
       и участвует в сравнениях фильтров, машинный перевод не должен иметь шанса его перебить.
    2. `tr_map` (карта `src_hash -> text`, план 27-02 `database.db.fetch_translations`,
       загруженная ОДИН раз за запрос через `load_map` ниже) — по хешу текущего текста.
    3. Fail-soft: ни яруса A, ни перевода в карте нет -> возвращается русский `text` как есть
       (делегат никогда не видит дыру вместо текста, D-04)."""
    if not text or lang != "en":
        return text
    layer_a = UI_EN.get(text)
    if layer_a is not None:
        return layer_a
    return tr_map.get(src_hash(text)) or text


async def load_map(lang: str) -> dict[str, str]:
    """Карта `src_hash -> text` для языка — ОДНА выборка на запрос делегата, не N SELECT-ов
    на каждый переводимый текст (`form_spec()` резолвит ~43 шага по 1-4 чтения настроек
    каждый — поход в БД на каждый текст удвоил бы чтения на рендер анкеты).

    `lang == "ru"` -> пустой словарь и НОЛЬ чтений (`tr()` для русского и так возвращает текст
    как есть, поход в БД был бы чистой тратой). Модуль-глобальный кеш намеренно НЕ заводится:
    процессов, которые могут дёрнуть это, два (бот и `miniapp`) — понадобился бы ревизионный
    счётчик синхронизации между ними, то есть целый класс багов инвалидации ради экономии
    одного локального SELECT на запрос."""
    if lang == "ru":
        return {}
    return await db.fetch_translations(lang)


def resolve_lang(module_on: bool, stored: str | None, language_code: str | None) -> str:
    """Чистая функция — лестница резолюции языка делегата (27-RESEARCH.md, план 27-04 её
    вызывает на `/start` и в главном меню):

    1. Модуль выключен -> `"ru"` безусловно, даже если у делегата уже есть сохранённый `"en"`
       (A-05: выключенный модуль не меняет поведение бота ни на байт).
    2. Есть сохранённый выбор (`users.lang` — `"ru"` или `"en"`) -> он и побеждает; делегат
       явно выбирал, клиентский `language_code` тут уже не имеет значения.
    3. `language_code` клиента Telegram начинается с `"ru"` -> `"ru"` (не надо спрашивать
       человека, чей клиент и так по-русски).
    4. Иначе -> `"ask"` — отдельный ТРЕТИЙ исход, не молчаливое `"en"`: язык клиента Telegram
       не равен языку человека (часть российских делегатов держит клиент на английском),
       молча переключить анкету на английский было бы регрессом. Вызывающий показывает выбор
       кнопками (D-06, «бот для людей» — ничего не угадываем, спрашиваем)."""
    if not module_on:
        return "ru"
    if stored in ("ru", "en"):
        return stored
    if language_code and language_code.startswith("ru"):
        return "ru"
    return "ask"


async def delegate_lang(telegram_id: int, language_code: str | None = None) -> str:
    """Обёртка над `resolve_lang` для реального делегата — сама читает тумблер модуля и
    сохранённый язык. Fail-soft по всей цепочке (D-04): любое исключение (нет пользователя,
    сбой БД) -> `"ru"` и `logger.error`, делегат никогда не видит ошибку из-за языка.

    Может вернуть `"ask"` (см. `resolve_lang`) — это НЕ ошибка, это сигнал вызывающему
    показать экран выбора языка."""
    try:
        module_on = await get_setting_typed("delegate_lang_enabled") == "on"
        stored = await db.get_stored_lang(telegram_id)
        return resolve_lang(module_on, stored, language_code)
    except Exception:  # noqa: BLE001 — намеренно широкий fail-soft (D-04)
        logger.error("delegate_lang: сбой резолюции языка для %s", telegram_id, exc_info=True)
        return "ru"


async def context(telegram_id: int, language_code: str | None = None) -> tuple[str, dict]:
    """`(lang, tr_map)` одним вызовом — то, что зовут воронки вывода делегатского текста
    (план 27-04 — Mini App, план 27-05 — бот) перед тем, как прогнать резолвленные тексты
    формы через `tr()`. Если `delegate_lang` вернул `"ask"` (язык ещё не выбран), карта
    переводов всё равно грузится для `stored`-независимого случая — вызывающий сам решает,
    показывать ли экран выбора вместо анкеты; `tr_map` пустая для нерешённого/русского языка,
    т.к. `load_map` не читает БД при `lang == "ru"`."""
    lang = await delegate_lang(telegram_id, language_code)
    tr_map = await load_map(lang if lang in ("ru", "en") else "ru")
    return lang, tr_map


async def tr_for_user(telegram_id: int, text: str) -> str:
    """Одна строка кода — на язык делегата `telegram_id`, для мест вне его апдейта (ответ орга
    на вопрос или SOS уходит из чужого чата). Fail-soft: любой сбой — русский текст как есть."""
    try:
        lang, tr_map = await context(telegram_id)
        return tr(text, lang, tr_map)
    except Exception as e:
        logger.warning("i18n.tr_for_user(%s) failed: %s", telegram_id, e)
        return text


async def context_cached(telegram_id: int, maps: dict[str, dict]) -> tuple[str, dict]:
    """`context()` для массовой рассылки: язык читается на каждого получателя, а карта
    переводов грузится один раз на язык за всю рассылку (`maps` — словарь вызывающего,
    живёт один прогон). Без этого рассылка на 1000 делегатов делала бы 1000 выборок
    всей таблицы переводов."""
    lang = await delegate_lang(telegram_id)
    key = lang if lang in ("ru", "en") else "ru"
    if key not in maps:
        maps[key] = await load_map(key)
    return lang, maps[key]


# ── Phase 27 → Mini App за пределами анкеты (задача «делегатский интерфейс на английском») ──
#
# `tr()` сверху уже не завязан на группу `SETTINGS_SCHEMA`, из которой пришёл текст — ярус B
# ищет по хешу СОДЕРЖИМОГО (`src_hash`), ярус A — по точному тексту. Поэтому хабу/статусу/
# заданиям/монетам/рейтингу/профилю/FAQ достаточно тех же двух помощников ниже, а не отдельной
# копии `DELEGATE_GROUPS` — расширять её ради экранов вне анкеты (LANG-08, i18n_sources.py)
# не нужно и не нужно трогать: те же самые ключи `get_setting_typed`/`get_setting_typed_for_city`
# просто читаются через тонкую обёртку, переводящую результат.
async def tr_setting(key: str, lang: str, tr_map: dict[str, str]) -> str | None:
    """`get_setting_typed(key)`, прогнанный через `tr()` — один вызов вместо двух на каждый
    делегатский текст Mini App вне анкеты (хаб, статус, задания, монеты, рейтинг, профиль,
    FAQ, обзор). Ленивый импорт `settings_schema` — тот же приём, что уже использует
    `database/db.py::_maybe_enqueue_translation`, ради разрыва цикла (`settings_schema`
    импортирует `database.db` на уровне модуля)."""
    from domain.settings.schema import get_setting_typed

    value = await get_setting_typed(key)
    return tr(value, lang, tr_map) if value else value


async def tr_setting_for_city(
    key: str, city: str | None, lang: str, tr_map: dict[str, str],
) -> str | None:
    """То же самое, что `tr_setting`, но для городского оверрайда
    (`cities.get_setting_typed_for_city`) — хаб и экран статуса читают событийные тексты
    по городу делегата."""
    from domain.cities import get_setting_typed_for_city

    from domain.settings.template_guard import after_translation

    value = await get_setting_typed_for_city(key, city)
    if not value:
        return value
    return after_translation(key, value, tr(value, lang, tr_map))
