"""Сторож системных ключей: они остаются общими.

Карта планирования в тесте не открывается. Каталог в gitignore, в CI его нет.
Мастер автоотказа в это множество не входит: его забирает план джоб.
"""
import domain.cities as cities
from domain.settings.schema import SETTINGS_SCHEMA

# 57 ключей таблицы «Системное» плюс выключатель городов и имя вкладки магазина.
STAY_GLOBAL = (
    "event_type",
    "miniapp_theme_bg",
    "miniapp_theme_heading_font",
    "miniapp_theme_pattern",
    "miniapp_theme_pattern_enabled",
    "miniapp_theme_playful_tone",
    "miniapp_theme_preset",
    "miniapp_theme_secondary",
    "role_caps_game_manager",
    "role_caps_marketing_manager",
    "role_caps_owner",
    "role_caps_reg_manager",
    "role_caps_reg_volunteer",
    "role_caps_stats_manager",
    "role_caps_volunteer",
    "role_game_manager_enabled",
    "role_marketing_manager_enabled",
    "role_owner_enabled",
    "role_reg_manager_enabled",
    "role_reg_volunteer_enabled",
    "role_stats_manager_enabled",
    "role_volunteer_enabled",
    "city_tab_suffix__game",
    "city_tab_suffix__game_coins_log",
    "city_tab_suffix__game_history",
    "city_tab_suffix__incomplete",
    "city_tab_suffix__party",
    "city_tab_suffix__short",
    "enroll_people_tab",
    "enroll_sessions_tab",
    "game_coins_log_tab",
    "game_history_tab",
    "game_matrix_tab",
    "google_sheet_id",
    "history_sheet_tab",
    "incomplete_sheet_tab",
    "main_sheet_tab",
    "party_sheet_tab",
    "polls_sheet_tab",
    "preselect_tab",
    "questions_sheet_tab",
    "sheet_logs_autosync",
    "sheet_tab_bot_prefix",
    "short_sheet_tab",
    "allowlist_refresh_minutes",
    "chat_refresh_minutes",
    "incomplete_sync_hours",
    "nudge_scan_minutes",
    "proxy_connect_timeout",
    "proxy_recheck_seconds",
    "proxy_switch_dwell_seconds",
    "resume_retry_minutes",
    "uat_seed_enabled",
    "uat_seed_testers",
    "vk_community_id",
    "vk_community_token",
    "vk_enabled",
    "event_city_enabled",
    "shop_sheet_tab",
)


def test_stay_global_is_fifty_nine_and_excludes_reject_master():
    assert len(STAY_GLOBAL) == 59
    assert len(set(STAY_GLOBAL)) == 59
    assert "reject_rules_enabled" not in STAY_GLOBAL


def test_stay_global_keys_exist_and_are_not_per_city():
    for key in STAY_GLOBAL:
        assert key in SETTINGS_SCHEMA, key
        assert cities.is_per_city(key) is False, key


def test_named_system_switches_stay_global():
    for key in ("event_city_enabled", "shop_sheet_tab", "event_type"):
        assert cities.is_per_city(key) is False, key
