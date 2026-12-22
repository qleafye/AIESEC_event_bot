"""Phase 13 (refac-split-god-files) Plan 01 — safety net BEFORE any handler code moves.

TEST-VALUE-260815.md's "КЛЮЧЕВОЙ ФАКТ": every existing admin/registration test calls a
handler FUNCTION directly, never through the Dispatcher — router registration order, decorator
filters, and middleware attachment are covered by NOTHING. This file closes that gap with two
independent nets:

Task 1 — a golden order+filter snapshot of all FOUR routers (admin, payment, registration,
user_actions), walked in the SAME include order main.py uses. Reuses the exact key-derivation
helpers proven in tests/test_roles_phase8.py (`_decorator_lines`/`_keys_from_decorator`/
`_keys_for_handler`) so the snapshot travels with a handler across a file move — only order,
handler name, and derived filter keys are captured, never line numbers or module paths.

Task 2(a) — a feed_update smoke test that builds the REAL Dispatcher (identical include order)
and drives genuine aiogram Update objects through it, proving cross-router first-match routing
(the exact property every direct-call test bypasses). Task 2(b), the M1 `is_question_reply`
capability-gate regression test, lives in its own file (test_question_reply_gate_260816.py) per
the plan's file mapping.

Drift note (2026-08-18): the plan was authored 2026-08-15 against a smaller admin.py/
registration.py; Phases 14/09.3/7.3 added handlers since (season_*, coinsman_*, city_*,
settings_edit_city*, menu_reset_city*, rereg_start, recall_*, ...). The golden snapshot below
was captured by RUNNING the enumeration helper against CURRENT HEAD (0a76d7e), not transcribed
from the plan — it is authoritative for today's code, not the plan's stale example.

Drift note (2026-08-19, quick 260819-gtl, task title + cover photo): 15 handlers appended
(292 -> 307), re-captured by RUNNING `_build_snapshot_lines()` against HEAD after the quick
task's changes -- diffed against the prior 292-line snapshot to confirm every pre-existing
line stayed byte-for-byte identical in the same relative order (pure appends, no reorders):
admin.router gained `game_task_title_step`/`game_task_photo_step`/`game_task_photo_step_invalid`
(GameTaskCreate wizard's new title-first/photo steps), `cancel_game_task_edit`/
`game_task_edittitle_step`/`game_task_editphoto_step`/`game_task_editphoto_invalid`
(new GameTaskEdit point-edit flow), `game_task_photo_skip`/`game_task_edit_screen`/
`game_task_edittitle_start`/`game_task_editphoto_start`/`game_task_removephoto` (new
moderate_game callbacks); user_actions.router gained `mytask_open`/`mytask_back` (the new
delegate task-card open/back-navigation flow).

Drift note (2026-09-13, квик 260913-16o, подтверждение выключения модерации): 2 хендлера
вставлены (496 -> 498), re-captured by RUNNING `_build_snapshot_lines()` against HEAD and
diffed against the prior 496-line snapshot -- pure insert, zero reorders: admin.router gained
`approval_auto_go`/`approval_auto_no` (шов `handlers/settings/admin_settings_audit.py`), встав СРАЗУ
после `toggle_reg_form_haptics` (хвост шва `admin_reg_form`, который тот же шов-модуль
`admin_settings_audit` импортирует следующим по цепочке `admin_sections.py`) и ПЕРЕД
`sync_sheet` (первый хендлер, который `handlers/admin.py` импортирует напрямую после
`admin_settings` в своём собственном теле) -- НЕ в хвосте всего admin.router, вопреки
изначальному предположению плана: реальная точка вставки определяется цепочкой импортов
(`admin_settings.py` -> ... -> `admin_sections.py` -> `admin_reg_form` -> тут), не позицией
файла на диске.

Дрифт-нота (2026-09-14, квик 260914-rgq, список заявок): 2 хендлера вставлены (515 -> 517),
re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed against the prior
515-line snapshot -- pure insert, zero reorders: admin.router gained `admin_app_list_open`/
`apl_page` (шов `handlers/applications/admin_app_list.py`, экран «📇 Список заявок»), точка вставки — хвост
цепочки импортов `admin_sections.py` СРАЗУ ПОСЛЕ `admin_lookup` и ПЕРЕД `sync_sheet` (тот же
хвостовой приём, что у соседних швов раздела «📋 Заявки»). Плановый текст этой задачи оценивал
базу в 498 -> 500 строк по состоянию на момент авторства плана; фактическая база на HEAD
исполнения — 515 (после 30-07, задача 4), снимок пересчитан механически, не по плановой
арифметике.

Дрифт-нота (2026-09-14, квик 260914-rgr, задача 2, экран «💬 Чат»): 5 хендлеров вставлены
(517 -> 522), re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed
against the prior 517-line snapshot -- pure insert, zero reorders: admin.router gained
`admin_chat`/`chat_chat_tracking_toggle`/`chat_refresh_now`/`chat_unbind`/`chat_unbind_go`
(шов `handlers/admin_chat.py`), точка вставки — хвост цепочки импортов `admin_sections.py`
СРАЗУ ПОСЛЕ `admin_app_list` и ПЕРЕД `sync_sheet` (тот же хвостовой приём, что у соседнего
шва «📇 Список заявок» выше).

Дрифт-нота (2026-09-15, правка «привязка через личку админа»): -6/+1 (523 -> 518).
`handlers/admin_chat.py` снесён целиком (экран «💬 Чат» больше не существует — привязка
чата идёт через личку промоутера, `handlers/chat/group_chat.py`), из admin.router ушли все шесть
его хендлеров (пять из квика 260914-rgr + `chat_broadcast_out` отдельной задачи 3); взамен
`handlers/settings/admin_settings.py` получил один общий тумблер `toggle_chat_tracking_enabled`,
вставший в хвост блока простых `_toggle_module_setting` тумблеров, сразу после
`toggle_quiet_hours`. Пересчитано RUNNING `_build_snapshot_lines()` и сверено diff'ом с
прежним 523-строчным снапшотом.

Дрифт-нота (2026-09-24, ревью «аудит ключей после 8c0d8af»): +10 хендлеров, чистая вставка
(723 -> 733), пересчитано RUNNING `_build_snapshot_lines()` и сверено diff'ом с прежним
723-строчным снапшотом. Экран «⚙️ Тексты и тайминги» SOS — пять хендлеров
(`asos_settings_open`/`asos_noop`/`asos_set_delay`/`asos_delay_custom_start`/
`asos_settings_edit_start`, `handlers/forum/admin_sos.py`) вставлены сразу после `sos_resolve`
(конец файла admin_sos.py, но раньше `handlers/forum/session_feedback.py` в цепочке импортов —
message-хендлер `admin_reply_to_sos` в поток callback_query не попадает вовсе, поэтому
текстовое «в хвосте файла» и «место в снапшоте» не совпадают). Экран «⭐ Отзывы о сессиях»
— пять хендлеров (`prog_fbset_open`/`prog_fbtoggle`/`prog_fbdelay`/`prog_fbdelay_custom_start`/
`prog_fbtext_edit`, `handlers/forum/session_feedback.py`) вставлены сразу после `prog_fbc_open`
(тот же файл, простое добавление в хвост).

Дрифт-нота (2026-10-10, приёмка 09.10, свободный текст на сводке): +1 хендлер, чистая вставка —
`process_confirm_other` (`handlers/reg/reg_flow.py`) сразу после `process_confirm_edit`: всё, кроме
«Всё верно»/«Изменить», в состоянии сводки получает подсказку вместо тишины.

Drift note (2026-10-28, делегации в одном месте): +1 хендлер `dlg_off_alert` (тумблер
«🔔 Напоминать о выключенных делегациях» на экране «🏫 Делегации») вставлен после `dlg_game`;
1368 -> 1369, re-captured by RUNNING `_build_snapshot_lines()`, pure insert, zero reorders.

Drift note (2026-10-28, назначение внешней формы): +10 хендлеров — `extf_newp` (шаг «🎯 Для чего
эта форма?» мастера подключения, handlers/ext_forms/admin_ext_forms_connect.py, после
`extf_keys_ok`) и `extf_purpose`/`extf_purpose_set`/`extf_purpose_ok`/`extf_reg`/`extf_regq`/
`extf_regqset`/`extf_regcity`/`extf_regcityset`/`extf_regappr` (новый шов
handlers/ext_forms/admin_ext_forms_purpose.py, после хендлеров admin_ext_forms_push);
1369 -> 1379, re-captured by RUNNING `_build_snapshot_lines()`, pure insert, zero reorders.
"""
import asyncio
import time
from contextlib import contextmanager

from aiogram import Bot, Dispatcher
from aiogram.dispatcher.event.bases import UNHANDLED
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from tests.test_roles_phase8 import _keys_for_handler, _roles_ready

from handlers import admin as admin_mod
from handlers import payment as payment_mod
from handlers import registration as registration_mod
from handlers import user_actions as user_actions_mod
from handlers.states import Broadcast

ADMIN_ID = 900801
STRANGER_ID = 900804

# main.py:304-308 — the exact wiring order this whole plan protects. A correct split keeps
# this list byte-for-byte identical (one shared router object per god-file); ANY reorder is a
# T-13-02 threat-register violation.
_ROUTERS_IN_MAIN_ORDER = [
    ("admin", admin_mod),
    ("payment", payment_mod),
    ("registration", registration_mod),
    ("user_actions", user_actions_mod),
]


# ── Task 1: order + filter snapshot ─────────────────────────────────────────────────────────

def _iter_router_handlers(router_name, router_module):
    router = router_module.router
    for observer_name in ("message", "callback_query"):
        observer = getattr(router, observer_name)
        for handler_obj in observer.handlers:
            yield router_name, observer_name, handler_obj


def _build_snapshot_lines():
    """One line per registered handler, in router-include-order then observer.handlers order
    (both authoritative — observer.handlers order IS aiogram's own first-match dispatch order).
    Format: "router|observer|handler_name|key1,key2,..." — no line numbers, no module paths."""
    lines = []
    for router_name, router_module in _ROUTERS_IN_MAIN_ORDER:
        for r_name, observer_name, handler_obj in _iter_router_handlers(router_name, router_module):
            name = handler_obj.callback.__name__
            keys = _keys_for_handler(handler_obj, observer_name)
            lines.append(f"{r_name}|{observer_name}|{name}|{','.join(keys)}")
    return lines


