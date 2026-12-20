"""Phase 09.2 (A) — per-city settings override: registry flag + resolver.

Назначение файла (контракт, а не просто набор проверок):

    «Реестр — единственный источник правды о том, что можно переопределить по городу.
    Модуль городов выключен -> резолвер отдаёт РОВНО то же, что get_setting/
    get_setting_typed, при любом городе и любом сохранённом переопределении.»

Секции (наполняются по задачам плана 09.2-01):
    Task 1 — состав ключей с `per_city` в SETTINGS_SCHEMA (тест-сторож, равенство множеств).
    Task 2 — `menu_*` как enum-записи реестра (group "menu"), не toggle, не в REG_DEFAULTS.
    Task 3 — резолвер `cities.get_setting_for_city`/`get_setting_typed_for_city`.

pytest-asyncio в этом окружении нет — каждый async-хелпер гоняется через asyncio.run(), а
config.DB_PATH указывает на файл в tmp_path; та же конвенция, что в
tests/test_city_offparity_phase72.py.
"""
import asyncio

from config import config
from database import db
import domain.settings.schema as s
import domain.cities as cities
from tests._dbtpl import fast_init_db


# ── Task 1: состав per_city-ключей реестра ──────────────────────────────────────────

# Явный список всех per_city-ключей реестра. Новый городской ключ обязан попасть сюда
# осознанно, а не побочным эффектом правки реестра.
# menu_miniapp (Phase 19 D-10) — обычная enum-запись группы "menu" (domain/settings/schema.py:1466),
# per_city у неё такой же, как у остальных menu_*; этого требуют соседние тесты
# test_menu_keys_match_menu_buttons_literal / test_menu_keys_are_enum_on_off_default_on_per_city.
EXPECTED_PER_CITY_KEYS = {
    "aiesec_role_options",
    "amb_candidate_ack_text",
    "amb_count_deadline",
    "amb_decline_all_text",
    "amb_hide_invitee_names",
    "amb_invite_threshold",
    "amb_invite_threshold_done_text",
    "amb_invite_threshold_done_with_count_text",
    "amb_invite_threshold_left_text",
    "amb_invite_threshold_with_count_text",
    "amb_invitee_masked_label_text",
    "amb_invitees_counts_text",
    "amb_join_mode",
    "amb_next_step_done_text",
    "amb_next_step_networking_text",
    "amb_next_step_o2o_text",
    "amb_o2o_quota",
    "amb_progress_text",
    "amb_qualified_program",
    "amb_referral_catchup_reason_text",
    "amb_referral_points_text",
    "amb_referral_restore_reason_text",
    "amb_referral_reversal_reason_text",
    "amb_removed_text",
    "amb_show_link_stats",
    "amb_slots_full_text",
    "amb_slots_limit",
    "amb_status_candidate_text",
    "amb_status_no_pack_text",
    "amb_status_pack_text",
    "amb_taken_text",
    "amb_team_selection_enabled",
    "amb_tier1_next_label",
    "amb_tier1_quota",
    "amb_tier1_quota_on",
    "amb_tier1_text",
    "amb_tier1_threshold",
    "amb_tier1_waitlist_text",
    "amb_tier2_granted_text",
    "amb_tier2_quota_on",
    "amb_tier2_threshold",
    "amb_tier2_waitlist_text",
    "amb_tier3_quota",
    "amb_tier3_quota_on",
    "amb_tier3_text",
    "amb_tier3_threshold",
    "amb_tier3_waitlist_text",
    "amb_tier4_next_label",
    "amb_tier4_quota",
    "amb_tier4_quota_on",
    "amb_tier4_text",
    "amb_tier4_threshold",
    "amb_tier4_waitlist_text",
    "amb_tier5_next_label",
    "amb_tier5_quota",
    "amb_tier5_quota_on",
    "amb_tier5_text",
    "amb_tier5_threshold",
    "amb_tier5_waitlist_text",
    "amb_tiers_count",
    "amb_tiers_require_approved",
    "amb_wave_place_text",
    "ambassador_block_header_text",
    "ambassador_leave_button_text",
    "ambassador_leave_confirm_no_button_text",
    "ambassador_leave_confirm_text",
    "ambassador_leave_confirm_yes_button_text",
    "ambassador_leave_done_text",
    "ambassador_path_label_content",
    "ambassador_path_label_invite",
    "ambassador_path_label_none",
    "ambassador_path_prompt_text",
    "ambassador_referral_coins",
    "approve_text",
    "approve_text__auto",
    "approve_text__party",
    "ask_question_no_recipients_text",
    "ask_question_send_failed_text",
    "ask_question_sent_text",
    "ask_question_text_only_text",
    "balance_back_button_text",
    "balance_history_button_text",
    "balance_history_empty",
    "balance_history_header_text",
    "balance_history_next_button_text",
    "balance_history_prev_button_text",
    "balance_screen_header",
    "balance_source_manual_label",
    "balance_source_referral_label",
    "balance_source_task_label",
    "balance_top_button_text",
    "chat_bind_reconcile_done_text",
    "chat_bind_reconcile_start_text",
    "chat_rating_burst_gap_seconds",
    "chat_rating_day_cap",
    "chat_rating_day_weight",
    "chat_rating_giving_weight",
    "chat_rating_length_base",
    "chat_rating_length_cap",
    "chat_rating_media_score",
    "chat_rating_mode",
    "chat_rating_post_cumulative",
    "chat_rating_post_enabled",
    "chat_rating_post_footer",
    "chat_rating_post_time",
    "chat_rating_post_title_formula",
    "chat_rating_post_title_rules",
    "chat_rating_post_top",
    "chat_rating_post_total_title",
    "chat_rating_post_weekday",
    "chat_rating_reaction_cap",
    "chat_rating_reaction_weight",
    "chat_rating_reply_cap",
    "chat_rating_reply_weight",
    "chat_rating_sticker_score",
    "chat_rules_checkin_max",
    "chat_rules_checkin_points",
    "chat_rules_comment_points",
    "chat_rules_currency",
    "chat_rules_post_min_chars",
    "chat_rules_referral_points",
    "chat_rules_social_max",
    "chat_rules_social_points",
    "chat_rules_social_tasks",
    "chat_rules_valuable_min_chars",
    "chat_rules_valuable_points",
    "checkin_message_text",
    "checkin_not_arrived_cant_button_text",
    "checkin_not_arrived_coming_button_text",
    "checkin_not_arrived_here_button_text",
    "checkin_not_arrived_text",
    "checkin_qr_broadcast_enabled",
    "checkin_qr_broadcast_text",
    "checkin_qr_broadcast_time",
    "checkin_qr_morning_catchup_until",
    "checkin_qr_morning_repeat_time",
    "checkin_qr_morning_text",
    "checkin_undo_changed_text",
    "checkin_undo_failed_text",
    "checkin_undo_refused_text",
    "checkin_volunteer_guide_broadcast_enabled",
    "checkin_volunteer_guide_broadcast_time",
    "city_options",
    "city_reg_all_closed_text",
    "city_reg_close_date",
    "city_reg_closed_text",
    "city_tz_offset",
    "coins_manual_amount_presets",
    "coins_manual_notify_text",
    "consent_broadcast_list",
    "consent_button_text",
    "consent_enabled",
    "consent_list",
    "consent_recollect_enabled",
    "consent_recollect_text",
    "consent_version",
    "contact_person",
    "contact_tg",
    "contact_vk",
    "contacts_groups_label_text",
    "contacts_person_label_text",
    "daily_digest_enabled",
    "dashboard_block_ambassadors",
    "dashboard_block_case_optin",
    "dashboard_block_courses",
    "dashboard_block_delegations",
    "dashboard_block_dropout",
    "dashboard_block_dynamics",
    "dashboard_block_funnel",
    "dashboard_block_game",
    "dashboard_block_it3plus",
    "dashboard_block_months",
    "dashboard_block_polls",
    "dashboard_block_referrals",
    "dashboard_block_study_fields",
    "dashboard_block_universities",
    "delegate_chat_link",
    "delegation_close_date",
    "delegation_welcome_existing_text",
    "delegation_welcome_text",
    "department_options",
    "edit_granted_notify_text",
    "edu_conditional",
    "edu_studying_statuses",
    "education_status_options",
    "english_level_options",
    "event_date",
    "event_place_address",
    "event_place_name",
    "event_time",
    "experience_options",
    "faq_ask_button_text",
    "faq_back_button_text",
    "faq_empty_text",
    "faq_intro_text",
    "faq_question_gone_text",
    "faq_question_not_found_text",
    "formats_options",
    "forum_date",
    "forum_day_menu_enabled",
    "forum_day_menu_start_time",
    "forum_day_report_enabled",
    "forum_day_report_time",
    "forum_end_time",
    "forum_noshow_poll_enabled",
    "forum_noshow_poll_option_changed_mind_text",
    "forum_noshow_poll_option_far_text",
    "forum_noshow_poll_option_forgot_text",
    "forum_noshow_poll_option_other_text",
    "forum_noshow_poll_option_study_work_text",
    "forum_noshow_poll_question_text",
    "forum_noshow_poll_time",
    "forum_stats_card_caption_text",
    "forum_stats_card_enabled",
    "forum_time",
    "forum_timezone",
    "forum_welcome_enabled",
    "forum_welcome_text",
    "full_approval",
    "game_back_button_text",
    "game_category_label_hard",
    "game_category_label_light",
    "game_category_label_medium",
    "game_category_label_referral",
    "game_category_label_special",
    "game_late_penalty_percent",
    "game_proof_already_empty_text",
    "game_proof_collected_template",
    "game_proof_done_button",
    "game_proof_done_hint",
    "game_proof_empty_hint",
    "game_proof_overflow_text",
    "game_proof_prompt_any",
    "game_proof_prompt_link",
    "game_proof_prompt_pdf",
    "game_proof_prompt_photo",
    "game_proof_prompt_text",
    "game_proof_remove_last_button",
    "game_proof_type_label_link",
    "game_proof_type_label_pdf",
    "game_proof_type_label_photo",
    "game_proof_type_label_text",
    "game_proof_type_unspecified_text",
    "game_proof_unrecognized_text",
    "game_resubmit_limit",
    "game_submit_accepted_text",
    "game_submit_already_text",
    "game_submit_button_text",
    "game_submit_cancelled_text",
    "game_submit_deadline_passed_text",
    "game_submit_digest_minutes",
    "game_submit_limit_text",
    "game_submit_notify_mode",
    "game_submit_race_text",
    "game_task_archived_submit_text",
    "game_task_archived_text",
    "game_task_detail_status_label",
    "game_task_gone_text",
    "game_task_invalid_text",
    "game_task_list_empty",
    "game_task_list_page_label",
    "game_task_no_deadline_text",
    "game_task_not_found_text",
    "game_task_not_visible_text",
    "game_task_other_city_text",
    "game_task_overdue_hint_text",
    "game_task_penalty_hint_text",
    "game_task_photo_prompt",
    "game_task_preview_intro",
    "game_task_title_prompt",
    "game_wizard_preview_title",
    "game_wizard_publish_btn",
    "goal_options",
    "housing_options",
    "info_address_label_text",
    "info_choose_text",
    "info_date_label_text",
    "info_date_lead_text",
    "info_date_pending_text",
    "info_pending_text",
    "info_place_label_text",
    "info_place_pending_text",
    "info_screen_title_text",
    "info_time_label_text",
    "info_venue_title_text",
    "interview_booked_text",
    "interview_closed_text",
    "interview_full_text",
    "interview_moved_text",
    "interview_reschedule_spent_text",
    "leaderboard_empty_text",
    "leaderboard_header_text",
    "leaderboard_rank_line_text",
    "local_committee_options",
    "lost_found_enabled",
    "menu_checkin_qr",
    "menu_checkin_qr_label",
    "menu_coins",
    "menu_coins_label",
    "menu_contacts",
    "menu_contacts_label",
    "menu_edit_anketa",
    "menu_edit_anketa_label",
    "menu_faq",
    "menu_faq_label",
    "menu_game_tasks",
    "menu_game_tasks_label",
    "menu_important",
    "menu_important_label",
    "menu_info",
    "menu_info_label",
    "menu_invites",
    "menu_invites_label",
    "menu_lang",
    "menu_lang_label",
    "menu_miniapp",
    "menu_miniapp_label",
    "menu_payment_label",
    "menu_program",
    "menu_program_label",
    "menu_question",
    "menu_question_label",
    "menu_quiz",
    "menu_referral",
    "menu_referral_label",
    "menu_session_enroll",
    "menu_sos",
    "menu_sos_label",
    "menu_speakers",
    "menu_speakers_label",
    "miniapp_applications_filter_all",
    "miniapp_applications_filter_changed",
    "miniapp_applications_filter_flagged",
    "miniapp_applications_filter_full",
    "miniapp_applications_filter_party",
    "miniapp_applications_filter_short",
    "miniapp_empty_applications",
    "miniapp_empty_applications_filtered",
    "miniapp_empty_applications_skipped",
    "miniapp_form_ambassador_copied_toast_text",
    "miniapp_form_ambassador_copy_button_text",
    "miniapp_form_ambassador_cta_text",
    "miniapp_form_ambassador_later_text",
    "miniapp_form_ambassador_link_heading_text",
    "miniapp_form_ambassador_link_note_text",
    "miniapp_form_ambassador_offer_body_text",
    "miniapp_form_ambassador_offer_heading_text",
    "miniapp_form_complete_home_cta_text",
    "miniapp_hub_balance_eyebrow",
    "miniapp_hub_balance_unit",
    "miniapp_hub_countdown_date",
    "miniapp_hub_days_fact_text",
    "miniapp_hub_next_eyebrow",
    "miniapp_hub_pending_body_text",
    "miniapp_hub_pending_days",
    "miniapp_hub_pending_heading_text",
    "miniapp_hub_referral_invites_text",
    "miniapp_hub_referral_label_text",
    "miniapp_hub_rejected_body_text",
    "miniapp_hub_rejected_cta_text",
    "miniapp_hub_rejected_heading_text",
    "miniapp_hub_rejected_reason_text",
    "miniapp_hub_sections_eyebrow",
    "miniapp_hub_tasks_fact_text",
    "miniapp_leaderboard_plate_eyebrow",
    "miniapp_leaderboard_plate_unit",
    "miniapp_profile_approved_text",
    "miniapp_profile_contacts_eyebrow",
    "miniapp_profile_edited_text",
    "miniapp_profile_form_eyebrow",
    "miniapp_profile_form_progress_text",
    "miniapp_profile_greeting_fallback_text",
    "miniapp_profile_privacy_note",
    "miniapp_profile_submitted_text",
    "miniapp_task_deadline_left_text",
    "miniapp_task_proof_eyebrow",
    "miniapp_task_proof_note",
    "miniapp_task_review_note",
    "miniapp_task_todo_eyebrow",
    "miniapp_tasks_plate_eyebrow",
    "nudge_after_minutes",
    "nudge_enabled",
    "nudge_remaining_fallback_text",
    "nudge_text",
    "onsite_approve_button_text",
    "onsite_approve_confirm_text",
    "onsite_approved_scanner_text",
    "onsite_link_error_text",
    "onsite_move_confirm_text",
    "onsite_override_button_text",
    "onsite_override_confirm_text",
    "onsite_pending_title_text",
    "onsite_reg_already_approved_text",
    "onsite_reg_bad_name_text",
    "onsite_reg_bad_phone_text",
    "onsite_reg_closed_text",
    "onsite_reg_done_text",
    "onsite_reg_enabled",
    "onsite_reg_existing_text",
    "onsite_reg_foreign_contact_text",
    "onsite_reg_intro_text",
    "onsite_reg_name_prompt_text",
    "onsite_reg_phone_prompt_text",
    "onsite_reg_rate_limited_text",
    "onsite_reg_university_prompt_text",
    "onsite_reg_university_too_long_text",
    "onsite_register_button_text",
    "onsite_register_hint_text",
    "onsite_remove_button_text",
    "onsite_remove_confirm_text",
    "onsite_remove_refused_text",
    "onsite_wrong_city_text",
    "party_approval",
    "party_track_full_label_text",
    "party_track_noovernight_label_text",
    "party_track_overnight_label_text",
    "payment_deadline",
    "payment_deadline_label_text",
    "payment_details_template_text",
    "payment_enabled",
    "payment_option_gone_text",
    "payment_option_invalid_text",
    "payment_option_picker_header_text",
    "payment_option_wrong_track_text",
    "payment_options",
    "payment_overdue_text",
    "payment_pay_later_button_text",
    "payment_pay_later_menu_hint_text",
    "payment_pay_later_text",
    "payment_penalties_label_text",
    "payment_receipt_received_text",
    "payment_reminder_first_days",
    "payment_reminder_second_days",
    "payment_reminder_text",
    "payment_reminders_enabled",
    "payment_requisites",
    "payment_requisites_by_lc",
    "payment_requisites_label_text",
    "penalty_schedule",
    "pending_gate_text",
    "pending_notify_mode",
    "position_options",
    "preselect_fail_text",
    "preselect_link",
    "preselect_no_username_text",
    "program_miniapp_view",
    "quiet_hours_enabled",
    "quiet_hours_end",
    "quiet_hours_start",
    "quiz_choose_sessions_button",
    "quiz_disabled_text",
    "quiz_menu_label",
    "quiz_my_result_button",
    "quiz_no_level_label",
    "quiz_no_result_text",
    "quiz_not_approved_text",
    "quiz_points_max",
    "quiz_question_header",
    "quiz_restarted_text",
    "quiz_result_header",
    "quiz_result_line",
    "quiz_resume_text",
    "quiz_retake_button",
    "quiz_start_button",
    "readiness_options",
    "recall_generic_prompt_text",
    "referral_link_prompt_text",
    "referral_list_empty_text",
    "referral_list_header_text",
    "reg_case_optin_description_text",
    "reg_complete_text",
    "reg_composite_chat_check_heading_text",
    "reg_composite_chat_confirm_button_text",
    "reg_composite_chat_fix_button_text",
    "reg_composite_edu_done_hint_text",
    "reg_composite_edu_subtitle_text",
    "reg_composite_edu_toggle_off_hint",
    "reg_composite_edu_toggle_off_label",
    "reg_composite_edu_toggle_on_hint",
    "reg_composite_edu_toggle_on_label",
    "reg_composite_toggle_note_text",
    "reg_edit_closed_text",
    "reg_edit_policy",
    "reg_form_back_cta_text",
    "reg_form_cancel_changes_confirm_text",
    "reg_form_cancel_changes_text",
    "reg_form_chips",
    "reg_form_chips_hint_text",
    "reg_form_chips_label_text",
    "reg_form_closed_text",
    "reg_form_complete_body_text",
    "reg_form_complete_heading_text",
    "reg_form_conflict_text",
    "reg_form_consent_required_text",
    "reg_form_continue_in_chat_text",
    "reg_form_cta_text",
    "reg_form_draft_saved_text",
    "reg_form_edit_submit_cta_text",
    "reg_form_edited_heading_text",
    "reg_form_edited_pending_heading_text",
    "reg_form_edu_card",
    "reg_form_edu_card_hint_text",
    "reg_form_edu_card_label_text",
    "reg_form_haptics",
    "reg_form_haptics_hint_text",
    "reg_form_haptics_label_text",
    "reg_form_header_settings",
    "reg_form_header_settings_hint_text",
    "reg_form_header_settings_label_text",
    "reg_form_held_by_bot_text",
    "reg_form_limit_counter",
    "reg_form_limit_counter_hint_text",
    "reg_form_limit_counter_label_text",
    "reg_form_lookup_search",
    "reg_form_lookup_search_hint_text",
    "reg_form_lookup_search_label_text",
    "reg_form_manager_degrade_note_text",
    "reg_form_manager_included_eyebrow_text",
    "reg_form_manager_preview_button_text",
    "reg_form_manager_subtitle_text",
    "reg_form_manager_title_text",
    "reg_form_more_questions_text",
    "reg_form_multi_pick_min_text",
    "reg_form_next_cta_text",
    "reg_form_no_draft_text",
    "reg_form_not_set_text",
    "reg_form_optional_badge_text",
    "reg_form_prior_answer_badge_text",
    "reg_form_profile_edit_cta_text",
    "reg_form_progress_text",
    "reg_form_questions_eyebrow",
    "reg_form_rejected_banner_text",
    "reg_form_repeatable",
    "reg_form_repeatable_hint_text",
    "reg_form_repeatable_label_text",
    "reg_form_resubmit_heading_text",
    "reg_form_resume_file_missing_text",
    "reg_form_resume_fork_code_error_text",
    "reg_form_resume_no_chat_text",
    "reg_form_resume_other_way_text",
    "reg_form_resume_text_button_text",
    "reg_form_resume_text_only_text",
    "reg_form_resume_too_large_text",
    "reg_form_resume_upload_button_text",
    "reg_form_resume_upload_error_text",
    "reg_form_resume_wrong_type_text",
    "reg_form_selection_visible_note_text",
    "reg_form_share_contact_text",
    "reg_form_skip_button_text",
    "reg_form_skip_cta_text",
    "reg_form_status_screen",
    "reg_form_status_screen_hint_text",
    "reg_form_status_screen_label_text",
    "reg_form_submit_cta_text",
    "reg_form_takeover_cta_text",
    "reg_form_updated_in_chat_badge_text",
    "reg_form_v2_master_hint_text",
    "reg_form_v2_master_label_text",
    "reg_header_settings_haptics_label_text",
    "reg_header_settings_haptics_off_text",
    "reg_header_settings_haptics_on_text",
    "reg_header_settings_lang_label_text",
    "reg_header_settings_scope_note_text",
    "reg_header_settings_theme_auto_text",
    "reg_header_settings_theme_dark_text",
    "reg_header_settings_theme_label_text",
    "reg_header_settings_theme_light_text",
    "reg_link_recognized_text",
    "reg_link_resume_hint_text",
    "reg_lookup_hint_default_text",
    "reg_lookup_normalized_note_text",
    "reg_mini_portfolio_skip_label",
    "reg_multi_limit_counter_text",
    "reg_multi_limit_error_text",
    "reg_multi_limit_hint_max_text",
    "reg_multi_limit_hint_mid_text",
    "reg_multi_limit_hint_text",
    "reg_multi_limit_hint_zero_text",
    "reg_multi_min_hint_text",
    "reg_multi_min_max_hint_text",
    "reg_nudge_app_button_text",
    "reg_offer_ref_link",
    "reg_option_hint__alumni_status__aiesecer",
    "reg_option_hint__alumni_status__alumni",
    "reg_option_hint__alumni_status__neither",
    "reg_phone_share_button_text",
    "reg_phone_share_hint_text",
    "reg_prompt_activity_break",
    "reg_prompt_activity_chat",
    "reg_prompt_activity_count",
    "reg_prompt_activity_forums",
    "reg_prompt_activity_org",
    "reg_prompt_age",
    "reg_prompt_aiesec_role",
    "reg_prompt_allergies",
    "reg_prompt_alumni_status",
    "reg_prompt_ambassador",
    "reg_prompt_arrival",
    "reg_prompt_arrival_date",
    "reg_prompt_attendance_format",
    "reg_prompt_bed_partner",
    "reg_prompt_bed_sharing",
    "reg_prompt_birth_date",
    "reg_prompt_case_optin",
    "reg_prompt_cc_shop",
    "reg_prompt_city",
    "reg_prompt_comments",
    "reg_prompt_course",
    "reg_prompt_department",
    "reg_prompt_education_status",
    "reg_prompt_email",
    "reg_prompt_english_level",
    "reg_prompt_exp_content",
    "reg_prompt_exp_organizers",
    "reg_prompt_expectations",
    "reg_prompt_experience",
    "reg_prompt_food_pref",
    "reg_prompt_formats",
    "reg_prompt_full_name",
    "reg_prompt_goal",
    "reg_prompt_housing",
    "reg_prompt_informal_day",
    "reg_prompt_local_committee",
    "reg_prompt_mini_direction",
    "reg_prompt_mini_portfolio",
    "reg_prompt_mini_projects",
    "reg_prompt_missing_skills",
    "reg_prompt_needs_certificate",
    "reg_prompt_payment_plan_date",
    "reg_prompt_phone",
    "reg_prompt_position",
    "reg_prompt_readiness",
    "reg_prompt_resume",
    "reg_prompt_resume_link",
    "reg_prompt_source",
    "reg_prompt_specialty",
    "reg_prompt_stack",
    "reg_prompt_study_field",
    "reg_prompt_transport",
    "reg_prompt_university",
    "reg_prompt_vk",
    "reg_prompt_volunteer",
    "reg_prompt_work_sphere",
    "reg_prompt_work_status",
    "reg_q_activity_break",
    "reg_q_activity_chat",
    "reg_q_activity_count",
    "reg_q_activity_forums",
    "reg_q_activity_org",
    "reg_q_age",
    "reg_q_aiesec_role",
    "reg_q_allergies",
    "reg_q_alumni_status",
    "reg_q_ambassador",
    "reg_q_arrival",
    "reg_q_arrival_date",
    "reg_q_attendance",
    "reg_q_bed_partner",
    "reg_q_bed_sharing",
    "reg_q_birth_date",
    "reg_q_case_optin",
    "reg_q_cc_shop",
    "reg_q_certificate",
    "reg_q_city",
    "reg_q_comments",
    "reg_q_course",
    "reg_q_department",
    "reg_q_education",
    "reg_q_email",
    "reg_q_english",
    "reg_q_exp_content",
    "reg_q_exp_organizers",
    "reg_q_expectations",
    "reg_q_experience",
    "reg_q_food",
    "reg_q_formats",
    "reg_q_goal",
    "reg_q_housing",
    "reg_q_informal_day",
    "reg_q_lc",
    "reg_q_mini_direction",
    "reg_q_mini_portfolio",
    "reg_q_mini_projects",
    "reg_q_payment_date",
    "reg_q_phone",
    "reg_q_position",
    "reg_q_readiness",
    "reg_q_resume",
    "reg_q_resume_link",
    "reg_q_skills",
    "reg_q_source",
    "reg_q_specialty",
    "reg_q_stack",
    "reg_q_study_field",
    "reg_q_transport",
    "reg_q_university",
    "reg_q_vk",
    "reg_q_volunteer",
    "reg_q_work",
    "reg_q_work_sphere",
    "reg_repeatable_add_button_text",
    "reg_repeatable_chat_parity_note_text",
    "reg_repeatable_edit_action_text",
    "reg_repeatable_item_label_text",
    "reg_reset_notify_text",
    "reg_resubmit_after_reject",
    "reg_resubmit_closed_text",
    "reg_resume_continue_label",
    "reg_resume_fork_file_label",
    "reg_resume_fork_link_label",
    "reg_resume_fork_none_label",
    "reg_resume_fork_pick_hint_text",
    "reg_resume_fork_text_invalid_text",
    "reg_resume_fork_text_label",
    "reg_resume_link_other_hint_text",
    "reg_resume_link_whitelist_hint_text",
    "reg_resume_mini_only_notice_text",
    "reg_resume_mode",
    "reg_resume_restart_confirm_text",
    "reg_resume_restart_label",
    "reg_resume_review_label",
    "reg_review_eyebrow_text",
    "reg_review_fill_action_text",
    "reg_review_group_about_text",
    "reg_review_group_event_text",
    "reg_review_group_study_text",
    "reg_review_skipped_prefix_text",
    "reg_review_submit_button_text",
    "reg_review_summary_text",
    "reg_review_title_text",
    "reg_scoring_enabled",
    "reg_skip_source_for_referred",
    "reg_status_approved_badge_text",
    "reg_status_approved_body_text",
    "reg_status_approved_step1_body_text",
    "reg_status_approved_step1_title_text",
    "reg_status_approved_step2_body_text",
    "reg_status_approved_step2_title_text",
    "reg_status_approved_step3_body_text",
    "reg_status_approved_step3_title_text",
    "reg_status_approved_title_text",
    "reg_status_edit_button_text",
    "reg_status_fix_eyebrow_text",
    "reg_status_next_eyebrow_text",
    "reg_status_pay_button_text",
    "reg_status_payment_due_label_text",
    "reg_status_payment_reminder_note_text",
    "reg_status_reason_eyebrow_text",
    "reg_status_rejected_badge_text",
    "reg_status_rejected_body_text",
    "reg_status_rejected_title_text",
    "reg_status_resubmit_button_text",
    "reg_status_review_badge_text",
    "reg_status_review_body_text",
    "reg_status_review_step1_body_text",
    "reg_status_review_step1_title_text",
    "reg_status_review_step2_body_text",
    "reg_status_review_step2_title_text",
    "reg_status_review_step3_body_text",
    "reg_status_review_step3_title_text",
    "reg_status_review_title_text",
    "reg_status_saved_answers_label_text",
    "reg_status_tile_approved_text",
    "reg_status_tile_rejected_text",
    "reg_status_tile_review_text",
    "reg_submit_digest_max_minutes",
    "reg_submit_digest_minutes",
    "amb_interest_label", "amb_interest_visible",
    "reg_channel_enabled", "reg_channel_label", "reg_channel_url",
    "reg_submit_notify_format",
    "reg_submit_notify_mode",
    "regional_noshow_accept_button_text",
    "regional_noshow_already_answered_text",
    "regional_noshow_confirm_question_text",
    "regional_noshow_done_text",
    "regional_noshow_failed_text",
    "regional_noshow_move_status",
    "regional_noshow_no_user_text",
    "regional_noshow_offer_enabled",
    "regional_noshow_offer_text",
    "regional_noshow_offer_time",
    "regional_noshow_rereview_text",
    "regional_noshow_target_city",
    "regional_noshow_unavailable_text",
    "regional_noshow_wrong_city_text",
    "registration_mode",
    "reject_rules_enabled",
    "reject_rules_return_text",
    "reject_text",
    "reserve_invite_text",
    "resubmit_granted_notify_text",
    "revert_pending_notify_text",
    "score_course_from",
    "score_experience_counts",
    "score_it_fields",
    "score_readiness_counts",
    "score_senior_statuses",
    "score_stack_from",
    "season_recap_dismissed",
    "session_enroll_back_button",
    "session_enroll_change_button",
    "session_enroll_clear_button",
    "session_enroll_closed_label",
    "session_enroll_common_button",
    "session_enroll_common_label",
    "session_enroll_common_note",
    "session_enroll_common_optional",
    "session_enroll_confirm_button",
    "session_enroll_confirmed_text",
    "session_enroll_deadline",
    "session_enroll_disabled_text",
    "session_enroll_enabled",
    "session_enroll_err_closed",
    "session_enroll_err_deadline",
    "session_enroll_err_full",
    "session_enroll_full_label",
    "session_enroll_intro_text",
    "session_enroll_menu_label",
    "session_enroll_mix_button",
    "session_enroll_next_button",
    "session_enroll_no_sessions_text",
    "session_enroll_not_approved_text",
    "session_enroll_quiz_offer",
    "session_enroll_quiz_offer_go_button",
    "session_enroll_quiz_offer_skip_button",
    "session_enroll_quiz_offer_text",
    "session_enroll_replace_no",
    "session_enroll_replace_question",
    "session_enroll_replace_yes",
    "session_enroll_scan_book_button",
    "session_enroll_scan_done_text",
    "session_enroll_scan_error_text",
    "session_enroll_scan_none_text",
    "session_enroll_scan_other_text",
    "session_enroll_scan_rebook_button",
    "session_enroll_schedule_empty",
    "session_enroll_schedule_title",
    "session_enroll_session_line",
    "session_enroll_slot_text",
    "session_enroll_unavailable_text",
    "session_feedback_delay_minutes",
    "session_feedback_enabled",
    "session_feedback_prompt_text",
    "session_morning_enabled",
    "session_morning_head",
    "session_morning_overview_head",
    "session_morning_time",
    "session_remind_audience",
    "session_remind_enabled",
    "session_remind_minutes",
    "session_remind_text",
    "setup_wizard_dismissed",
    "shop_cancel_confirm_button_text",
    "shop_cancel_confirm_text",
    "shop_cancel_keep_button_text",
    "shop_cancelled_by_staff_notify_text",
    "shop_cancelled_text",
    "shop_hours_text",
    "shop_issued_notify_text",
    "shop_my_reservations_button_text",
    "shop_my_reservations_empty_text",
    "shop_my_reservations_header_text",
    "shop_photo_caption_text",
    "shop_photos_button_text",
    "shop_photos_failed_text",
    "shop_reservation_cancel_button_text",
    "shop_reservation_gone_text",
    "shop_reservation_qr_button_text",
    "shop_reservation_qr_footer_text",
    "shop_reserve_hint_text",
    "shop_reserved_text",
    "shop_take_button_text",
    "shop_take_confirm_button_text",
    "shop_take_confirm_text",
    "short_approval",
    "sos_active_days",
    "sos_claimed_escalation_text",
    "sos_claimed_remind_minutes",
    "sos_claimed_remind_text",
    "sos_collecting_timeout_minutes",
    "sos_delivery_failed_text",
    "sos_escalation_minutes",
    "sos_fallback_contact_text",
    "sos_reopen_window_minutes",
    "sos_sent_text",
    "source_options",
    "stack_options",
    "start_returning_cta_text",
    "start_text",
    "start_text_registered",
    "study_field_options",
    "transport_options",
    "university_options",
    "volunteer_invite_enabled",
    "volunteer_invite_link_expired_text",
    "waitlist_heading_text",
    "wave_deadline_reminder_hours",
    "wave_deadline_reminder_text",
    "wave_end_manager_text",
    "wave_ended_note_text",
    "wave_prize_places",
    "wave_rating_button_text",
    "wave_rating_closed_text",
    "wave_rating_header_text",
    "wave_rating_not_eligible_text",
    "wave_rating_own_line_text",
    "wave_rating_show_names",
    "wave_results_announce_text",
    "wave_results_prize_text",
    "wave_results_winner_text",
    "wave_start_button_text",
    "miniapp_applications_approve_all_button",
    "miniapp_applications_approve_all_confirm",
    "miniapp_applications_approve_button",
    "miniapp_applications_hide_all",
    "miniapp_applications_history_label",
    "miniapp_applications_next_button",
    "miniapp_applications_reject_button",
    "miniapp_applications_reject_cancel",
    "miniapp_applications_reject_no_reason",
    "miniapp_applications_reject_own_reason",
    "miniapp_applications_restart_button",
    "miniapp_applications_resume_none",
    "miniapp_applications_resume_open",
    "miniapp_applications_resume_open_link",
    "miniapp_applications_show_all",
    "miniapp_applications_undo_button",
    "miniapp_applications_undo_too_late",
    "miniapp_applications_undone_toast",
    "miniapp_coins_ops_count_text",
    "miniapp_empty_admin_tasks",
    "miniapp_empty_admin_tasks_archived",
    "miniapp_empty_review",
    "miniapp_empty_review_skipped",
    "miniapp_load_error_text",
    "miniapp_network_error_text",
    "miniapp_onboarding_cta",
    "miniapp_onboarding_hero",
    "miniapp_onboarding_steps",
    "miniapp_onboarding_steps_title",
    "miniapp_onboarding_text",
    "miniapp_retry_button",
    "miniapp_settings_batch_bar_text",
    "miniapp_settings_batch_discard_text",
    "miniapp_settings_city_default_badge_text",
    "miniapp_settings_city_override_count_text",
    "miniapp_settings_city_override_list_text",
    "miniapp_settings_city_own_badge_text",
    "miniapp_settings_dangerous_saved_toast_text",
    "miniapp_settings_diff_confirm_cta_text",
    "miniapp_settings_diff_confirm_dangerous_cta_text",
    "miniapp_settings_diff_heading_text",
    "miniapp_settings_diff_was_label_text",
    "miniapp_settings_diff_will_label_text",
    "miniapp_settings_error_toast_text",
    "miniapp_settings_group_count_text",
    "miniapp_settings_load_error_text",
    "miniapp_settings_loading_text",
    "miniapp_settings_preview_button_text",
    "miniapp_settings_preview_heading_text",
    "miniapp_settings_reg_matrix_full_label_text",
    "miniapp_settings_reg_matrix_party_label_text",
    "miniapp_settings_reg_matrix_short_label_text",
    "miniapp_settings_reset_city_label_text",
    "miniapp_settings_reset_default_confirm_text",
    "miniapp_settings_reset_default_label_text",
    "miniapp_settings_saved_toast_text",
    "miniapp_settings_search_count_text",
    "miniapp_settings_search_empty_body_text",
    "miniapp_settings_search_empty_heading_text",
    "miniapp_settings_search_placeholder_text",
    "miniapp_settings_search_suggest_text",
    "miniapp_settings_sheets_needs_confirm_text",
    "miniapp_settings_stale_badge_text",
    "miniapp_settings_stale_current_value_text",
    "miniapp_settings_stale_keep_label_text",
    "miniapp_settings_stale_overwrite_label_text",
    "miniapp_settings_theme_preview_eyebrow_text",
    "miniapp_settings_theme_preview_heading_text",
    "miniapp_settings_theme_preview_sub_text",
    "miniapp_settings_upload_413_text",
    "miniapp_settings_upload_offline_text",
    "miniapp_settings_upload_wrong_type_text",
    "miniapp_settings_value_default_text",
    "miniapp_settings_value_not_set_text",
    "miniapp_settings_value_set_text",
    "miniapp_shop_balance_text",
    "miniapp_shop_cancel_button_text",
    "miniapp_shop_cancel_text",
    "miniapp_shop_cancel_yes_text",
    "miniapp_shop_closed_text",
    "miniapp_shop_code_text",
    "miniapp_shop_empty_text",
    "miniapp_shop_keep_text",
    "miniapp_shop_limit_text",
    "miniapp_shop_my_title_text",
    "miniapp_shop_price_text",
    "miniapp_shop_qr_button_text",
    "miniapp_shop_reserve_off_text",
    "miniapp_shop_reserved_text",
    "miniapp_shop_short_text",
    "miniapp_shop_sold_out_text",
    "miniapp_shop_stock_text",
    "miniapp_shop_take_button_text",
    "miniapp_shop_take_yes_text",
    "miniapp_submit_approved_text",
    "miniapp_submit_limit_text",
    "miniapp_submit_pending_text",
    "miniapp_tile_dashboard_label",
    "miniapp_upload_caption_delegate",
    "miniapp_upload_caption_staff",
    "miniapp_upload_cover_not_image_text",
    "miniapp_upload_failed_text",
    "miniapp_upload_too_large_text",
    "wave_start_message_text",
}

