"""Подключение черновика к выборам МСП из штатного редактора анкет."""
import html
import secrets

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from config import config
from database.db import get_poll
from handlers.access.admin_caps import has_capability
from handlers.settings.admin_core import _admin_city_view
from services.comms import msp_forms


KEEP_REGISTRATION = "Анкету выборов удалить нельзя. Регистрации сохраняются и после закрытия."


async def owner_error(admin_id: int) -> str | None:
    if admin_id not in config.ADMIN_IDS or not await has_capability(admin_id, "broadcast"):
        return "Управлять регистрацией на выборы может владелец с правом рассылки."
    scope, _ = await _admin_city_view(admin_id)
    if scope is not None:
        return "Переключите город в шапке на «Все города»."
    return None


async def draft_button(poll: dict, admin_id: int | None):
    if poll.get("status") != "draft" or poll.get("city") is not None or admin_id not in config.ADMIN_IDS:
        return None
    if not await msp_forms.conference_season() or await owner_error(admin_id):
        return None
    return InlineKeyboardButton(
        text="Открыть регистрацию на выборы МСП", callback_data=f"psv_draft:{poll['id']}:msp"
    )


async def configure(callback, state, pid: int, token: str | None) -> None:
    from handlers.comms.admin_survey_builder import _btn, _edit

    owner = callback.from_user.id
    error = await owner_error(owner)
    if error:
        await callback.answer(error, show_alert=True)
        return
    if token is not None:
        pending = (await state.get_data()).get("msp_confirmation", {})
        if pending.get("token") != token or pending.get("pid") != pid:
            await callback.answer("Подтверждение устарело. Откройте черновик заново.", show_alert=True)
            return
        error = await msp_forms.open_draft(pid, pending["season"], owner)
        await state.clear()
        if error:
            await callback.answer(error, show_alert=True)
            return
        await callback.answer()
        kb = InlineKeyboardMarkup(inline_keyboard=[[_btn("К карточке анкеты", f"poll_card:{pid}")]])
        await _edit(
            callback,
            "Регистрация на выборы МСП открыта. Рассылка не запускалась. "
            "Чтобы завершить приём заявок, откройте карточку анкеты и нажмите «Закрыть».", kb,
        )
        return
    season = await msp_forms.conference_season()
    if not season:
        await callback.answer("Сначала укажите тип «Конференция» и сезон события.", show_alert=True)
        return
    error = await msp_forms.draft_error(pid, season)
    if error:
        await callback.answer(error, show_alert=True)
        return
    poll = await get_poll(pid)
    if poll is None:
        await callback.answer("Анкета уже удалена.", show_alert=True)
        return
    token = secrets.token_hex(8)
    await state.clear()
    await state.update_data(msp_confirmation={"pid": pid, "season": season, "token": token})
    kb = InlineKeyboardMarkup(inline_keyboard=[
        [_btn("Да, открыть регистрацию", f"psv_draft:{pid}:msp:{token}")],
        [_btn("Отмена", f"psv_draft:{pid}")],
    ])
    await callback.answer()
    await _edit(
        callback,
        f"Открыть регистрацию на выборы МСП в сезоне «{html.escape(season)}»?\n\n"
        f"Анкета №{pid} — «{html.escape(poll['question'])}». После открытия заменить её в этом сезоне нельзя. "
        "Регистрация бесплатна и доступна без заявки на конференцию. "
        "Если нужны имя или контакты участника, добавьте эти вопросы в анкету. Рассылки не будет.", kb,
    )