# GOLDEN — captured 2026-08-18 against HEAD 0a76d7e (handlers/admin.py 7868 lines,
# handlers/registration.py 3461 lines) by running _build_snapshot_lines() once against the
# unrefactored code. 292 handlers total across all four routers. Any reorder, dropped handler,
# or changed filter literal changes this list and fails the assert below — that IS the point.
#
# Drift note (2026-08-19, Phase 16-01, GAME-UI-01): 5 handlers appended (307 -> 312),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD after this plan's changes --
# diffed against the prior 307-line snapshot to confirm every OTHER pre-existing line stayed
# byte-for-byte identical in the same relative order (pure appends + 2 in-place key renames,
# no reorders): user_actions.router gained `gbal_history`/`gbal_top`/`gbal_back` (new «🪙
# Баланс» screen: history pagination / top-10 leaderboard / back-to-summary) and
# `gtasks_page`/`gtasks_noop` (new list-pagination nav row). `mytask_open`/`mytask_back` are
# NOT new handlers -- only their decorator filter literal changed (CONTEXT.md `<specifics>`
# rename `mytask:` -> `gtask_open:`, `mytask_back` -> `gtasks_back:N`), so their derived "keys"
# column changed in place at the SAME position, not appended as a new line.
#
# Drift note (2026-08-20, Phase 16-02, GAME-UI-02): 2 handlers appended (312 -> 314),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD after this plan's changes and
# diffed against the prior 312-line snapshot -- every pre-existing line byte-for-byte identical
# in the same relative order, no reorders, no key changes: user_actions.router gained
# `gs_remove_last` («🗑 Убрать последнее» -- pop of the FSM draft) and `gs_cancel` (inline
# «❌ Отмена» on the counter message), both GameSubmit.proof-gated, registered right after
# `finalize_game_submission` (gs_done) so the gs_* group stays contiguous. `_game_done_kb` was
# never a router handler -- its removal changes no line.
#
# Drift note (2026-08-20, Phase 16-03, GAME-UI-03): 15 handlers appended (314 -> 329),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD after this plan's changes and
# diffed against the prior 314-line snapshot -- every pre-existing line byte-for-byte identical
# in the same relative order, no reorders, no key changes (pure appends). All 15 live in the
# NEW seam module handlers/game/admin_game_tasks.py (imported in admin.py right after
# admin_gamification, so they land last among admin.router's handlers): message observers
# `game_task_editdesc_step`/`game_task_editcoins_step`/`game_task_editdeadline_step`
# (GameTaskEdit text/coins/deadline point-edits); callback observers
# `game_task_editdesc_start`/`game_task_editcoins_start`/`game_task_editdeadline_start`/
# `game_task_editdeadline_preset`/`game_task_editdeadline_custom` (point-edit entries +
# deadline presets), `game_task_preview`/`game_task_preview_close` («👁 Как видит делегат»),
# `game_task_deadline_preset`/`game_task_deadline_custom` (wizard deadline presets),
# `game_task_wizard_edit_menu`/`game_task_wizard_back`/`game_task_wizard_edit_field` (final-step
# «✏️ Изменить» field menu). handlers/game/game_task_wizard.py (extracted pure helpers) and the
# admin_gamification.py rewrites (list/archive/edit-card/confirm-kb) add or reorder no handler.
#
# Drift note (2026-08-20, Phase 16-04, GAME-UI-03): 1 handler inserted (329 -> 330),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed against the prior
# 329-line snapshot -- every pre-existing line byte-for-byte identical, no reorders, no key
# changes. The ONE new line is `coinsman_amount_step_pick` (`coinsman_amount:*`, the quick-pick
# amount buttons of «🪙 Монеты вручную»), registered in admin_gamification.py right after
# `coinsman_amount_step` -- i.e. it lands at its registration position between
# `coinsman_sign_step` and `coinsman_confirm` (an in-place insertion, not a tail append; its
# filter literal is unique, so first-match semantics of every neighbour are unaffected).
# handlers/game/game_review_render.py (extracted pure renders/keyboards, no router) and the
# seam-import chain change (admin_game_tasks is now imported from admin_gamification's tail,
# not from admin.py -- makes the order identical for every module import order) add or
# reorder no handler.
# Drift note (2026-08-19, quick 260819, preselect landing toggle): 1 handler inserted (330 -> 331),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed against the prior
# 330-line snapshot -- every pre-existing line byte-for-byte identical, no reorders, no key
# changes. The ONE new line is `toggle_preselect_enabled` («🎯 Предотбор по таблице» on/off
# button of the «⚙️ Настройки» landing), registered in admin_settings.py right after
# `toggle_party_fork_question` -- an in-place insertion among the sibling module toggles; its
# filter literal is unique (F.data == "toggle_preselect_enabled"), so first-match semantics of
# every neighbour are unaffected.
# Drift note (2026-08-19, quick 260819, coinsman quick-pick catch-all): 1 handler inserted
# (331 -> 332), re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed against
# the prior 331-line snapshot -- every pre-existing line byte-for-byte identical, no reorders,
# no key changes. The ONE new line is `coinsman_amount_stale` (`coinsman_amount:*`, NO state
# filter), registered in admin_gamification.py right AFTER `coinsman_amount_step_pick` -- the
# order matters: first-match gives the CoinsManual.amount-gated handler precedence, and the
# catch-all only takes taps outside that state (stale «Или выберите сумму:» keyboard), so no
# neighbour's semantics change.
# Drift note (2026-08-19, quick 260819, scheduler/reminder keys in registry): 2 handlers
# inserted (332 -> 334), re-captured by RUNNING `_build_snapshot_lines()` against HEAD and
# diffed against the prior 332-line snapshot -- every pre-existing line byte-for-byte
# identical, no reorders, no key changes. The two new lines are `toggle_pending_reminder`
# («📋 Сводка о заявках») and `toggle_nudge_enabled` («⏰ Догонялка анкет»), the landing on/off
# buttons for pending_reminder_enabled / nudge_enabled (now declared enum in SETTINGS_SCHEMA),
# registered in admin_settings.py right after `toggle_preselect_enabled` -- in-place insertion
# among the sibling module toggles; both filter literals are unique.
# Drift note (2026-08-22, quick 260822, списочные настройки по пунктам): 5 handlers inserted
# (334 -> 339), re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed
# against the prior 334-line snapshot -- every pre-existing line byte-for-byte identical, no
# reorders, no key changes. All five live in the NEW seam module handlers/settings/admin_settings_lists.py
# (imported as the last statement of admin_settings.py, so they land right after its last
# handler, before admin_cities): message observer `settings_list_add_item`
# (EditSetting.waiting_for_list_item -- a NEW state, so `settings_edit_value` on
# waiting_for_value is unaffected) and callback observers `settings_list_add_start`
# («➕ Добавить пункт»), `settings_list_del_pick` («🗑 Удалить пункт» picker),
# `settings_list_rm_go` (tap on an item) and `settings_list_replace_start` («✏️ Заменить список
# целиком»). Filter literals are unique prefixes (settings_list_del: vs settings_list_rm:).
# Drift note (2026-08-22, quick: дайджест сдач геймы): 1 handler inserted (339 -> 340 после слияния с «➕ пункт»),
# re-captured by RUNNING `_build_snapshot_lines()` and diffed against the prior snapshot --
# pure insertion, no reorders. The new line is `toggle_game_submit_notify` (тумблер
# «каждую сдачу отдельно / пачкой» на экране «🎮 Геймификация»), registered in
# admin_gamification.py right after `show_game_review`; the filter literal is unique.
#
# Drift note (2026-08-22, quick consent-versioning): 2 handlers added (340 -> 342 после слияния с «➕ пункт» и дайджестом), re-captured
# by RUNNING `_build_snapshot_lines()` and diffed against the prior 334-line snapshot -- every
# pre-existing line byte-for-byte identical in the same relative order. admin.router gained
# `toggle_consent_recollect` (seam handlers/regform/admin_consent.py, imported at the tail of
# admin_settings.py -> lands right after the settings block, before admin_cities);
# registration.router gained `consent_renew_accept` (seam handlers/reg/reg_consent.py, imported
# after reg_steps -> last in registration.router).
#
# Drift note (2026-08-22, Phase 15-02, D-19 dashboard settings screen): 2 handlers appended
# (362 -> 364), re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed
# against the prior 362-line snapshot -- every pre-existing line byte-for-byte identical in
# the same relative order, pure appends, no reorders. The two new lines are
# `open_dashboard_settings` (`admin_dashboard_settings`, opens «📊 Дашборд») and
# `toggle_dashboard_block` (`dash_block:*`, flips one of the eight block toggles), both in the
# NEW seam module handlers/settings/admin_dashboard.py, imported at the tail of admin_settings.py right
# after admin_settings_lists -> land last among admin.router's handlers.
#
# Drift note (2026-08-23, Phase 19-08, D-06/D-10): 13 handlers appended (364 -> 376),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD and diffed against the prior
# 364-line snapshot -- every pre-existing line byte-for-byte identical in the same relative
# order, pure appends/insertions, no reorders. admin.router gained 12 lines from the NEW seam
# module handlers/settings/admin_miniapp.py («🎨 Оформление» Mini App screen), imported at the tail of
# admin_settings.py right after admin_dashboard: message observers `miniapp_accent_step`/
# `miniapp_logo_step`/`miniapp_logo_step_invalid` (own small FSM group MiniAppTheme, land
# right after admin_settings_lists's `settings_list_add_item` in the message bucket — no
# OTHER message handler moves, since admin_dashboard itself registers none) and callback_query
# observers `open_miniapp_settings`/`toggle_miniapp_enabled`/`toggle_miniapp_staff_only`/
# `toggle_miniapp_section`/`miniapp_edit_accent_start`/`miniapp_edit_logo_start`/
# `miniapp_remove_logo`/`miniapp_cancel_edit` (land right after `toggle_dashboard_block`).
# user_actions.router gained 1 line, `open_miniapp_button` (reply-button «📱 Приложение» ->
# inline web_app), registered at the very tail of handlers/user_actions.py, right after
# `process_question` -> lands last among user_actions.router's message handlers, before the
# gbal_*/gtask_* callback_query block.
#
# Drift note (2026-08-24, Phase 19.1-07, D-20): net +10 handlers (376 -> 386), re-captured by
# RUNNING `_build_snapshot_lines()` against HEAD and diffed against the prior 376-line snapshot
# -- every OTHER pre-existing line byte-for-byte identical in the same relative order (verified
# by diffing both snapshots with every `miniapp` line filtered out first — zero remaining
# diff). Second seam `handlers/settings/admin_miniapp_theme.py` (пресеты BlueBook/YouLead/Своя + ручки
# кастома D-04) imported at the tail of admin_settings.py right after admin_miniapp, replacing
# the old accent/logo edit flow that used to live in admin_miniapp.py itself:
# REMOVED (7, admin_miniapp.py): message `miniapp_accent_step`, `miniapp_logo_step`,
# `miniapp_logo_step_invalid`; callback_query `miniapp_edit_accent_start`,
# `miniapp_edit_logo_start`, `miniapp_remove_logo`, `miniapp_cancel_edit` — accent editing is
# now `miniapp_theme_color:accent` and logo upload/remove is `miniapp_theme_photo:logo` /
# `miniapp_theme_remove_photo:logo` in the new seam, both under the SAME FSM group
# (`MiniAppTheme`, now with 10 fields instead of 2: `logo`, `color`, `logo_dark`, `cover`,
# `cover_dark`, 4× `sticker_*`, `coin_icon`).
# ADDED (17, admin_miniapp_theme.py): message `miniapp_theme_color_step` (one text-input state
# shared by all three color handles, handle carried in `state.get_data()`),
# `miniapp_theme_photo_step`/`miniapp_theme_photo_step_invalid` (one `StateFilter(*9 states)`
# pair covering all nine photo slots — logo×2, cover×2, sticker×4, coin_icon — instead of 9
# near-duplicate per-slot handlers, kept regex-derivable by spelling every `MiniAppTheme.*`
# token out literally on the SAME physical `@router.message(...)` line, since
# `_decorator_lines()` only reads lines starting with `"@router."`); callback_query
# `open_miniapp_theme` (entry from admin_miniapp.py's new «🎭 Пресеты и ручки оформления»
# button), `miniapp_theme_noop` («Своя» marker tap), `miniapp_theme_cancel_edit` (shared
# cancel for every text/photo edit in this seam), `miniapp_preset_pick`/`miniapp_preset_apply`/
# `miniapp_preset_cancel` (preset tap -> preview photo/text fallback -> confirm),
# `miniapp_theme_reset_start`/`miniapp_theme_reset_go` (reset-to-preset confirm), colors
# `miniapp_theme_color_start`, font `miniapp_theme_font_pick`, toggles
# `miniapp_theme_toggle_playful`/`miniapp_theme_toggle_pattern`, and the two prefix-dispatched
# asset entries `miniapp_theme_photo_start`/`miniapp_theme_remove_photo` (cover all nine slots
# via callback_data suffix, same `toggle_miniapp_section`-style dispatch already used one seam
# over). Net: -7 + 17 = +10 lines (376 -> 386).
# Drift note (2026-08-31, Phase 20, 20-01): +1 handler (386 -> 387) -- хвостовой seam-импорт
# handlers/settings/admin_sections.py в конце handlers/settings/admin_settings.py регистрирует один
# `show_admin_section` (admin_sec:*). Снапшот ПЕРЕСНЯТ прогоном `_build_snapshot_lines()`
# против HEAD и сдиффен с прежним 386-строчным: единственное изменение -- вставка одной
# строки после хвоста admin_miniapp_theme (конец цепочки швов admin_settings), все
# существующие строки остались байт-в-байт на прежних местах в прежнем порядке.
# Drift note (2026-09-02, Phase 21, 21-07 Task 1): +1 handler (387 -> 388) -- новый tail-
# хендлер `appr_history` (кнопка «🕓 История» в карточке заявки, D-15) дописан в самый конец
# handlers/applications/admin_moderation.py, поэтому встал сразу после `rcpt_view` (последний хендлер
# этого шва) и перед `show_admin_settings_guide` (первый хендлер следующего шва,
# admin_roles.py). Снапшот ПЕРЕСНЯТ прогоном `_build_snapshot_lines()` и сдиффен с прежним
# 387-строчным -- единственное изменение: одна вставленная строка, всё остальное на прежних
# местах в прежнем порядке.
# Drift note (2026-09-02, Phase 21, 21-07 Task 2): +1 handler (388 -> 389) -- новый
# `toggle_reg_edit_remoderation` («Изменённая анкета — снова на модерацию», D-12) дописан в
# handlers/settings/admin_settings.py сразу после `toggle_nudge_enabled` (тот же принцип, что и у
# соседних тумблеров: физическая позиция декоратора в файле = позиция в этом снапшоте), поэтому
# встал между `toggle_nudge_enabled` и `toggle_payment_reminders`. Снапшот ПЕРЕСНЯТ прогоном
# `_build_snapshot_lines()` и сдиффен с прежним 388-строчным -- единственное изменение: одна
# вставленная строка, всё остальное на прежних местах в прежнем порядке.
# Drift note (2026-09-02, Phase 21, 21-09 Task 3): +3 handlers (389 -> 392) -- новый шов
# handlers/reg/reg_resume.py («▶️ Продолжить с шага N / 🔄 Заново», D-18) импортируется ПОСЛЕДНИМ в
# конце handlers/registration.py (после reg_flow/reg_steps/reg_consent), поэтому его три
# callback_query-хендлера (reg_resume_continue/reg_resume_restart/reg_resume_restart_yes)
# встали в САМЫЙ ХВОСТ registration.router, сразу после `consent_renew_accept` и перед первой
# строкой user_actions.router. Снапшот ПЕРЕСНЯТ прогоном `_build_snapshot_lines()` и сдиффен с
# прежним 389-строчным -- единственное изменение: три вставленные строки подряд, всё остальное
# на прежних местах в прежнем порядке.
# Drift note (2026-09-02, quick 260902-tzh): +5 handlers (392 -> 397) -- карточка заявки по
# единой схеме анкеты: новый tail-хендлер `appr_full` («📄 Полная анкета» при переполнении
# карточки, moderation_card.fit_card) дописан в самый конец handlers/applications/admin_moderation.py сразу
# после `appr_history`; новый шов handlers/applications/admin_modcard.py (экран «🧾 Поля карточки заявки» —
# `modcard_open`/`modcard_toggle`/`modcard_limit`/`modcard_noop`) импортируется ПОСЛЕДНИМ в
# конце handlers/applications/admin_moderation.py (после appr_full), поэтому все пять встали подряд между
# `appr_history` и `show_admin_settings_guide` (первый хендлер следующего шва, admin_roles.py).
# Снапшот ПЕРЕСНЯТ прогоном `_build_snapshot_lines()` и сдиффен с прежним 392-строчным --
# единственное изменение: пять вставленных строк подряд, всё остальное на прежних местах в
# прежнем порядке.
#
# Drift note (quick 260902-vth, 397 -> 400): новый шов `handlers/sheets/admin_sheet_logs.py` (экран
# «🕓 Журналы в таблицу», раздел «📊 Данные») импортируется ПОСЛЕДНИМ в хвосте
# handlers/settings/admin_sections.py (после его собственного `show_admin_section`) — три хендлера
# (sheet_logs_open/sheet_logs_autosync_toggle/sheet_logs_sync_go) встали строго между
# `show_admin_section` и `show_admin_cities` (первый хендлер следующего шва). Пересъёмка
# `_build_snapshot_lines()` + diff с прежним 397-строчным подтвердили: чистая вставка трёх
# строк, весь остальной порядок байт-в-байт тот же.
#
# Drift note (module-size split, 414 handlers unchanged -- REORDER, not insert/delete):
# handlers/regform/admin_reg_config.py (1451 lines, over tests/test_module_size_convention_260816.py's
# DEFAULT_CEILING) was split. `show_reg_questions`/`toggle_reg_question`/`reg_q_track_switch`/
# `toggle_party_question`/`toggle_short_question`/`reg_resume_mode_toggle`/`reg_q_reset_city`/
# `reg_q_reset_city_go`/`reg_q_noop`/`reg_questions_back`/`admin_reg_prompts`/
# `reg_prompt_track_switch`/`reg_prompt_edit`/`reg_prompt_rst`/`reg_prompt_rst_go` moved to the
# new `handlers/regform/admin_reg_percity.py` seam, which imports the three `_refresh_*_sheet_header`
# helpers back from admin_reg_config.py at module level (that module loads FIRST in
# handlers/admin.py's seam-import order) — so admin_reg_percity's own handlers now register
# AFTER admin_reg_config's remaining `admin_event_preset`/`preset_apply`/`preset_confirm`/
# `show_menu_buttons`/`toggle_menu_button`/`menu_buttons_back`/`menu_reset_city`/
# `menu_reset_city_go` (previously interleaved: questions, then event-preset, then prompts,
# then menu, in one file). All 15 moved handlers keep their OWN relative order (questions
# block, then prompts block, unchanged internally) and every filter/name is byte-identical --
# only the block-level position shifted. Re-captured by RUNNING `_build_snapshot_lines()`
# against HEAD after the split and diffed against the prior 414-line snapshot: zero insertions/
# deletions, one block relocated (confirmed by counting `reg_q`/`preset`/`menu_`/`reg_prompt`/
# `reg_questions`/`admin_event_preset`/`admin_reg_prompts` occurrences before/after -- same 23
# lines, same internal order within each of the two sub-blocks).
#
# Drift note (module-size split, admin_settings.py, 414 handlers unchanged -- REORDER only):
# `sync_sheet`/`rebuild_sheet_confirm`/`rebuild_sheet` (admin_settings.py, 2211 lines, over its
# KNOWN_OVERAGES ceiling of 2174) moved to the new `handlers/sheets/admin_sheets.py` seam, imported
# right after `admin_settings` in handlers/admin.py -- these three handlers now register right
# after everything else that stayed in admin_settings.py (previously mid-file, right after
# `cancel_edit_setting_callback` and before `settings_back_to_admin`). Re-captured by RUNNING
# `_build_snapshot_lines()` against HEAD and diffed against the prior 414-line snapshot: zero
# insertions/deletions, the same three lines relocated from right before `settings_back_to_admin`
# to right after `sheet_logs_sync_go` (and before `show_admin_cities`), all other lines
# byte-for-byte identical in the same order.
# Drift note (Phase 30, 30-01, A2-08, 487 -> 496 handlers -- PURE APPEND): девять новых
# callback-хендлеров тумблеров «Анкета 2.0» (`handlers/regform/admin_reg_form.py`, шов, декорирующий
# общий `admin.router`, импортируется последним в хвостовой цепочке `handlers/settings/admin_sections.py`
# -- сразу после `admin_quiet_hours`) регистрируются ПОСЛЕ `admin_quiet_hours` и ПЕРЕД
# `admin_sync_sheet` (`handlers/sheets/admin_sheets.py`, импортируется в `handlers/admin.py` только
# после того, как весь хвост `admin_settings.py`, включая `admin_sections`, отработал).
# Re-captured by RUNNING `_build_snapshot_lines()` against HEAD after this plan's changes и
# diffed против прежнего 487-строчного снимка (`difflib.SequenceMatcher`): ровно одна вставка
# из 9 строк в позиции 169, ни одна существующая строка не сдвинулась и не изменилась.
# Drift note (Quick 260919-mlu, Task 3, 524 -> 527 handlers -- PURE APPEND): три новых
# callback-хендлера развилки «была своя вкладка, имя меняется» (`handlers/sheets/admin_sheet_tabs.py`,
# шов, декорирующий общий `admin.router`, импортируется последним в хвостовой цепочке
# `handlers/settings/admin_sections.py` -- сразу после `admin_app_list`) регистрируются ПОСЛЕ
# `apl_page` и ПЕРЕД `sync_sheet`. Re-captured by RUNNING `_build_snapshot_lines()` against
# HEAD after this quick's changes и diffed против прежнего 524-строчного снимка
# (`difflib.SequenceMatcher`): ровно одна вставка из 3 строк в позиции 198, ни одна
# существующая строка не сдвинулась и не изменилась.
# Drift note (Quick 260919-mlu, Task 4, 527 -> 531 handlers -- PURE APPEND): четыре новых
# callback-хендлера массовых кнопок «Добавить/Убрать префикс» (sheet_tabs_prefix_add/_del —
# экран подтверждения, sheet_tabs_prefix_add_go/_del_go — исполнение), тот же шов
# `handlers/sheets/admin_sheet_tabs.py`, встали ПОСЛЕ sheet_tab_newtab_go и ПЕРЕД sync_sheet (та
# же точка регистрации, что у Task 3). Re-captured by RUNNING `_build_snapshot_lines()`
# against HEAD и diffed против прежнего 527-строчного снимка (`difflib.SequenceMatcher`):
# ровно одна вставка из 4 строк в позиции 201, ни одна существующая строка не сдвинулась и
# не изменилась.
# Drift note (Phase 31, план 31-08, задача 1, D-09/D-15/D-16, 531 -> 538 handlers -- PURE
# APPEND): новый шов `handlers/applications/admin_reject_rules.py` («🚫 Правила автоотказа») — задача 1:
# экран списка, общий рубильник, вход в заготовку/своё правило (карточка и FSM-имя/текст —
# задача 2, копирование/удаление — задача 3, БЕЗ новых регистраций хендлеров в этом же файле —
# только заполнение тел уже существующих функций). Импортирован ХВОСТОМ `admin_sections.py`
# СРАЗУ ПОСЛЕ `admin_sheet_tabs` (тот же хвостовой приём, что у соседних швов раздела «📋
# Заявки»). Re-captured by RUNNING `_build_snapshot_lines()` against HEAD и diffed против
# прежнего 531-строчного снимка: 7 новых строк (`admin_reject_rules`/`arr_p`/`arr_master`/
# `arr_t`/`arr_noop`/`arr_new`/`arr_preset`), ни одна существующая строка не сдвинулась и не
# изменилась. Все 7 — callback_query, встали в общем callback_query-бакете СРАЗУ ПОСЛЕ
# `sheet_tabs_prefix_del_go` и ПЕРЕД `sync_sheet`.
# Drift note (Phase 31, план 31-08, задача 2, D-09: карточка правила, 538 -> 549 handlers --
# PURE APPEND): 4 message-хендлера (`arr_text_cancel` зарегистрирован ДВАЖДЫ — на
# `RejectRuleEdit.name` и `RejectRuleEdit.text`, `arr_name_step`/`arr_text_step`) встали в
# message-бакете СРАЗУ ПОСЛЕ `admin_lookup_search_step` и ПЕРЕД `cancel_city_form` — раньше по
# фактическому порядку импорта, чем `handlers/cities/admin_cities.py` (точка вставки определяется
# цепочкой импортов, а не позицией файла на диске); 7 callback_query-хендлеров (`arr_v`/
# `arr_act`/`arr_city`/`arr_citypick`/`arr_track`/`arr_name`/`arr_text`) встали СРАЗУ ПОСЛЕ
# `arr_preset` и ПЕРЕД `sync_sheet`. `arr_t` (`arr_toggle_enabled`) НЕ переехал — его тело
# поправлено (редрей карточки вместо списка), а РЕГИСТРАЦИЯ осталась ровно там же, где её
# поставила задача 1 (сразу после `arr_master`, перед `arr_noop`) — иначе строка золотого
# снимка сдвинулась бы (реордер), а не просто добавилась. Re-captured by RUNNING
# `_build_snapshot_lines()` against HEAD и diffed (`difflib.SequenceMatcher`) против прежнего
# 538-строчного снимка: ровно 2 вставки (4 + 7 строк), 0 удалений, 0 реордеров.
# Drift note (Phase 31, план 31-08, задача 3, D-12/D-26: копирование/удаление, 549 -> 553
# handlers -- PURE APPEND): 4 callback_query-хендлера (`arr_copy`/`arr_copygo`/`arr_d`/
# `arr_dgo`) встали СРАЗУ ПОСЛЕ `arr_text` и ПЕРЕД `sync_sheet` — хвост того же блока
# `handlers/applications/admin_reject_rules.py`, что задача 2. Re-captured by RUNNING
# `_build_snapshot_lines()` against HEAD и diffed (`difflib.SequenceMatcher`) против прежнего
# 549-строчного снимка: ровно одна вставка из 4 строк, 0 удалений, 0 реордеров — этим планом
# 31-08 весь шов `handlers/applications/admin_reject_rules.py` завершён (531 -> 553 суммарно за три коммита).
#
# Drift note (32-06, задача 2, D-29: экран рейтинга волны, 578 -> 579 handlers -- PURE APPEND):
# один новый callback_query-хендлер `show_wave_rating` (`ambwave`) встал в самый хвост
# user_actions.router, сразу после `faq_ask` (последний хендлер файла handlers/user_actions.py
# на момент этого плана) — кнопка «🏅 Рейтинг волны» в списке заданий не несёт wave_id, гейт
# целиком в самом хендлере (T-32-06-01). Re-captured by RUNNING `_build_snapshot_lines()`
# against HEAD и diffed (`difflib.SequenceMatcher`) против прежнего 578-строчного снимка: ровно
# одна вставка из 1 строки, 0 удалений, 0 реордеров.
#
# Drift note (32-06, задача 3, D-24/D-32/D-38: путь/выход/возврат, 579 -> 584 handlers -- PURE
# APPEND): пять новых callback_query-хендлеров (`ambassador_path_pick`/`ambassador_leave_start`/
# `ambassador_leave_cancel`/`ambassador_leave_confirm`/`ambassador_join` — callback'ы
# `ambpath:*`/`ambleave`/`ambleave_no`/`ambleave_go`/`ambjoin`) встали в самый хвост
# user_actions.router, сразу после `show_wave_rating` (последний хендлер файла на момент этого
# плана). Re-captured by RUNNING `_build_snapshot_lines()` against HEAD и diffed
# (`difflib.SequenceMatcher`) против прежнего 579-строчного снимка: ровно одна вставка из 5
# строк, 0 удалений, 0 реордеров.
#
# Drift note (32-10, задача 2, D-06/D-10/D-11: «🌊 Волны» — список + визард создания/копии,
# 584 -> 595 handlers -- PURE APPEND, ДВЕ вставки): 2 message-хендлера
# (`wave_create_dates_step`/`wave_create_intro_step`, state:WaveCreate:*) встали в
# message-бакете СРАЗУ ПОСЛЕ `game_task_editdeadline_step` и ПЕРЕД `poll_wizard_cancel` —
# та же точка, что и остальные хендлеры `handlers/game/admin_game_tasks.py` (правильная позиция
# определяется цепочкой импортов, а не позицией нового файла на диске: `handlers/
# admin_game_waves.py` импортирован В ХВОСТЕ `admin_game_tasks.py`, значит его хендлеры
# регистрируются сразу вслед за последним хендлером этого файла). 9 callback_query-хендлеров
# (`show_wave_card`/`show_wave_list`/`wave_create_start`/`wave_copy_last_start`/
# `wave_create_intro_skip`/`wave_create_redates`/`wave_create_go`/`wave_copy_go`/
# `wave_create_cancel`) встали СРАЗУ ПОСЛЕ `game_task_wizard_edit_field` (последний
# callback-хендлер admin_game_tasks.py) и ПЕРЕД `show_admin_polls`. Re-captured by RUNNING
# `_build_snapshot_lines()` against HEAD и diffed (`difflib.SequenceMatcher`) против прежнего
# 584-строчного снимка: ровно две вставки (2 + 9 строк), 0 удалений, 0 реордеров.
# Drift note (32-10, задача 3: карточка волны — правка/активация/удаление/копия, 595 -> 604
# handlers -- PURE APPEND): `_wave_card_screen`/`show_wave_card` физически определены В ФАЙЛЕ
# РАНЬШЕ визарда создания/копии (задача 2), поэтому их новые хендлеры регистрируются раньше
# по порядку: 3 message-хендлера (state:WaveEdit:*) встали СРАЗУ ПОСЛЕ
# game_task_editdeadline_step и ПЕРЕД wave_create_dates_step; 6 callback_query-хендлеров
# встали СРАЗУ ПОСЛЕ show_wave_card и ПЕРЕД show_wave_list. Пересчитано RUNNING
# `_build_snapshot_lines()` и сверено diff'ом (difflib.SequenceMatcher) с прежним
# 595-строчным снимком: ровно две вставки (3 + 6 строк), 0 удалений, 0 реордеров.
#
# Drift note (32-12, задача 1, D-12/D-28: шаги «Волна»/«Аудитория» визарда задания, 604 -> 606
# handlers -- PURE APPEND): 2 новых callback_query-хендлера (`game_task_wave_step`/
# `game_task_audience_step`, шов `handlers/game/admin_game_tasks.py`) физически определены СРАЗУ
# ПОСЛЕ `game_task_wizard_edit_field` (последний хендлер этого шва) и ПЕРЕД хвостовым импортом
# `handlers/game/admin_game_waves.py` — встали в тот же промежуток порядка, между
# `game_task_wizard_edit_field` и `show_wave_card`. Пересчитано RUNNING
# `_build_snapshot_lines()` и сверено diff'ом (difflib.SequenceMatcher) с прежним 604-строчным
# снимком: ровно одна вставка из 2 строк, 0 удалений, 0 реордеров.
#
# Drift note (план 32-11, D-16/D-17: экран итогов волны, 606 -> 609 handlers -- PURE APPEND):
# 3 новых callback_query-хендлера (`wave_finish_screen`/`wave_finish_confirm`/`wave_finish_go`,
# шов `handlers/game/admin_game_waves.py`) физически определены В ХВОСТЕ файла, СРАЗУ ПОСЛЕ
# `wave_create_cancel` (последний хендлер этого шва) и ПЕРЕД `show_admin_polls`. Пересчитано
# RUNNING `_build_snapshot_lines()` и сверено diff'ом (difflib.SequenceMatcher) с прежним
# 606-строчным снимком: ровно одна вставка из 3 строк, 0 удалений, 0 реордеров.
#
# Drift note (ревизия 32-FIX, CR-04/WR-06: визард волны вынесен в handlers/admin_game_wave_
# wizard.py, 609 -> 611 handlers -- INSERT + REORDER, ни один хендлер не потерян): визард
# создания/копии/правки волны (`WaveCreate`/`WaveEdit`, `wavenew`/`wavecopy*`/`waveedit*`/
# `wc*`) переехал из `handlers/game/admin_game_waves.py` в новый шов `handlers/admin_game_wave_
# wizard.py`, импортированный В ХВОСТЕ первого файла (та же цепочка импортов, физическая
# точка регистрации не изменилась). Message-бакет: 2 новые строки `wave_wizard_cancel`
# (CR-04 — общий обработчик «Отмена»/любой команды для ОБЕИХ FSM-групп, зарегистрирован
# ДВУМЯ декораторами, отдельная строка на каждую) вставлены СРАЗУ ПЕРЕД `wave_edit_dates_step`
# — та же позиция, где раньше начинался блок `wave_edit_*`/`wave_create_*` (чистая вставка,
# 5 существующих строк этого блока остались на месте в прежнем порядке). Callback_query-
# бакет — РЕОРДЕР: `wave_edit_field_start`/`wave_copy_from_card`/`wave_create_*` (визард,
# теперь физически определены В НОВОМ ФАЙЛЕ, импортированном ПОСЛЕ всего, что осталось в
# `admin_game_waves.py`) переехали с позиции сразу после `show_wave_card` на позицию после
# `wave_finish_go` (последний хендлер, оставшийся в `admin_game_waves.py`); `show_wave_list`/
# `wave_finish_screen`/`wave_finish_confirm`/`wave_finish_go` не двигались физически в файле,
# но поднялись выше в снимке, освободив место визарду. Пересчитано RUNNING
# `_build_snapshot_lines()` и сверено diff'ом (difflib.SequenceMatcher) с прежним 609-строчным
# снимком: 1 вставка из 2 строк (message) + 1 блочный реордер из 11 строк (callback_query,
# 0 добавлений/удалений внутри блока) — итого 609 + 2 = 611.
#
# Drift note (квик 260923, AUTOREJ-REPORT, D-I: экран «📊 Отчётность автоотказа», 611 -> 613
# handlers -- PURE APPEND): новый шов `handlers/applications/admin_reject_reports.py`, импортирован из
# хвоста `handlers/settings/admin_sections.py` СРАЗУ ПОСЛЕ `admin_reject_rules` (та же цепочка импортов
# — сам `admin_reject_rules` тянет `admin_reject_cond`/`admin_reject_journal` своим хвостом
# первым, поэтому физически 2 новые строки встали ПОСЛЕ `arj_csv_export` и ПЕРЕД `sync_sheet`).
# 2 новых callback_query-хендлера (`admin_reject_reports`/`arp_sync`). Re-captured by RUNNING
# `_build_snapshot_lines()` против HEAD и diffed (difflib.SequenceMatcher) против прежнего
# 611-строчного снимка: ровно одна вставка из 2 строк, 0 удалений, 0 реордеров.
#
# Drift note (форум-ночь п.4, расписание форума в боте, 642 -> 678 handlers -- PURE APPEND, ДВЕ
# вставки): новые швы `handlers/forum/admin_program.py` (импортирован из хвоста
# `handlers/settings/admin_sections.py` СРАЗУ ПОСЛЕ `admin_reject_reports`) и `handlers/
# admin_program_halls.py` (импортирован хвостом самого `admin_program.py`, потолок размера
# модуля). 9 message-хендлеров (`prog_daynew_cancel`/`prog_daynew_step`/`prog_field_cancel`/
# `prog_time_step`/`prog_title_step`/`prog_speaker_step`/`prog_description_step`/
# `prog_hallname_cancel`/`prog_hallname_step`) встали СРАЗУ ПОСЛЕ `arc_num_step` (последний
# message-хендлер `admin_reject_cond.py`) и ПЕРЕД `cancel_city_form` — точка вставки
# определяется цепочкой импортов, не позицией файла на диске (тот же приём, что у предыдущих
# drift-нот). 27 callback_query-хендлеров (`admin_program_entry`/`prog_city_open`/
# `prog_daynew_start`/`prog_day_open`/`prog_new_start`/`prog_ftyes`/`prog_ftno`/`prog_wcancel`/
# `prog_hallscreen_open`/`prog_hp_pick`/`prog_wconfirm_yes`/`prog_wconfirm_no`/`prog_fhyes`/
# `prog_hpnew_start`/`prog_v_open`/`prog_field_start`/`prog_delete_confirm`/`prog_delete_go`/
# `prog_halls_open`/`prog_hallcreate_start`/`prog_hallrename_start`/`prog_halldel_confirm`/
# `prog_halldel_go`/`prog_copy_pick_source`/`prog_copy_pick_day`/`prog_copy_confirm`/
# `prog_copy_go`) встали СРАЗУ ПОСЛЕ `arp_sync` (последний callback_query-хендлер
# `admin_reject_reports.py`) и ПЕРЕД `sync_sheet`. Re-captured by RUNNING
# `_build_snapshot_lines()` против HEAD и diffed (difflib.SequenceMatcher) против прежнего
# 642-строчного снимка: ровно две вставки (9 + 27 строк), 0 удалений, 0 реордеров.
#
# Drift note (форум-ночь п.4, делегатский экран «🗓 Программа», 678 -> 681 handlers -- PURE
# APPEND, ДВЕ вставки): новый шов `handlers/forum/program.py`, импортирован из хвоста
# `handlers/user_actions.py` СРАЗУ ПОСЛЕ `show_my_checkin_qr` и ПЕРЕД `reg_handoff_idle_fallback`
# (тот — фолбэк-хендлер `StateFilter(None), F.text` без ограничений, обязан оставаться
# последним message-хендлером user_actions.router). 1 message-хендлер (`show_program_schedule`,
# `F.text.in_(MENU_TEXTS["menu_schedule"])` — derived key пуст, тот же класс фильтра, что у
# `show_faq`/`show_my_checkin_qr` рядом) встал СРАЗУ ПОСЛЕ `show_my_checkin_qr` и ПЕРЕД
# `reg_handoff_idle_fallback`. 2 callback_query-хендлера (`pds_day_open`/`pds_days_back`) встали
# СРАЗУ ПОСЛЕ `faq_ask` (последний callback_query-хендлер, физически определённый в файле ДО
# точки импорта) и ПЕРЕД `show_wave_rating` (`ambwave` — первый callback_query-хендлер,
# физически определённый ПОСЛЕ точки импорта: show_wave_rating/ambpath/ambleave*/ambjoin/
# checkinqr_confirm все идут дальше по файлу, чем show_my_checkin_qr/reg_handoff_idle_fallback).
# Re-captured by RUNNING
# `_build_snapshot_lines()` против HEAD и diffed (difflib.SequenceMatcher) против прежнего
# 678-строчного снимка: ровно две вставки (1 + 2 строки), 0 удалений, 0 реордеров.
#
# Drift note (форум-ночь п.9, идея №15/D-24, «⭐ Отзыв о сессии одним тапом», 718 -> 723
# handlers -- PURE APPEND, ТРИ вставки): новый шов `handlers/forum/session_feedback.py`,
# декорирующий ОБА общих роутера (докстринг модуля объясняет псевдоним `delegate_router` для
# `user_actions.router` — capability-скан ищет буквальный текст `"@router."`, второй роутер не
# может называться так же). Импортирован из хвоста `handlers/user_actions.py` СРАЗУ ПОСЛЕ
# `sos_handlers` и ПЕРЕД `reg_handoff_idle_fallback`; первый импорт `handlers.admin.router`
# внутри него триггерит ПОЛНУЮ загрузку `handlers/admin.py` (ещё не был импортирован к этому
# моменту исполнения `user_actions.py`) — поэтому 2 admin-хендлера (`prog_fbday_open`/
# `prog_fbc_open`) встали в САМЫЙ КОНЕЦ admin.router (после `sos_resolve`, последнего
# зарегистрированного к тому моменту), а не рядом с `admin_program`. 1 message-хендлер
# (`sfb_comment_step`, `state:SessionFeedbackComment:*` — но derived key пуст, StatesGroup ещё
# не отражён в фильтре построчно тем же классом, что `sos_followup_step` рядом) встал СРАЗУ
# ПОСЛЕ `sos_followup_step` и ПЕРЕД `reg_handoff_idle_fallback`. 2 callback_query-хендлера
# (`sfb_rate`/`sfb_offer_comment`) встали СРАЗУ ПОСЛЕ `sos_pick_category` (последний
# callback_query-хендлер, физически определённый в sos.py ДО точки импорта session_feedback) и
# ПЕРЕД `show_wave_rating`. Re-captured by RUNNING `_build_snapshot_lines()` против HEAD и
# diffed (difflib.SequenceMatcher) против прежнего 718-строчного снимка: ровно три вставки
# (2 + 1 + 2 строки), 0 удалений, 0 реордеров.
# Drift note (D-29, 24.09, «одна кнопка программы»): -1 user_actions.message
# (`show_program_schedule`, `F.text.in_(MENU_TEXTS["menu_schedule"])`) — своей кнопки меню
# больше нет, `handlers/forum/program.py::send_program_schedule_text` стал обычной функцией,
# вызываемой напрямую из `show_program` (та же строка снимка, что и раньше, не переехала —
# объединённая кнопка живёт под старым ключом `menu_program`). Пересчитано RUNNING
# `_build_snapshot_lines()` и сверено diff'ом с прежним 727-строчным снимком: одно чистое
# удаление, 0 вставок, 0 реордеров (727 -> 726).
# Drift note (D-36, 24.09, «Форум: функции» + недостающий экран шпаргалки волонтёра): +8
# handlers.admin.router (handlers/forum/admin_forum_functions.py, импортирован ХВОСТОМ admin.py
# сразу после admin_sos) — 3 message (`cancel_checkinvol_time_edit` регистрируется ДВАЖДЫ,
# `Command("cancel")` и `F.text == "Отмена"`, тот же приём, что у соседних cancel_* в файле,
# плюс `checkinvol_time_step`), встали в хвост message-блока admin.router, СРАЗУ ПОСЛЕ
# `admin_reply_to_sos` (последний message-хендлер, физически зарегистрированный к этому
# моменту исполнения). 5 callback_query (`admin_forum_functions_entry`/
# `admin_forum_functions_city_pick`/`checkinvol_cfg_screen`/`checkinvol_toggle_go`/
# `checkinvol_time_start`) встали СРАЗУ ПОСЛЕ `asos_settings_edit_start` и ПЕРЕД
# `prog_fbday_open` — `handlers/forum/session_feedback.py` (владелец prog_fb*) импортируется ПОЗЖЕ,
# лениво через хвост `handlers/forum/program.py`/`handlers/user_actions.py`, а не из admin.py
# напрямую, поэтому его хендлеры физически регистрируются на УЖЕ существующем `admin.router`
# позже моих — не реордер, естественный порядок двух независимых цепочек импорта. Пересчитано
# RUNNING `_build_snapshot_lines()` против HEAD и diffed (difflib.SequenceMatcher) против
# прежнего 726-строчного снимка: ровно две чистые вставки (3 + 5 строк), 0 удалений, 0
# реордеров (726 -> 734).
#
# Drift note (25.09, Phase 33, delegate-card admin actions): 14 handlers inserted (830 -> 844),
# re-captured by RUNNING `_build_snapshot_lines()` against HEAD after rebase onto main 238b924
# and diffed (difflib.SequenceMatcher) against the prior 830-line snapshot -- one contiguous
# insertion, 0 deletions, 0 reorders, every pre-existing line byte-for-byte identical in the
# same relative order. The 14 new lines are admin.router callbacks from three seam modules
# (handlers/applications/admin_revert_pending.py: revertp_start/toggle/apply/cancel, handlers/
# admin_resubmit_grant.py: resubg_start/toggle/apply/cancel/revoke, handlers/applications/admin_edit_grant.py:
# editg_start/toggle/apply/cancel/revoke), registered right after `lostfound_toggle_go` and
# before `prog_fbday_open` (import order of the three new seams in admin.py's tail).
# Drift note (30.09, тумблер «🤝 Отбор амбассадоров»): 2 handlers inserted (932 -> 934) прямо
# перед `show_amb_entry` (handlers/amb/admin_amb_section.py): `amb_section_off` — алерт на устаревшие
# кнопки раздела при выключенном модуле (фильтр-функция, поэтому колонка ключей пуста; обязан
# стоять ДО хендлеров раздела), и `toggle_amb_team_selection` — сам тумблер. Пересчитано
# `_build_snapshot_lines()`, остальные строки не сдвинулись относительно друг друга.
# Дрифт-нота (03.10, приёмка хаба форума): +3 хендлера admin.router — forumfn_qr_screen/forumfn_qr_set/forumfn_back (handlers/forum/admin_forum_hub_nav.py, импорт последним в хвосте admin.py), чистая вставка (968 -> 971).
# Дрифт-нота (03.10, приёмка хаба форума): +1 хендлер admin.router — forumfn_open (handlers/forum/admin_forum_hub_nav.py), чистая вставка (971 -> 972).
# Дрифт-нота (03.10, приёмка мастера сессии): +1 хендлер admin.router — prog_wretime (handlers/forum/admin_program_halls.py), чистая вставка (972 -> 973).
# Дрифт-нота (09.10, личные Яндекс Формы): +7 хендлеров admin.router (3 message + 4 callback_query,
# handlers/ext_forms/admin_ext_forms_push.py), две чистые вставки рядом с extf_connect_link и extf_keys_ok (1063 -> 1070);
# мастер подключения личной формы (admin_ext_forms_connect.py): +3 хендлера (extf_push_title, extf_push,
# extf_push_title_default), чистые вставки рядом с extf_connect_link и extf_add_google (1070 -> 1073).
# Дрифт-нота (24.10, анкета из нескольких вопросов в «📊 Опросах»): +54 хендлера, чистые вставки
# (1271 -> 1325), пересчитано RUNNING `_build_snapshot_lines()` и сверено diff'ом
# (difflib.SequenceMatcher) с прежним 1271-строчным снимком: 5 вставок, 0 удалений, 0 реордеров.
# admin.router: конструктор анкеты и вопросы (admin_survey_builder/admin_survey_question/
# admin_survey_results, `psv_*`) плюс `poll_new_single` -- вставлены рядом с экраном «📊 Опросы»
# (цепочка импортов admin.py) в четырёх точках; user_actions.router: `survey_text_step`/
# `survey_non_text_step` (message) и `sv_start`/`sv_continue`/`sv_option`/`sv_done`/`sv_skip`/
# `sv_scale`/`sv_table` (callback_query) -- ПЕРЕД `reg_handoff_idle_fallback`.
# Дрифт-нота (28.10, сертификаты после форума): +18 хендлеров, чистые вставки (1325 -> 1343), пересчитано
# RUNNING `_build_snapshot_lines()` и сверено difflib.SequenceMatcher: 4 вставки, 0 удалений, 0 реордеров.
# admin.router: certadm_* (handlers/forum/admin_certificates.py, хвост admin.py) — 4 message + 9 callback_query;
# Дрифт-нота (04.11, сертификат волонтёра уходит сам): +2 admin.callback_query certadm_yes/certadm_rm
# сразу после certadm_ppl, чистая вставка (1369 -> 1371).
# user_actions.router: /certificate, ввод имени, cert_get/cert_edit/cert_ok — ПЕРЕД reg_handoff_idle_fallback.
# Дрифт-нота (28.10, магазин баллов): +25 хендлеров, чистые вставки (1343 -> 1368), пересчитано
# RUNNING `_build_snapshot_lines()` и сверено difflib.SequenceMatcher: 3 вставки, 0 удалений, 0 реордеров.
# admin.router: /shop + ввод (4 message) и shp_*/admin_shop (20 callback_query) из handlers/game/admin_shop.py, хвост admin.py;
# user_actions.router: витрина shopv (handlers/game/shop_delegate.py) — ПЕРЕД reg_handoff_idle_fallback.
# Дрифт-нота (03.11, экран чата города): +18 хендлеров admin.router, чистые вставки (1369 -> 1387).
# 2 message (ввод лимита и срока) сразу после shop_edit_input; 5 callback сводки и 11 callback экрана
# сразу после shop_sales_csv и перед prog_fbday. Пересчитано RUNNING `_build_snapshot_lines()`.
# Дрифт-нота (28.10, оформление карточки QR): +16 хендлеров admin.router, чистые вставки (1368 -> 1384),
# пересчитано RUNNING `_build_snapshot_lines()` и сверено difflib.SequenceMatcher: 2 вставки, 0 удалений,
# 0 реордеров. handlers/settings/admin_qr_card_theme.py (шов-импорт из хвоста admin_miniapp_theme.py):
# 3 message (qrct_photo_step/qrct_document_step/qrct_image_step_invalid) после miniapp_theme_photo_step_invalid
# и 13 callback_query qrct_* после miniapp_theme_remove_photo; pure insert, zero reorders.
# Дрифт-нота (28.10, бронь в магазине баллов): +13 хендлеров, чистые вставки поверх уже слитого снимка, пересчитано
# по составу строк. admin.router: ввод кода брони (1 message, state:ShopAdmin:*) и shp_resv/shp_code/shp_rc/shp_rgo/shp_rcan/shp_rcango
# (6 callback_query) из handlers/game/admin_shop_reserve.py (хвост admin_shop.py) — сразу после хендлеров admin_shop;
# user_actions.router: shopv_take/shopv_go/shopv_my/shopv_qr/shopv_cancel/shopv_cgo — сразу после shop_showcase,
# ПЕРЕД reg_handoff_idle_fallback. Pure insert, zero reorders.
# Дрифт-нота (28.10, фото товара в магазине баллов): +7 хендлеров, чистые вставки (1381 -> 1388), пересчитано
# RUNNING `_build_snapshot_lines()` и сверено difflib.SequenceMatcher: 3 вставки, 0 удалений, 0 реордеров.
# admin.router: фото товара (handlers/game/admin_shop_photo.py, хвост admin_shop.py после admin_shop_reserve) —
# 3 message в state:ShopAdmin:* (shop_photo_got_photo/got_document/other) и shp_ph/shp_phdel/shp_phdelgo
# (3 callback_query) сразу после хендлеров admin_shop_reserve; user_actions.router: shopv_ph (альбом
# «🖼 Фото товаров») — сразу после shop_showcase, ПЕРЕД shop_take. Pure insert, zero reorders.
# Дрифт-нота (28.10, готовность к форуму): +5 хендлеров ready_list/ready_city/ready_skip/ready_unskip/ready_remind_toggle
# (handlers/settings/admin_readiness.py) — хвост цепочки admin_sections.py, сразу после admin_program.
GOLDEN_SNAPSHOT = """
admin|message|cmd_preview|cmd:preview
admin|message|cmd_program|cmd:program
admin|message|cmd_admin_help|cmd:admin
admin|message|cmd_coins|cmd:coins
admin|message|cmd_find_user|cmd:find
admin|message|cmd_create_link|cmd:create_link
admin|message|admin_reply_to_question|
admin|message|cmd_stats|cmd:stats
admin|message|cmd_stats_monthly|cmd:stats_monthly
admin|message|cancel_edit_setting|state:EditSetting:*,state:EditSetting:*
admin|message|cancel_edit_setting|state:EditSetting:*,state:EditSetting:*
admin|message|settings_receive_photo|state:EditSetting:*
admin|message|settings_receive_photo_invalid|state:EditSetting:*
admin|message|settings_receive_file_photo|state:EditSetting:*
admin|message|settings_receive_file_doc|state:EditSetting:*
admin|message|settings_receive_file_invalid|state:EditSetting:*
admin|message|settings_edit_value|state:EditSetting:*
admin|message|settings_list_add_item|state:EditSetting:*
admin|message|miniapp_theme_color_step|state:MiniAppTheme:*
admin|message|miniapp_theme_photo_step|state:MiniAppTheme:*
admin|message|miniapp_theme_photo_step_invalid|state:MiniAppTheme:*
admin|message|qrct_photo_step|state:QrCardTheme:*
admin|message|qrct_document_step|state:QrCardTheme:*
admin|message|qrct_image_step_invalid|state:QrCardTheme:*
admin|message|qrct_layout_photo|state:QrCardTheme:*
admin|message|qrct_layout_file|state:QrCardTheme:*
admin|message|qrct_layout_other|state:QrCardTheme:*
admin|message|admin_lookup_search_cancel|state:LookupAdmin:*
admin|message|admin_lookup_search_step|state:LookupAdmin:*
admin|message|apl_waitlist_reject_cancel|state:Approval:*
admin|message|apl_waitlist_reject_reason|state:Approval:*
admin|message|arr_text_cancel|state:RejectRuleEdit:*,state:RejectRuleEdit:*
admin|message|arr_text_cancel|state:RejectRuleEdit:*,state:RejectRuleEdit:*
admin|message|arr_name_step|state:RejectRuleEdit:*
admin|message|arr_text_step|state:RejectRuleEdit:*
admin|message|arc_num_cancel|state:RejectCond:*
admin|message|arc_num_step|state:RejectCond:*
admin|message|prog_daynew_cancel|state:ProgramDayCustom:*
admin|message|prog_daynew_step|state:ProgramDayCustom:*
admin|message|prog_field_cancel|state:ProgramSessionField:*
admin|message|prog_time_step|state:ProgramSessionField:*
admin|message|prog_title_step|state:ProgramSessionField:*
admin|message|prog_speaker_step|state:ProgramSessionField:*
admin|message|prog_description_step|state:ProgramSessionField:*
admin|message|prog_hallname_cancel|state:ProgramHallName:*
admin|message|prog_hallname_step|state:ProgramHallName:*
admin|message|interview_admin_value|state:InterviewAdmin:*
admin|message|txtprev_wait|state:EditSetting:*
admin|message|cancel_city_form|state:CityForm:*,state:CityForm:*
admin|message|cancel_city_form|state:CityForm:*,state:CityForm:*
admin|message|city_add_label_step|state:CityForm:*
admin|message|city_add_tab_step|state:CityForm:*
admin|message|city_edit_label_step|state:CityForm:*
admin|message|city_edit_tab_step|state:CityForm:*
admin|message|cancel_season_reset|state:SeasonReset:*,state:SeasonReset:*
admin|message|cancel_season_reset|state:SeasonReset:*,state:SeasonReset:*
admin|message|season_reset_name_step|state:SeasonReset:*
admin|message|season_reset_passphrase_step|state:SeasonReset:*
admin|message|cancel_season_import|state:SeasonImport:*,state:SeasonImport:*
admin|message|cancel_season_import|state:SeasonImport:*,state:SeasonImport:*
admin|message|season_import_file_step|state:SeasonImport:*
admin|message|season_import_file_invalid|state:SeasonImport:*
admin|message|season_import_name_step|state:SeasonImport:*
admin|message|cmd_export|cmd:export
admin|message|cmd_broadcast|cmd:broadcast
admin|message|cancel_broadcast|state:Broadcast:*,state:Broadcast:*
admin|message|cancel_broadcast|state:Broadcast:*,state:Broadcast:*
admin|message|process_broadcast|state:Broadcast:*
admin|message|cmd_broadcasts|cmd:broadcasts
admin|message|broadcast_schedule_when|state:Broadcast:*
admin|message|broadcast_schedule_message|state:Broadcast:*
admin|message|cmd_scheduled|cmd:scheduled
admin|message|cmd_refresh_allowlist|cmd:refresh_allowlist
admin|message|vk_broadcast_text|state:Broadcast:*
admin|message|lang_edit_message|state:Broadcast:*
admin|message|aq_answer_cancel|state:QuestionAnswer:*
admin|message|aq_answer_step|state:QuestionAnswer:*
admin|message|afaq_text_cancel|state:FaqItem:*
admin|message|afaq_text_step|state:FaqItem:*
admin|message|admin_i18n_edit_cancel|state:AdminI18nEdit:*
admin|message|admin_i18n_edit_step|state:AdminI18nEdit:*
admin|message|appr_reject_cancel|state:Approval:*
admin|message|appr_reject_reason|state:Approval:*
admin|message|rcpt_reject_cancel|state:ReceiptReview:*
admin|message|rcpt_reject_reason|state:ReceiptReview:*
admin|message|cmd_settings_guide|cmd:settings_guide
admin|message|roles_add_cancel|state:StaffAdd:*
admin|message|roles_add_person|state:StaffAdd:*
admin|message|roles_expiry_custom_cancel|state:RolesExpiryEdit:*,state:RolesExpiryEdit:*
admin|message|roles_expiry_custom_cancel|state:RolesExpiryEdit:*,state:RolesExpiryEdit:*
admin|message|roles_expiry_custom_step|state:RolesExpiryEdit:*
admin|message|cancel_game_task_create|state:GameTaskCreate:*,state:GameTaskCreate:*
admin|message|cancel_game_task_create|state:GameTaskCreate:*,state:GameTaskCreate:*
admin|message|game_task_title_step|state:GameTaskCreate:*
admin|message|game_task_text_step|state:GameTaskCreate:*
admin|message|game_task_photo_step|state:GameTaskCreate:*
admin|message|game_task_photo_step_invalid|state:GameTaskCreate:*
admin|message|game_task_coins_step|state:GameTaskCreate:*
admin|message|game_task_deadline_step|state:GameTaskCreate:*
admin|message|cancel_game_task_edit|state:GameTaskEdit:*,state:GameTaskEdit:*
admin|message|cancel_game_task_edit|state:GameTaskEdit:*,state:GameTaskEdit:*
admin|message|game_task_edittitle_step|state:GameTaskEdit:*
admin|message|game_task_editphoto_step|state:GameTaskEdit:*
admin|message|game_task_editphoto_invalid|state:GameTaskEdit:*
admin|message|coinsman_cancel_text|state:CoinsManual:*,state:CoinsManual:*
admin|message|coinsman_cancel_text|state:CoinsManual:*,state:CoinsManual:*
admin|message|coinsman_person_step|state:CoinsManual:*
admin|message|coinsman_amount_step|state:CoinsManual:*
admin|message|coinsman_reason_step|state:CoinsManual:*
admin|message|grev_step_cancel|state:GameReview:*,state:GameReview:*
admin|message|grev_step_cancel|state:GameReview:*,state:GameReview:*
admin|message|grev_approve_amount_step|state:GameReview:*
admin|message|grev_reject_reason|state:GameReview:*
admin|message|game_task_editdesc_step|state:GameTaskEdit:*
admin|message|game_task_editcoins_step|state:GameTaskEdit:*
admin|message|game_task_editdeadline_step|state:GameTaskEdit:*
admin|message|wave_wizard_cancel|state:WaveCreate:*,state:WaveEdit:*
admin|message|wave_wizard_cancel|state:WaveCreate:*,state:WaveEdit:*
admin|message|wave_edit_dates_step|state:WaveEdit:*
admin|message|wave_edit_intro_step|state:WaveEdit:*
admin|message|wave_edit_prize_step|state:WaveEdit:*
admin|message|wave_create_dates_step|state:WaveCreate:*
admin|message|wave_create_intro_step|state:WaveCreate:*
admin|message|amb_exclude_person_step|state:AmbExclude:*
admin|message|amb_exclude_reason_step|state:AmbExclude:*
admin|message|amb_exclude_confirm_hint|state:AmbExclude:*
admin|message|poll_wizard_cancel|state:PollCreate:*,state:PollCreate:*
admin|message|poll_wizard_cancel|state:PollCreate:*,state:PollCreate:*
admin|message|poll_question_step|state:PollCreate:*
admin|message|poll_options_step|state:PollCreate:*
admin|message|poll_schedule_when|state:PollCreate:*
admin|message|survey_cancel|state:SurveyBuild:*,state:SurveyBuild:*
admin|message|survey_cancel|state:SurveyBuild:*,state:SurveyBuild:*
admin|message|survey_title_step|state:SurveyBuild:*
admin|message|survey_title_save|state:SurveyBuild:*
admin|message|survey_intro_save|state:SurveyBuild:*
admin|message|survey_outro_save|state:SurveyBuild:*
admin|message|survey_question_text_save|state:SurveyBuild:*
admin|message|survey_schedule_when|state:SurveyBuild:*
admin|message|survey_qtext|state:SurveyBuild:*
admin|message|survey_qoptions_step|state:SurveyBuild:*
admin|message|survey_qmore_text|state:SurveyBuild:*
admin|message|survey_scale_lo|state:SurveyBuild:*
admin|message|survey_scale_hi|state:SurveyBuild:*
admin|message|survey_qrows_step|state:SurveyBuild:*
admin|message|survey_qna_text|state:SurveyBuild:*
admin|message|cmd_delete_user|cmd:delete_user
admin|message|cancel_checkin_import|state:CheckinImport:*,state:CheckinImport:*
admin|message|cancel_checkin_import|state:CheckinImport:*,state:CheckinImport:*
admin|message|checkin_import_file_step|state:CheckinImport:*
admin|message|checkin_import_file_invalid|state:CheckinImport:*
admin|message|cancel_checkin_test_upload|state:CheckinTestUpload:*,state:CheckinTestUpload:*
admin|message|cancel_checkin_test_upload|state:CheckinTestUpload:*,state:CheckinTestUpload:*
admin|message|checkin_test_file_step|state:CheckinTestUpload:*
admin|message|checkin_test_file_invalid|state:CheckinTestUpload:*
admin|message|cancel_checkinqr_time_edit|state:CheckinQrTimeEdit:*,state:CheckinQrTimeEdit:*
admin|message|cancel_checkinqr_time_edit|state:CheckinQrTimeEdit:*,state:CheckinQrTimeEdit:*
admin|message|checkinqr_time_step|state:CheckinQrTimeEdit:*
admin|message|venue_revoke_find_cancel|state:VenueRevokeFind:*,state:VenueRevokeFind:*
admin|message|venue_revoke_find_cancel|state:VenueRevokeFind:*,state:VenueRevokeFind:*
admin|message|venue_revoke_find_step|state:VenueRevokeFind:*
admin|message|asos_bind_cancel|state:SosChatBind:*
admin|message|asos_bind_step|state:SosChatBind:*
admin|message|admin_reply_to_sos|
admin|message|cancel_checkinvol_time_edit|state:CheckinVolGuideTimeEdit:*,state:CheckinVolGuideTimeEdit:*
admin|message|cancel_checkinvol_time_edit|state:CheckinVolGuideTimeEdit:*,state:CheckinVolGuideTimeEdit:*
admin|message|checkinvol_time_step|state:CheckinVolGuideTimeEdit:*
admin|message|cancel_forumdaymenu_time_edit|state:ForumDayMenuTimeEdit:*,state:ForumDayMenuTimeEdit:*
admin|message|cancel_forumdaymenu_time_edit|state:ForumDayMenuTimeEdit:*,state:ForumDayMenuTimeEdit:*
admin|message|forumdaymenu_time_step|state:ForumDayMenuTimeEdit:*
admin|message|cancel_forumdayreport_time_edit|state:ForumDayReportTimeEdit:*,state:ForumDayReportTimeEdit:*
admin|message|cancel_forumdayreport_time_edit|state:ForumDayReportTimeEdit:*,state:ForumDayReportTimeEdit:*
admin|message|forumdayreport_time_step|state:ForumDayReportTimeEdit:*
admin|message|cancel_forumnoshowpoll_time_edit|state:ForumNoshowPollTimeEdit:*,state:ForumNoshowPollTimeEdit:*
admin|message|cancel_forumnoshowpoll_time_edit|state:ForumNoshowPollTimeEdit:*,state:ForumNoshowPollTimeEdit:*
admin|message|forumnoshowpoll_time_step|state:ForumNoshowPollTimeEdit:*
admin|message|cancel_rgnm_time_edit|state:RegionalNoshowMoveTimeEdit:*,state:RegionalNoshowMoveTimeEdit:*
admin|message|cancel_rgnm_time_edit|state:RegionalNoshowMoveTimeEdit:*,state:RegionalNoshowMoveTimeEdit:*
admin|message|rgnm_time_step|state:RegionalNoshowMoveTimeEdit:*
admin|message|prog_photo_receive|state:ProgramPhotoUpload:*
admin|message|prog_photo_not_photo|state:ProgramPhotoUpload:*
admin|message|prog_agd_receive|state:ProgramPhotoUpload:*
admin|message|prog_agd_not_photo|state:ProgramPhotoUpload:*
admin|message|volunteer_invite_wizard_cancel|state:VolunteerInviteWizard:*,state:VolunteerInviteWizard:*
admin|message|volunteer_invite_wizard_cancel|state:VolunteerInviteWizard:*,state:VolunteerInviteWizard:*
admin|message|volinv_link_date_step|state:VolunteerInviteWizard:*
admin|message|volinv_rights_date_step|state:VolunteerInviteWizard:*
admin|message|lost_found_cmd|cmd:found
admin|message|lost_found_cancel_wizard|state:LostFoundNew:*,state:LostFoundNew:*
admin|message|lost_found_cancel_wizard|state:LostFoundNew:*,state:LostFoundNew:*
admin|message|lost_found_photo_step|state:LostFoundNew:*
admin|message|lost_found_photo_invalid|state:LostFoundNew:*
admin|message|lost_found_where_step|state:LostFoundNew:*
admin|message|resumerep_cancel_text|state:ResumeReplace:*
admin|message|resumerep_receive_file|state:ResumeReplace:*
admin|message|resumerep_receive_other|state:ResumeReplace:*
admin|message|chrate_value|state:ChatRatingEdit:*
admin|message|chat_import_cancel|state:ChatExportImport:*,state:ChatExportImport:*
admin|message|chat_import_cancel|state:ChatExportImport:*,state:ChatExportImport:*
admin|message|chat_import_file|state:ChatExportImport:*
admin|message|chat_import_not_document|state:ChatExportImport:*
admin|message|chclean_delay_value|state:ChatCleanupEdit:*
admin|message|chpost_value|state:ChatRatingPostEdit:*
admin|message|amb_limit_value|state:AmbSlotsEdit:*
admin|message|appoint_person_step|state:AmbAppoint:*
admin|message|attach_invitee_step|state:AmbAttach:*
admin|message|attach_referrer_step|state:AmbAttach:*
admin|message|attach_note_step|state:AmbAttach:*
admin|message|attach_confirm_text|state:AmbAttach:*
admin|message|revoke_person_step|state:AmbTierRevoke:*
admin|message|revoke_pick_hint|state:AmbTierRevoke:*
admin|message|amb_points_value|state:AmbPointsEdit:*
admin|message|source_link_cancel_text|state:SourceLinkCreate:*,state:SourceLinkCreate:*
admin|message|source_link_cancel_text|state:SourceLinkCreate:*,state:SourceLinkCreate:*
admin|message|source_link_tag_step|state:SourceLinkCreate:*
admin|message|extf_appkeys_cancel|state:ExtFormAppKeys:*
admin|message|extf_appkeys_client_id|state:ExtFormAppKeys:*
admin|message|extf_appkeys_client_secret|state:ExtFormAppKeys:*
admin|message|extf_oauth_cancel|state:ExtFormOAuth:*
admin|message|extf_oauth_code|state:ExtFormOAuth:*
admin|message|extf_oauth_org|state:ExtFormOAuth:*
admin|message|extf_connect_cancel|state:ExtFormConnect:*
admin|message|extf_connect_link|state:ExtFormConnect:*
admin|message|extf_push_title|state:ExtFormConnect:*
admin|message|extf_import_cancel|state:ExtFormImport:*
admin|message|extf_import_file|state:ExtFormImport:*
admin|message|extf_import_not_file|state:ExtFormImport:*
admin|message|dlg_cutoff_input|state:DelegationEdit:*
admin|message|dlg_text_input|state:DelegationEdit:*
admin|message|dlg_link_person|state:DelegationLink:*
admin|message|cointr_cancel_text|state:CoinsTransfer:*,state:CoinsTransfer:*
admin|message|cointr_cancel_text|state:CoinsTransfer:*,state:CoinsTransfer:*
admin|message|cointr_link|state:CoinsTransfer:*
admin|message|prog_trk_cancel_word|state:ProgramTrackEdit:*
admin|message|prog_cmp_cancel_word|state:ProgramCompetencyEdit:*
admin|message|prog_lim_cancel_word|state:ProgramEnrollLimit:*
admin|message|prog_trk_name_step|state:ProgramTrackEdit:*
admin|message|prog_cmp_name_step|state:ProgramCompetencyEdit:*
admin|message|prog_enrlim_step|state:ProgramEnrollLimit:*
admin|message|prog_qz_cancel_word|state:QuizEdit:*
admin|message|prog_qz_value|state:QuizEdit:*
admin|message|prog_qzimp_cancel_word|state:QuizImport:*,state:QuizImport:*
admin|message|prog_qzimp_cancel_word|state:QuizImport:*,state:QuizImport:*
admin|message|prog_qzimp_file|state:QuizImport:*
admin|message|prog_qzimp_not_file|state:QuizImport:*
admin|message|bot_avatar_cancel_text|state:BotAvatar:*,state:BotAvatar:*
admin|message|bot_avatar_cancel_text|state:BotAvatar:*,state:BotAvatar:*
admin|message|bot_avatar_photo|state:BotAvatar:*
admin|message|bot_avatar_not_photo|state:BotAvatar:*
admin|message|settings_search_query|state:SettingsSearch:*
admin|message|settings_search_not_text|state:SettingsSearch:*
admin|message|sheet_target_cancel|state:SheetTarget:*,state:SheetTarget:*
admin|message|sheet_target_cancel|state:SheetTarget:*,state:SheetTarget:*
admin|message|sheet_target_receive|state:SheetTarget:*
admin|message|certadm_open_input|state:CertAdmin:*
admin|message|certadm_tpl_file|state:CertAdmin:*
admin|message|certadm_tpl_not_file|state:CertAdmin:*
admin|message|certadm_ppl_input|state:CertAdmin:*
admin|message|certadm_ppl_file|state:CertAdmin:*
admin|message|certadm_ppl_other|state:CertAdmin:*
admin|message|certadm_kind_title|state:CertAdmin:*
admin|message|certadm_kind_title_other|state:CertAdmin:*
admin|message|certadm_font_file|state:CertAdmin:*
admin|message|certadm_font_other|state:CertAdmin:*
admin|message|shop_command|cmd:shop
admin|message|shop_find_input|state:ShopAdmin:*
admin|message|shop_new_input|state:ShopAdmin:*
admin|message|shop_edit_input|state:ShopAdmin:*
admin|message|shop_code_input|state:ShopAdmin:*
admin|message|shop_photo_got_photo|state:ShopAdmin:*
admin|message|shop_photo_got_document|state:ShopAdmin:*
admin|message|shop_photo_other|state:ShopAdmin:*
admin|message|city_chat_limit_value|state:CityChatEdit:*
admin|message|city_chat_days_value|state:CityChatEdit:*
admin|message|find_person_cancel|state:FindPerson:*,state:FindPerson:*
admin|message|find_person_cancel|state:FindPerson:*,state:FindPerson:*
admin|message|find_person_message|state:FindPerson:*
admin|message|findw_cancel_text|state:FindWrite:*
admin|message|findw_receive|state:FindWrite:*
admin|message|rsv_file|state:ReserveInvite:*
admin|callback_query|workspace_action|desk:*
admin|callback_query|show_admin_stats|admin_stats
admin|callback_query|show_admin_monthly_stats|admin_monthly_stats
admin|callback_query|show_admin_source_stats|admin_source_stats,admin_source_stats:*
admin|callback_query|show_stuck_questions|admin_stuck_questions
admin|callback_query|show_admin_settings|admin_settings
admin|callback_query|show_settings_group|settings_group:*
admin|callback_query|settings_group_noop|settings_group_noop
admin|callback_query|toggle_registration_mode|settings_toggle_reg
admin|callback_query|settings_regmode_reset|settings_regmode_reset
admin|callback_query|settings_regmode_reset_go|settings_regmode_reset_go:*
admin|callback_query|toggle_full_approval|settings_toggle_full_approval
admin|callback_query|toggle_short_approval|settings_toggle_short_approval
admin|callback_query|toggle_party_approval|settings_toggle_party_approval
admin|callback_query|toggle_payment_enabled|toggle_payment_enabled
admin|callback_query|toggle_consent_enabled|toggle_consent_enabled
admin|callback_query|toggle_party_enabled|toggle_party_enabled
admin|callback_query|toggle_party_fork_question|toggle_party_fork_question
admin|callback_query|toggle_preselect_enabled|toggle_preselect_enabled
admin|callback_query|toggle_pending_reminder|toggle_pending_reminder
admin|callback_query|toggle_nudge_enabled|toggle_nudge_enabled
admin|callback_query|toggle_quiet_hours|toggle_quiet_hours
admin|callback_query|toggle_chat_tracking_enabled|toggle_chat_tracking_enabled
admin|callback_query|toggle_daily_digest|toggle_daily_digest
admin|callback_query|toggle_checkin_qr_enabled|toggle_checkin_qr_enabled
admin|callback_query|toggle_wave_rating_show_names|toggle_wave_rating_show_names
admin|callback_query|toggle_delegate_lang_enabled|toggle_delegate_lang_enabled
admin|callback_query|toggle_delegate_lang_ask_on_start|toggle_delegate_lang_ask_on_start
admin|callback_query|toggle_reg_skip_source_for_referred|toggle_reg_skip_source_for_referred
admin|callback_query|toggle_reg_referrer_must_be_ambassador|toggle_reg_referrer_must_be_ambassador
admin|callback_query|toggle_reg_offer_ref_link|toggle_reg_offer_ref_link
admin|callback_query|toggle_resume_filename_short_mode|toggle_resume_filename_short_mode
admin|callback_query|toggle_reg_scoring_enabled|toggle_reg_scoring_enabled*
admin|callback_query|toggle_apps_queue_sort_by_score|toggle_apps_queue_sort_by_score
admin|callback_query|toggle_reg_submit_notify|toggle_reg_submit_notify
admin|callback_query|toggle_reg_edit_remoderation|toggle_reg_edit_remoderation
admin|callback_query|toggle_reg_edit_policy|toggle_reg_edit_policy
admin|callback_query|toggle_reg_resubmit_after_reject|toggle_reg_resubmit_after_reject
admin|callback_query|toggle_payment_reminders|toggle_payment_reminders
admin|callback_query|toggle_uni_mode|toggle_uni_mode
admin|callback_query|toggle_edu_conditional|toggle_edu_conditional
admin|callback_query|toggle_show_progress|toggle_show_progress
admin|callback_query|toggle_notify_mode|settings_toggle_notify
admin|callback_query|pending_notify_action|settings_notify:*
admin|callback_query|toggle_bonus|settings_toggle_bonus
admin|callback_query|settings_file_start|settings_file:*
admin|callback_query|settings_edit_start|settings_edit:*
admin|callback_query|settings_edit_city|settings_edit_city:*
admin|callback_query|settings_reset_city|settings_reset_city:*
admin|callback_query|settings_reset_city_go|settings_reset_city_go:*
admin|callback_query|settings_photo_start|settings_photo:*
admin|callback_query|cancel_edit_setting_callback|settings_cancel
admin|callback_query|cancel_city_view_callback|settings_cancel:*
admin|callback_query|settings_back_to_admin|settings_back
admin|callback_query|admin_consent_pdfs|admin_consent_pdfs
admin|callback_query|consent_pdf_set|consent_pdf_set:*
admin|callback_query|sheets_tab_confirm_go|sheets_tab_confirm
admin|callback_query|sheets_tab_cancel_go|sheets_tab_cancel
admin|callback_query|show_admin_export|admin_export_csv
admin|callback_query|export_incomplete|admin_export_incomplete
admin|callback_query|toggle_consent_recollect|toggle_consent_recollect
admin|callback_query|settings_list_add_start|settings_list_add:*
admin|callback_query|settings_list_del_pick|settings_list_del:*
admin|callback_query|settings_list_rm_go|settings_list_rm:*
admin|callback_query|settings_list_replace_start|settings_list_replace:*
admin|callback_query|settings_list_attr_toggle|settings_list_attr:*
admin|callback_query|open_dashboard_settings|admin_dashboard_settings
admin|callback_query|toggle_dashboard_block|dash_block:*
admin|callback_query|open_miniapp_settings|admin_miniapp_settings
admin|callback_query|toggle_miniapp_enabled|miniapp_toggle_enabled
admin|callback_query|toggle_miniapp_staff_only|miniapp_toggle_staff_only
admin|callback_query|toggle_miniapp_section|miniapp_section:*
admin|callback_query|cycle_miniapp_motion|miniapp_cycle_motion
admin|callback_query|open_miniapp_theme|miniapp_theme_open
admin|callback_query|miniapp_theme_noop|miniapp_theme_noop
admin|callback_query|miniapp_theme_cancel_edit|miniapp_theme_cancel_edit
admin|callback_query|miniapp_preset_pick|miniapp_preset:*
admin|callback_query|miniapp_preset_apply|miniapp_preset_apply:*
admin|callback_query|miniapp_preset_cancel|miniapp_preset_cancel
admin|callback_query|miniapp_theme_reset_start|miniapp_theme_reset
admin|callback_query|miniapp_theme_reset_go|miniapp_theme_reset_go
admin|callback_query|miniapp_theme_color_start|miniapp_theme_color:*
admin|callback_query|miniapp_theme_font_pick|miniapp_theme_font:*
admin|callback_query|miniapp_theme_toggle_playful|miniapp_theme_toggle_playful
admin|callback_query|miniapp_theme_toggle_pattern|miniapp_theme_toggle_pattern
admin|callback_query|miniapp_theme_photo_start|miniapp_theme_photo:*
admin|callback_query|miniapp_theme_remove_photo|miniapp_theme_remove_photo:*
admin|callback_query|qrct_open|qrct_open
admin|callback_query|qrct_cancel_edit|qrct_cancel_edit
admin|callback_query|qrct_pick|qrct_pick:*
admin|callback_query|qrct_set|qrct_set:*
admin|callback_query|qrct_toggle|qrct_toggle:*
admin|callback_query|qrct_photo|qrct_photo:*
admin|callback_query|qrct_remove|qrct_remove:*
admin|callback_query|qrct_preview|qrct_preview
admin|callback_query|qrct_save|qrct_save
admin|callback_query|qrct_save_go|qrct_save_go
admin|callback_query|qrct_discard|qrct_discard
admin|callback_query|qrct_reset|qrct_reset
admin|callback_query|qrct_reset_go|qrct_reset_go
admin|callback_query|qrct_layout|qrct_layout
admin|callback_query|qrct_layout_rm|qrct_layout_rm
admin|callback_query|qrct_layout_rm_go|qrct_layout_rm_go
admin|callback_query|show_admin_section|admin_sec:*
admin|callback_query|sheet_logs_open|sheet_logs_open
admin|callback_query|sheet_logs_autosync_toggle|sheet_logs_autosync_toggle
admin|callback_query|sheet_logs_sync_go|sheet_logs_sync_go
admin|callback_query|admin_quiet_hours|admin_quiet_hours
admin|callback_query|toggle_reg_form_v2|toggle_reg_form_v2
admin|callback_query|toggle_reg_form_chips|toggle_reg_form_chips
admin|callback_query|toggle_reg_form_lookup_search|toggle_reg_form_lookup_search
admin|callback_query|toggle_reg_form_edu_card|toggle_reg_form_edu_card
admin|callback_query|toggle_reg_form_repeatable|toggle_reg_form_repeatable
admin|callback_query|toggle_reg_form_limit_counter|toggle_reg_form_limit_counter
admin|callback_query|toggle_reg_form_status_screen|toggle_reg_form_status_screen
admin|callback_query|toggle_reg_form_header_settings|toggle_reg_form_header_settings
admin|callback_query|toggle_reg_form_haptics|toggle_reg_form_haptics
admin|callback_query|approval_auto_go|approval_auto_go:*
admin|callback_query|approval_auto_no|approval_auto_no:*
admin|callback_query|admin_lookup|admin_lookup
admin|callback_query|admin_lookup_kind|admin_lookup:kind:*
admin|callback_query|admin_lookup_queue|admin_lookup:q:*
admin|callback_query|admin_lookup_reject|admin_lookup:qr:*
admin|callback_query|admin_lookup_merge_start|admin_lookup:qm:*
admin|callback_query|admin_lookup_chips|admin_lookup:c:*
admin|callback_query|admin_lookup_unpin|admin_lookup:cu:*
admin|callback_query|admin_lookup_pin_start|admin_lookup:cp:*
admin|callback_query|admin_lookup_search_pick|admin_lookup:sel:*
admin|callback_query|admin_app_list_open|admin_app_list
admin|callback_query|apl_page|apl:*
admin|callback_query|sheet_tab_rename_go|sheet_tab_rename_go
admin|callback_query|sheet_tab_reuse_go|sheet_tab_reuse_go
admin|callback_query|sheet_tab_newtab_go|sheet_tab_newtab_go
admin|callback_query|sheet_tabs_prefix_add|sheet_tabs_prefix_add
admin|callback_query|sheet_tabs_prefix_del|sheet_tabs_prefix_del
admin|callback_query|sheet_tabs_prefix_add_go|sheet_tabs_prefix_add_go
admin|callback_query|sheet_tabs_prefix_del_go|sheet_tabs_prefix_del_go
admin|callback_query|arr_master_on|arr_master_on:*
admin|callback_query|admin_reject_rules|admin_reject_rules
admin|callback_query|arr_page|arr_p:*
admin|callback_query|arr_master_toggle|arr_master,arr_master:go
admin|callback_query|arr_toggle_enabled|arr_t:*
admin|callback_query|arr_new_start|arr_new
admin|callback_query|arr_preset_pick|arr_preset:*
admin|callback_query|arr_view|arr_v:*
admin|callback_query|arr_act_toggle|arr_act:*
admin|callback_query|arr_city_start|arr_city:*
admin|callback_query|arr_citypick|arr_citypick:*
admin|callback_query|arr_track_toggle|arr_track:*
admin|callback_query|arr_name_start|arr_name:*
admin|callback_query|arr_text_start|arr_text:*
admin|callback_query|arr_copy_start|arr_copy:*
admin|callback_query|arr_copy_go|arr_copygo:*
admin|callback_query|arr_delete_confirm|arr_d:*
admin|callback_query|arr_delete_go|arr_dgo:*
admin|callback_query|arc_add|arc_add:*
admin|callback_query|arc_steppage|arc_steppage:*
admin|callback_query|arc_step|arc_step:*
admin|callback_query|arc_op|arc_op:*
admin|callback_query|arc_val_toggle|arc_val:*
admin|callback_query|arc_valpage|arc_valpage:*
admin|callback_query|arc_valdone|arc_valdone:*
admin|callback_query|arc_num_start|arc_num:*
admin|callback_query|arc_dellist|arc_dellist:*
admin|callback_query|arc_del|arc_del:*
admin|callback_query|arc_cancel|arc_cancel:*
admin|callback_query|arc_presetlist|arc_presetlist:*
admin|callback_query|arc_preset_pick|arc_preset:*
admin|callback_query|arc_dry|arc_dry:*
admin|callback_query|arc_gate|arc_gate:*
admin|callback_query|arc_dry_go|arc_dry_go:*
admin|callback_query|admin_reject_journal_open|admin_reject_journal
admin|callback_query|arj_page|arj_p:*
admin|callback_query|arj_toggle_returned|arj_all:*
admin|callback_query|arj_back_confirm|arj_back:*
admin|callback_query|arj_back_go|arj_backgo:*
admin|callback_query|arj_csv_export|arj_csv
admin|callback_query|admin_reject_reports|admin_reject_reports
admin|callback_query|arp_sync|arp_sync
admin|callback_query|reject_retro_menu|rjretro
admin|callback_query|reject_retro_preview|rjretro_p:*
admin|callback_query|reject_retro_go|rjretro_go:*
admin|callback_query|admin_program_entry|admin_program
admin|callback_query|prog_city_open|prog_city:*
admin|callback_query|prog_daynew_start|prog_daynew:*
admin|callback_query|prog_day_open|prog_day:*
admin|callback_query|prog_new_start|prog_new:*
admin|callback_query|prog_ftyes|prog_ftyes:*
admin|callback_query|prog_ftno|prog_ftno:*
admin|callback_query|prog_wcancel|prog_wcancel
admin|callback_query|prog_hallscreen_open|prog_hallscreen:*
admin|callback_query|prog_hp_pick|prog_hp:*
admin|callback_query|prog_wconfirm_yes|prog_wconfirm_yes
admin|callback_query|prog_wconfirm_no|prog_wconfirm_no
admin|callback_query|prog_fhyes|prog_fhyes:*
admin|callback_query|prog_hpnew_start|prog_hpnew:*
admin|callback_query|prog_v_open|prog_v:*
admin|callback_query|prog_field_start|prog_field:*
admin|callback_query|prog_delete_confirm|prog_d:*
admin|callback_query|prog_delete_go|prog_dgo:*
admin|callback_query|prog_halls_open|prog_halls:*
admin|callback_query|prog_hallcreate_start|prog_hallcreate:*
admin|callback_query|prog_hallrename_start|prog_hallrename:*
admin|callback_query|prog_halldel_confirm|prog_halldel:*
admin|callback_query|prog_halldel_go|prog_halldelgo:*
admin|callback_query|prog_copy_pick_source|prog_copy:*
admin|callback_query|prog_copy_pick_day|prog_copysrc:*
admin|callback_query|prog_copy_confirm|prog_copyday:*
admin|callback_query|prog_copy_go|prog_copygo:*
admin|callback_query|prog_wretime|prog_wretime
admin|callback_query|appr_waitlist|appr_waitlist:*
admin|callback_query|toggle_apps_waitlist|toggle_apps_waitlist
admin|callback_query|open_interviews|admin_interviews
admin|callback_query|interview_admin_tap|ivadm:*
admin|callback_query|ready_list|ready_list
admin|callback_query|ready_city|ready_city:*
admin|callback_query|ready_skip|ready_skip:*
admin|callback_query|ready_unskip|ready_unskip:*
admin|callback_query|ready_remind_toggle|ready_remind_toggle
admin|callback_query|show_settings_history|admin_settings_history
admin|callback_query|show_export_history|admin_export_history
admin|callback_query|show_role_history|admin_role_history
admin|callback_query|phchk_save|phchk_save
admin|callback_query|phchk_fix|phchk_fix
admin|callback_query|phchk_retry|phchk_retry
admin|callback_query|txtprev_save|txtprev_save
admin|callback_query|txtprev_drop|txtprev_drop
admin|callback_query|settings_edit_all|settings_edit_all:*
admin|callback_query|show_partner_export|admin_export_partner
admin|callback_query|sync_sheet|admin_sync_sheet
admin|callback_query|rebuild_sheet_confirm|admin_rebuild_sheet
admin|callback_query|rebuild_sheet|admin_rebuild_sheet_go
admin|callback_query|show_admin_cities|admin_cities
admin|callback_query|toggle_event_city_enabled|toggle_event_city_enabled
admin|callback_query|city_toggle|city_toggle:*
admin|callback_query|city_default|city_default:*
admin|callback_query|city_add|city_add
admin|callback_query|city_rename_start|city_rename:*
admin|callback_query|city_tab_start|city_tab:*
admin|callback_query|city_delete_confirm|city_del:*
admin|callback_query|city_delete_go|city_del_go:*
admin|callback_query|season_reset_start|admin_season_reset
admin|callback_query|season_reset_go|season_reset_go
admin|callback_query|season_import_start|admin_season_import
admin|callback_query|season_import_go|season_import_go
admin|callback_query|admin_city_switch|admin_city_switch*
admin|callback_query|admin_city_pick|admin_city_pick:*
admin|callback_query|admin_menu_root|admin_menu
admin|callback_query|dedupe_sheet_confirm|admin_dedupe_sheet
admin|callback_query|dedupe_sheet_run|admin_dedupe_sheet_go
admin|callback_query|show_admin_broadcast|admin_broadcast
admin|callback_query|process_broadcast_all|broadcast_all
admin|callback_query|process_broadcast_local_file|broadcast_local
admin|callback_query|process_broadcast_unsubscribed|broadcast_unsubscribed
admin|callback_query|process_broadcast_incomplete|broadcast_incomplete
admin|callback_query|cancel_broadcast_callback|broadcast_cancel
admin|callback_query|bc_important_toggle|bc_important_toggle
admin|callback_query|bc_go|bc_go
admin|callback_query|bc_no|bc_no
admin|callback_query|bc_no_after_start|bc_no
admin|callback_query|bc_stop|bc_stop:*
admin|callback_query|bc_rev|bc_rev:*
admin|callback_query|bc_revno|bc_revno*
admin|callback_query|bc_revgo|bc_revgo:*
admin|callback_query|admin_broadcast_log|admin_broadcast_log
admin|callback_query|admin_broadcast_scheduled|admin_broadcast_scheduled
admin|callback_query|broadcast_schedule_start|broadcast_schedule
admin|callback_query|broadcast_schedule_quiet_choice|bcast_quiet:*
admin|callback_query|sched_important_toggle|sched_important_toggle
admin|callback_query|sched_no|sched_no
admin|callback_query|sched_go|sched_go
admin|callback_query|sched_cancel|sched_cancel_*
admin|callback_query|broadcast_filter_start|broadcast_filter
admin|callback_query|filter_pick_field|
admin|callback_query|filter_pick_date|filter_f_date
admin|callback_query|filter_pick_date_op|filter_d_after,filter_d_before
admin|callback_query|filter_page_nav|filter_optpage:*
admin|callback_query|filter_pick_value|filter_opt:*
admin|callback_query|filter_back|filter_back
admin|callback_query|filter_count|filter_count
admin|callback_query|filter_send_now|filter_send_now
admin|callback_query|filter_schedule|filter_schedule
admin|callback_query|cksf_start|cksf_start:*
admin|callback_query|cksf_city_pick|cksf_city:*
admin|callback_query|cksf_day_pick|cksf_day:*
admin|callback_query|cksf_session_pick|cksf_pick:*
admin|callback_query|cksf_cancel|cksf_cancel
admin|callback_query|extff_start|extff_start
admin|callback_query|extff_form|extff_form:*
admin|callback_query|extff_pick|extff_pick:*
admin|callback_query|extff_cancel|extff_cancel
admin|callback_query|bcseason_all|bcseason_all
admin|callback_query|bcseason_cur|bcseason_cur
admin|callback_query|bcseason_only|bcseason_only
admin|callback_query|bcseason_sched|bcseason_sched
admin|callback_query|enrf_start|enrf_start:*
admin|callback_query|enrf_city_pick|enrf_city:*
admin|callback_query|enrf_day_pick|enrf_day:*
admin|callback_query|enrf_session_pick|enrf_pick:*
admin|callback_query|enrf_cancel|enrf_cancel
admin|callback_query|bcstatus_only|bcstatus_only
admin|callback_query|bcstatus_filter|bcstatus_filter
admin|callback_query|bciv_toggle|bciv_toggle
admin|callback_query|bc_consent_open|bc_consent_open
admin|callback_query|bc_consent_long|bc_consent_long
admin|callback_query|bc_consent_pick|bc_consent:*
admin|callback_query|bc_consent_clear|bc_consent_clear
admin|callback_query|vk_broadcast_start|broadcast_vk
admin|callback_query|vk_broadcast_go|bcvk_go
admin|callback_query|vk_broadcast_no|bcvk_no
admin|callback_query|bc_lang_open|bc_lang
admin|callback_query|sched_lang_open|sched_lang
admin|callback_query|bc_lang_base|bc_lang_base:*
admin|callback_query|bc_lang_prepare|bc_lang_prepare
admin|callback_query|bc_lang_edit|bc_lang_edit
admin|callback_query|bc_lang_original|bc_lang_original
admin|callback_query|bc_lang_approve|bc_lang_approve
admin|callback_query|bc_lang_back|bc_lang_back
admin|callback_query|bc_retry|bc_retry:*
admin|callback_query|admin_event_preset|admin_event_preset
admin|callback_query|preset_apply|preset_apply:*
admin|callback_query|preset_confirm|preset_confirm:*
admin|callback_query|show_menu_buttons|admin_menu_buttons
admin|callback_query|toggle_menu_button|menu_toggle:*
admin|callback_query|menu_buttons_back|menu_back
admin|callback_query|menu_reset_city|menu_reset_city
admin|callback_query|menu_reset_city_go|menu_reset_city_go:*
admin|callback_query|show_reg_questions|admin_reg_questions
admin|callback_query|toggle_reg_question|reg_q_toggle:*
admin|callback_query|reg_q_track_switch|reg_q_track:*
admin|callback_query|toggle_party_question|reg_q_ptoggle:*
admin|callback_query|toggle_short_question|reg_q_stoggle:*
admin|callback_query|reg_resume_mode_toggle|reg_resume_mode_toggle
admin|callback_query|reg_q_reset_city|reg_q_reset_city
admin|callback_query|reg_q_reset_city_go|reg_q_reset_city_go:*
admin|callback_query|reg_q_noop|reg_q_noop
admin|callback_query|reg_questions_back|reg_q_back
admin|callback_query|admin_reg_prompts|admin_reg_prompts
admin|callback_query|reg_prompt_track_switch|reg_prompt_track:*
admin|callback_query|reg_prompt_edit|reg_prompt_edit:*
admin|callback_query|reg_prompt_rst|reg_prompt_rst:*
admin|callback_query|reg_prompt_rst_go|reg_prompt_rst_go:*
admin|callback_query|reg_help_edit|reg_help_edit:*
admin|callback_query|reg_help_rst|reg_help_rst:*
admin|callback_query|reg_help_rst_go|reg_help_rst_go:*
admin|callback_query|admin_questions|admin_questions
admin|callback_query|aq_page|aq:*
admin|callback_query|aq_answer_start|aq_answer:*
admin|callback_query|admin_faq|admin_faq
admin|callback_query|afaq_page|afaq_p:*
admin|callback_query|afaq_view|afaq_v:*
admin|callback_query|afaq_move_up|afaq_up:*
admin|callback_query|afaq_move_down|afaq_dn:*
admin|callback_query|afaq_toggle_enabled|afaq_t:*
admin|callback_query|afaq_toggle_city|afaq_c:*
admin|callback_query|afaq_delete_confirm|afaq_d:*
admin|callback_query|afaq_delete_go|afaq_dgo:*
admin|callback_query|afaq_from_question|afaq_from:*
admin|callback_query|afaq_draft_edit_question|afaq_dq
admin|callback_query|afaq_draft_edit_answer|afaq_da
admin|callback_query|afaq_save_draft|afaq_save
admin|callback_query|afaq_cancel_draft|afaq_cancel
admin|callback_query|afaq_new_start|afaq_new
admin|callback_query|afaq_edit_question_start|afaq_eq:*
admin|callback_query|afaq_edit_answer_start|afaq_ea:*
admin|callback_query|admin_i18n_entry|admin_i18n
admin|callback_query|admin_i18n_noop|admin_i18n_noop
admin|callback_query|admin_i18n_list_page|admin_i18n:*
admin|callback_query|admin_i18n_row|admin_i18n_row:*
admin|callback_query|admin_i18n_edit_new_start|admin_i18n_edit_new:*
admin|callback_query|admin_i18n_edit_start|admin_i18n_edit:*
admin|callback_query|admin_i18n_retranslate_confirm|admin_i18n_retr:*
admin|callback_query|admin_i18n_retranslate_go|admin_i18n_retr_go:*
admin|callback_query|admin_i18n_seed|admin_i18n_seed
admin|callback_query|show_applications|admin_applications
admin|callback_query|appr_flag_toggle|appr_flag:*
admin|callback_query|appr_skip|appr_skip:*
admin|callback_query|appr_resume|appr_resume:*
admin|callback_query|appr_approve|appr_approve:*
admin|callback_query|appr_reject_start|appr_reject:*
admin|callback_query|appr_all_confirm|appr_all
admin|callback_query|appr_all_no|appr_all_no
admin|callback_query|appr_all_yes|appr_all_yes*
admin|callback_query|show_receipts|admin_receipts
admin|callback_query|rcpt_confirm|rcpt_confirm:*
admin|callback_query|rcpt_reject_start|rcpt_reject:*
admin|callback_query|rcpt_skip|rcpt_skip:*
admin|callback_query|rcpt_view|rcpt_view:*
admin|callback_query|appr_history|appr_history:*
admin|callback_query|appr_full|appr_full:*
admin|callback_query|modcard_open|modcard_open
admin|callback_query|modcard_toggle|modcard_toggle:*
admin|callback_query|modcard_sync|modcard_sync
admin|callback_query|modcard_limit|modcard_limit:*
admin|callback_query|modcard_noop|modcard_noop
admin|callback_query|admin_reg_scoring|admin_reg_scoring
admin|callback_query|scoring_toggle|scoring_toggle:*
admin|callback_query|scoring_drop|scoring_drop:*
admin|callback_query|scoring_limit|scoring_limit:*
admin|callback_query|scoring_noop|scoring_noop
admin|callback_query|show_admin_settings_guide|admin_settings_guide
admin|callback_query|show_roles|admin_roles
admin|callback_query|toggle_role_enabled|roles_toggle:*
admin|callback_query|show_role_caps|roles_caps:*
admin|callback_query|toggle_role_cap|roles_cap:*
admin|callback_query|roles_city_start|roles_city:*
admin|callback_query|roles_city_pick|roles_city_pick:*
admin|callback_query|roles_add_start|roles_add
admin|callback_query|roles_add_for|roles_addfor:*
admin|callback_query|roles_assign|roles_addrole:*
admin|callback_query|roles_remove|roles_del:*
admin|callback_query|roles_remove_yes|roles_del_ok:*
admin|callback_query|roles_expiry_start|rexp:*
admin|callback_query|roles_expiry_go|rexp_go:*
admin|callback_query|roles_expiry_custom_start|rexp_custom:*
admin|callback_query|show_game_tasks|admin_game_tasks
admin|callback_query|show_game_archive|admin_game_archive
admin|callback_query|game_task_archive_go|gtarchive_go:*
admin|callback_query|game_task_unarchive|gtunarchive:*
admin|callback_query|game_task_archive_confirm|gtarchive:*
admin|callback_query|game_task_delete_confirm|gtdelete:*
admin|callback_query|game_task_delete_go|gtdelete_go:*
admin|callback_query|game_task_new|gtnew
admin|callback_query|game_task_photo_skip|gtphoto_skip
admin|callback_query|game_task_category_step|gtcat:*
admin|callback_query|game_task_proof_step|gtproof:*
admin|callback_query|game_task_proof_done|gtproof_done
admin|callback_query|game_task_city_step|gttcity:*
admin|callback_query|game_task_confirm|gtconfirm
admin|callback_query|game_task_create_cancel|gtcancel
admin|callback_query|game_task_edit_screen|gtedit:*
admin|callback_query|game_task_edittitle_start|gtedittitle:*
admin|callback_query|game_task_editphoto_start|gteditphoto:*
admin|callback_query|game_task_removephoto|gtremovephoto:*
admin|callback_query|admin_coins_manual|admin_coins_manual
admin|callback_query|coinsman_cancel_cb|coinsman_cancel
admin|callback_query|coinsman_sign_step|coinsman_sign:*
admin|callback_query|coinsman_amount_step_pick|coinsman_amount:*
admin|callback_query|coinsman_amount_stale|coinsman_amount:*
admin|callback_query|coinsman_confirm|coinsman_confirm
admin|callback_query|admin_coins_journal|admin_coins_journal
admin|callback_query|coinsjrn_page|coinsjrn_page:*
admin|callback_query|coinsjrn_csv|coinsjrn_csv
admin|callback_query|show_game_review|admin_game_review
admin|callback_query|toggle_game_submit_notify|toggle_game_submit_notify
admin|callback_query|grev_skip|grev_skip:*
admin|callback_query|grev_approve|grev_approve:*
admin|callback_query|grev_approve_custom_start|grev_approve_custom:*
admin|callback_query|grev_reject_start|grev_reject:*
admin|callback_query|sync_game_sheets_confirm|admin_game_sync_sheet
admin|callback_query|sync_game_sheets|admin_game_sync_sheet_go
admin|callback_query|show_game_stats|admin_game_stats
admin|callback_query|game_task_editdesc_start|gteditdesc:*
admin|callback_query|game_task_editcoins_start|gteditcoins:*
admin|callback_query|game_task_editdeadline_start|gteditdeadline:*
admin|callback_query|game_task_editdeadline_preset|gteditdeadline_preset:*
admin|callback_query|game_task_editdeadline_custom|gteditdeadline_custom
admin|callback_query|game_task_preview|gtpreview:*
admin|callback_query|game_task_preview_close|gtpreview_close
admin|callback_query|game_task_deadline_preset|gtdeadline_preset:*
admin|callback_query|game_task_deadline_custom|gtdeadline_custom
admin|callback_query|game_task_wizard_edit_menu|gtwiz_edit_menu
admin|callback_query|game_task_wizard_back|gtwiz_back
admin|callback_query|game_task_wizard_edit_field|gtwiz_edit:*
admin|callback_query|game_task_wave_step|gtwave:*
admin|callback_query|game_task_audience_step|gtaud:*
admin|callback_query|show_wave_card|wave:*
admin|callback_query|wave_activate_confirm|waveactivate:*
admin|callback_query|wave_activate_go|waveactivate_go:*
admin|callback_query|wave_delete_confirm|wavedel:*
admin|callback_query|wave_delete_go|wavedel_go:*
admin|callback_query|show_wave_list|admin_game_waves
admin|callback_query|wave_finish_screen|wavefin:*
admin|callback_query|wave_finish_confirm|wavefin_go:*
admin|callback_query|wave_finish_go|wavefin_do:*
admin|callback_query|wave_edit_field_start|waveedit:*
admin|callback_query|wave_copy_from_card|wavecopy:*
admin|callback_query|wave_create_start|wavenew
admin|callback_query|wave_copy_last_start|wavecopy
admin|callback_query|wave_create_intro_skip|wcintro_skip
admin|callback_query|wave_create_redates|wcredates
admin|callback_query|wave_create_go|wccreate_go
admin|callback_query|wave_copy_go|wavecopy_go:*
admin|callback_query|wave_create_cancel|wccancel
admin|callback_query|show_amb_tiers|admin_amb_tiers
admin|callback_query|amb_tiers_toggle|ambt_toggle:*
admin|callback_query|amb_tiers_csv|ambt_csv
admin|callback_query|amb_exclude_start|ambt_excl
admin|callback_query|amb_exclude_start_from_list|ambt_excl_l
admin|callback_query|amb_exclude_cancel|ambt_excl_cancel
admin|callback_query|amb_exclude_go|ambt_excl_go
admin|callback_query|amb_exclusions_list|ambt_excl_list:*
admin|callback_query|amb_unexclude_confirm|ambt_unexcl:*
admin|callback_query|amb_unexclude_go|ambt_unexcl_go:*
admin|callback_query|amb_fill_preview|ambt_fill
admin|callback_query|amb_fill_go|ambt_fill_go:*
admin|callback_query|show_admin_polls|admin_polls
admin|callback_query|show_admin_polls_closed|admin_polls_closed
admin|callback_query|show_poll_card|poll_card:*
admin|callback_query|poll_close_action|poll_close:*
admin|callback_query|poll_export_action|poll_export:*
admin|callback_query|poll_delete_confirm|poll_del:*
admin|callback_query|poll_delete_go|poll_del_go:*
admin|callback_query|poll_new|poll_new
admin|callback_query|poll_new_single|poll_new_single
admin|callback_query|poll_cancel_callback|poll_cancel
admin|callback_query|poll_options_done|poll_opts_done
admin|callback_query|poll_toggle_setting|poll_tg_anon,poll_tg_multi
admin|callback_query|poll_settings_next|poll_settings_next
admin|callback_query|poll_audience_pick|poll_aud:*
admin|callback_query|poll_send_now|poll_send_now
admin|callback_query|poll_schedule_start|poll_schedule
admin|callback_query|survey_new|psv_new
admin|callback_query|survey_draft|psv_draft:*
admin|callback_query|survey_title_ask|psv_title:*
admin|callback_query|survey_intro_ask|psv_intro:*
admin|callback_query|survey_outro_ask|psv_outro:*
admin|callback_query|survey_question_card|psv_q:*
admin|callback_query|survey_question_text_ask|psv_qtxt:*
admin|callback_query|survey_question_up|psv_qup:*
admin|callback_query|survey_question_down|psv_qdn:*
admin|callback_query|survey_question_delete_ask|psv_qdel:*
admin|callback_query|survey_question_delete_go|psv_qdelgo:*
admin|callback_query|survey_preview|psv_prev:*
admin|callback_query|survey_link_qr|psv_link:*
admin|callback_query|survey_go|psv_go:*
admin|callback_query|survey_audience_pick|poll_aud:*
admin|callback_query|survey_send_now|psv_send:*
admin|callback_query|survey_schedule_start|psv_sched:*
admin|callback_query|survey_qadd|psv_qadd:*
admin|callback_query|survey_qtype|psv_qt:*
admin|callback_query|survey_qoptions_done|psv_qopts
admin|callback_query|survey_qmax|psv_qmax:*
admin|callback_query|survey_qmore|psv_qmore:*
admin|callback_query|survey_qmore_done|psv_qmore_done
admin|callback_query|survey_qrows_done|psv_qrows
admin|callback_query|survey_qna|psv_qna:*
admin|callback_query|survey_qreq|psv_qreq
admin|callback_query|survey_qsave|psv_qsave
admin|callback_query|survey_results|psv_res:*
admin|callback_query|survey_text_answers|psv_txt:*
admin|callback_query|survey_copy|psv_copy:*
admin|callback_query|survey_nudge_go|psv_nudge_go:*
admin|callback_query|survey_nudge_ask|psv_nudge:*
admin|callback_query|delete_user_confirm|delu_go:*
admin|callback_query|delete_user_cancel|delu_no
admin|callback_query|show_admin_checkin|admin_checkin
admin|callback_query|cna_send_confirm|cna_send:*
admin|callback_query|cna_send_go|cna_send_go:*
admin|callback_query|cna_send_cancel|cna_send_no
admin|callback_query|checkin_upload_start|checkin_upload_start
admin|callback_query|checkin_point_city_pick|checkin_point_city:*
admin|callback_query|checkin_point_pick|checkin_point:*
admin|callback_query|checkin_reissue_confirm|checkin_reissue:*
admin|callback_query|checkin_reissue_go|checkin_reissue_yes:*
admin|callback_query|checkin_reissue_cancel|checkin_reissue_no
admin|callback_query|checkin_test_start|checkin_test_start
admin|callback_query|checkin_test_qr|checkin_test_qr
admin|callback_query|checkinqr_send_confirm|checkinqr_send:*
admin|callback_query|checkinqr_send_go|checkinqr_send_go:*
admin|callback_query|checkinqr_send_cancel|checkinqr_send_no
admin|callback_query|checkinqr_cfg_screen|checkinqr_cfg:*
admin|callback_query|checkinqr_toggle_go|checkinqr_toggle:*
admin|callback_query|checkinqr_time_start|checkinqr_time:*
admin|callback_query|venue_log_open|admin_venue_log
admin|callback_query|venue_log_page_cb|vlog:*
admin|callback_query|venue_log_staff_pick|vlogst
admin|callback_query|venue_revoke_find|vrv_find
admin|callback_query|venue_revoke_user|vrv_u:*
admin|callback_query|venue_revoke_confirm|vrv_p:*
admin|callback_query|venue_revoke_go|vrv_go:*
admin|callback_query|checkin_training_sheet|checkin_training_sheet
admin|callback_query|training_move_open|checkin_training_move
admin|callback_query|training_move_pick|ctm_pick:*
admin|callback_query|training_move_go|ctm_go:*
admin|callback_query|training_move_cancel|ctm_no
admin|callback_query|admin_sos|admin_sos
admin|callback_query|asos_city_open|asos_city:*
admin|callback_query|asos_page|asos:*
admin|callback_query|asos_bind_start|asos_bind
admin|callback_query|sos_claim|sos_claim:*
admin|callback_query|sos_takeover|sos_takeover:*
admin|callback_query|sos_takeover_go|sos_takeover_go:*
admin|callback_query|sos_takeover_no|sos_takeover_no:*
admin|callback_query|sos_resolve|sos_resolve:*
admin|callback_query|asos_settings_open|asos_settings
admin|callback_query|asos_noop|asos_noop
admin|callback_query|asos_set_delay|asos_set_delay:*
admin|callback_query|asos_delay_custom_start|asos_delay_custom:*
admin|callback_query|asos_settings_edit_start|asos_settings_edit:*
admin|callback_query|admin_forum_functions_entry|admin_forum_functions
admin|callback_query|admin_forum_functions_city_pick|forumfn_city:*
admin|callback_query|checkinvol_cfg_screen|checkinvol_cfg:*
admin|callback_query|checkinvol_toggle_go|checkinvol_toggle:*
admin|callback_query|checkinvol_time_start|checkinvol_time:*
admin|callback_query|forumdaymenu_cfg_screen|forumdaymenu_cfg:*
admin|callback_query|forumdaymenu_toggle_go|forumdaymenu_toggle:*
admin|callback_query|forumdaymenu_time_start|forumdaymenu_time:*
admin|callback_query|forumwelcome_cfg_screen|forumwelcome_cfg:*
admin|callback_query|forumwelcome_toggle_go|forumwelcome_toggle:*
admin|callback_query|forumdayreport_cfg_screen|forumdayreport_cfg:*
admin|callback_query|forumdayreport_toggle_go|forumdayreport_toggle:*
admin|callback_query|forumdayreport_time_start|forumdayreport_time:*
admin|callback_query|forumdayreport_now_go|forumdayreport_now:*
admin|callback_query|forumdayreport_csv_go|forumdayreport_csv:*
admin|callback_query|forumnoshowpoll_cfg_screen|forumnoshowpoll_cfg:*
admin|callback_query|forumnoshowpoll_toggle_go|forumnoshowpoll_toggle:*
admin|callback_query|forumnoshowpoll_time_start|forumnoshowpoll_time:*
admin|callback_query|rgnm_cfg_screen|rgnm_cfg:*
admin|callback_query|rgnm_toggle_go|rgnm_toggle:*
admin|callback_query|rgnm_time_start|rgnm_time:*
admin|callback_query|rgnm_status_toggle_go|rgnm_status_toggle:*
admin|callback_query|rgnm_target_start|rgnm_target_start:*
admin|callback_query|rgnm_target_pick|rgnm_target_pick:*
admin|callback_query|prog_view_toggle_go|prog_view_toggle:*
admin|callback_query|prog_photo_start|prog_photo:*
admin|callback_query|prog_photo_cancel|prog_photo_cancel:*
admin|callback_query|prog_photo_del_ask|prog_photo_del:*
admin|callback_query|prog_photo_del_go|prog_photo_delgo:*
admin|callback_query|prog_agd_open|prog_agd:*
admin|callback_query|prog_agd_upload|prog_agdup:*
admin|callback_query|prog_agd_back|prog_agdx:*
admin|callback_query|prog_agd_show|prog_agdshow:*
admin|callback_query|prog_agd_del_ask|prog_agddel:*
admin|callback_query|prog_agd_del_go|prog_agddelgo:*
admin|callback_query|checkin_stats_open|checkin_stats
admin|callback_query|checkin_stats_refresh|checkin_stats_refresh
admin|callback_query|checkin_stats_csv|checkin_stats_csv
admin|callback_query|forum_ready_open|forum_ready:*
admin|callback_query|forum_ready_refresh|forum_ready_re:*
admin|callback_query|citymove_start|citymv_start:*
admin|callback_query|citymove_pick_city|citymv_pick:*
admin|callback_query|citymove_notify_toggle|citymv_notify:*
admin|callback_query|citymove_apply|citymv_apply:*
admin|callback_query|citymove_cancel|citymv_cancel:*
admin|callback_query|checkin_floor_open|checkin_floor
admin|callback_query|checkin_floor_refresh|checkin_floor_refresh
admin|callback_query|volinvite_entry|volinvite_entry
admin|callback_query|volinvite_city_pick|volinvite_city_pick:*
admin|callback_query|volinvite_cfg_screen|volinvite_cfg:*
admin|callback_query|volinvite_toggle_go|volinvite_toggle:*
admin|callback_query|volinvite_new_start|volinvite_new:*
admin|callback_query|volinv_link_expiry_pick|volinv_le:*
admin|callback_query|volinv_rights_expiry_pick|volinv_re:*
admin|callback_query|volinv_limit_pick_and_create|volinv_lim:*
admin|callback_query|volinv_revoke_confirm|volinv_revoke:*
admin|callback_query|volinv_revoke_go|volinv_revoke_go:*
admin|callback_query|volinv_revoke_no|volinv_revoke_no:*
admin|callback_query|volinv_users_list|volinv_users:*
admin|callback_query|volinv_remove_user|volinv_removeuser:*
admin|callback_query|lost_found_new_entry|lost_found_new
admin|callback_query|lostfound_city_pick|lostfound_city_pick:*
admin|callback_query|lost_found_cancel_preview|lostfound_cancel
admin|callback_query|lost_found_publish|lostfound_publish
admin|callback_query|lostfound_return|lostfound_return:*
admin|callback_query|lostfound_cfg_screen|lostfound_cfg:*
admin|callback_query|lostfound_toggle_go|lostfound_toggle:*
admin|callback_query|revertp_start|revertp_start:*
admin|callback_query|revertp_toggle|revertp_toggle:*
admin|callback_query|revertp_apply|revertp_apply:*
admin|callback_query|revertp_cancel|revertp_cancel:*
admin|callback_query|resubg_start|resubg_start:*
admin|callback_query|resubg_toggle|resubg_toggle:*
admin|callback_query|resubg_apply|resubg_apply:*
admin|callback_query|resubg_cancel|resubg_cancel:*
admin|callback_query|resubg_revoke|resubg_revoke:*
admin|callback_query|editg_start|editg_start:*
admin|callback_query|editg_toggle|editg_toggle:*
admin|callback_query|editg_apply|editg_apply:*
admin|callback_query|editg_cancel|editg_cancel:*
admin|callback_query|editg_revoke|editg_revoke:*
admin|callback_query|regreset_start|regreset_start:*
admin|callback_query|regreset_toggle|regreset_toggle:*
admin|callback_query|regreset_apply|regreset_apply:*
admin|callback_query|regreset_cancel|regreset_cancel:*
admin|callback_query|resumerep_start|resumerep_start:*
admin|callback_query|resumerep_cancel|resumerep_cancel:*
admin|callback_query|sheet_reconcile_open|admin_sheet_reconcile
admin|callback_query|sheet_reconcile_csv|sheetrec_csv
admin|callback_query|sheet_reconcile_append_confirm|sheetrec_append_confirm
admin|callback_query|sheet_reconcile_append_go|sheetrec_append_go
admin|callback_query|sheet_reconcile_status_confirm|sheetrec_status_confirm
admin|callback_query|sheet_reconcile_status_go|sheetrec_status_go
admin|callback_query|sheet_reconcile_resend_confirm|sheetrec_resend_confirm
admin|callback_query|sheet_reconcile_resend_go|sheetrec_resend_go
admin|callback_query|forumstats_cfg_screen|forumstats_cfg:*
admin|callback_query|forumstats_toggle_go|forumstats_toggle:*
admin|callback_query|forumstats_preview_go|forumstats_preview:*
admin|callback_query|forumstats_pick_go|forumstats_pick:*
admin|callback_query|forumstats_send_go|forumstats_send_go:*
admin|callback_query|chat_rating_open|admin_chat_rating
admin|callback_query|chrate_back|chrate:back
admin|callback_query|chrate_mode|chrate:mode:*
admin|callback_query|chrate_edit|chrate:edit:*
admin|callback_query|chrate_reset|chrate:rst:*
admin|callback_query|chrate_tasks|chrate:tasks:*
admin|callback_query|chrate_task_toggle|chrate:task:*
admin|callback_query|chat_import_open|chimp:open
admin|callback_query|chat_import_pick|chimp:chat:*
admin|callback_query|chat_import_cancel_button|chimp:cancel
admin|callback_query|chat_import_go|chimp:go
admin|callback_query|chat_cleanup_open|admin_chat_cleanup
admin|callback_query|chclean_toggle|chclean:t:*
admin|callback_query|chclean_delay|chclean:delay
admin|callback_query|chat_reconcile_now|admin_chat_reconcile
admin|callback_query|chpost_open|chpost:open:*
admin|callback_query|chpost_toggle|chpost:toggle:*
admin|callback_query|chpost_day|chpost:day:*
admin|callback_query|chpost_cumulative|chpost:cum:*
admin|callback_query|chpost_edit|chpost:edit:*
admin|callback_query|chpost_preview|chpost:preview:*
admin|callback_query|chpost_publish_ask|chpost:pub:*
admin|callback_query|chpost_publish_cancel|chpost:no
admin|callback_query|chpost_publish_go|chpost:go:*
admin|callback_query|onsitereg_cfg_screen|onsitereg_cfg:*
admin|callback_query|onsitereg_toggle_go|onsitereg_toggle:*
admin|callback_query|onsitereg_qr_send|onsitereg_qr:*
admin|callback_query|amb_section_off|
admin|callback_query|toggle_amb_team_selection|toggle_amb_team_selection
admin|callback_query|show_amb_entry|admin_amb_entry
admin|callback_query|amb_mode_confirm|ambs_mode
admin|callback_query|amb_mode_apply|ambs_mode_go:*
admin|callback_query|amb_limit_start|ambs_limit
admin|callback_query|amb_limit_cancel|ambs_limit_cancel
admin|callback_query|amb_texts_menu|ambs_texts
admin|callback_query|show_candidates|admin_amb_candidates
admin|callback_query|candidates_page|ambc:*
admin|callback_query|person_card|ambp:*
admin|callback_query|take_person|ambc_take:*
admin|callback_query|later_person|ambc_later:*
admin|callback_query|toggle_pack|ambc_pack:*
admin|callback_query|give_slot|ambc_slot:*
admin|callback_query|remove_confirm|ambc_rm:*
admin|callback_query|remove_apply|ambc_rm_go:*
admin|callback_query|candidates_csv|ambc_csv
admin|callback_query|show_form_card|ambc_card:*
admin|callback_query|decline_all_confirm|ambc_decl
admin|callback_query|decline_all_cancel|ambc_decl_no
admin|callback_query|decline_all_go|ambc_decl_go:*
admin|callback_query|appoint_start|ambc_add
admin|callback_query|appoint_cancel|ambc_add_cancel
admin|callback_query|appoint_pick|ambc_add_pick:*
admin|callback_query|appoint_go|ambc_add_go:*
admin|callback_query|archive_csv|ambc_arch_csv
admin|callback_query|attach_start|admin_amb_attach
admin|callback_query|attach_cancel|ambj_cancel
admin|callback_query|attach_pick|ambj_pick:*
admin|callback_query|attach_go|ambj_go
admin|callback_query|show_ladder|ambl:main
admin|callback_query|ladder_add|ambl_add
admin|callback_query|ladder_del|ambl_del
admin|callback_query|ladder_del_go|ambl_del_go
admin|callback_query|ladder_quota_toggle|ambl_quota:*
admin|callback_query|ladder_require_toggle|ambl_req
admin|callback_query|revoke_start|ambl_rev
admin|callback_query|revoke_cancel|ambl_rev_cancel
admin|callback_query|revoke_pick|ambl_rev_pick:*
admin|callback_query|revoke_go|ambl_rev_go:*
admin|callback_query|promote_confirm|ambl_prom:*
admin|callback_query|promote_go|ambl_prom_go:*
admin|callback_query|unrevoke_list|ambl_unrev
admin|callback_query|unrevoke_go|ambl_unrev_go:*
admin|callback_query|show_amb_points|admin_amb_points
admin|callback_query|amb_points_start|ambpt_coins
admin|callback_query|amb_points_cancel|ambpt_coins_cancel
admin|callback_query|amb_points_toggle|ambpt_toggle:*
admin|callback_query|amb_backfill_preview|ambpt_fill
admin|callback_query|amb_backfill_go|ambpt_fill_go*
admin|callback_query|amb_reset_menu|ambrst
admin|callback_query|amb_reset_preview|ambrst_p:*
admin|callback_query|amb_reset_go|ambrst_go:*
admin|callback_query|amb_separator|amb_sep
admin|callback_query|amb_addon_ask|amb_addon_ask:*
admin|callback_query|amb_addon_go|amb_addon_go:*
admin|callback_query|amb_off_note|amb_off_note
admin|callback_query|amb_addon_look|amb_addon_look
admin|callback_query|forumfn_qr_screen|forumfn_qr:*
admin|callback_query|forumfn_qr_set|forumfn_qr_set:*
admin|callback_query|forumfn_back|forumfn_back:*
admin|callback_query|forumfn_open|forumfn_open:*
admin|callback_query|show_source_links|admin_source_links
admin|callback_query|source_link_new|srclink_new
admin|callback_query|source_link_cancel|srclink_cancel
admin|callback_query|admin_ext_forms|admin_ext_forms
admin|callback_query|extf_page|extf_p:*
admin|callback_query|extf_card|extf_card:*
admin|callback_query|extf_pause|extf_pause:*
admin|callback_query|extf_resume|extf_resume:*
admin|callback_query|extf_notify|extf_notify:*
admin|callback_query|extf_disable|extf_disable:*
admin|callback_query|extf_disable_ok|extf_disable_ok:*
admin|callback_query|extf_purge|extf_purge:*
admin|callback_query|extf_purge_ok|extf_purge_ok:*
admin|callback_query|extf_view|extf_view:*
admin|callback_query|extf_appkeys|extf_appkeys
admin|callback_query|extf_appkeys_edit|extf_appkeys_edit
admin|callback_query|extf_oauth|extf_oauth
admin|callback_query|extf_oauth_noorg|extf_oauth_noorg
admin|callback_query|extf_tab|extf_tab:*
admin|callback_query|extf_tabnew|extf_tabnew:*
admin|callback_query|extf_tabpick|extf_tabpick:*
admin|callback_query|extf_tabnone|extf_tabnone:*
admin|callback_query|extf_hook|extf_hook:*
admin|callback_query|extf_rehook|extf_rehook:*
admin|callback_query|extf_rehook_ok|extf_rehook_ok:*
admin|callback_query|extf_add_yandex|extf_add:yandex
admin|callback_query|extf_add_google|extf_add:google
admin|callback_query|extf_push|extf_push
admin|callback_query|extf_push_title_default|extf_push_title_default
admin|callback_query|extf_gtab|extf_gtab:*
admin|callback_query|extf_gwarn_ok|extf_gwarn_ok
admin|callback_query|extf_gwarn_no|extf_gwarn_no
admin|callback_query|extf_key|extf_key:u,extf_key:p
admin|callback_query|extf_keyset|extf_keyset:*
admin|callback_query|extf_keys_ok|extf_keys_ok
admin|callback_query|extf_newp|extf_newp:*
admin|callback_query|extf_import_start|extf_import:*
admin|callback_query|extf_pkeys|extf_pkeys:*
admin|callback_query|extf_pkey|extf_pkey:*
admin|callback_query|extf_pkeyset|extf_pkeyset:*
admin|callback_query|extf_purpose|extf_purpose:*
admin|callback_query|extf_purpose_set|extf_purpose_set:*
admin|callback_query|extf_purpose_ok|extf_purpose_ok:*
admin|callback_query|extf_reg|extf_reg:*
admin|callback_query|extf_regq|extf_regq:*
admin|callback_query|extf_regqset|extf_regqset:*
admin|callback_query|extf_regcity|extf_regcity:*
admin|callback_query|extf_regcityset|extf_regcityset:*
admin|callback_query|extf_regappr|extf_regappr:*
admin|callback_query|admin_delegations|admin_delegations
admin|callback_query|dlg_univ|dlg_univ:*
admin|callback_query|dlg_form_pick|dlg_form_pick
admin|callback_query|dlg_form|dlg_form:*
admin|callback_query|dlg_keys|dlg_keys
admin|callback_query|dlg_key|dlg_key:*
admin|callback_query|dlg_keyset|dlg_keyset:*
admin|callback_query|dlg_keys_ok|dlg_keys_ok
admin|callback_query|dlg_cancel|dlg_cancel
admin|callback_query|dlg_game|dlg_game
admin|callback_query|dlg_off_alert|dlg_off_alert
admin|callback_query|dlg_cutoff|dlg_cutoff
admin|callback_query|dlg_courses|dlg_courses
admin|callback_query|dlg_course|dlg_course:*
admin|callback_query|dlg_courses_done|dlg_courses_done
admin|callback_query|dlg_apply|dlg_apply
admin|callback_query|dlg_arm|dlg_arm
admin|callback_query|dlg_arm_yes|dlg_arm_yes
admin|callback_query|dlg_disarm|dlg_disarm
admin|callback_query|dlg_text|dlg_text
admin|callback_query|dlg_text_pick|dlg_text:*
admin|callback_query|dlg_sheet|dlg_sheet
admin|callback_query|dlg_tab|dlg_tab:*
admin|callback_query|dlg_check|dlg_check
admin|callback_query|dlg_write_on|dlg_write_on
admin|callback_query|dlg_write_yes|dlg_write_yes
admin|callback_query|dlg_write_off|dlg_write_off
admin|callback_query|dlg_write_off_yes|dlg_write_off_yes
admin|callback_query|dlg_review|dlg_review:*
admin|callback_query|dlg_card|dlg_card:*
admin|callback_query|dlg_ta|dlg_ta:*
admin|callback_query|dlg_absent|dlg_absent:*
admin|callback_query|dlg_link|dlg_link:*
admin|callback_query|dlg_pick|dlg_pick:*
admin|callback_query|dlg_link_yes|dlg_link_yes
admin|callback_query|forumtz_cfg_screen|forumtz_cfg:*
admin|callback_query|forumtz_set_go|forumtz_set:*
admin|callback_query|admin_coins_transfer|admin_coins_transfer
admin|callback_query|cointr_cancel|cointr_cancel
admin|callback_query|cointr_tab|cointr_tab:*
admin|callback_query|cointr_go|cointr_go:*
admin|callback_query|settings_enum_pick|settings_enum_pick:*
admin|callback_query|export_participants|admin_export_participants
admin|callback_query|prog_tmok|prog_tmok:*
admin|callback_query|prog_tmno|prog_tmno
admin|callback_query|prog_lmok|prog_lmok:*
admin|callback_query|prog_lmno|prog_lmno
admin|callback_query|prog_trkl|prog_trkl:*
admin|callback_query|prog_trkn|prog_trkn:*
admin|callback_query|prog_trko|prog_trko:*
admin|callback_query|prog_trkr|prog_trkr:*
admin|callback_query|prog_trkm|prog_trkm:*
admin|callback_query|prog_trkx|prog_trkx:*
admin|callback_query|prog_trkxgo|prog_trkxgo:*
admin|callback_query|prog_cmpl|prog_cmpl:*
admin|callback_query|prog_cmpn|prog_cmpn:*
admin|callback_query|prog_cmpo|prog_cmpo:*
admin|callback_query|prog_cmpr|prog_cmpr:*
admin|callback_query|prog_cmpm|prog_cmpm:*
admin|callback_query|prog_cmpx|prog_cmpx:*
admin|callback_query|prog_cmpxgo|prog_cmpxgo:*
admin|callback_query|prog_enrcancel|prog_enrcancel
admin|callback_query|prog_enrcard|prog_enrcard:*
admin|callback_query|prog_enrtrk|prog_enrtrk:*
admin|callback_query|prog_enrtrkgo|prog_enrtrkgo:*
admin|callback_query|prog_enrcmp|prog_enrcmp:*
admin|callback_query|prog_enrcl|prog_enrcl:*
admin|callback_query|prog_enrlim0|prog_enrlim0:*
admin|callback_query|prog_enrlim|prog_enrlim:*
admin|callback_query|prog_enrl|prog_enrl:*
admin|callback_query|prog_enrlt|prog_enrlt:*
admin|callback_query|prog_enrx|prog_enrx:*
admin|callback_query|prog_enrset|prog_enrset:*
admin|callback_query|prog_enrsw|prog_enrsw:*
admin|callback_query|prog_enrqo|prog_enrqo:*
admin|callback_query|prog_enrco|prog_enrco:*
admin|callback_query|prog_enrdl|prog_enrdl:*
admin|callback_query|prog_enrtx|prog_enrtx:*
admin|callback_query|prog_enrte|prog_enrte:*
admin|callback_query|prog_enrsh|prog_enrsh:*
admin|callback_query|prog_enrshgo|prog_enrshgo:*
admin|callback_query|prog_srm|prog_srm:*
admin|callback_query|prog_srmon|prog_srmon:*
admin|callback_query|prog_srmmo|prog_srmmo:*
admin|callback_query|prog_srmmin|prog_srmmin:*
admin|callback_query|prog_srmtx|prog_srmtx:*
admin|callback_query|prog_srmtm|prog_srmtm:*
admin|callback_query|prog_srmex|prog_srmex:*
admin|callback_query|prog_srmaud|prog_srmaud:*
admin|callback_query|prog_qz|prog_qz:*
admin|callback_query|prog_qzcancel|prog_qzcancel
admin|callback_query|prog_qzsw|prog_qzsw:*
admin|callback_query|prog_qzrt|prog_qzrt:*
admin|callback_query|prog_qzmode|prog_qzmode:*
admin|callback_query|prog_qzf|prog_qzf:*
admin|callback_query|prog_qzql|prog_qzql:*
admin|callback_query|prog_qzqn|prog_qzqn:*
admin|callback_query|prog_qzq|prog_qzq:*
admin|callback_query|prog_qzqe|prog_qzqe:*
admin|callback_query|prog_qzqm|prog_qzqm:*
admin|callback_query|prog_qzqx|prog_qzqx:*
admin|callback_query|prog_qzqxgo|prog_qzqxgo:*
admin|callback_query|prog_qzon|prog_qzon:*
admin|callback_query|prog_qzo|prog_qzo:*
admin|callback_query|prog_qzoe|prog_qzoe:*
admin|callback_query|prog_qzoc|prog_qzoc:*
admin|callback_query|prog_qzop|prog_qzop:*
admin|callback_query|prog_qzox|prog_qzox:*
admin|callback_query|prog_qzoxgo|prog_qzoxgo:*
admin|callback_query|prog_qzl|prog_qzl:*
admin|callback_query|prog_qzln|prog_qzln:*
admin|callback_query|prog_qzlo|prog_qzlo:*
admin|callback_query|prog_qzle|prog_qzle:*
admin|callback_query|prog_qzlx|prog_qzlx:*
admin|callback_query|prog_qzlxgo|prog_qzlxgo:*
admin|callback_query|prog_qzst|prog_qzst:*
admin|callback_query|prog_qzlink|prog_qzlink:*
admin|callback_query|prog_qztx|prog_qztx:*
admin|callback_query|prog_qzte|prog_qzte:*
admin|callback_query|prog_qzimp|prog_qzimp:*
admin|callback_query|prog_qztpl|prog_qztpl:*
admin|callback_query|prog_qzapply|prog_qzapply:*
admin|callback_query|prog_qzimpno|prog_qzimpno:*
admin|callback_query|bot_avatar_open|admin_bot_avatar
admin|callback_query|bot_avatar_cancel|botava_cancel
admin|callback_query|bot_avatar_set_go|botava_set_yes
admin|callback_query|bot_avatar_remove_ask|botava_rm
admin|callback_query|bot_avatar_remove_go|botava_rm_yes
admin|callback_query|decresend_start|decresend_start:*
admin|callback_query|decresend_go|decresend_go:*
admin|callback_query|decresend_cancel|decresend_cancel:*
admin|callback_query|settings_search_start|settings_search
admin|callback_query|settings_search_cancel|settings_search_cancel
admin|callback_query|sheet_target_screen|admin_sheet_target
admin|callback_query|sheet_target_set|sheet_target_set
admin|callback_query|sheet_target_apply|sheet_target_apply
admin|callback_query|sheet_target_env|sheet_target_env
admin|callback_query|sheet_target_env_go|sheet_target_env_go
admin|callback_query|setup_wizard_overview|setupw_city,setupw_pick:*,admin_setup_wizard
admin|callback_query|setup_wizard_overview|setupw_city,setupw_pick:*,admin_setup_wizard
admin|callback_query|setup_wizard_overview|setupw_city,setupw_pick:*,admin_setup_wizard
admin|callback_query|setup_wizard_step|setupw_s:*
admin|callback_query|setup_wizard_field|setupw_f:*
admin|callback_query|setup_wizard_screen|setupw_scr:*
admin|callback_query|certadm_home|certadm_home
admin|callback_query|certadm_open|certadm_open
admin|callback_query|certadm_tpls|certadm_tpls
admin|callback_query|certadm_tpl|certadm_tpl:*
admin|callback_query|certadm_tpldel|certadm_tpldel:*
admin|callback_query|certadm_ppl|certadm_ppl:*
admin|callback_query|certadm_yes|certadm_yes:*
admin|callback_query|certadm_rm|certadm_rm:*
admin|callback_query|certadm_clr|certadm_clr:*
admin|callback_query|certadm_clrgo|certadm_clrgo:*
admin|callback_query|certadm_preview|certadm_preview
admin|callback_query|certadm_kind_new|certadm_kind_new
admin|callback_query|certadm_kind_aud|certadm_kind_aud:*
admin|callback_query|certadm_kind_role|certadm_kind_role:*
admin|callback_query|certadm_kind_fld|certadm_kind_fld:*
admin|callback_query|certadm_kind_day|certadm_kind_day:*
admin|callback_query|certadm_kind_del|certadm_kind_del:*
admin|callback_query|certadm_kind_open|certadm_kind:*
admin|callback_query|certadm_font|certadm_font
admin|callback_query|certadm_font_clear|certadm_font_clear
admin|callback_query|shop_home|admin_shop,shp_work
admin|callback_query|shop_home_edit|shp_home,shp_hm
admin|callback_query|shop_home_page|shp_hp:*
admin|callback_query|shop_toggle_open|shp_open,shp_open:m
admin|callback_query|shop_sell_start|shp_sell,shp_sell:m
admin|callback_query|shop_card|shp_u:*
admin|callback_query|shop_pick|shp_p:*
admin|callback_query|shop_go|shp_go:*
admin|callback_query|shop_undo|shp_undo:*
admin|callback_query|shop_undo_go|shp_undogo:*
admin|callback_query|shop_items|shp_items,shp_items:m
admin|callback_query|shop_item|shp_it:*
admin|callback_query|shop_item_toggle|shp_act:*
admin|callback_query|shop_item_delete|shp_del:*
admin|callback_query|shop_item_delete_go|shp_delgo:*
admin|callback_query|shop_new|shp_new,shp_new:m
admin|callback_query|shop_edit|shp_ed:*
admin|callback_query|shop_top|shp_top:*
admin|callback_query|shop_top_csv|shp_topcsv,shp_topcsv:m
admin|callback_query|shop_sales|shp_sales:*
admin|callback_query|shop_sales_csv|shp_salescsv,shp_salescsv:m
admin|callback_query|shop_sales_sheet|shp_salessheet,shp_salessheet:m
admin|callback_query|shop_toggle_reserve|shp_resv,shp_resv:m
admin|callback_query|shop_code_start|shp_code,shp_code:m
admin|callback_query|shop_res_card|shp_rc:*
admin|callback_query|shop_res_issue|shp_rgo:*
admin|callback_query|shop_res_cancel|shp_rcan:*
admin|callback_query|shop_res_cancel_go|shp_rcango:*
admin|callback_query|shop_photo_start|shp_ph:*
admin|callback_query|shop_photo_delete|shp_phdel:*
admin|callback_query|shop_photo_delete_go|shp_phdelgo:*
admin|callback_query|on_summary_button|cchat:keep:*,cchat:ask:*,cchat:yes:*,cchat:no:*,cchat:page:*
admin|callback_query|on_summary_button|cchat:keep:*,cchat:ask:*,cchat:yes:*,cchat:no:*,cchat:page:*
admin|callback_query|on_summary_button|cchat:keep:*,cchat:ask:*,cchat:yes:*,cchat:no:*,cchat:page:*
admin|callback_query|on_summary_button|cchat:keep:*,cchat:ask:*,cchat:yes:*,cchat:no:*,cchat:page:*
admin|callback_query|on_summary_button|cchat:keep:*,cchat:ask:*,cchat:yes:*,cchat:no:*,cchat:page:*
admin|callback_query|city_chat_open|admin_city_chat
admin|callback_query|city_chat_pick|cchat:open:*
admin|callback_query|city_chat_join_mode|cchat:req:*
admin|callback_query|city_chat_open_mode|cchat:now:*
admin|callback_query|city_chat_no_limit|cchat:lnone:*
admin|callback_query|city_chat_no_days|cchat:dnone:*
admin|callback_query|city_chat_ask_limit|cchat:lask:*
admin|callback_query|city_chat_ask_days|cchat:dask:*
admin|callback_query|city_chat_summary|cchat:sum:*
admin|callback_query|city_chat_apply|cchat:apply:*
admin|callback_query|city_chat_stay|cchat:stay:*
admin|callback_query|findw_start|findw_start:*
admin|callback_query|findw_cancel|findw_cancel:*
admin|callback_query|apprej_start|apprej_start:*
admin|callback_query|apprej_apply|apprej_apply:*
admin|callback_query|apprej_cancel|apprej_cancel:*
admin|callback_query|rsv_open|rsv
admin|callback_query|rsv_act|rsv:*
admin|callback_query|prog_fbday_open|prog_fbday:*
admin|callback_query|prog_fbc_open|prog_fbc:*
admin|callback_query|prog_fbset_open|prog_fbset:*
admin|callback_query|prog_fbtoggle|prog_fbtoggle:*
admin|callback_query|prog_fbdelay|prog_fbdelay:*
admin|callback_query|prog_fbdelay_custom_start|prog_fbdelay_custom:*
admin|callback_query|prog_fbtext_edit|prog_fbtext:*
payment|message|process_receipt_document|state:Registration:*
payment|message|process_receipt_photo|state:Registration:*
payment|message|process_receipt_invalid|state:Registration:*
payment|callback_query|process_payment_option|pay_option:*
payment|callback_query|process_pay_later|pay_later*
registration|message|process_recall_ignore|state:Registration:*
registration|message|cmd_start|cmd:start
registration|message|cancel_registration|state:Registration:*
registration|message|process_confirm_ok|state:Registration:*
registration|message|process_confirm_edit|state:Registration:*
registration|message|process_confirm_other|state:Registration:*
registration|message|process_resume|state:Registration:*
registration|message|process_resume_text|state:Registration:*
registration|message|process_resume_invalid|state:Registration:*
registration|message|process_date_input|state:Registration:*
registration|message|process_select_input|state:Registration:*
registration|message|process_multi_ignore|state:Registration:*
registration|message|process_ambassador|state:Registration:*
registration|message|process_consent_ignore|state:Registration:*
registration|message|process_full_name|state:Registration:*
registration|message|process_age|state:Registration:*
registration|message|process_email|state:Registration:*
registration|message|process_phone_contact|state:Registration:*
registration|message|process_phone|state:Registration:*
registration|message|process_vk|state:Registration:*
registration|message|process_city|state:Registration:*
registration|message|process_source|state:Registration:*
registration|message|process_local_committee|state:Registration:*
registration|message|process_position|state:Registration:*
registration|message|process_education_status|state:Registration:*
registration|message|process_university|state:Registration:*
registration|message|process_course|state:Registration:*
registration|message|process_specialty|state:Registration:*
registration|message|process_work_status|state:Registration:*
registration|message|process_work_sphere|state:Registration:*
registration|message|process_missing_skills|state:Registration:*
registration|message|process_expectations|state:Registration:*
registration|message|process_informal_day|state:Registration:*
registration|message|process_attendance_format|state:Registration:*
registration|message|process_comments|state:Registration:*
registration|message|process_department|state:Registration:*
registration|message|process_aiesec_role|state:Registration:*
registration|message|process_needs_certificate|state:Registration:*
registration|message|process_english_level|state:Registration:*
registration|message|process_allergies|state:Registration:*
registration|message|process_food_pref|state:Registration:*
registration|message|process_alumni_status|state:Registration:*
registration|message|process_arrival|state:Registration:*
registration|message|process_housing|state:Registration:*
registration|message|process_bed_sharing|state:Registration:*
registration|message|process_bed_partner|state:Registration:*
registration|message|process_transport|state:Registration:*
registration|message|process_cc_shop|state:Registration:*
registration|message|process_exp_organizers|state:Registration:*
registration|message|process_exp_content|state:Registration:*
registration|message|process_volunteer|state:Registration:*
registration|message|menu_lang_open|
registration|message|process_mini_projects|state:Registration:*
registration|message|process_mini_portfolio|state:Registration:*
registration|message|process_mini_direction|state:Registration:*
registration|message|process_case_optin|state:Registration:*
registration|message|process_activity_org|state:Registration:*
registration|message|process_activity_forums|state:Registration:*
registration|message|process_activity_count|state:Registration:*
registration|message|process_activity_chat|state:Registration:*
registration|message|process_activity_break|state:Registration:*
registration|message|process_resume_link|state:Registration:*
registration|message|receive_lookup_text|
registration|message|receive_repeat_field|state:Registration:*
registration|callback_query|recall_keep|recall_keep:*
registration|callback_query|recall_change|recall_change:*
registration|callback_query|party_pick|party_pick:*
registration|callback_query|admin_rereg|admin_rereg
registration|callback_query|rereg_start|rereg_start
registration|callback_query|party_fallback_full|party_fallback_full
registration|callback_query|city_pick|city_pick:*
registration|callback_query|cancel_registration_confirm|reg_cancel_yes
registration|callback_query|cancel_registration_dismiss|reg_cancel_no
registration|callback_query|process_multi_toggle|regmulti:*
registration|callback_query|process_multi_done|regmulti_done:*
registration|callback_query|process_consent_accept|consent_accept:*
registration|callback_query|consent_renew_accept|consent_renew:*
registration|callback_query|lang_pick_choose|lang_pick:*
registration|callback_query|reg_resume_continue|reg_resume:continue
registration|callback_query|reg_resume_restart|reg_resume:restart
registration|callback_query|reg_resume_restart_yes|reg_resume:restart_yes
registration|callback_query|reg_handoff_to_bot|reg_handoff:to_bot
registration|callback_query|regfork_pick|regfork:*
registration|callback_query|regamb_want|regamb:want
registration|callback_query|regamb_later|regamb:later
registration|callback_query|reglookup_pick|reglookup:*
registration|callback_query|regedu_pick|regedu:*
registration|callback_query|regrepeat_pick|regrepeat:*
registration|callback_query|manager_fill_form|
user_actions|message|show_my_coins|
user_actions|message|show_leaderboard|
user_actions|message|show_game_tasks|
user_actions|message|cancel_game_submit|state:GameSubmit:*
user_actions|message|receive_proof|state:GameSubmit:*
user_actions|message|upload_receipt_entry|
user_actions|message|show_info_menu|
user_actions|message|show_program|
user_actions|message|show_speakers|
user_actions|message|show_contacts|
user_actions|message|my_referral_link|
user_actions|message|my_referrals|
user_actions|message|show_faq|
user_actions|message|ask_organizer_start|
user_actions|message|cancel_question|state:Question:*
user_actions|message|process_question|state:Question:*
user_actions|message|open_miniapp_button|
user_actions|message|show_my_checkin_qr|
user_actions|message|show_important_today|
user_actions|message|sos_start|
user_actions|message|sos_collecting_done|state:SosReport:*
user_actions|message|sos_collecting_location|state:SosReport:*
user_actions|message|sos_collecting_step|state:SosReport:*
user_actions|message|sos_delegate_followup|
user_actions|message|sfb_comment_step|
user_actions|message|fnsp_other_step|state:ForumNoshowPollOther:*
user_actions|message|session_enroll_menu|
user_actions|message|quiz_menu|
user_actions|message|menu_edit_anketa|
user_actions|message|survey_text_step|
user_actions|message|survey_non_text_step|
user_actions|message|certificate_command|cmd:certificate
user_actions|message|certificate_name_input|state:CertificateName:*
user_actions|message|coming_yes|
user_actions|message|coming_no|
user_actions|message|interview_menu|
user_actions|message|transfer_feed_here|cmd:write_here
user_actions|message|reg_handoff_idle_fallback|
user_actions|callback_query|gbal_history|gbal_history:*
user_actions|callback_query|gbal_top|gbal_top
user_actions|callback_query|gbal_back|gbal_back
user_actions|callback_query|mytask_open|gtask_open:*
user_actions|callback_query|mytask_back|gtasks_back:*
user_actions|callback_query|gtasks_page|gtasks_page:*
user_actions|callback_query|gtasks_noop|gtasks_noop
user_actions|callback_query|mytask_submit_start|mytask_submit:*
user_actions|callback_query|finalize_game_submission|gs_done
user_actions|callback_query|gs_remove_last|gs_remove_last
user_actions|callback_query|gs_cancel|gs_cancel
user_actions|callback_query|info_date|info_date
user_actions|callback_query|info_place|info_place
user_actions|callback_query|faq_page|faq_list:*
user_actions|callback_query|faq_open_answer|faq_q:*
user_actions|callback_query|faq_ask|faq_ask
user_actions|callback_query|pds_day_open|pds_day:*
user_actions|callback_query|pds_days_back|pds_days
user_actions|callback_query|sfb_rate|
user_actions|callback_query|sfb_dismiss|
user_actions|callback_query|sfb_offer_comment|
user_actions|callback_query|fnsp_answer|fnsp:*
user_actions|callback_query|se_open|se:open
user_actions|callback_query|se_skip_quiz|se:skipq
user_actions|callback_query|se_quiz|se:quiz
user_actions|callback_query|se_track|se:t:*
user_actions|callback_query|se_slot|se:s:*
user_actions|callback_query|se_pick|se:p:*
user_actions|callback_query|se_replace|se:r:*
user_actions|callback_query|se_keep|se:k:*
user_actions|callback_query|se_clear|se:c:*
user_actions|callback_query|se_common|se:g
user_actions|callback_query|se_common_toggle|se:g:*
user_actions|callback_query|se_my|se:my
user_actions|callback_query|se_edit|se:ed
user_actions|callback_query|se_confirm|se:ok
user_actions|callback_query|quiz_go|qz:go
user_actions|callback_query|quiz_answer|qz:a:*
user_actions|callback_query|quiz_result|qz:res
user_actions|callback_query|quiz_retake|qz:re
user_actions|callback_query|sv_start|sv:s:*
user_actions|callback_query|sv_continue|sv:c:*
user_actions|callback_query|sv_option|sv:o:*
user_actions|callback_query|sv_done|sv:d:*
user_actions|callback_query|sv_skip|sv:k:*
user_actions|callback_query|sv_scale|sv:n:*
user_actions|callback_query|sv_table|sv:t:*
user_actions|callback_query|certificate_get|cert_get
user_actions|callback_query|certificate_edit|cert_edit
user_actions|callback_query|certificate_send|cert_ok
user_actions|callback_query|shop_showcase|shopv
user_actions|callback_query|shop_showcase_page|shopv_p:*
user_actions|callback_query|shop_photos|shopv_ph
user_actions|callback_query|shop_take|shopv_take:*
user_actions|callback_query|shop_take_go|shopv_go:*
user_actions|callback_query|shop_my|shopv_my
user_actions|callback_query|shop_my_qr|shopv_qr:*
user_actions|callback_query|shop_cancel|shopv_cancel:*
user_actions|callback_query|shop_cancel_go|shopv_cgo:*
user_actions|callback_query|interview_open|iv_open
user_actions|callback_query|interview_pick|iv_pick:*
user_actions|callback_query|interview_move|iv_move
user_actions|callback_query|interview_move_to|iv_moveto:*
user_actions|callback_query|interview_cancel|iv_cancel
user_actions|callback_query|interview_cancel_yes|iv_cancel_yes
user_actions|callback_query|show_wave_rating|ambwave
user_actions|callback_query|ambassador_path_pick|ambpath:*
user_actions|callback_query|ambassador_leave_start|ambleave
user_actions|callback_query|ambassador_leave_cancel|ambleave_no
user_actions|callback_query|ambassador_leave_confirm|ambleave_go
user_actions|callback_query|ambassador_join|ambjoin
user_actions|callback_query|checkin_qr_confirm_receipt|checkinqr_confirm
user_actions|callback_query|checkin_not_arrived_respond|cna:*
user_actions|callback_query|checkin_not_arrived_show_qr|cna_qr
user_actions|callback_query|regional_noshow_move_accept|rnm_accept
user_actions|callback_query|regional_noshow_move_confirm|rnm_confirm
user_actions|callback_query|regional_noshow_move_decline|rnm_decline
user_actions|callback_query|mute_broadcasts_today|bc_mute_today
user_actions|callback_query|unmute_broadcasts_today|bc_unmute_today
user_actions|callback_query|consent_tap|cns:*
user_actions|callback_query|toggle_notice_broadcasts|bc_notice_bc
user_actions|callback_query|toggle_notice_game|bc_notice_game
user_actions|callback_query|toggle_notice_reminders|bc_notice_rem
user_actions|callback_query|part_withdraw|part_withdraw:*
""".strip("\n").splitlines()