def test_per_city_key_set_matches_first_wave_literal():
    actual = {k for k, v in s.SETTINGS_SCHEMA.items() if v.get("per_city")}
    missing = sorted(actual - EXPECTED_PER_CITY_KEYS)
    extra = sorted(EXPECTED_PER_CITY_KEYS - actual)
    assert not missing and not extra, f"лишние per_city: {missing}; пропали: {extra}"


def test_approve_track_texts_are_per_city():
    assert s.SETTINGS_SCHEMA["approve_text__party"].get("per_city") is True
    assert s.SETTINGS_SCHEMA["approve_text__auto"].get("per_city") is True


def test_no_per_city_key_is_photo_or_file_type():
    for key, entry in s.SETTINGS_SCHEMA.items():
        if entry.get("per_city"):
            assert entry["type"] not in ("photo", "file"), key


# ── Task 2: menu_* как enum-записи реестра (group "menu") ──────────────────────────

def test_menu_keys_match_menu_buttons_literal():
    from keyboards.builders import MENU_BUTTONS

    menu_button_keys = {k for k, _ in MENU_BUTTONS}
    registry_menu_keys = {k for k, v in s.SETTINGS_SCHEMA.items() if v["group"] == "menu"}
    assert menu_button_keys == registry_menu_keys


# Phase 27 (27-04, LANG-01): единственное отступление от конвенции menu_* default "on" —
# `menu_lang` рождается выключенной, менеджер включает её сам ПОСЛЕ модуля перевода
# (обоснование — комментарий у ключа в domain/settings/schema.py). Explicit override, а не смена
# самого инварианта: любой ДРУГОЙ будущий menu_* ключ по-прежнему обязан быть default "on".
_MENU_DEFAULT_OVERRIDES = {"menu_lang": "off"}


