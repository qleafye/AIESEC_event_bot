"""Раздел админки «📝 Внешние формы»: список форм (Яндекс/Google), карточка формы, пауза,
отключение, удаление собранного с подтверждением, тумблер уведомлений и просмотр ответов
делегата с карточки /find.

Шов на общий `handlers.admin.router`: своего Router нет, каждый декоратор — в одну строку
(инвариант cap-теста), `admin_sections` импортируется лениво (цикл на уровне модуля).
Права — в handlers/access/admin_caps.py: раздел и все `extf_*` — `settings`, просмотр ответов
делегата `extf_view:*` — `moderate_reg` (как у /find). Мастер подключения (ссылка, вход через
Яндекс, ключи приложения, вкладка таблицы, адрес для Яндекса) живёт в соседних швах: здесь
для них только кнопки-входы.

Все значения из чужих форм (названия, вопросы, ответы) идут в HTML-сообщения только через
`html.escape`. ID формы, секрет приёмника и ключи вопросов менеджеру не показываются."""
import html as html_module

from aiogram import F, types
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from database import ext_forms_db as xdb
from handlers.access.admin_caps import has_capability
from handlers.admin import router
from services.delegations.delegations_off_alert import form_delegation_state
from services.ext_forms.ext_forms_purpose import PURPOSE_LABELS, purpose_of
from services.infra.timeutil import msk_now

FORMS_PAGE = 8
ANSWER_TEXT_MAX = 3500

_PLATFORM_LABEL = {"yandex": "Яндекс Форма", "google": "Google Форма"}
_STATUS_WORDS = {
    "active": "принимает ответы",
    "paused": "на паузе",
    "disabled": "отключена",
}


def _e(value) -> str:
    return html_module.escape(str(value if value is not None else ""))