def test_handler_order_and_filter_snapshot_matches_golden():
    """Task 1: the core assert. A refactor that keeps ONE shared router object per god-file
    (this phase's chosen split — main.py itself is never touched) leaves this list byte-for-
    byte identical; ANY reorder, dropped handler, or changed filter literal fails here first,
    before a single manual smoke-check is needed."""
    actual = _build_snapshot_lines()
    assert actual == GOLDEN_SNAPSHOT


def test_golden_snapshot_admin_spot_check_order():
    """Acceptance criteria spot-check: cmd_admin_help (the /admin entry point, current name for
    what the plan's stale text calls "cmd_admin") registers before the settings_* screen, which
    registers before the appr_* moderation queue, which registers before admin_game_* — i.e.
    admin.py's top-to-bottom authoring order is preserved in observer.handlers order."""
    admin_lines = [l for l in GOLDEN_SNAPSHOT if l.startswith("admin|")]
    idx_cmd_admin = next(i for i, l in enumerate(admin_lines) if "|cmd_admin_help|" in l)
    idx_settings = next(i for i, l in enumerate(admin_lines) if "|show_admin_settings|" in l)
    idx_appr = next(i for i, l in enumerate(admin_lines) if "|show_applications|" in l)
    idx_game = next(i for i, l in enumerate(admin_lines) if "|show_game_tasks|" in l)
    assert idx_cmd_admin < idx_settings < idx_appr < idx_game


