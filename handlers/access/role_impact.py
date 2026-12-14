"""Show a global profile's reach before its checkboxes are changed."""
import html as html_module

from config import config
from database.db import list_staff
from domain.settings.schema import get_setting_typed
from services.access.person_label import person_label
from shared.staff_access import LABELS as CAP_LABELS, ROLES, role_caps_key


async def render_role_caps_text(role: str, viewer: int | None = None) -> str:
    meta = ROLES[role]
    caps = [c for c in await get_setting_typed(role_caps_key(role)) if c in CAP_LABELS]
    lines = [
        f"🛂 <b>Права роли: {meta['label']}</b>",
        "",
        "Отметьте, что этой роли можно делать. Нажатие сразу сохраняется.",
        "",
    ]
    from services.infra.timeutil import msk_now
    today = msk_now().date().isoformat()
    affected = [row for row in await list_staff() if row["role"] == role and
                (not row["expires_at"] or row["expires_at"] >= today)]
    lines.append(f"Назначений в пределах срока · {len(affected)}")
    for row in affected if viewer in config.ADMIN_IDS else []:
        if sum(map(len, lines)) > 2400:
            lines.append("Полный список доступен в разделе команды Mini App.")
            break
        name = html_module.escape((await person_label(row["telegram_id"]))[:90])
        lines.append(f"• {name} · {html_module.escape(row['city'] or 'Все города')}")
    if caps:
        lines.append("Сейчас разрешено: " + ", ".join(CAP_LABELS.get(c, c) for c in caps))
    else:
        lines.append("Сейчас роль <b>не может ничего</b> — ни одно право не отмечено.")
    lines.append("")
    lines.append(
        "⚠️ Права ролей меняет только владелец бота. "
        "Остальным нажатие ничего не сохранит."
    )
    return "\n".join(lines)