def _btn(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def _back(callback_data: str = "admin_ext_forms") -> InlineKeyboardButton:
    from handlers.settings.admin_sections import back_button  # ленивый шов: цикл на уровне модуля
    return back_button(callback_data)


def _tail_id(data: str) -> int | None:
    try:
        return int(str(data).split(":", 1)[1])
    except (IndexError, ValueError):
        return None


def _message_of(target):
    return getattr(target, "message", None) or target


async def _show(target, text: str, kb: InlineKeyboardMarkup, *, edit: bool = True) -> None:
    msg = _message_of(target)
    if edit and hasattr(msg, "edit_text"):
        await msg.edit_text(text, parse_mode="HTML", reply_markup=kb)
    else:
        await msg.answer(text, parse_mode="HTML", reply_markup=kb)


# ── список ────────────────────────────────────────────────────────────────────────────────

def _access_line_text(conn) -> str:
    if conn is None:
        return "Доступ к Яндекс Формам не подключён"
    if conn.get("status") == "ok":
        return "✅ Доступ к Яндекс Формам подключён"
    return "⚠️ Доступ к Яндекс Формам потерян — войдите заново, форму заново подключать не нужно"


def _access_lost(f: dict) -> bool:
    err = f.get("sync_error") or ""
    if f.get("platform") == "google" and "«Читатель»" in err:
        return True
    if f.get("platform") == "yandex" and "войдите заново" in err:
        return True
    return False


def _status_word(f: dict, access_lost: bool = False) -> str:
    """Пока доступ потерян, в базе статус остаётся active — иначе опрос перестанет повторять сверку."""
    if f.get("status") == "active" and (access_lost or _access_lost(f)):
        if f.get("platform") == "google":
            return (
                "доступ к таблице потерян — верните роль «Читатель», "
                "ссылку заново присылать не нужно"
            )
        return "доступ потерян — войдите заново, форму заново подключать не нужно"
    return _STATUS_WORDS.get(f.get("status"), "—")


def _form_button_text(f: dict, *, access_lost: bool = False) -> str:
    text = f"{f['title']} · {f['total']} ответов"
    if f.get("unmatched"):
        text += f" · ⚠️ {f['unmatched']} без делегата"
    if access_lost or _access_lost(f):
        text += " · ⚠️"
    if f.get("status") == "paused":
        text += " · ⏸"
    elif f.get("status") == "disabled":
        text += " · ⛔"
    return text[:60]


async def _yandex_connection_lost() -> bool:
    conn = await xdb.get_yandex_connection()
    return conn is not None and conn.get("status") != "ok"


async def render_forms_screen(offset: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    forms = await xdb.list_forms()
    conn = await xdb.get_yandex_connection()
    yandex_lost = conn is not None and conn.get("status") != "ok"
    lines = ["📝 <b>Внешние формы</b>", _access_line_text(conn)]
    rows: list[list[InlineKeyboardButton]] = []
    if not forms:
        lines.append("\nПока ни одной формы. Подключите форму — ответы будут сами попадать "
                     "в карточки делегатов.")
    else:
        lines.append(f"\nВсего форм: {len(forms)}. «Без делегата» — ответы, которых не удалось "
                     "сопоставить с анкетой в боте.")
        offset = max(0, min(offset, max(0, len(forms) - 1)))
        for f in forms[offset:offset + FORMS_PAGE]:
            lost = _access_lost(f) or (
                yandex_lost and f.get("platform") == "yandex" and f.get("status") == "active"
            )
            rows.append([_btn(_form_button_text(f, access_lost=lost), f"extf_card:{f['id']}")])
        nav: list[InlineKeyboardButton] = []
        if offset > 0:
            nav.append(_btn("⬅️", f"extf_p:{max(0, offset - FORMS_PAGE)}"))
        if offset + FORMS_PAGE < len(forms):
            nav.append(_btn("➡️", f"extf_p:{offset + FORMS_PAGE}"))
        if nav:
            rows.append(nav)
    rows.append([_btn("➕ Подключить Яндекс Форму", "extf_add:yandex")])
    rows.append([_btn("➕ Подключить Google Форму", "extf_add:google")])
    rows.append([_btn("🔑 Войти через Яндекс", "extf_oauth")])
    rows.append([_btn("🔑 Ключи приложения Яндекса", "extf_appkeys")])
    rows.append([_back("admin_ext_forms")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data == "admin_ext_forms")
async def admin_ext_forms(callback: types.CallbackQuery):
    text, kb = await render_forms_screen(0)
    await _show(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("extf_p:"))
async def extf_page(callback: types.CallbackQuery):
    offset = _tail_id(callback.data) or 0
    text, kb = await render_forms_screen(offset)
    await _show(callback, text, kb)
    await callback.answer()


# ── карточка ──────────────────────────────────────────────────────────────────────────────

async def _form_with_stats(form_id: int) -> dict | None:
    for f in await xdb.list_forms():
        if f["id"] == form_id:
            return f
    return None


def _card_text(f: dict, dlg_lines: list[str] | None = None, purpose: str | None = None,
               access_lost: bool = False) -> str:
    status = _status_word(f, access_lost)
    lines = [
        f"📝 <b>{_e(f['title'])}</b>",
        _PLATFORM_LABEL.get(f["platform"], "Форма"),
    ]
    if purpose in PURPOSE_LABELS:
        lines.append(f"🎯 Назначение: {PURPOSE_LABELS[purpose]}")
    if purpose == "registration":
        people = int(f.get("reg_waiting_people") or 0)
        answers = int(f.get("reg_waiting") or 0)
        lines.append(
            f"📝 Заявок из формы: {f.get('reg_done') or 0} · "
            f"ждут /start: {people} чел. по нику, ответов: {answers}"
        )
        missing = int(f.get("reg_missing_fio") or 0)
        if missing:
            lines.append(
                f"⚠️ ФИО не найдено в {missing} ответах: вопрос переименовали или не выбрали. "
                "Ответы сохранены. Откройте «Настройки регистрации» и укажите вопрос ФИО — "
                "заявки создадутся после выбора."
            )
    lines += [
        f"Состояние: {status}",
        f"Ответов: {f['total']}",
        f"Не сопоставлено с делегатом: {f['unmatched']}",
        f"Последний ответ: {_e(f.get('last_answer_at') or 'ещё не было')}",
    ]
    push = f.get("ingest_mode") == "push"
    if push:
        lines.append("Режим: личная форма — ответы присылает интеграция формы")
        if f["total"] == 0:
            lines.append("⏳ Ждёт первый ответ: настройте интеграцию («🔗 Адрес и инструкция») "
                         "или загрузите старые ответы файлом")
        if f.get("push_warning"):
            lines.append(f"⚠️ {_e(f['push_warning'])}")
    elif f.get("last_sync_at"):
        lines.append(f"Последняя сверка: {_e(f['last_sync_at'])}")
    if f.get("sync_error"):
        lines.append(f"⚠️ Ошибка сверки: {_e(f['sync_error'])}")
    lines.append(f"Вкладка таблицы: {_e(f['mirror_tab']) if f.get('mirror_tab') else 'не выбрана'}")
    if f.get("mirror_error"):
        lines.append(f"⚠️ Вкладка: {_e(f['mirror_error'])}")
    lines.append("Уведомления о новых ответах: " + ("включены" if f.get("notify") else "выключены"))
    lines.extend(dlg_lines or ())
    return "\n".join(lines)


def _card_kb(f: dict, dlg_button: InlineKeyboardButton | None = None,
             purpose: str | None = None) -> InlineKeyboardMarkup:
    fid = f["id"]
    rows: list[list[InlineKeyboardButton]] = []
    if purpose in PURPOSE_LABELS:
        rows.append([_btn(f"🎯 Назначение: {PURPOSE_LABELS[purpose]}", f"extf_purpose:{fid}")])
    if purpose == "registration":
        rows.append([_btn("📝 Настройки регистрации", f"extf_reg:{fid}")])
    if f["status"] == "active":
        rows.append([_btn("⏸ Поставить на паузу", f"extf_pause:{fid}")])
    elif f["status"] == "paused":
        rows.append([_btn("▶️ Возобновить", f"extf_resume:{fid}")])
    notify_text = "🔔 Уведомления о новых ответах: " + ("вкл" if f.get("notify") else "выкл")
    rows.append([_btn(notify_text, f"extf_notify:{fid}")])
    if f.get("ingest_mode") == "push":
        rows.append([_btn("📥 Загрузить старые ответы", f"extf_import:{fid}")])
        rows.append([_btn("🔑 Вопросы ника и телефона", f"extf_pkeys:{fid}")])
    rows.append([_btn("📋 Вкладка таблицы", f"extf_tab:{fid}")])
    if f["platform"] == "yandex":
        rows.append([_btn("🔗 Адрес и инструкция", f"extf_hook:{fid}")])
    if dlg_button is not None:
        rows.append([dlg_button])
    if f["status"] != "disabled":
        rows.append([_btn("⛔ Отключить", f"extf_disable:{fid}")])
    if f["total"] > 0:
        rows.append([_btn("🗑 Удалить собранное", f"extf_purge:{fid}")])
    rows.append([_back("admin_ext_forms")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def render_form_card(message_or_callback, form_id: int, *, edit: bool = True) -> bool:
    """Рисует карточку формы; False — формы больше нет. Экспорт для мастера подключения."""
    f = await _form_with_stats(form_id)
    if f is None:
        return False
    uid = getattr(getattr(message_or_callback, "from_user", None), "id", None)
    dlg_lines, dlg_button = await _delegations_block(f, uid)
    purpose = await purpose_of(f)
    lost = _access_lost(f) or (
        f.get("platform") == "yandex" and f.get("status") == "active" and await _yandex_connection_lost()
    )
    await _show(message_or_callback, _card_text(f, dlg_lines, purpose, lost),
                _card_kb(f, dlg_button, purpose), edit=edit)
    return True


async def _delegations_block(f: dict, uid: int | None) -> tuple[list[str], InlineKeyboardButton | None]:
    """Строка «🏫 Делегации: …» и кнопка перехода к настройке — только у формы, относящейся к
    делегациям: подключение формы делегации не включает, и без этой строки менеджер считал их
    работающими. Кнопку видит только держатель `moderate_reg` (экран делегаций под ним)."""
    st = await form_delegation_state(f)
    if not st["relevant"]:
        return [], None
    if st["armed_here"]:
        line = "🏫 Делегации: включены"
    elif st["armed_other_title"] is not None:
        line = f"🏫 Делегации: включены для формы «{_e(st['armed_other_title'])}»"
    else:
        line = "🏫 Делегации: выключены"
    button = None
    if uid is not None and await has_capability(uid, "moderate_reg"):
        from handlers.delegations.admin_delegations import delegations_locked  # ленивый: порядок регистрации
        from services.delegations.delegations import delegation_form_id
        free = await delegation_form_id() is None and not await delegations_locked(uid)
        button = _btn("🏫 Настроить делегации", f"dlg_form:{f['id']}" if free else "admin_delegations")
    else:
        line += " — настраивает менеджер с правом «📋 Модерация заявок»: «📋 Заявки → 🏫 Делегации»"
    lines = [line]
    if st["stale_off"]:
        lines.append("⚠️ В форме есть вопрос про вуз, а делегации выключены больше суток — "
                     "бот не одобряет делегатов из этой формы.")
    return lines, button


async def _open_card(callback: types.CallbackQuery, answer_text: str | None = None) -> int | None:
    form_id = _tail_id(callback.data)
    if form_id is None or not await render_form_card(callback, form_id):
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return None
    await callback.answer(answer_text)
    return form_id


@router.callback_query(F.data.startswith("extf_card:"))
async def extf_card(callback: types.CallbackQuery):
    await _open_card(callback)


@router.callback_query(F.data.startswith("extf_pause:"))
async def extf_pause(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    f = await xdb.get_form(form_id) if form_id is not None else None
    if f is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    if f["status"] == "active":
        await xdb.set_form_status(form_id, "paused")
    await _open_card(callback, "Приём ответов на паузе.")


@router.callback_query(F.data.startswith("extf_resume:"))
async def extf_resume(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    f = await xdb.get_form(form_id) if form_id is not None else None
    if f is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    # Отключённую форму возобновлять нельзя: интеграцию в самой форме менеджер уже убрал.
    if f["status"] == "paused":
        await xdb.set_form_status(form_id, "active")
    await _open_card(callback, "Приём ответов возобновлён.")


@router.callback_query(F.data.startswith("extf_notify:"))
async def extf_notify(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    f = await xdb.get_form(form_id) if form_id is not None else None
    if f is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    if f.get("notify"):
        await xdb.set_form_notify(form_id, False)
        note = "Уведомления выключены."
    else:
        # notified_at = «сейчас»: иначе первая же рассылка принесла бы пачку старых ответов.
        await xdb.set_form_notified(form_id, msk_now().strftime("%Y-%m-%d %H:%M:%S"))
        await xdb.set_form_notify(form_id, True)
        note = "Уведомления включены: сообщу только о новых ответах."
    await _open_card(callback, note)


# ── отключение ────────────────────────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("extf_disable:"))
async def extf_disable(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    f = await xdb.get_form(form_id) if form_id is not None else None
    if f is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    n = await xdb.count_answers(form_id)
    text = (
        f"⛔ <b>Отключить форму «{_e(f['title'])}»?</b>\n\n"
        f"Новые ответы перестанут приниматься. Собранные {n} анкет останутся в боте и в таблице."
    )
    if f["platform"] == "yandex":
        text += ("\n\nУдалите интеграцию и в самой форме: откройте форму в Яндекс Формах → "
                 "«Интеграции» → уберите адрес бота. Иначе Яндекс продолжит присылать ответы.")
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn("⛔ Да, отключить", f"extf_disable_ok:{form_id}")],
        [_btn("Отмена", f"extf_card:{form_id}")],
    ])
    await _show(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("extf_disable_ok:"))
async def extf_disable_ok(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    if form_id is None or await xdb.get_form(form_id) is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    await xdb.set_form_status(form_id, "disabled")
    await _open_card(callback, "Форма отключена. Собранное осталось.")


# ── удаление собранного ───────────────────────────────────────────────────────────────────

@router.callback_query(F.data.startswith("extf_purge:"))
async def extf_purge(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    f = await xdb.get_form(form_id) if form_id is not None else None
    if f is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    n = await xdb.count_answers(form_id)
    text = (
        f"🗑 <b>Удалить собранное по форме «{_e(f['title'])}»?</b>\n\n"
        f"Пропадут {n} анкет из бота, заново они не подтянутся. Строки во вкладке таблицы "
        "останутся — с личными данными, удалите их там сами. Отменить нельзя."
    )
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn("🗑 Да, удалить", f"extf_purge_ok:{form_id}")],
        [_btn("Отмена", f"extf_card:{form_id}")],
    ])
    await _show(callback, text, kb)
    await callback.answer()


@router.callback_query(F.data.startswith("extf_purge_ok:"))
async def extf_purge_ok(callback: types.CallbackQuery):
    form_id = _tail_id(callback.data)
    if form_id is None or await xdb.get_form(form_id) is None:
        await callback.answer("Форма не найдена — обновите список.", show_alert=True)
        return
    deleted = await xdb.delete_form_answers(form_id)
    await _open_card(callback, f"Удалено {deleted} анкет")


# ── ответы делегата ───────────────────────────────────────────────────────────────────────

def _answer_text(item: dict, number: int, total: int) -> str:
    when = item.get("answered_at") or item.get("received_at") or ""
    head = f"📝 <b>{_e(item.get('title'))}</b> · {_e(when)}"
    if total > 1:
        head += f"\nАнкета {number} из {total}"
    body_lines = []
    for q in item.get("payload") or []:
        if not isinstance(q, dict):
            continue
        body_lines.append(f"{_e(q.get('label'))}: {_e(q.get('value'))}")
    body = "\n".join(body_lines)
    room = ANSWER_TEXT_MAX - len(head) - 2
    if len(body) > room:
        body = body[:max(0, room - 1)] + "…"
    return head + "\n\n" + body


@router.callback_query(F.data.startswith("extf_view:"))
async def extf_view(callback: types.CallbackQuery):
    parts = str(callback.data).split(":")
    try:
        tid = int(parts[1])
        offset = int(parts[2]) if len(parts) > 2 else 0
    except (IndexError, ValueError):
        await callback.answer("Не понял, чьи ответы показать.", show_alert=True)
        return
    from services.applications.personal_letter import OTHER_CITY, gate
    if (await gate(callback.from_user.id, tid))[1] == OTHER_CITY:
        await callback.answer(OTHER_CITY, show_alert=True)
        return
    items = await xdb.answers_for_user(tid)
    if not items:
        await callback.answer("У делегата нет ответов во внешних формах", show_alert=True)
        return
    offset = max(0, min(offset, len(items) - 1))
    nav: list[InlineKeyboardButton] = []
    if offset > 0:
        nav.append(_btn("⬅️", f"extf_view:{tid}:{offset - 1}"))
    if offset + 1 < len(items):
        nav.append(_btn("➡️", f"extf_view:{tid}:{offset + 1}"))
    kb = InlineKeyboardMarkup(inline_keyboard=[nav] if nav else [])
    text = _answer_text(items[offset], offset + 1, len(items))
    msg = callback.message
    # С карточки /find ответы приходят отдельным сообщением, чтобы не затирать карточку;
    # листание правит это же сообщение (offset в callback_data).
    if len(parts) > 2:
        await msg.edit_text(text, parse_mode="HTML", reply_markup=kb)
    else:
        await msg.answer(text, parse_mode="HTML", reply_markup=kb)
    await callback.answer()

# Вход через Яндекс и ключи приложения (шов).
from handlers.ext_forms import admin_ext_forms_oauth  # noqa: E402,F401
from handlers.ext_forms import admin_ext_forms_setup  # noqa: E402,F401
from handlers.ext_forms import admin_ext_forms_connect  # noqa: E402,F401
from handlers.ext_forms import admin_ext_forms_push  # noqa: E402,F401
from handlers.ext_forms import admin_ext_forms_purpose  # noqa: E402,F401