def test_menu_keys_are_enum_on_off_default_on_per_city():
    from keyboards.builders import MENU_BUTTONS

    for key, label in MENU_BUTTONS:
        entry = s.SETTINGS_SCHEMA[key]
        assert entry["type"] == "enum", key
        assert entry["options"] == ["on", "off"], key
        assert entry["default"] == _MENU_DEFAULT_OVERRIDES.get(key, "on"), key
        assert entry["group"] == "menu", key
        assert entry.get("per_city") is True, key
        assert entry["label"] == label, key
        assert entry["prompt"] is None, key


def test_menu_parse_equivalence_with_live_idiom():
    """`_parse_setting("menu_info", raw)` for the "should the button show" decision must
    agree with today's live idiom `val is None or val == "on"`, for every raw value the
    toggle handler actually ever writes (None/"on"/"off") plus an unrecognized value
    ("junk" — never written, but must still hide the button like today)."""
    # Literal assertions from CONTEXT/plan behavior: None and "" (both falsy) resolve to
    # the registry default "on" via the enum branch's `raw if raw else default` (D-15,
    # the SAME "falsy -> default" contract every other enum key already uses). "" is not a
    # raw value the toggle handler ever writes (it only ever writes "on"/"off"/leaves the
    # row absent), so this is a documented, unreachable-in-practice widening of the old
    # idiom, not a live behavior change.
    assert s._parse_setting("menu_info", None) == "on"
    assert s._parse_setting("menu_info", "") == "on"
    assert s._parse_setting("menu_info", "off") == "off"
    assert s._parse_setting("menu_info", "junk") == "junk"

    def live_idiom_shows_button(val):
        return val is None or val == "on"

    # Equivalence table over every REACHABLE raw value (None/"on"/"off") plus "junk" (an
    # unrecognized value, which must still resolve to "hidden" under both the old raw
    # idiom and the registry).
    for raw in (None, "on", "off", "junk"):
        resolved_shows_button = s._parse_setting("menu_info", raw) == "on"
        assert resolved_shows_button == live_idiom_shows_button(raw), raw