def test_snapshot_total_handler_count_is_292():
    """Second, independent invariant besides content — a handler silently added/removed
    without touching this file's golden text (impossible for a normal edit, but this guards
    against a golden-string typo slipping past review) is caught by count alone."""
    # Phase 28 (28-09, SU-10, задача 2): +1 admin_settings.py callback_query
    # toggle_resume_filename_short_mode, встал сразу после toggle_reg_offer_ref_link и перед
    # toggle_reg_scoring_enabled (472 -> 473).
    # Phase 28 (28-08, SU-08, задача 1): +5 handlers/regform/admin_reg_scoring.py callback_query
    # (admin_reg_scoring/scoring_toggle/scoring_drop/scoring_limit/scoring_noop), шов
    # импортируется из хвоста admin_moderation.py сразу после admin_modcard и перед
    # show_admin_settings_guide (466 -> 471); (28-08, SU-08, задача 3): +1 admin_settings.py
    # callback_query toggle_apps_queue_sort_by_score, встал сразу после
    # toggle_reg_scoring_enabled и перед toggle_reg_edit_remoderation (471 -> 472).
    # Phase 28 (28-07, SU-08, задача 3): +1 admin_settings.py callback_query
    # toggle_reg_scoring_enabled, встал сразу после toggle_reg_offer_ref_link и перед
    # toggle_reg_edit_remoderation (465 -> 466).
    # Phase 28 (28-06, SU-05/SU-06/SU-07, задача 2): +2 handlers/reg/reg_ambassador.py
    # (callback_query regamb_want/regamb_later), хвост callback_query-блока
    # registration.router, сразу после regfork_pick и перед user_actions.message
    # show_my_coins — шов импортируется из хвоста registration.py сразу после
    # reg_resume_fork (463 -> 465).
    # Phase 28 (28-06, SU-05/SU-06/SU-07, задача 1): +3 admin_settings.py callback_query
    # (toggle_reg_skip_source_for_referred/toggle_reg_referrer_must_be_ambassador/
    # toggle_reg_offer_ref_link), встали сразу после toggle_delegate_lang_ask_on_start и перед
    # toggle_reg_edit_remoderation (460 -> 463).
    # quick 260819: +toggle_preselect_enabled, +coinsman_amount_stale, +toggle_pending_reminder/
    # +toggle_nudge_enabled. Опросы (260822): +20 — 5 message (мастер PollCreate, две строки
    # poll_wizard_cancel = два декоратора) в хвост admin.message, 15 callback (список/карточка
    # admin_polls + мастер admin_poll_wizard) в хвост admin.callback_query; чистый аппенд,
    # перепроверен прогоном _build_snapshot_lines() и diff'ом с прежним 334-строчным снапшотом.
    # Quick 260910-okb (BC-01/02/03): +3 handlers/comms/admin_broadcasts.py callback_query (bc_go/
    # bc_no/bc_stop -- превью+подтверждение/отмена/остановка немедленной рассылки), встали
    # сразу после cancel_broadcast_callback и перед broadcast_schedule_start (473 -> 476);
    # чистый аппенд, перепроверен прогоном _build_snapshot_lines() и diff'ом с прежним
    # 473-строчным снапшотом.
    # Quick 260910-okb (BC-05/06): +1 admin.message cmd_broadcasts (/broadcasts, хвост
    # message-блока рассылки, сразу после process_broadcast и перед broadcast_schedule_when)
    # +4 admin.callback_query (bc_rev/bc_revno/bc_revgo -- отзыв у получателей;
    # admin_broadcast_log -- экран «Последние рассылки»), встали сразу после bc_stop и перед
    # broadcast_schedule_start (476 -> 481); чистый аппенд, перепроверен прогоном
    # _build_snapshot_lines() и diff'ом с прежним 476-строчным снапшотом.
    # Квик 260910-ro7 (DELU-01..08): +3 handlers/access/admin_purge.py (скрытая команда
    # «/delete_user») -- message cmd_delete_user, хвост admin.message (сразу после
    # poll_schedule_when); callback_query delete_user_confirm/delete_user_cancel, хвост
    # admin.callback_query (сразу после poll_schedule_start) -- шов импортируется из самого
    # хвоста admin.py, после admin_gamification/admin_polls (481 -> 484); чистый аппенд,
    # перепроверен прогоном _build_snapshot_lines() и diff'ом с прежним 481-строчным снапшотом.
    # Quick 260911-805 (W4-03): +1 handlers/comms/admin_quiet_hours.py (callback_query
    # admin_quiet_hours -- экран «🌙 Тихие часы»), встал сразу после sheet_logs_sync_go и перед
    # sync_sheet: шов импортируется из хвоста handlers/settings/admin_sections.py, СРАЗУ ПОСЛЕ импорта
    # admin_sheet_logs (D-03) -- та же точка регистрации, что у sheet_logs_* выше (484 -> 485);
    # чистая вставка, перепроверена прогоном _build_snapshot_lines() и diff'ом с прежним
    # 484-строчным снапшотом (единственная строка сдвинула всё после неё на одну позицию, ни
    # одна другая строка не поменялась и не переставилась).
    # Квик 260913-16o: +2 handlers/settings/admin_settings_audit.py (callback_query approval_auto_go/
    # approval_auto_no — подтверждение выключения модерации), встали сразу после
    # toggle_reg_form_haptics и перед sync_sheet: шов импортируется из хвоста
    # handlers/settings/admin_sections.py, СРАЗУ ПОСЛЕ admin_reg_form (496 -> 498); чистая вставка,
    # перепроверена прогоном _build_snapshot_lines() и diff'ом с прежним 496-строчным
    # снапшотом — ровно две новые строки, ни одна другая не поменялась и не переставилась.
    # Phase 30 (30-06, задача 4, A2-01/03/04/05): +5 handlers/reg/reg_types_lookup.py,
    # handlers/reg/reg_types_composite.py, handlers/reg/reg_types_repeatable.py — message
    # receive_lookup_text/receive_repeat_field встали в хвост message-блока registration.router
    # (сразу после process_resume_link, перед recall_keep — первым callback_query registration);
    # callback_query reglookup_pick/regedu_pick/regrepeat_pick встали в хвост callback_query-блока
    # registration.router (сразу после regamb_later, перед началом user_actions.router) — три
    # новых шва импортируются из хвоста handlers/registration.py, СРАЗУ ПОСЛЕ reg_ambassador
    # (498 -> 503); чистая вставка (два места, оба хвосты своих observer-блоков), перепроверена
    # прогоном `_build_snapshot_lines()` и diff'ом с прежним 498-строчным снапшотом — ровно пять
    # новых строк, ни одна другая строка не поменялась и не переставилась.
    # Phase 30 (30-01, A2-08): +9 handlers/regform/admin_reg_form.py; (30-07, A2-03): +11
    # handlers/settings/admin_lookup.py (2 message + 9 callback_query) -> 503 + 11 = 514;
    # (30-07, задача 4): +1 admin_settings_lists.py::settings_list_attr_toggle -> 515.
    # Квик 260914-rgq (RGQ-01): +2 handlers/applications/admin_app_list.py (callback_query
    # admin_app_list_open/apl_page — экран «📇 Список заявок»), встали сразу после
    # admin_lookup_search_pick и перед sync_sheet: шов импортируется из хвоста
    # handlers/settings/admin_sections.py, СРАЗУ ПОСЛЕ admin_lookup (515 -> 517); чистая вставка,
    # перепроверена прогоном `_build_snapshot_lines()` и diff'ом с прежним 515-строчным
    # снапшотом — ровно две новые строки, ни одна другая не поменялась и не переставилась.
    # Квик 260914-rgr (RGR-01..07, задача 2): +5 handlers/admin_chat.py (callback_query
    # admin_chat/chat_chat_tracking_toggle/chat_refresh_now/chat_unbind/chat_unbind_go —
    # экран «💬 Чат»), встали сразу после apl_page и перед sync_sheet: шов импортируется из
    # хвоста handlers/settings/admin_sections.py, СРАЗУ ПОСЛЕ admin_app_list (517 -> 522); чистая
    # вставка, перепроверена прогоном `_build_snapshot_lines()` и diff'ом (difflib.
    # SequenceMatcher) с прежним 517-строчным снапшотом — ровно пять новых строк в позиции
    # 194, ни одна другая не поменялась и не переставилась.
    # Квик 260914-rgr (RGR-01..07, задача 3): +1 handlers/admin_chat.py callback_query
    # chat_broadcast_out (кнопка «📣 Рассылка не вступившим» — попадает в мастер рассылки с
    # проставленным фильтром «не в чате»), встал сразу после chat_unbind_go и перед
    # sync_sheet — тот же шов, что остальные хендлеры admin_chat.py (522 -> 523); чистая
    # вставка, перепроверена прогоном `_build_snapshot_lines()` и diff'ом с прежним
    # 522-строчным снапшотом.
    #
    # Правка 15.09 (владелец, «привязка через личку админа»): -6/+1 (523 -> 518).
    # `handlers/admin_chat.py` снесён целиком вместе с экраном «💬 Чат» — пять его хендлеров
    # (admin_chat/chat_chat_tracking_toggle/chat_refresh_now/chat_unbind/chat_unbind_go) и
    # шестой, добавленный отдельно задачей 3 (chat_broadcast_out), убраны из admin.router
    # одним куском (были встык, сразу после apl_page и перед sync_sheet — см. дрифт-ноты
    # выше). Взамен добавлена ОДНА строка `toggle_chat_tracking_enabled`
    # (handlers/settings/admin_settings.py) — тумблер учёта чата теперь общий тумблер раздела
    # «🔧 Управление», встал в хвост уже существующего блока простых `_toggle_module_setting`
    # тумблеров, СРАЗУ ПОСЛЕ `toggle_quiet_hours` и ПЕРЕД `toggle_delegate_lang_enabled` —
    # перепроверено прогоном `_build_snapshot_lines()` и diff'ом (difflib.unified_diff) с
    # прежним 523-строчным снапшотом: ровно одна вставка в позиции ~110 и ровно одно
    # удаление шести строк в позиции ~193, ни одна другая строка не поменялась и не
    # переставилась.
    # +1: bc_no_after_start — страховочная «Отмена» без фильтра состояния после старта
    # рассылки (admin_broadcasts.py, 15.09), встал сразу после bc_no и перед bc_stop.
    # +1: admin_broadcast_scheduled — кнопка «⏰ Запланированные» на экране рассылок (UAT
    # 15.09, admin_broadcasts.py), встал сразу после admin_broadcast_log и перед
    # broadcast_schedule_start (520 -> 521).
    # Квик 260916 (дайджест заявок): +1 admin_settings.py toggle_reg_submit_notify
    # (callback_query, тумблер «каждую заявку отдельно / пачкой» раздела «📋 Заявки»), встал
    # сразу после toggle_apps_queue_sort_by_score и перед toggle_reg_edit_remoderation
    # (521 -> 522); чистая вставка, перепроверена прогоном `_build_snapshot_lines()` и diff'ом
    # (difflib.unified_diff) с прежним 521-строчным снапшотом — ровно одна вставленная строка,
    # ни одна другая не поменялась и не переставилась.
    # Квик 260916 («📊 Итоги дня»): +1 admin_settings.py toggle_daily_digest (callback_query,
    # тумблер вечерней сводки менеджерам раздела «🔧 Управление»), встал сразу после
    # toggle_chat_tracking_enabled и перед toggle_delegate_lang_enabled (522 -> 523) — тот же
    # хвост блока простых _toggle_module_setting тумблеров, что и у соседа. Чистая вставка,
    # перепроверена прогоном `_build_snapshot_lines()` и diff'ом (difflib.unified_diff).
    # Квик 260919-m9x: +1 handlers/applications/admin_modcard.py callback_query modcard_sync («показать
    # всё, что спрашиваем»), встал сразу после modcard_toggle и перед modcard_limit —
    # порядок объявления в файле (523 -> 524).
    # Квик 260919-mlu (Task 3): +3 handlers/sheets/admin_sheet_tabs.py callback_query
    # (sheet_tab_rename_go/sheet_tab_reuse_go/sheet_tab_newtab_go — развилка «была своя
    # вкладка, имя меняется»), встали сразу после apl_page и перед sync_sheet: шов
    # импортируется из хвоста handlers/settings/admin_sections.py, СРАЗУ ПОСЛЕ admin_app_list
    # (524 -> 527); чистая вставка, перепроверена прогоном `_build_snapshot_lines()` и
    # diff'ом (difflib.SequenceMatcher) с прежним 524-строчным снапшотом — ровно три новые
    # строки в позиции 198, ни одна другая не поменялась и не переставилась.
    # Квик 260919-mlu (Task 4): +4 handlers/sheets/admin_sheet_tabs.py callback_query
    # (sheet_tabs_prefix_add/_del/_add_go/_del_go — массовые кнопки «Добавить/Убрать
    # префикс»), встали сразу после sheet_tab_newtab_go и перед sync_sheet, тот же шов
    # (527 -> 531); чистая вставка, перепроверена прогоном `_build_snapshot_lines()` и
    # diff'ом (difflib.SequenceMatcher) с прежним 527-строчным снапшотом — ровно четыре
    # новые строки в позиции 201, ни одна другая не поменялась и не переставилась.
    # Phase 31 (план 31-08, задача 1): +7 handlers/applications/admin_reject_rules.py callback_query
    # (admin_reject_rules/arr_p/arr_master/arr_t/arr_noop/arr_new/arr_preset — экран списка
    # «🚫 Правила автоотказа»), шов импортируется из хвоста handlers/settings/admin_sections.py СРАЗУ
    # ПОСЛЕ admin_sheet_tabs (531 -> 538); чистая вставка, перепроверена прогоном
    # `_build_snapshot_lines()` и diff'ом с прежним 531-строчным снапшотом — 7 новых строк, ни
    # одна другая не поменялась и не переставилась. Задачи 2/3 того же плана заполняют тела
    # существующих функций и добавляют СВОИ хендлеры отдельными коммитами того же плана.
    # Phase 31 (план 31-08, задача 2): +11 handlers/applications/admin_reject_rules.py (4 message —
    # `arr_text_cancel`x2/`arr_name_step`/`arr_text_step`, 7 callback_query — `arr_v`/`arr_act`/
    # `arr_city`/`arr_citypick`/`arr_track`/`arr_name`/`arr_text` — карточка правила по макету
    # D-09) (538 -> 549); чистая вставка, `arr_t` регистрацию не менял (только тело), diff'ом
    # (difflib.SequenceMatcher) подтверждено 0 удалений/реордеров.
    # Phase 31 (план 31-08, задача 3): +4 handlers/applications/admin_reject_rules.py callback_query
    # (`arr_copy`/`arr_copygo`/`arr_d`/`arr_dgo` — копирование в другой город, удаление с
    # подтверждением) (549 -> 553); чистая вставка, diff'ом (difflib.SequenceMatcher)
    # подтверждено 0 удалений/реордеров.
    # Phase 31 (план 31-10): конструктор условий правила — новый шов
    # handlers/applications/admin_reject_cond.py, импортируется хвостом из handlers/applications/admin_reject_rules.py
    # (самая последняя строка того файла), поэтому все его хендлеры встают в САМЫЙ ХВОСТ
    # admin.router. -1 admin.callback_query (arr_noop — заглушка конструктора снесена целиком,
    # кнопки карточки правила теперь ведут в arc_add/arc_dellist/arc_dry/arc_gate напрямую);
    # +2 admin.message (arc_num_cancel/arc_num_step — ввод числа/даты для условий int/date/
    # birth_date, RejectCond.num), встали сразу после arr_text_step и перед cancel_city_form
    # (первым message-хендлером блока CityForm); +16 admin.callback_query (arc_add/arc_steppage/
    # arc_step/arc_op/arc_val_toggle/arc_valpage/arc_valdone/arc_num_start/arc_dellist/arc_del/
    # arc_cancel/arc_presetlist/arc_preset_pick/arc_dry/arc_gate/arc_dry_go), встали в хвост
    # callback_query-блока admin.router, сразу после arr_delete_go (553 -> 570). Пересчитано
    # RUNNING `_build_snapshot_lines()` и сверено diff'ом (difflib.SequenceMatcher) с прежним
    # 553-строчным снимком: ровно одно удаление (arr_noop) в позиции ~215 и ровно две вставки
    # (2 строки в позиции ~25 внутри message-блока, 16 строк в самом хвосте callback_query-
    # блока) — ни одна другая строка не поменялась и не переставилась.
    # Phase 31 (план 31-11): журнал «🤖 Автоотказы» — новый шов handlers/applications/admin_reject_journal.py,
    # импортируется хвостом из handlers/applications/admin_reject_cond.py (самая последняя строка того
    # файла), поэтому все его хендлеры встают в САМЫЙ ХВОСТ admin.router: +6 admin.callback_query
    # (admin_reject_journal_open/arj_page/arj_toggle_returned/arj_back_confirm/arj_back_go/
    # arj_csv_export), встали сразу после arc_dry_go и перед sync_sheet (570 -> 576). Пересчитано
    # RUNNING `_build_snapshot_lines()` и сверено diff'ом (difflib.unified_diff) с прежним
    # 570-строчным снимком: ровно одна вставка из 6 строк, ни одна другая строка не поменялась и
    # не переставилась.
    # Phase 31 (план 31-11, задача 3): чип «только помеченные правилами» в очереди бота — новый
    # хендлер admin.callback_query appr_flag_toggle, встал в handlers/applications/admin_moderation.py СРАЗУ
    # ПОСЛЕ show_applications и ПЕРЕД appr_skip (576 -> 577). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом (difflib.unified_diff) с прежним 576-строчным
    # снимком: ровно одна вставка одной строки, ни одна другая строка не поменялась и не
    # переставилась.
    # Тумблер «имена в рейтинге волны»: новый хендлер admin.callback_query
    # toggle_wave_rating_show_names, handlers/settings/admin_settings.py, встал СРАЗУ ПОСЛЕ
    # toggle_daily_digest и ПЕРЕД toggle_delegate_lang_enabled — среди соседних тумблеров
    # раздела настроек, а не в хвосте admin.router (577 -> 578). Точка регистрации в файле
    # не переехала: соседний shadowing-риск проверен (ни один более ранний
    # `F.data.startswith(...)` в admin_settings.py не покрывает эту строку), поэтому перенос
    # в хвост файла не требовался. Пересчитано RUNNING `_build_snapshot_lines()` и сверено
    # diff'ом (difflib.SequenceMatcher) с прежним 577-строчным снимком: ровно одна вставка
    # одной строки, ни одна другая строка не поменялась и не переставилась.
    # 32-06 задача 2: экран рейтинга волны, +1 user_actions.callback_query show_wave_rating
    # (ambwave), хвост user_actions.router (578 -> 579).
    # 32-06 задача 3: путь/выход/возврат амбассадора, +5 user_actions.callback_query, хвост
    # user_actions.router (579 -> 584).
    # 32-10 задача 2: «🌊 Волны» — список + визард создания/копии, +2 admin.message
    # (state:WaveCreate:*) + +9 admin.callback_query, handlers/game/admin_game_waves.py (584 -> 595).
    # 32-10 задача 3: карточка волны, +3 admin.message (state:WaveEdit:*) + +6
    # admin.callback_query (595 -> 604).
    # 32-12 задача 1: шаги «Волна»/«Аудитория» визарда задания, +2 admin.callback_query
    # (game_task_wave_step/game_task_audience_step) (604 -> 606).
    # План 32-11 (D-16/D-17): экран итогов волны, +3 admin.callback_query
    # (wave_finish_screen/wave_finish_confirm/wave_finish_go, handlers/game/admin_game_waves.py) —
    # физически в хвосте файла, СРАЗУ ПОСЛЕ wave_create_cancel и ПЕРЕД show_admin_polls (та же
    # точка вставки, что и остальные хендлеры этого шва). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 606-строчным снимком: ровно одна
    # вставка из 3 строк, 0 удалений, 0 реордеров (606 -> 609).
    # Квик 260922-wrg (задача 1): +1 admin_settings.py callback_query
    # toggle_reg_resubmit_after_reject, встал сразу после toggle_reg_edit_policy и перед
    # toggle_payment_reminders (та же точка регистрации в файле, что у toggle_reg_edit_policy
    # выше) — чистая вставка, пересчитано `_build_snapshot_lines()` и сверено diff'ом с прежним
    # 611-строчным снимком: ровно одна вставка, 0 удалений, 0 реордеров (611 -> 612).
    # Квик 260923 (AUTOREJ-REPORT, D-I): +2 admin.callback_query (admin_reject_reports/arp_sync,
    # handlers/applications/admin_reject_reports.py) — чистая вставка, пересчитано `_build_snapshot_lines()`
    # и сверено diff'ом с прежним 612-строчным снимком: ровно одна вставка из 2 строк, 0
    # удалений, 0 реордеров (612 -> 614).
    # Квик 260923 (форум-чекин, D-01..D-04): +1 user_actions.message show_my_checkin_qr, встал
    # сразу после open_miniapp_button и перед reg_handoff_idle_fallback (тот же приём, что у
    # menu_miniapp) — чистая вставка, пересчитано `_build_snapshot_lines()` и сверено diff'ом
    # с прежним 614-строчным снимком: ровно одна вставка из 1 строки, 0 удалений, 0 реордеров
    # (614 -> 615).
    # Квик 260923 (форум-чекин, D-01..D-04): +1 admin.callback_query toggle_checkin_qr_enabled
    # (handlers/settings/admin_settings.py), встал сразу после toggle_daily_digest и перед
    # toggle_wave_rating_show_names — чистая вставка, пересчитано `_build_snapshot_lines()` и
    # сверено diff'ом с прежним 615-строчным снимком: ровно одна вставка из 1 строки, 0
    # удалений, 0 реордеров (615 -> 616).
    # Phase 12 (FORUM-CHECKIN.md, раздел «✅ Отметки на форуме»): +7 handlers/forum/admin_checkin.py —
    # шов импортируется из ХВОСТА handlers/admin.py (после admin_purge), поэтому все его
    # хендлеры встают в самый хвост СВОЕГО observer-блока: +4 admin.message
    # (cancel_checkin_import — два декоратора, Command("cancel")/F.text=="Отмена", значит два
    # отдельных registration-объекта на одну функцию; checkin_import_file_step;
    # checkin_import_file_invalid), встали сразу после cmd_delete_user и перед первым
    # callback_query-хендлером admin.router (show_admin_stats); +3 admin.callback_query
    # (show_admin_checkin/checkin_upload_start/checkin_point_pick), встали в самый хвост
    # callback_query-блока admin.router, сразу после delete_user_cancel и перед первым
    # хендлером payment.router (616 -> 623). Пересчитано RUNNING `_build_snapshot_lines()` и
    # сверено diff'ом (difflib.SequenceMatcher) с прежним 616-строчным снимком: ровно две
    # вставки (4 строки в message-блоке, 3 строки в callback_query-блоке), 0 удалений, 0
    # реордеров.
    # Форум-ночь B1 (идея №10): +3 admin.callback_query (checkin_reissue_confirm/
    # checkin_reissue_go/checkin_reissue_cancel, handlers/forum/admin_checkin.py) — тот же шов,
    # встают в самый хвост callback_query-блока admin.router (сразу после checkin_point_pick,
    # перед первым хендлером payment.router) — чистая вставка, пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 623-строчным снимком: ровно одна
    # вставка из 3 строк, 0 удалений, 0 реордеров (623 -> 626).
    # Форум-ночь B4 (идея №8): +6 handlers/forum/admin_checkin.py — «🧪 Проверить приложение-сканер»:
    # +4 admin.message (cancel_checkin_test_upload — два декоратора, Command("cancel")/
    # F.text=="Отмена", значит два отдельных registration-объекта; checkin_test_file_step;
    # checkin_test_file_invalid), встали сразу после checkin_import_file_invalid и перед
    # первым callback_query-хендлером admin.router (show_admin_stats) — та же позиция, что
    # у самого CheckinImport-блока выше; +2 admin.callback_query (checkin_test_start/
    # checkin_test_qr), встали в самый хвост callback_query-блока admin.router, сразу после
    # checkin_reissue_cancel и перед первым хендлером payment.router — чистая вставка,
    # пересчитано RUNNING `_build_snapshot_lines()` и сверено diff'ом с прежним 626-строчным
    # снимком: ровно две вставки (4 строки в message-блоке, 2 строки в callback_query-блоке),
    # 0 удалений, 0 реордеров (626 -> 632).
    # Форум-ночь п.3 (D-03, идея №2): +10 хендлеров — handlers/forum/admin_checkin.py получил
    # рассылку QR (checkinqr_send_confirm/checkinqr_send_go/checkinqr_send_cancel/
    # checkinqr_cfg_screen/checkinqr_toggle_go/checkinqr_time_start — 6 admin.callback_query,
    # встали в самый хвост callback_query-блока admin.router, сразу после checkin_test_qr и
    # перед первым хендлером payment.router; cancel_checkinqr_time_edit — два декоратора,
    # Command("cancel")/F.text=="Отмена" — и checkinqr_time_step — 3 admin.message, встали
    # сразу после checkin_test_file_invalid и перед первым callback_query-хендлером
    # admin.router, show_admin_stats), плюс handlers/user_actions.py получил
    # checkin_qr_confirm_receipt (1 user_actions.callback_query, самый хвост файла, сразу
    # после ambassador_join) — пересчитано RUNNING `_build_snapshot_lines()` и сверено
    # diff'ом (difflib.SequenceMatcher) с прежним 632-строчным снимком: ровно три вставки
    # (3+6+1 строк), 0 удалений, 0 реордеров (632 -> 642).
    # Форум-ночь п.4 (расписание форума в боте): +36 хендлеров — handlers/forum/admin_program.py +
    # handlers/forum/admin_program_halls.py (9 admin.message + 27 admin.callback_query, см. drift-ноту
    # над GOLDEN_SNAPSHOT) — 642 -> 678.
    # Форум-ночь п.4 (делегатский экран «🗓 Программа»): +3 хендлера — handlers/forum/program.py
    # (1 user_actions.message + 2 user_actions.callback_query, см. drift-ноту над
    # GOLDEN_SNAPSHOT) — 678 -> 681.
    # Форум-ночь п.5 (D-18, точки-сессии в загрузке CSV): +1 хендлер — handlers/forum/admin_checkin.py
    # получил checkin_point_city_pick (admin.callback_query, checkin_point_city:*) — встал сразу
    # после checkin_upload_start и ПЕРЕД checkin_point_pick (город выбирается ДО точки, тот же
    # порядок, что в самом файле). Пересчитано RUNNING `_build_snapshot_lines()` и сверено
    # diff'ом с прежним 681-строчным снимком: ровно одна вставка, 0 удалений, 0 реордеров
    # (681 -> 682).
    # Форум-ночь п.6 (D-25, идея №14): +5 хендлеров — handlers/comms/admin_broadcast_session_filter.py
    # (мастер «Были/Не были на сессии …»: cksf_start/cksf_city_pick/cksf_day_pick/
    # cksf_session_pick/cksf_cancel, все admin.callback_query) — шов импортируется из хвоста
    # admin_broadcasts.py, встал сразу после filter_schedule и ПЕРЕД admin_event_preset (та же
    # позиция, что у остального хвоста admin_broadcasts.py). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 682-строчным снимком: ровно пять
    # вставок, 0 удалений, 0 реордеров (682 -> 687).
    # Форум-ночь п.6 (D-25, идея №14, шаблон «Не пришёл»): +5 хендлеров — 3
    # admin.callback_query в handlers/forum/admin_checkin.py (cna_send_confirm/cna_send_go/
    # cna_send_cancel, встали сразу после show_admin_checkin и ПЕРЕД checkin_upload_start,
    # та же позиция, что у блока «🚪 Не пришли» на самом экране) + 2 user_actions.callback_query
    # в handlers/user_actions.py (checkin_not_arrived_respond/checkin_not_arrived_show_qr,
    # хвост файла, сразу после checkin_qr_confirm_receipt). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 687-строчным снимком: ровно пять
    # вставок, 0 удалений, 0 реордеров (687 -> 692).
    # Форум-ночь п.7 («❗ Важное»): +4 admin.callback_query в handlers/comms/admin_broadcasts.py —
    # bc_important_toggle (встал сразу после cancel_broadcast_callback и ПЕРЕД bc_go, тумблер
    # экрана подтверждения мгновенной рассылки) + sched_important_toggle/sched_no/sched_go
    # (встали сразу после broadcast_schedule_quiet_choice и ПЕРЕД sched_cancel — новый экран
    # подтверждения отложенной рассылки, Broadcast.schedule_confirm). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 692-строчным снимком: ровно две
    # вставки (1+3 строки), 0 удалений, 0 реордеров (692 -> 696).
    # Форум-ночь п.7 («🔕 Не присылать сегодня»): +2 user_actions.callback_query
    # (mute_broadcasts_today/unmute_broadcasts_today, bc_mute_today/bc_unmute_today) — хвост
    # файла, сразу после checkin_not_arrived_show_qr. Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 696-строчным снимком: ровно одна
    # вставка из 2 строк, 0 удалений, 0 реордеров (696 -> 698).
    # Форум-ночь п.7 («❗ Важное» делегатская лента): +1 user_actions.message
    # (show_important_today, menu_important) — встал сразу после show_program_schedule и ПЕРЕД
    # reg_handoff_idle_fallback (тот же приём, что у соседей выше). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 698-строчным снимком: ровно одна
    # вставка из 1 строки, 0 удалений, 0 реордеров (698 -> 699).
    # Форум-ночь п.8 (идея №19, SOS): +9 user_actions.message (sos_start/sos_details_cancel/
    # sos_details_skip/sos_details_step/sos_location_cancel/sos_location_skip/
    # sos_location_step/sos_location_invalid/sos_delegate_followup, шов handlers/forum/sos.py) —
    # встали сразу после show_important_today и ПЕРЕД reg_handoff_idle_fallback (тот же приём,
    # что у program/menu_important выше) + 1 user_actions.callback_query (sos_pick_category,
    # sos_cat:*) — встал сразу после pds_days_back и ПЕРЕД show_wave_rating. Пересчитано
    # RUNNING `_build_snapshot_lines()` и сверено diff'ом с прежним 699-строчным снимком: две
    # чистые вставки (9+1 строк), 0 удалений, 0 реордеров (699 -> 709).
    # Форум-ночь п.8 (SOS), менеджерская сторона (handlers/forum/admin_sos.py): +3 admin.message
    # (asos_bind_cancel/asos_bind_step/admin_reply_to_sos) — встали в хвост message-блока
    # admin.router, сразу после checkinqr_time_step и ПЕРЕД началом admin.callback_query
    # (show_admin_stats) + 5 admin.callback_query (admin_sos/asos_page/asos_bind_start/
    # sos_claim/sos_resolve) — встали в хвост callback_query-блока admin.router, сразу после
    # checkinqr_time_start и ПЕРЕД началом payment.router (шов импортируется самым хвостом
    # handlers/admin.py). Пересчитано RUNNING `_build_snapshot_lines()` и сверено diff'ом с
    # прежним 709-строчным снимком: две чистые вставки (3+5 строк), 0 удалений, 0 реордеров
    # (709 -> 717).
    # Ревью 24.09 (находка 3, SOS): +1 user_actions.message (sos_followup_step, state:
    # SosReport:*) — «свежий» открытый SOS предлагает дополнить, следующее сообщение делегата
    # уходит в тред тем же хвостом, что sos_delegate_followup (handlers/forum/sos.py). Встал сразу
    # после sos_delegate_followup и ПЕРЕД reg_handoff_idle_fallback (тот же файл, следующая
    # функция по исходнику). Чистая вставка, 0 удалений, 0 реордеров (717 -> 718).
    # Форум-ночь п.9 (идея №15/D-24, «⭐ Отзыв о сессии одним тапом»): +5 — 2 admin.callback_query
    # (prog_fbday_open/prog_fbc_open, в конец admin.router), 1 user_actions.message
    # (sfb_comment_step, сразу после sos_followup_step и ПЕРЕД reg_handoff_idle_fallback), 2
    # user_actions.callback_query (sfb_rate/sfb_offer_comment, сразу после sos_pick_category и
    # ПЕРЕД show_wave_rating) — см. Drift note над GOLDEN_SNAPSHOT. Три чистые вставки, 0
    # удалений, 0 реордеров (718 -> 723).
    # Ревью 24.09 (аудит ключей после 8c0d8af): +10 admin.callback_query — экран «⚙️ Тексты и
    # тайминги» SOS (asos_settings_open/asos_noop/asos_set_delay/asos_delay_custom_start/
    # asos_settings_edit_start, handlers/forum/admin_sos.py, сразу после sos_resolve и ПЕРЕД
    # prog_fbday_open) + экран «⭐ Отзывы о сессиях» (prog_fbset_open/prog_fbtoggle/prog_fbdelay/
    # prog_fbdelay_custom_start/prog_fbtext_edit, handlers/forum/session_feedback.py, сразу после
    # prog_fbc_open и ПЕРЕД началом payment.router) — см. Drift note над GOLDEN_SNAPSHOT. Две
    # чистые вставки, 0 удалений, 0 реордеров (723 -> 733).
    # D-31 (24.09, «SOS без категорий»): категорийный визард делегатской стороны SOS снесён —
    # -9/+3 user_actions.message (`sos_details_cancel`/`sos_details_skip`/`sos_details_step`/
    # `sos_location_cancel`/`sos_location_skip`/`sos_location_step`/`sos_location_invalid`/
    # `sos_followup_step` сняты, вместо них 3 — `sos_collecting_done`/`sos_collecting_location`/
    # `sos_collecting_step`, единое состояние `SosReport.collecting`, встали на месте старого
    # блока сразу после `sos_start` и ПЕРЕД `sos_delegate_followup`, который остался на месте
    # файла, но сдвинулся выше в снимке вместе с блоком) + -1 user_actions.callback_query
    # (`sos_pick_category`/`sos_cat:*` снят — категорий-кнопок больше нет). Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом с прежним 733-строчным снимком: 2 чистых
    # удаления блоков (9+1), 1 чистая вставка (3), 0 реордеров вне удалённого/вставленного
    # диапазона (733 -> 727).
    # D-29 (24.09, «одна кнопка программы у делегата»): +1 admin.callback_query
    # (prog_view_toggle_go|prog_view_toggle:*, handlers/forum/admin_program_view.py) — шов
    # импортируется из хвоста handlers/admin.py, СРАЗУ ПОСЛЕ admin_forum_functions; встал
    # сразу после checkinvol_time_start и ПЕРЕД prog_fbday_open. Пересчитано RUNNING
    # `_build_snapshot_lines()` и сверено diff'ом (difflib.unified_diff) с прежним
    # 734-строчным снимком: ровно одна чистая вставка, 0 удалений, 0 реордеров (734 -> 735).
    # Бэклог чек-ина п.10 («📊 Статистика прихода»): +3 admin.callback_query
    # (checkin_stats_open/checkin_stats_refresh/checkin_stats_csv, handlers/forum/admin_checkin_stats.py)
    # — шов импортируется из хвоста handlers/admin.py, СРАЗУ ПОСЛЕ admin_program_view; встали
    # сразу после prog_view_toggle_go и ПЕРЕД prog_fbday_open. Одна чистая вставка (735 -> 738).
    # Бэклог чек-ина №25 («🚦 Готовность к форуму»): +2 admin.callback_query (forum_ready_open/
    # forum_ready_refresh, handlers/forum/admin_forum_ready.py) — шов из хвоста handlers/admin.py сразу
    # после admin_checkin_stats; одна чистая вставка перед prog_fbday_open (738 -> 740).
    # Идеи №31/№32 (журнал площадки, снятие отметки): шов handlers/forum/admin_venue.py импортируется
    # из хвоста handlers/forum/admin_checkin.py — +3 admin.message (venue_revoke_find_cancel x2/
    # venue_revoke_find_step, сразу после checkinqr_time_step) и +7 admin.callback_query
    # (venue_log_open/venue_log_page_cb/venue_log_staff_pick/venue_revoke_find/venue_revoke_user/
    # venue_revoke_confirm/venue_revoke_go, сразу после checkinqr_time_start и ПЕРЕД admin_sos).
    # Пересчитано RUNNING `_build_snapshot_lines()`, difflib: две чистые вставки, 0 удалений,
    # 0 реордеров (вставки независимы от п.10/№25; при слиянии 740 -> 750).
    # Бэклог чек-ина №12 («📍 Сейчас на площадке»): +2 admin.callback_query (checkin_floor_open/
    # checkin_floor_refresh, handlers/forum/admin_checkin_floor.py) — шов из хвоста handlers/admin.py
    # сразу после admin_forum_ready; одна чистая вставка перед prog_fbday_open (750 -> 752).
    # Бэклог чек-ина №7 («🧪 Учебные QR»): +1 admin.callback_query checkin_training_sheet
    # (handlers/forum/admin_checkin_training.py) — шов из хвоста handlers/forum/admin_checkin.py сразу
    # после venue_revoke_go и ПЕРЕД admin_sos; одна чистая вставка (752 -> 753).
    # Фаза 33 (перевод делегата в другой город): admin.callback_query citymv_* из handlers/cities/admin_city_move.py — шов импортирован из хвоста handlers/admin.py после admin_forum_ready.
    # Пересчитано RUNNING `_build_snapshot_lines()`, difflib: 1 чистых вставок, 0 удалений, 0 реордеров (750 -> 754).
    # Слияние с main 3d0b70f: citymv_* (4) встают перед checkin_floor_* — порядок швов в хвосте
    # handlers/admin.py (admin_city_move, затем admin_checkin_floor); 753 + 4 = 757.
    # Трек «форум: делегат» после переноса на main 01d67ae (forum-1030 + перевод в город): хендлеры форума делегата, срока ролей, приглашений волонтёров, бюро находок.
    # Пересчитано RUNNING `_build_snapshot_lines()`, difflib: 7 чистых вставок, 0 удалений, 0 реордеров (757 -> 817).
    # Перенос неявившихся регионального форума в другой город: rnm_* делегата и экран настроек в хабе «🎪 Форум: функции».
    # Пересчитано RUNNING `_build_snapshot_lines()`, difflib: 3 чистых вставок, 0 удалений, 0 реордеров (817 -> 829).
    # Перевод в город: тумблер «🔔 Сообщить делегату» (citymove_notify_toggle) на экране подтверждения.
    # Пересчитано RUNNING `_build_snapshot_lines()`, difflib: 1 чистых вставок, 0 удалений, 0 реордеров (829 -> 830).
    # Phase 33 (delegate-card admin actions, 25.09): revertp_*/resubg_*/editg_* из трёх новых
    # швов (см. Drift note над GOLDEN_SNAPSHOT). Пересчитано RUNNING `_build_snapshot_lines()`,
    # difflib: одна чистая вставка (14 строк), 0 удалений, 0 реордеров (830 -> 844).
    # Phase 33 (delegate-card admin actions, задача 1, 26.09): regreset_* из нового шва
    # handlers/applications/admin_reg_reset.py («🧹 Сбросить зависшую анкету»), встал сразу после
    # editg_revoke и ПЕРЕД prog_fbday_open (точка регистрации — хвост импортов admin.py, тот
    # же приём, что у revertp_*/resubg_*/editg_* выше). Пересчитано RUNNING
    # `_build_snapshot_lines()`, difflib: одна чистая вставка (4 строки), 0 удалений, 0
    # реордеров (844 -> 848).
    # Phase 33 (delegate-card admin actions, задача 2, 26.09): roles_add_for
    # (handlers/access/admin_roles.py) — прямой вход в мастер выдачи роли с карточки /find, встал
    # СРАЗУ ПОСЛЕ roles_add_start и ПЕРЕД roles_assign (порядок регистрации callback_query
    # внутри admin_roles.py — физическое место функции в файле, между roles_add_person и
    # roles_assign). Пересчитано RUNNING `_build_snapshot_lines()`, difflib: одна чистая
    # вставка (1 строка), 0 удалений, 0 реордеров (848 -> 849).
    # Phase 33 (delegate-card admin actions, задача 3, 26.09): resumerep_* из нового шва
    # handlers/applications/admin_resume_replace.py («📎 Заменить резюме») — три message-хендлера
    # (state:ResumeReplace:*) встали в хвост message-блока admin.router (сразу после
    # lost_found_where_step, ПЕРЕД первым callback_query-хендлером show_admin_stats — тот же
    # приём, что у остальных state-хендлеров фазы, физическое место модуля в хвосте импортов
    # определяет то же самое место в message-блоке), два callback_query-хендлера встали сразу
    # после regreset_cancel и ПЕРЕД prog_fbday_open (та же точка регистрации, что у
    # regreset_* выше). Пересчитано RUNNING `_build_snapshot_lines()`, difflib: две чистых
    # вставки (3 строки + 2 строки), 0 удалений, 0 реордеров (849 -> 854).
    # Phase 33 (delegate-card admin actions, «Сверить с БД», 26.09): шесть
    # callback_query-хендлеров нового шва handlers/sheets/admin_sheet_reconcile.py
    # (sheet_reconcile_open/sheet_reconcile_csv/sheet_reconcile_append_confirm/
    # sheet_reconcile_append_go/sheet_reconcile_status_confirm/sheet_reconcile_status_go)
    # встали сразу после resumerep_cancel и ПЕРЕД prog_fbday_open — та же точка регистрации,
    # что у regreset_*/resumerep_* выше (модуль импортирован в самом хвосте handlers/admin.py,
    # сразу после admin_resume_replace). Пересчитано RUNNING `_build_snapshot_lines()`, difflib:
    # одна чистая вставка (6 строк), 0 удалений, 0 реордеров (854 -> 860).
    # Координатор 25.09 (учёт доставки решения): «📨 Переотправить решения» — два новых
    # callback_query-хендлера (sheet_reconcile_resend_confirm/sheet_reconcile_resend_go) в
    # handlers/sheets/admin_sheet_reconcile.py, встали сразу после sheet_reconcile_status_go и ПЕРЕД
    # prog_fbday_open (тот же файл, физическое место — хвост функций модуля, точка регистрации
    # не сдвинулась). Пересчитано RUNNING `_build_snapshot_lines()`, difflib: одна чистая
    # вставка (2 строки), 0 удалений, 0 реордеров (860 -> 862).
    # Идея №29 бэклога чек-ина («Твой Юлид в цифрах»): пять новых callback_query-хендлеров
    # (forumstats_cfg/forumstats_toggle/forumstats_preview/forumstats_pick/forumstats_send_go)
    # в новом шве handlers/forum/admin_forum_stats_card.py, импортирован в хвосте handlers/admin.py
    # СРАЗУ ПОСЛЕ admin_sheet_reconcile — встали сразу после sheet_reconcile_resend_go и ПЕРЕД
    # prog_fbday_open (та же точка регистрации, что у regreset_*/resumerep_*/sheetrec_* выше).
    # Пересчитано RUNNING `_build_snapshot_lines()`, difflib: одна чистая вставка (5 строк),
    # 0 удалений, 0 реордеров (862 -> 867).
    # Квик 260927 (рейтинг чата): новый шов handlers/chat/admin_chat_rating.py, импортирован в хвосте
    # handlers/admin.py СРАЗУ ПОСЛЕ admin_forum_stats_card — семь callback_query-хендлеров
    # (admin_chat_rating + chrate:*) встали сразу после forumstats_send_go, message-хендлер ввода
    # (state:ChatRatingEdit:*) — хвостом message-хендлеров admin.router, после
    # resumerep_receive_other. Пересчитано RUNNING `_build_snapshot_lines()`, difflib: две чистые
    # вставки (1 + 7 строк), 0 удалений, 0 реордеров (867 -> 875).
    # Квик 260927 (автоочистка служебных уведомлений): шов handlers/chat/admin_chat_cleanup.py сразу
    # после admin_chat_rating — три callback_query (admin_chat_cleanup/chclean:t:*/chclean:delay)
    # после chrate_task_toggle и message-хендлер ввода задержки после chrate_value. Две чистые
    # вставки (1 + 3 строки), 0 удалений, 0 реордеров (875 -> 879).
    # Квик 260927 (пост рейтинга в чат): шов handlers/chat/admin_chat_rating_post.py сразу после
    # admin_chat_cleanup — девять callback_query (chpost:*) после chclean_delay и message-хендлер
    # ввода (state:ChatRatingPostEdit:*) после chclean_delay_value. Две чистые вставки
    # (1 + 9 строк), 0 удалений, 0 реордеров (879 -> 889).
    # D-41 (регистрация на месте): шов handlers/forum/admin_onsite_reg.py в хвосте handlers/admin.py
    # сразу после admin_chat_cleanup — три callback_query (onsitereg_cfg:*/onsitereg_toggle:*/
    # onsitereg_qr:*) после chpost_publish_go (шов импортируется после admin_chat_rating_post).
    # Одна чистая вставка (3 строки), 0 удалений, 0 реордеров (889 -> 892).
    # 29.09 (колонка «В чате»): кнопка «🔄 Сверить состав чата» — callback_query
    # chat_reconcile_now (admin_chat_reconcile) хвостом шва handlers/chat/admin_chat_cleanup.py, сразу
    # после chclean_delay. Одна чистая вставка, 0 удалений, 0 реордеров (892 -> 893).
    # 29.09 (квалифицированная амбассадорка СкиллАп 5): шов handlers/amb/admin_amb_tiers.py
    # хвостом мастера волн (admin_game_wave_wizard.py) — 3 admin.message (state:AmbExclude:*)
    # сразу после wave_create_intro_step и 9 admin.callback_query сразу после
    # wave_create_cancel. Сверено diff'ом (difflib.SequenceMatcher): две чистые вставки
    # (3 + 9 строк), 0 удалений, 0 реордеров (893 -> 905).
    # 30.09 (раздел «🤝 Амбассадоры»): шов handlers/amb/admin_amb_section.py хвостом
    # handlers/forum/admin_onsite_reg.py — admin.message amb_limit_value (state:AmbSlotsEdit:*) сразу
    # после chpost_value и 6 admin.callback_query сразу после onsitereg_qr_send. Сверено
    # diff'ом (difflib): две чистые вставки (1 + 6 строк), 0 удалений, 0 реордеров (905 -> 912).
    # 30.09 (экран «🙋 Кандидаты и команда»): шов handlers/amb/admin_amb_candidates.py хвостом
    # handlers/amb/admin_amb_section.py — 11 admin.callback_query сразу после amb_texts_menu.
    # Сверено diff'ом (difflib): одна чистая вставка, 0 удалений, 0 реордеров (912 -> 923).
    # 30.09 (массовые действия амбассадоров): шов handlers/amb/admin_amb_bulk.py хвостом
    # handlers/amb/admin_amb_candidates.py — admin.message appoint_person_step (state:AmbAppoint:*)
    # сразу после amb_limit_value и 8 admin.callback_query сразу после show_form_card. Сверено
    # diff'ом (difflib): две чистые вставки (1 + 8), 0 удалений, 0 реордеров (923 -> 932).
    # 30.09 (тумблер «🤝 Отбор амбассадоров»): 2 admin.callback_query (amb_section_off,
    # toggle_amb_team_selection) сразу перед show_amb_entry. Одна чистая вставка (932 -> 934).
    # (закрепление приглашённого): шов handlers/amb/admin_amb_journal.py хвостом
    # handlers/amb/admin_amb_bulk.py — 4 admin.message (state:AmbAttach:*) сразу после
    # appoint_person_step и 4 admin.callback_query сразу после archive_csv. Сверено diff'ом
    # (difflib): две чистые вставки (4 + 4), 0 удалений, 0 реордеров (934 -> 942).
    # 01.10 (лестница ступеней): шов handlers/amb/admin_amb_tier_ladder.py хвостом
    # handlers/amb/admin_amb_journal.py — 2 admin.message (state:AmbTierRevoke:*) сразу после
    # attach_confirm_text и 12 admin.callback_query сразу после attach_go. Сверено diff'ом
    # (difflib): две чистые вставки (2 + 12), 0 удалений, 0 реордеров (942 -> 956).
    # 01.10 («💰 Баллы и приватность»): шов handlers/amb/admin_amb_points.py хвостом
    # handlers/amb/admin_amb_tier_ladder.py — 1 admin.message (state:AmbPointsEdit:*) сразу после
    # revoke_pick_hint и 4 admin.callback_query сразу после promote_go. Две чистые вставки
    # (1 + 4), 0 удалений, 0 реордеров (956 -> 961).
    # 01.10 («↩️ Вернуть ступень»): 2 admin.callback_query (unrevoke_list/unrevoke_go) сразу после
    # promote_go — одна чистая вставка, 0 удалений, 0 реордеров (961 -> 963).
    # 03.10 («🆘 Настройки SOS» из хаба с городом): 1 admin.callback_query (asos_city_open)
    # сразу после admin_sos — одна чистая вставка, 0 удалений, 0 реордеров (963 -> 964).
    # 03.10 (фото программы своё у города, handlers/forum/admin_program_view.py): 2 admin.message
    # (state:ProgramPhotoUpload:*) сразу после rgnm_time_step и 2 admin.callback_query
    # (prog_photo/prog_photo_cancel) сразу после prog_view_toggle_go. Две чистые вставки
    # (2 + 2), 0 удалений, 0 реордеров (964 -> 968).
    # 03.10 («🗑 Убрать фото программы»): 2 admin.callback_query (prog_photo_del_ask/
    # prog_photo_del_go) сразу после prog_photo_cancel — одна чистая вставка (973 -> 975).
    # 03.10 («🔁 Перехватить» взятый SOS, handlers/forum/admin_sos.py): 3 admin.callback_query
    # (sos_takeover/sos_takeover_go/sos_takeover_no) сразу после sos_claim и ПЕРЕД sos_resolve —
    # одна чистая вставка, 0 удалений, 0 реордеров (975 -> 978).
    # Роль «📣 Маркетинг (метки)» (handlers/applications/admin_source_links.py, хвост handlers/admin.py):
    # 3 admin.message (state:SourceLinkCreate:*) сразу после amb_points_value и 3
    # admin.callback_query (show_source_links/source_link_new/source_link_cancel) сразу после
    # forumfn_open. Сверено diff'ом: две чистые вставки (3 + 3), 0 реордеров (978 -> 984).
    # Внешние формы (Яндекс/Google): +42 хендлера admin — раздел «📝 Внешние формы», ключи
    # приложения Яндекса (ExtFormAppKeys) и фильтр рассылки по форме (extff_*); существующий
    # порядок не менялся, только вставки (984 -> 1026).
    # Делегации вузов: +8 хендлеров admin — экран «🏫 Делегации» (handlers/delegations/admin_delegations.py,
    # импорт последним в хвосте admin.py): admin_delegations/dlg_univ/dlg_form_pick/dlg_form/
    # dlg_keys/dlg_key/dlg_keyset/dlg_keys_ok; только вставки в хвост (1026 -> 1034).
    # Делегации вузов, настройки с экрана: +2 admin.message (state:DelegationEdit:* — ввод даты
    # отсечки и текста делегату) в хвост message и +8 admin.callback_query (dlg_cancel/dlg_game/
    # dlg_cutoff/dlg_courses/dlg_course/dlg_courses_done/dlg_text/dlg_text_pick) сразу после
    # dlg_keys_ok; только вставки (1034 -> 1044).
    # Делегации вузов, лист UR REGS (handlers/delegations/admin_delegations_sheet.py, импорт из хвоста
    # admin_delegations.py): +7 admin.callback_query (dlg_sheet/dlg_tab/dlg_check/dlg_write_on/
    # dlg_write_yes/dlg_write_off/dlg_write_off_yes) сразу после dlg_text_pick; одна чистая
    # вставка, сверено SequenceMatcher'ом (1044 -> 1051).
    # Делегации вузов, проверка курса и ручная привязка (handlers/delegations/admin_delegations_review.py,
    # импорт из хвоста admin_delegations.py после sheet): +1 admin.message
    # (state:DelegationLink:* — кого привязать) сразу после dlg_text_input и +7
    # admin.callback_query (dlg_review/dlg_card/dlg_ta/dlg_absent/dlg_link/dlg_pick/dlg_link_yes)
    # сразу после dlg_write_off_yes; две чистые вставки, SequenceMatcher (1051 -> 1059).
    # Делегации вузов, ревью: +1 admin.callback_query (dlg_apply — подтверждение пересчёта уже
    # пришедших ответов после смены вопросов/отсечки/курсов) сразу после dlg_courses_done;
    # одна чистая вставка (1059 -> 1060).
    # Снятие роли с подтверждением: +1 admin.callback_query (roles_remove_yes) сразу после
    # roles_remove; одна чистая вставка (1060 -> 1061).
    # Часовой пояс города: forumtz_cfg_screen/forumtz_set_go перед prog_fbday_open (1061 -> 1063).
    # Личные Яндекс Формы (handlers/ext_forms/admin_ext_forms_push.py, импорт из хвоста admin_ext_forms.py):
    # +3 admin.message (state:ExtFormImport:* — отмена/файл/не файл) сразу после
    # extf_connect_link и +4 admin.callback_query (extf_import_start/extf_pkeys/extf_pkey/
    # extf_pkeyset) сразу после extf_keys_ok; две чистые вставки (1063 -> 1070).
    # Мастер личной Яндекс Формы (handlers/ext_forms/admin_ext_forms_connect.py): +1 admin.message
    # (extf_push_title, ExtFormConnect.push_title) сразу после extf_connect_link и +2
    # admin.callback_query (extf_push/extf_push_title_default) сразу после extf_add_google;
    # две чистые вставки (1070 -> 1073).
    # 2026-10-09, квик 261009-1v0: делегации «✅ Включить делегации» — +3 admin.callback_query
    # (dlg_arm/dlg_arm_yes/dlg_disarm) сразу после dlg_apply; одна чистая вставка (1073 -> 1076).
    # Перенос баллов из таблицы (handlers/game/admin_coins_transfer.py, хвост admin.py): +3 admin.message
    # (state:CoinsTransfer:* — отмена дважды/ссылка) и +4 admin.callback_query в хвосте; чистые
    # вставки (1076 -> 1083).
    # Enum-настройки кнопками (handlers/settings/admin_settings_enum.py, хвост admin.py): +1
    # admin.callback_query settings_enum_pick в хвосте; чистая вставка (1083 -> 1084).
    # 09.10 (/start менеджера, handlers/reg/reg_manager_start.py): +1 registration.callback_query
    # (manager_fill_form) в хвост registration.router после regrepeat_pick (1084 -> 1085).
    # 09.10: «👥 Список участников» (handlers/applications/admin_participants.py): +1 admin.callback_query
    # (export_participants) перед prog_fbday_open (1085 -> 1086).
    # 09.10 (ступени амбассадоров): +3 admin.callback_query — amb_exclude_start_from_list сразу
    # после amb_exclude_start, amb_fill_preview/amb_fill_go в конце группы ambt_* (1086 -> 1089).
    # 09.10 (переотправка решения одному делегату, handlers/applications/admin_resend_decision.py): +3 admin.
    # callback_query (decresend_start/decresend_go/decresend_cancel) перед prog_fbday_open; чистая
    # вставка (1089 -> 1092).
    # Запись на сессии и тест компетенций (слияние с main): фильтры рассылки, проверка подстановок, админка записи/теста и подтверждения, потоки делегата session_enroll/quiz; чистые вставки поверх снимка main, SequenceMatcher (1086 -> 1200).
    # 09.10 (кнопка меню «✏️ Изменить анкету», handlers/reg/menu_edit_anketa.py): +1 user_actions.message
    # menu_edit_anketa сразу после quiz_menu, до reg_handoff_idle_fallback (1200 -> 1201).
    # 09.10 (подзаголовки раздела «🤝 Амбассадоры»): +1 admin.callback_query amb_separator (amb_sep)
    # в хвосте handlers/amb/admin_amb_section.py, перед forumfn_qr_screen (1201 -> 1202).
    # 09.10 «🖼 Аватар бота» (handlers/settings/admin_bot_avatar.py, хвост admin.py): +4 admin.message
    # (state:BotAvatar:* — отмена дважды/фото/не фото) и +4 admin.callback_query в хвосте
    # перед decresend_start; две чистые вставки (1202 -> 1210). Ревью: +1 admin.callback_query
    # bot_avatar_set_go (подтверждение «Поставить это фото?») после bot_avatar_cancel (1210 -> 1211).
    # 09.10 («🔎 Найти настройку», handlers/settings/admin_settings_search.py): +2 admin.message
    # (settings_search_query/settings_search_not_text) после prog_qzimp_not_file и +2 admin.
    # callback_query (settings_search_start/settings_search_cancel) после decresend_cancel;
    # чистые вставки, сверено SequenceMatcher поверх аватара (1211 -> 1215).
    # 09.10 («🔗 Какая таблица», handlers/sheets/admin_sheet_target.py, хвост admin.py после
    # admin_settings_search): +3 admin.message (state:SheetTarget:* — отмена дважды/ссылка) после
    # settings_search_not_text и +5 admin.callback_query после settings_search_cancel; чистые
    # вставки, сверено SequenceMatcher (1215 -> 1223).
    # 10.10 (свободный текст на сводке анкеты): +1 registration.message process_confirm_other
    # сразу после process_confirm_edit (1223 -> 1224).
    # 10.10 (ретро-применение автоотказа): +3 admin.callback_query сразу после arp_sync (1224 -> 1227).
    # 10.10 («Начислить за прошлых приглашённых»): +2 admin.callback_query после amb_points_toggle (1227 -> 1229).
    # 10.10 («Сбросить статусы» амбассадоров): +3 admin.callback_query после amb_backfill_go (1229 -> 1232).
    # 10.10 (ревью разовых операций): кнопка «Начислить» несёт числа предпросмотра, фильтр
    # amb_backfill_go стал startswith("ambpt_fill_go") — состав хендлеров прежний, меняется литерал.
    # 10.10 («Загрузить историю чата»): +4 admin.message и +4 admin.callback_query у экрана рейтинга чата (1232 -> 1240).
    # 10.10 (общая настройка при городе в шапке, handlers/settings/admin_settings_global.py — хвост
    # admin_settings.py после admin_settings_placeholders): +1 admin.callback_query settings_edit_all
    # сразу после phchk_retry, чистая вставка (1240 -> 1241).
    # 10.10 («🚀 Первая настройка» в боте, handlers/settings/admin_setup_wizard.py): +3 admin.callback_query
    # в хвосте admin.router; чистая вставка, сверено SequenceMatcher (1240 -> 1243).
    # Слияние обеих вставок: 1241 + 3 = 1244.
    # 10.10 (мастер: экраны «🔘 Кнопки меню»/«📋 Вопросы регистрации» с возвратом в шаг): +1 admin.callback_query
    # setup_wizard_screen после setup_wizard_field; чистая вставка (1244 -> 1245).
    # 10.10: bcstatus_only/bcstatus_filter (разбивка рассылки по статусу заявки) после enrf_cancel (1245 -> 1247).
    # 11.10 (правило включено при выключенных всех правилах, handlers/applications/admin_reject_master.py —
    # импорт в начале admin_reject_rules.py): +1 admin.callback_query arr_master_on прямо перед
    # admin_reject_rules; чистая вставка (1247 -> 1248).
    # 12.10 (картинка дня программы, handlers/forum/admin_program_view.py): +2 admin.message и +6 admin.callback_query
    # prog_agd* после prog_photo_del_go (callback) / prog_photo_not_photo (message); чистая вставка (1248 -> 1256).
    # 14.10 (развилка «тест / сразу к записи»): +1 admin prog_enrqo, +2 user_actions se:skipq/se:quiz; чистая вставка (1256 -> 1259).
    # 14.10 (вкладки записи на сессии): +2 admin prog_enrsh/prog_enrshgo; чистая вставка (1259 -> 1261).
    # 15.10 (запись на общие сессии): +1 admin prog_enrco, +2 user_actions se:g/se:g:*; чистая вставка (1261 -> 1264).
    # 15.10 (напоминания о сессиях, handlers/forum/admin_session_remind.py): +7 admin prog_srm/srmon/srmmo/srmmin/srmtx/srmtm/srmex; чистая вставка (1264 -> 1271).
    # 29.10 (ссылка и QR конкретного опроса): +1 admin.callback_query survey_link_qr
    # (psv_link:*) сразу после survey_preview и перед survey_go; чистая вставка (1368 -> 1369).
    # 03.11 (экран чата города): +18 admin.router, чистая вставка (1369 -> 1387).
    # Лист ожидания, интервью, партнёрский CSV и согласие в рассылке: +16.
    # Вместе с чатом города: 1369 + 18 + 16 = 1403.
    # 03.11 (/find по id и пересылке): +3 admin.message после полей чата города (1403 -> 1406).
    # 04.11 (сертификат волонтёра и амбассадора уходит сам): +2 admin.callback_query
    # certadm_yes/certadm_rm сразу после certadm_ppl.
    # 04.11 (список людей файлом): +2 admin.message certadm_ppl_file/certadm_ppl_other
    # сразу после certadm_ppl_input. Вместе: 1406 + 4 = 1410.
    # Кнопки аудитории напоминания: +1 admin.callback_query prog_srmaud сразу после prog_srmex (1410 -> 1411).
    # 01.11 (выход из оценки сессии): +1 user_actions.callback_query sfb_dismiss сразу после sfb_rate
    # и перед sfb_offer_comment (1411 -> 1412).
    # 09.11 («✉️ Написать» с карточки /find): +2 admin.message findw_cancel_text/findw_receive
    # после find_person_message и +2 admin.callback_query findw_start/findw_cancel после
    # city_chat_stay (1464 -> 1468).
    # 09.11 (догонялка несдатчиков анкеты): +2 admin.callback_query psv_nudge/psv_nudge_go
    # сразу после survey_copy (1468 -> 1470).
    # 09.11 («✅ Одобрить» rejected с /find): +3 admin.callback_query apprej_start/apply/cancel
    # сразу после findw_cancel (1470 -> 1473).
    # Перенос сканов с тренировки: +4 admin.callback_query training_move_open/pick/go/cancel
    # сразу после checkin_training_sheet и перед admin_sos (1473 -> 1477).
    # «Позвать резерв»: +1 admin.message rsv_file после findw_receive и +2 admin.callback_query
    # rsv_open/rsv_act сразу после apprej_cancel, перед prog_fbday_open (1477 -> 1480).
    # Пульт надстроек амбассадоров: +4 admin.callback_query сразу после amb_separator (1480 -> 1484).
    # 10.11 (страницы витрины): +1 admin shp_hp:* после shp_home, +1 user_actions shopv_p:* после shopv (1484 -> 1486).
    # Превью текста делегата: +1 admin.message txtprev_wait после interview_admin_value,
    # +2 admin.callback_query txtprev_save/txtprev_drop после phchk_retry (1486 -> 1489).
    # Три выключателя уведомлений: +3 user_actions.callback_query после consent_tap (1489 -> 1492).
    # «Дойду» / «Не дойду»: +2 user_actions.message сразу перед reg_handoff_idle_fallback (1492 -> 1494).
    # /write_here: +1 user_actions.message сразу перед reg_handoff_idle_fallback (1494 -> 1495).
    # Рассылка ВК: +1 admin.message после cmd_refresh_allowlist и +3 admin.callback_query
    # сразу после bc_consent_clear (1495 -> 1499).
    # Виды сертификата: +4 сообщения и +9 кнопок сразу после экрана сертификатов.
    # Тот же прогон записал уже стоявшее меню интервью и сдвиг его четырёх кнопок (1499 -> 1513).
    # Макет карточки QR: +3 сообщения и +3 кнопки сразу после приёма картинки темы и сброса цветов (1513 -> 1519).
    # Вкладка магазина: +1 admin.callback_query shop_sales_sheet сразу после shop_sales_csv (1519 -> 1520).
    # Карточка листа ожидания в списке заявок: +2 admin.message
    # apl_waitlist_reject_cancel/apl_waitlist_reject_reason сразу после admin_lookup_search_step (1520 -> 1522).
    # Просмотр городского поля: +1 admin.callback_query cancel_city_view_callback сразу после settings_cancel (1522 -> 1523).
    # UAT-9: +1 admin.message lang_edit_message сразу после vk_broadcast_text и +9 кнопок
    # языка и повтора сразу после vk_broadcast_no (1526 -> 1536).
    # UAT-9 X76: +1 user_actions.callback_query part_withdraw после toggle_notice_reminders (1536 -> 1537).
    # U33/Y17: отмена записи на интервью и подтверждение отмены.
    # YouLead: +1 обработчик подтверждения режима уведомлений после toggle_notify_mode.
    assert len(GOLDEN_SNAPSHOT) == 1550
    # 28.10 (магазин баллов): +25 хендлеров, чистая вставка (1343 -> 1368).
    # 28.10 (сертификаты после форума): +18 хендлеров, чистая вставка (1325 -> 1343).
    # 24.10 (анкета из нескольких вопросов): +54 хендлера, чистая вставка (1271 -> 1325).
    # (callback_query toggle_reg_form_v2/chips/lookup_search/edu_card/repeatable/limit_counter/
    # status_screen/header_settings/haptics — девять тумблеров «Анкета 2.0»), встали сразу после
    # admin_quiet_hours и перед sync_sheet: шов импортируется из хвоста
    # handlers/settings/admin_sections.py, СРАЗУ ПОСЛЕ импорта admin_quiet_hours — та же точка
    # регистрации, что у admin_quiet_hours выше (487 -> 496); чистая вставка, перепроверена
    # прогоном _build_snapshot_lines() и diff'ом (difflib.SequenceMatcher) с прежним
    # 487-строчным снапшотом — ровно одна вставка из 9 строк, ни одна другая строка не
    # поменялась и не переставилась.
    # Квик 260912-0jc (W5, Задача 4): +1 admin_i18n.py admin_i18n_seed (callback_query, «догонялка перевода» -- встал сразу после admin_i18n_retranslate_go и перед show_applications, шов импортируется из хвоста admin.py на том же месте, что и остальные admin_i18n_* хендлеры) (486 -> 487); чистая вставка, переснята прогоном _build_snapshot_lines() и сдиффена с прежним 486-строчным снапшотом -- единственная вставленная строка, всё остальное байт-в-байт и в том же относительном порядке. Квик 260911-w2m: +1 admin_settings.py toggle_reg_edit_policy (callback_query, сразу после toggle_reg_edit_scoring/apps_queue_sort_by_score блока и перед toggle_reg_edit_remoderation); Quick 260911-805: +1; Квик 260910-ro7: +3; Quick 260910-okb: +3, +5; Phase 28 (28-09): +1; (28-08): +5, +1; (28-07): +1; (28-06): +3, +2
    # handlers/reg/reg_resume_fork.py — message process_resume_link (хвост message-блока
    # registration.router, сразу после process_case_optin и перед первым callback_query
    # recall_keep) + callback_query regfork_pick (хвост callback_query-блока
    # registration.router, сразу после reg_handoff_to_bot и перед user_actions.message
    # show_my_coins) — шов импортируется из хвоста registration.py сразу после
    # reg_extra_steps (458 -> 460).
    # Phase 28 (28-02, SU-01/SU-04): +4
    # handlers/reg/reg_extra_steps.py (message process_mini_projects/process_mini_portfolio/
    # process_mini_direction/process_case_optin), хвост message-блока registration.router
    # (после menu_lang_open, перед первым callback_query recall_keep) — шов импортируется
    # из хвоста registration.py сразу после reg_handoff (454 -> 458). Phase 27-06 (LANG-05/09): +10 handlers/i18n/admin_i18n.py
    # (message admin_i18n_edit_cancel/admin_i18n_edit_step, хвост message-блока
    # admin.router после afaq_text_step; callback_query admin_i18n_entry/admin_i18n_noop/
    # admin_i18n_list_page/admin_i18n_row/admin_i18n_edit_new_start/admin_i18n_edit_start/
    # admin_i18n_retranslate_confirm/admin_i18n_retranslate_go, сразу после afaq_edit_answer_start
    # и перед show_applications — шов импортируется из хвоста handlers/admin.py сразу после
    # admin_faq) (444 -> 454). Phase 27-04 (LANG-01): +2 handlers/reg/reg_lang.py (message menu_lang_open, хвост message-блока registration.router; callback_query lang_pick_choose, сразу после consent_renew_accept и перед reg_resume_continue) (442 -> 444); Phase 27-02 (LANG-01): +2 admin_settings.py toggle_delegate_lang_enabled/toggle_delegate_lang_ask_on_start (callback_query, сразу после toggle_quiet_hours и перед toggle_reg_edit_remoderation) (440 -> 442); quick 260819: +toggle_preselect_enabled, +coinsman_amount_stale, +toggle_pending_reminder/+toggle_nudge_enabled; quick 260822: +5 settings_list_*, +toggle_game_submit_notify, +toggle_consent_recollect, +consent_renew_accept; опросы 260822: +20 (342 -> 362 после слияния); Phase 15-02: +2 open_dashboard_settings/toggle_dashboard_block (362 -> 364); Phase 19-08: +12 admin_miniapp.py (message: miniapp_accent_step/miniapp_logo_step/miniapp_logo_step_invalid; callback_query: open_miniapp_settings/toggle_miniapp_enabled/toggle_miniapp_staff_only/toggle_miniapp_section/miniapp_edit_accent_start/miniapp_edit_logo_start/miniapp_remove_logo/miniapp_cancel_edit), +1 user_actions.router open_miniapp_button (364 -> 376); Phase 19.1-07: -7 admin_miniapp.py (accent/logo edit flow replaced) +17 admin_miniapp_theme.py (presets + D-04 handles) = net +10 (376 -> 386); Phase 20-01: +1 admin_sections.py show_admin_section (386 -> 387); Phase 21-07 Task 1: +1 admin_moderation.py appr_history (387 -> 388); Phase 21-07 Task 2: +1 admin_settings.py toggle_reg_edit_remoderation (388 -> 389); Phase 21-09 Task 3: +3 handlers/reg/reg_resume.py (registration.router tail: reg_resume_continue/reg_resume_restart/reg_resume_restart_yes, callback_query) (389 -> 392); quick 260902-tzh: +1 admin_moderation.py appr_full, +4 handlers/applications/admin_modcard.py (modcard_open/modcard_toggle/modcard_limit/modcard_noop) (392 -> 397); quick 260902-vth: +3 handlers/sheets/admin_sheet_logs.py (sheet_logs_open/sheet_logs_autosync_toggle/sheet_logs_sync_go), встали сразу после show_admin_section (шов импортируется из хвоста admin_sections.py) и перед show_admin_cities (397 -> 400); quick 260904-2cj: +5 handlers/comms/admin_questions.py (message: aq_answer_cancel/aq_answer_step; callback_query: admin_questions/aq_page/aq_answer_start), шов встал сразу после admin_reg_config и перед admin_moderation (400 -> 405); quick 260904-3vm: +1 registration.router reg_handoff_to_bot (callback_query, хвост, после reg_resume_restart_yes) +1 user_actions.router reg_handoff_idle_fallback (message, хвост, после open_miniapp_button) (405 -> 407); quick 260904-dq1: +1 admin_settings.py toggle_quiet_hours (callback_query, сразу после toggle_nudge_enabled) +1 admin_broadcasts.py broadcast_schedule_quiet_choice (callback_query, сразу после broadcast_schedule_start) (407 -> 409); Phase 25: +3 admin_reg_config.py (reg_q_reset_city / reg_q_reset_city_go / reg_resume_mode_toggle) (409 -> 412); Phase 25 (CITYQ-05): +2 admin_reg_config.py (reg_prompt_rst / reg_prompt_rst_go) (412 -> 414); +3 admin_reg_percity.py (reg_help_edit/reg_help_rst/reg_help_rst_go) (414 -> 417); quick 260906-8uq (FAQ-01..06): +4 user_actions.router (message show_faq; callback_query faq_page/faq_open_answer/faq_ask, хвост роутера, перед ask_organizer_start/после reg_handoff_idle_fallback) + handlers/forum/admin_faq.py (message afaq_text_cancel/afaq_text_step; callback_query admin_faq/afaq_page/afaq_view/afaq_move_up/afaq_move_down/afaq_toggle_enabled/afaq_toggle_city/afaq_delete_confirm/afaq_delete_go/afaq_new_start/afaq_edit_question_start/afaq_edit_answer_start), шов встал сразу после admin_questions (417 -> 435); quick 260906-8uq задача 4 (FAQ-04, «❓ В FAQ» из журнала): +5 handlers/forum/admin_faq.py callback_query (afaq_from_question/afaq_draft_edit_question/afaq_draft_edit_answer/afaq_save_draft/afaq_cancel_draft), встали сразу после afaq_delete_go и перед afaq_new_start (тот же порядок, что и в исходном файле — новый блок кода вставлен между этими двумя хендлерами), чистая вставка (435 -> 440)


