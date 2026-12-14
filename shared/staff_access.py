"""Pure policy shared by the standalone dashboard, the bot and Mini App."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from hashlib import sha256

ALL = "*"
GLOBAL = {"common"}
LABELS = {
    "moderate_reg": "📋 Модерация заявок",
    "moderate_receipts": "🧾 Модерация чеков",
    "moderate_game": "🎮 Модерация геймификации",
    "moderate_amb": "🤝 Управление амбассадорами",
    "broadcast": "📢 Рассылки",
    "settings": "⚙️ Настройки",
    "stats": "📊 Статистика",
    "checkin": "✅ Отметки на форуме (чек-ин)",
    "checkin_approve": "📝 Одобрение на месте",
    "source_links": "🔗 Ссылки с метками",
    "event": "Параметры события",
    "program": "Программа и сессии",
    "program_media": "Фото программы",
    "content_text": "Тексты",
    "content_media": "Медиа",
    "preview": "Просмотр сценариев",
    "draft": "Подготовка черновика",
    "publish": "Публикация",
    "team": "Управление командой",
    "common": "Общие значения",
}
ALL_CAPABILITIES = list(LABELS)
NEW_ROLES = {
    "city_lead": {
        "label": "Руководитель города",
        "default_caps": [cap for cap in LABELS if cap not in {"settings", "common"}],
    },
    "content_manager": {
        "label": "Контент-менеджер",
        "default_caps": ["content_text", "content_media", "preview", "draft"],
    },
    "program_manager": {"label": "Менеджер программы", "default_caps": ["program", "program_media"]},
    "broadcast_manager": {"label": "Менеджер рассылок", "default_caps": ["broadcast"]},
}
ROLES = {
    "reg_manager": {"label": "🛂 Менеджер регистраций", "default_caps": ["moderate_reg", "moderate_receipts"]},
    "game_manager": {"label": "🎮 Менеджер геймификации", "default_caps": ["moderate_game"]},
    "stats_manager": {"label": "📊 Менеджер статистики", "default_caps": ["stats"]},
    "volunteer": {"label": "🎗 Волонтёр форума", "default_caps": ["checkin"]},
    "reg_volunteer": {"label": "🎗 Волонтёр регистрации", "default_caps": ["checkin", "checkin_approve"]},
    "marketing_manager": {"label": "📣 Маркетинг (метки)", "default_caps": ["source_links"]},
    "owner": {"label": "👑 Второй владелец", "default_caps": list(ALL_CAPABILITIES)},
    **NEW_ROLES,
}


def role_caps_key(role: str) -> str:
    return f"role_caps_{role}"


def role_enabled_key(role: str) -> str:
    return f"role_{role}_enabled"


def tokens(raw: str | None) -> set[str]:
    return {s.strip() for line in (raw or "").splitlines() for s in line.split(";") if s.strip()}


@dataclass(frozen=True)
class Assignment:
    role: str
    scope: str
    expires_at: str | None = None
    allow: frozenset[str] = frozenset()
    deny: frozenset[str] = frozenset()
    legacy: bool = False

    def active(self, today: date) -> bool:
        if self.expires_at is None:
            return True
        try:
            return date.fromisoformat(self.expires_at) >= today
        except ValueError:
            return False


@dataclass(frozen=True)
class Access:
    # Each entry keeps its own scope. Never combine a set of cities with a union of capabilities.
    entries: tuple[tuple[Assignment, frozenset[str]], ...]
    superadmin: bool
    version: str
    selected: str | None = None
    scoped: bool = False
    workspace: bool = False

    def caps(self, scope: str) -> set[str]:
        if not scope:
            return set()
        if self.superadmin:
            return set(ALL_CAPABILITIES)
        granted, denied = set(), set()
        for row, rights in self.entries:
            if row.scope in (ALL, scope):
                granted.update(rights)
                denied.update(row.deny)
            elif scope == ALL:
                # A global operation would also affect the excluded city.
                denied.update(row.deny)
        return granted - denied

    def allows(self, action: str, scope: str) -> bool:
        if action in ("integration", "role_template"):
            return self.superadmin and scope == ALL
        if action in GLOBAL and scope != ALL:
            return False
        if action == "common" and "settings" in self.caps(ALL):
            if any(row.legacy and row.scope == ALL and "settings" in caps for row, caps in self.entries):
                return not any("common" in row.deny for row, _ in self.entries)
        return action in self.caps(scope)

    def reason(self, action: str, scope: str) -> str:
        if self.allows(action, scope):
            return "allowed"
        if action in ("integration", "role_template"):
            return "superadmin_only"
        if any(action in caps and row.scope not in (scope, ALL) for row, caps in self.entries):
            return "outside_scope"
        return "not_granted"

    def current(self) -> str:
        """Old single-city consumers get a concrete city unless only global rights apply."""
        if self.scoped and self.selected and self.caps(self.selected):
            return self.selected
        for row, _ in self.entries:
            if row.scope != ALL and self.caps(row.scope):
                return row.scope
        return ALL


def decide(rows, settings, today: date, *, superadmin=False, selected=None, revision="") -> Access:
    entries = []
    for row in rows:
        if not row.scope or row.role not in ROLES or not row.active(today):
            continue
        if (settings.get(role_enabled_key(row.role)) or "on") != "on":
            continue
        saved = tokens(settings.get(role_caps_key(row.role)))
        rights = (saved or set(ROLES[row.role]["default_caps"])) | row.allow
        rights.intersection_update(LABELS)
        if row.scope != ALL:
            rights -= GLOBAL
        entries.append((row, frozenset(rights)))
    version = sha256(repr((revision, sorted(settings.items()), today, superadmin, selected)).encode()).hexdigest()
    return Access(tuple(entries), superadmin, version, selected, any(not row.legacy for row in rows))


# One statement gives even read-only clients a consistent snapshot. SELECT s.* supports
# old databases without the optional columns. Empty staff still returns the policy settings.
STAFF_SQL = """
    SELECT s.*, b.key AS policy_key, b.value AS policy_value
    FROM (SELECT 1) LEFT JOIN staff s ON s.telegram_id = ?
    LEFT JOIN bot_settings b ON b.key GLOB 'role_*' OR b.key IN ('staff_workspace','event_city_enabled') OR b.key = 'admin_city__' || ?
    ORDER BY s.rowid, b.key
