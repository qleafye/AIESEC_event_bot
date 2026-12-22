"""«🤝 Экспорт для партнёров» в «📊 Данные».

Колонки и фильтр одобренных живут в database/partner_export.py. Здесь только
кнопка и файл. Город шапки — тот же, что у полного экспорта.
"""
import csv
import html
import io

from aiogram import F, types
from aiogram.types import BufferedInputFile

from database.partner_export import export_partner_csv
from handlers.admin import router
from handlers.settings.admin_core import _admin_city_view
from services.settings.audit import ExportDeliveryError, export_delivery_text, send_audited_export


@router.callback_query(F.data == "admin_export_partner")
async def show_partner_export(callback: types.CallbackQuery):
    from services.product_chat import telegram_transport, track

    admin_id = callback.from_user.id
    flow_id = await track(
        surface="organizer_export", channel="telegram", raw_id=admin_id,
        goal="export", entry_type="button", outcome="started",
        button="export_open", screen="export", step="export",
        delivery_key=telegram_transport(callback),
    )
    scope, label = await _admin_city_view(admin_id)
    headers, rows = await export_partner_csv(city_scope=scope)
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";", quotechar='"', quoting=csv.QUOTE_MINIMAL)
    writer.writerow(headers)
    writer.writerows(rows)
    filename = "partners.csv" if scope is None else f"partners_{scope[0]}.csv"
    where = (
        "Одобренные текущего сезона" if label is None
        else f"Одобренные текущего сезона — {html.escape(str(label))}"
    )
    caption = f"{where}: {len(rows)}. Служебные поля в этот файл не входят."
    document = BufferedInputFile(output.getvalue().encode("utf-8-sig"), filename=filename)
    try:
        sent = await send_audited_export(
            callback.message.answer_document, document, caption,
            admin_id=admin_id, city=scope[0] if scope else None, export_kind="partner_csv",
        )
    except ExportDeliveryError as exc:
        await callback.answer(export_delivery_text(exc.outcome), show_alert=True)
        return
    if not sent:
        await callback.answer("Экспорт не отправлен: не удалось записать аудит.", show_alert=True)
        return
    from services.chat_tracking import emit_goal

    await emit_goal(
        admin_id, "export", "succeeded",
        channel="telegram", role="organizer",
        operation=f"partner-csv-{flow_id}" if flow_id else "partner-csv", flow_id=flow_id,
        step="export", screen="export",
    )
    await callback.answer()