def test_menu_keys_not_in_reg_defaults():
    from handlers.reg.reg_schema import REG_DEFAULTS
    from keyboards.builders import MENU_BUTTONS

    assert not (set(REG_DEFAULTS) & {k for k, _ in MENU_BUTTONS})


# ── Task 3: резолвер cities.get_setting_for_city / get_setting_typed_for_city ──────

def _db_ready(tmp_path, name):
    """Свежая база. `event_city_enabled` НЕ выставляется, если явно не сказано иначе —
    так тест ловит и случайное изменение дефолта тумблера."""
    config.DB_PATH = str(tmp_path / name)
    fast_init_db()


def test_per_city_key_builder_closed_set():
    code = cities.city_codes()[0]
    assert cities.per_city_key("start_text", code) == f"start_text__city__{code}"
    assert cities.per_city_key("start_text", "zzz-not-a-real-city") is None


def test_is_per_city():
    assert cities.is_per_city("start_text") is True
    assert cities.is_per_city("event_name") is False
    assert cities.is_per_city("нетТакого") is False


def test_get_setting_for_city_calls_cities_module_on_and_normalize_city():
    import inspect

    src = inspect.getsource(cities.get_setting_for_city)
    assert "cities_module_on" in src
    assert "normalize_city" in src


def test_resolver_module_off_is_byte_identical_to_get_setting(tmp_path):
    """Свежая база, event_city_enabled НЕ выставляется вовсе — переопределения для ВСЕХ
    городов записаны, но резолвер обязан вернуть только глобальное значение (T-092-02)."""
    _db_ready(tmp_path, "test_percity_offparity.db")

    async def scenario():
        await db.set_setting("start_text", "Глобальный текст")
        for code in cities.city_codes():
            await db.set_setting(cities.per_city_key("start_text", code), f"Текст для {code}")
        for code in list(cities.city_codes()) + [None, "unknown-code"]:
            resolved = await cities.get_setting_for_city("start_text", code)
            direct = await db.get_setting("start_text")
            assert resolved == direct == "Глобальный текст"

    asyncio.run(scenario())