"""


def from_snapshot(records, uid, today, admin_ids):
    settings, rows = {}, {}
    for record in records:
        if record["policy_key"] is not None:
            settings[record["policy_key"]] = record["policy_value"]
        if record["role"] is not None:
            row = dict(record)
            row.pop("policy_key")
            row.pop("policy_value")
            rows[(row["role"], row["city"])] = row
    selected = settings.pop(f"admin_city__{uid}", None)
    grants = [
        Assignment(r["role"], ALL if r["city"] is None else r["city"], r["expires_at"],
                   frozenset(tokens(r.get("extra_caps"))), frozenset(tokens(r.get("denied_caps"))),
                   legacy=not r.get("scoped"))
        for r in rows.values()
    ]
    from dataclasses import replace
    rollout = tokens(settings.get("staff_workspace"))
    access = decide(grants, settings, today, superadmin=uid in admin_ids,
                  selected=selected, revision=(uid, list(rows.values())))
    if access.scoped and settings.get("event_city_enabled") != "on":
        # Legacy consumers treat a disabled city filter as a global query. Only preserve
        # rights that are safe for a global operation, including local exceptions.
        global_caps = access.caps(ALL)
        access = replace(access, entries=tuple((row, frozenset(caps & global_caps))
                                              for row, caps in access.entries if row.scope == ALL),
                         selected=None)
    return replace(access, workspace="on" in rollout or str(uid) in rollout)
