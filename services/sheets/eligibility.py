"""Единая граница выгрузки регистраций и сверки Google Sheets."""


def submitted_for_season(user: dict, season: str | None) -> bool:
    if not user.get("telegram_id") or not user.get("status") or not user.get("registration_date"):
        return False
    return not season or user.get("season") == season