def test_resolver_non_per_city_key_ignores_override_even_when_module_on(tmp_path):
    _db_ready(tmp_path, "test_percity_nonflagged.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("event_name", "Глобальное название")
        code = cities.city_codes()[0]
        await db.set_setting(f"event_name__city__{code}", "Городское название")
        resolved = await cities.get_setting_for_city("event_name", code)
        assert resolved == "Глобальное название"

    asyncio.run(scenario())


def test_resolver_city_code_none_returns_global(tmp_path):
    _db_ready(tmp_path, "test_percity_none_city.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("start_text", "Глобальный текст")
        resolved = await cities.get_setting_for_city("start_text", None)
        assert resolved == "Глобальный текст"

    asyncio.run(scenario())


def test_missing_city_in_old_records_uses_common_value(tmp_path):
    _db_ready(tmp_path, "empty_city.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        await db.set_setting("start_text", "Общее")
        await db.set_setting(cities.per_city_key("start_text", cities.default_city_code()), "Город")
        for code in (None, "", " ", "*"):
            assert await cities.get_setting_for_city("start_text", code) == "Общее"
            assert await cities.get_setting_typed_for_city("start_text", code) == "Общее"

    asyncio.run(scenario())


def test_resolver_unknown_city_code_normalizes_to_default(tmp_path):
    _db_ready(tmp_path, "test_percity_unknown_city.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        default_code = cities.default_city_code()
        await db.set_setting("start_text", "Глобальный текст")
        await db.set_setting(
            cities.per_city_key("start_text", default_code), "Текст города по умолчанию",
        )
        resolved = await cities.get_setting_for_city("start_text", "totally-unknown-code")
        assert resolved == "Текст города по умолчанию"

    asyncio.run(scenario())


def test_resolver_override_present_returns_override(tmp_path):
    _db_ready(tmp_path, "test_percity_override_present.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        code = cities.city_codes()[0]
        await db.set_setting("start_text", "Глобальный текст")
        await db.set_setting(cities.per_city_key("start_text", code), "Городской текст")
        resolved = await cities.get_setting_for_city("start_text", code)
        assert resolved == "Городской текст"

    asyncio.run(scenario())


def test_resolver_empty_or_deleted_override_falls_back_to_global(tmp_path):
    _db_ready(tmp_path, "test_percity_empty_override.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        code = cities.city_codes()[0]
        await db.set_setting("start_text", "Глобальный текст")
        key = cities.per_city_key("start_text", code)

        await db.set_setting(key, "")
        resolved = await cities.get_setting_for_city("start_text", code)
        assert resolved == "Глобальный текст"

        await db.set_setting(key, "Городской текст")
        resolved = await cities.get_setting_for_city("start_text", code)
        assert resolved == "Городской текст"

        await db.delete_setting(key)
        resolved = await cities.get_setting_for_city("start_text", code)
        assert resolved == "Глобальный текст"

    asyncio.run(scenario())


def test_typed_resolver_registration_mode(tmp_path):
    _db_ready(tmp_path, "test_percity_typed_regmode.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        code = cities.city_codes()[0]
        await db.set_setting(cities.per_city_key("registration_mode", code), "full")
        resolved = await cities.get_setting_typed_for_city("registration_mode", code)
        assert resolved == "full"

        other_code = cities.city_codes()[-1]
        resolved_other = await cities.get_setting_typed_for_city("registration_mode", other_code)
        expected_global = await s.get_setting_typed("registration_mode")
        assert resolved_other == expected_global

    asyncio.run(scenario())


def test_typed_resolver_menu_toggle(tmp_path):
    _db_ready(tmp_path, "test_percity_typed_menu.db")

    async def scenario():
        await db.set_setting("event_city_enabled", "on")
        code = cities.city_codes()[0]
        await db.set_setting(cities.per_city_key("menu_info", code), "off")
        resolved = await cities.get_setting_typed_for_city("menu_info", code)
        assert resolved == "off"

        other_code = cities.city_codes()[-1]
        resolved_other = await cities.get_setting_typed_for_city("menu_info", other_code)
        assert resolved_other == "on"

    asyncio.run(scenario())


def test_city_override_codes(tmp_path):
    _db_ready(tmp_path, "test_percity_override_codes.db")

    async def scenario():
        # Module off -> empty list even with overrides already written.
        first = cities.city_codes()[0]
        await db.set_setting(f"start_text__city__{first}", "Городской текст")
        assert await cities.city_override_codes("start_text") == []

        await db.set_setting("event_city_enabled", "on")
        assert await cities.city_override_codes("start_text") == [first]

        last = cities.city_codes()[-1]
        await db.set_setting(f"start_text__city__{last}", "Другой городской текст")
        result = await cities.city_override_codes("start_text")
        # Order follows CITIES, only non-empty overrides included.
        expected_order = [c for c in cities.city_codes() if c in (first, last)]
        assert result == expected_order

        # Non-per_city key -> always empty.
        assert await cities.city_override_codes("event_name") == []

    asyncio.run(scenario())


def test_other_ready_toggle_and_number_follow_city(tmp_path):
    """Пустое поле города равно общему. Чужой город с пустым полем видит общее.
    Модуль выключен видит общее, даже если городская строка записана."""
    _db_ready(tmp_path, "test_other_ready_city.db")
    toggle = "edu_conditional"
    number = "chat_rating_burst_gap_seconds"
    own, other = cities.city_codes()[0], cities.city_codes()[1]

    async def scenario():
        await db.set_setting(toggle, "off")
        await db.set_setting(number, "90")
        await db.set_setting(cities.per_city_key(toggle, own), "")
        await db.set_setting(cities.per_city_key(number, other), "")
        await db.set_setting("event_city_enabled", "on")
        assert await cities.get_setting_typed_for_city(toggle, own) == "off"
        assert await cities.get_setting_typed_for_city(toggle, other) == "off"
        assert await cities.get_setting_typed_for_city(number, own) == 90
        assert await cities.get_setting_typed_for_city(number, other) == 90
        await db.set_setting(cities.per_city_key(toggle, own), "on")
        await db.set_setting(cities.per_city_key(number, own), "30")
        assert await cities.get_setting_typed_for_city(toggle, own) == "on"
        assert await cities.get_setting_typed_for_city(toggle, other) == "off"
        assert await cities.get_setting_typed_for_city(number, own) == 30
        assert await cities.get_setting_typed_for_city(number, other) == 90
        await db.set_setting("event_city_enabled", "off")
        assert await cities.get_setting_typed_for_city(toggle, own) == "off"
        assert await cities.get_setting_typed_for_city(number, own) == 90

    asyncio.run(scenario())