# ── Task 2(a): Dispatcher feed_update smoke — cross-router first-match routing ─────────────
#
# Every existing test (including the harness in test_roles_phase8.py) dispatches through a
# SINGLE router's own `propagate_event` — never through the actual Dispatcher chain main.py
# builds. This is the one place in the suite that proves an Update reaches its intended handler
# THROUGH the real 4-router chain (admin -> payment -> registration -> user_actions), not by
# calling the handler function directly and not by calling one router in isolation.

_DISPATCHER_CACHE: dict = {}


def _full_dispatcher():
    """Built ONCE per test session (module-level singleton routers can only be `include_router`-
    ed into one Dispatcher) with the EXACT include order from main.py:304-308."""
    if "dp" not in _DISPATCHER_CACHE:
        dp = Dispatcher(storage=MemoryStorage())
        payment_mod.init_payment_module(dp.storage)
        dp.include_router(admin_mod.router)
        dp.include_router(payment_mod.router)
        dp.include_router(registration_mod.router)
        dp.include_router(user_actions_mod.router)
        _DISPATCHER_CACHE["dp"] = dp
    return _DISPATCHER_CACHE["dp"]


def _make_message_update(update_id, text, user_id, chat_id=None):
    chat_id = chat_id if chat_id is not None else user_id
    user = User(id=user_id, is_bot=False, first_name="Test")
    chat = Chat(id=chat_id, type="private")
    msg = Message(message_id=update_id, date=int(time.time()), chat=chat, from_user=user, text=text)
    return Update(update_id=update_id, message=msg)


def _make_callback_update(update_id, data, user_id, chat_id=None):
    chat_id = chat_id if chat_id is not None else user_id
    user = User(id=user_id, is_bot=False, first_name="Test")
    chat = Chat(id=chat_id, type="private")
    msg = Message(message_id=update_id, date=int(time.time()), chat=chat, from_user=user, text="stub")
    cb = CallbackQuery(id=str(update_id), from_user=user, chat_instance="test", data=data, message=msg)
    return Update(update_id=update_id, callback_query=cb)


@contextmanager
def _spied(router_module, observer_name, func_name):
    """Replaces a HandlerObject's `.callback` in place (looked up fresh by aiogram's Observer
    on every trigger — see aiogram.dispatcher.event.telegram.TelegramEventObserver.trigger) with
    a recording spy, so the REAL router/filter/middleware chain runs unmodified up to the exact
    point the intended handler's body would start; the body itself never executes (no network,
    no DB side effects), which is exactly what a routing-only smoke test needs."""
    observer = getattr(router_module.router, observer_name)
    handler_obj = next(h for h in observer.handlers if h.callback.__name__ == func_name)
    original = handler_obj.callback
    calls = []

    async def _spy(*args, **kwargs):
        calls.append((args, kwargs))

    handler_obj.callback = _spy
    try:
        yield calls
    finally:
        handler_obj.callback = original


def test_feed_update_smoke_cross_router_first_match(tmp_path):
    _roles_ready(tmp_path)
    dp = _full_dispatcher()
    bot = Bot(token="123456:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA")
    try:
        # admin.router: callback -- admin_stats is the FIRST callback_query handler registered,
        # proving the admin router (included first) claims its own callback correctly.
        with _spied(admin_mod, "callback_query", "show_admin_stats") as calls:
            result = asyncio.run(dp.feed_update(bot, _make_callback_update(1, "admin_stats", ADMIN_ID)))
            assert result is not UNHANDLED
            assert len(calls) == 1

        # admin.router: command -- /admin.
        with _spied(admin_mod, "message", "cmd_admin_help") as calls:
            result = asyncio.run(dp.feed_update(bot, _make_message_update(2, "/admin", ADMIN_ID)))
            assert result is not UNHANDLED
            assert len(calls) == 1

        # admin.router: callback with a startswith() filter -- appr_approve:1.
        with _spied(admin_mod, "callback_query", "appr_approve") as calls:
            result = asyncio.run(dp.feed_update(bot, _make_callback_update(3, "appr_approve:1", ADMIN_ID)))
            assert result is not UNHANDLED
            assert len(calls) == 1

        # admin.router: state-gated message -- inside the Broadcast wizard, free text must
        # resolve to process_broadcast (not fall through to a sibling router).
        fsm = dp.fsm.resolve_context(bot, chat_id=ADMIN_ID, user_id=ADMIN_ID)
        asyncio.run(fsm.set_state(Broadcast.message))
        try:
            with _spied(admin_mod, "message", "process_broadcast") as calls:
                result = asyncio.run(dp.feed_update(bot, _make_message_update(4, "Всем привет", ADMIN_ID)))
                assert result is not UNHANDLED
                assert len(calls) == 1
        finally:
            asyncio.run(fsm.clear())

        # registration.router: /start -- admin.router (included first, no Command("start")
        # handler) and payment.router (no matching filter either) must NOT intercept it.
        with _spied(registration_mod, "message", "cmd_start") as calls:
            result = asyncio.run(dp.feed_update(bot, _make_message_update(5, "/start", STRANGER_ID)))
            assert result is not UNHANDLED
            assert len(calls) == 1

        # user_actions.router: a plain delegate callback -- last router in the chain, proves the
        # event survives three routers' worth of non-matches before reaching its handler.
        with _spied(user_actions_mod, "callback_query", "info_date") as calls:
            result = asyncio.run(dp.feed_update(bot, _make_callback_update(6, "info_date", STRANGER_ID)))
            assert result is not UNHANDLED
            assert len(calls) == 1
    finally:
        asyncio.run(bot.session.close())
