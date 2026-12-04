"""The live suite's coverage registry: every live case, what it proves and for which plan.

Each entry names one test in ``tests/live``, the suite (the workstream whose kick-off
it answers), the scope item of that kick-off, the rulings it proves and one line on
what it proves. ``docs/live-integration-coverage.md`` is this registry rendered;
``python -m tests.live.coverage`` writes it again after a change, and
``tests/live/test_coverage_registry.py`` (run by the default suite, no stack needed)
fails when a live test is missing here, an entry names no test, or the document is
out of date.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

DOCUMENT = "docs/live-integration-coverage.md"

#: The suites, by the workstream that wrote them, and what each kick-off covered.
SUITES: dict[str, str] = {
    "rc1": "test/0.3.0-live-e2e: the A18 rc1 checklist (items 0 to 11).",
    "conduit": "test/0.3.0-live-e2e-conduit: connections, credits and conduit (scopes 2 to 6).",
    "live-provider": "test/0.3.0-live-e2e: one live chat through a real service (item 6).",
    "projects-charts": (
        "test/0.3.0-projects-charts-verification: projects, charts, the panel and the "
        "built-in skills (scopes 1 to 5)."
    ),
    "tables-buttons": (
        "test/0.3.0-tables-buttons-verification: tables and buttons end to end with a synthetic "
        "KVASIR-shaped MCP server, every role and both modes (scopes 1 to 6)."
    ),
    "managed-plans": (
        "test/0.3.0-managed-plans-verification: a managed instance in the stack with a local "
        "AWS stub (no AWS), plans, alerts, requests and the deployment lock (scope 1). The "
        "month turning at midnight Sydney time and a switched-off alert staying silent are "
        "proved in process on PostgreSQL with a set clock "
        "(`tests/test_managed_plans_month_turn.py`)."
    ),
    "sharing-office": (
        "test/0.3.0-sharing-office-verification: skills sharing, canned prompts and the "
        "model's canned prompt suggestions, Office documents with charts, tables and "
        "templates, the chat page changes and the plan top-up hint, in server mode with "
        "three users and in personal mode (scopes 1 and 2); every bundled skill listed and "
        "loaded in each mode (Q143, PCV-3.03 and PCV-4.01)."
    ),
}

RC1 = "tests/live/test_rc1.py::"
CONDUIT = "tests/live/test_conduit.py::"
PROJECTS = "tests/live/test_projects_live.py::"
CHARTS = "tests/live/test_charts_live.py::"
PERSONAL = "tests/live/test_personal_live.py::"
SKILLS = "tests/live/test_skills_live.py::"
SCREENS = "tests/live/test_screens_live.py::"
TABLES = "tests/live/test_tables_buttons_live.py::"
TABLES_PERSONAL = "tests/live/test_tables_buttons_personal_live.py::"
PLANS = "tests/live/test_managed_plans_live.py::"
SHARING = "tests/live/test_sharing_office_live.py::"
SHARING_PERSONAL = "tests/live/test_sharing_office_personal_live.py::"


@dataclass(frozen=True)
class Case:
    id: str
    suite: str
    scope: str
    rulings: str
    test: str
    proves: str
    mode: str = "server"


CASES: tuple[Case, ...] = (
    # -- the rc1 checklist (A18) --------------------------------------------------------
    Case(
        "RC1-00",
        "rc1",
        "item 0",
        "A18",
        RC1 + "test_stack_has_the_created_administrator_and_two_invited_users",
        "The first administrator from bootstrap and two invited users exist.",
    ),
    Case(
        "RC1-11a",
        "rc1",
        "item 11",
        "A18",
        RC1 + "test_invitation_is_mailed_and_completed_from_the_link",
        "An invitation is mailed over STARTTLS and completed from its link.",
    ),
    Case(
        "RC1-11b",
        "rc1",
        "item 11",
        "A18",
        RC1 + "test_password_reset_is_mailed_and_completed_from_the_link",
        "A password reset is mailed, ends the old session and changes the password.",
    ),
    Case(
        "RC1-01",
        "rc1",
        "item 1",
        "A18",
        RC1 + "test_single_sign_on_against_the_oidc_provider",
        "Single sign-on against the OIDC provider behind the throwaway CA.",
    ),
    Case(
        "RC1-02",
        "rc1",
        "item 2",
        "A18",
        RC1 + "test_a_tool_category_a_user_may_not_have_is_refused",
        "A tool category a User may not have is neither offered nor run.",
    ),
    Case(
        "RC1-08",
        "rc1",
        "item 8",
        "A18",
        RC1 + "test_a_chat_attachment_is_never_seen_by_another_user",
        "One user's attachment is never listed, downloaded or read by another.",
    ),
    Case(
        "RC1-05",
        "rc1",
        "item 5",
        "A18",
        RC1 + "test_an_untrusted_tool_result_is_withheld_from_the_model",
        "An injected tool result is withheld from the model and recorded.",
    ),
    Case(
        "RC1-09",
        "rc1",
        "item 9",
        "A18",
        RC1 + "test_a_knowledge_graph_build_is_run_by_the_worker",
        "A knowledge-graph build is queued on web and run by the worker.",
    ),
    Case(
        "RC1-07",
        "rc1",
        "item 7",
        "A18",
        RC1 + "test_the_standby_worker_takes_over_when_the_active_one_stops",
        "The standby worker takes the lock when the active one stops.",
    ),
    Case(
        "RC1-10",
        "rc1",
        "item 10",
        "A18",
        RC1 + "test_a_connection_key_saved_on_one_replica_is_used_by_the_other",
        "A connection key saved on web is used by web2 without a restart.",
    ),
    Case(
        "RC1-04",
        "rc1",
        "item 4",
        "A18",
        RC1 + "test_a_personal_bundle_is_exported_and_imported_for_a_user",
        "A personal export imports for one user only; a second import is refused.",
    ),
    Case(
        "RC1-03",
        "rc1",
        "item 3",
        "A18, Q35",
        RC1 + "test_a_role_allowance_also_stops_the_plain_send_route",
        "A role allowance stops the plain send route without a model call.",
    ),
    # -- connections, credits and conduit -----------------------------------------------
    Case(
        "CON-2a",
        "conduit",
        "scope 2",
        "D101, D102",
        CONDUIT + "test_connections_of_two_services_discover_declare_and_refuse",
        "Connections of two services discover, take an overlay and refuse by residency.",
    ),
    Case(
        "CON-2b",
        "conduit",
        "scope 2",
        "Q54",
        CONDUIT + "test_a_model_declared_on_a_running_connection_can_be_used_at_once",
        "A model declared on a running connection is usable at once.",
    ),
    Case(
        "CON-3",
        "conduit",
        "scope 3",
        "D102",
        CONDUIT + "test_assignment_hides_a_connection_and_decides_each_allowance",
        "Assignment hides a connection and resolves each allowance.",
    ),
    Case(
        "CON-4",
        "conduit",
        "scope 4",
        "D102",
        CONDUIT + "test_credits_warn_at_80_stop_at_100_and_the_turn_in_flight_finishes",
        "Credits warn at 80%, stop at 100% and let the turn in flight finish.",
    ),
    Case(
        "CON-5a",
        "conduit",
        "scope 5",
        "A12",
        CONDUIT + "test_an_mcp_tool_over_http_through_conduit_is_called_and_audited",
        "An MCP tool over streamable HTTP is called through conduit and audited.",
    ),
    Case(
        "CON-5b",
        "conduit",
        "scope 5",
        "D102",
        CONDUIT + "test_a_skill_loaded_with_use_skill_reaches_the_model",
        "A skill an administrator imports is loaded with use_skill.",
    ),
    Case(
        "CON-5c",
        "conduit",
        "scope 5",
        "D102",
        CONDUIT + "test_a_forced_compaction_keeps_the_conversation_usable",
        "A forced compaction keeps the conversation usable.",
    ),
    Case(
        "CON-5d",
        "conduit",
        "scope 5",
        "Q55",
        CONDUIT + "test_the_stream_reports_a_compaction_after_the_reply",
        "The stream reports a compaction that ends a turn.",
    ),
    Case(
        "CON-6",
        "conduit",
        "scope 6",
        "D102",
        CONDUIT + "test_a_0_2_config_with_two_providers_becomes_two_connections_once",
        "A 0.2 config.yaml becomes two connections once, the key in the keychain.",
        "personal",
    ),
    Case(
        "LIVE-06",
        "live-provider",
        "item 6",
        "A18",
        "tests/live/test_live_provider.py::test_one_live_chat_through_the_named_connection",
        "One live chat through the connection named for the run (skipped without one).",
    ),
    # -- projects, charts, the panel and the built-in skills (wave 32) ------------------
    Case(
        "PCV-1.01",
        "projects-charts",
        "scope 1",
        "PC7, PC8",
        PROJECTS + "test_every_level_reaches_the_prompt_top_first_and_the_conversation_last",
        "Three levels of instructions reach the prompt top first, nearest wins, the conversation last.",
    ),
    Case(
        "PCV-1.02",
        "projects-charts",
        "scope 1",
        "PC10, PC11",
        PROJECTS + "test_a_contributors_resource_is_charged_to_the_owner_and_read_on_demand",
        "A Contributor's resource is charged to the owner, listed in the prompt and read on demand.",
    ),
    Case(
        "PCV-1.03",
        "projects-charts",
        "scope 1",
        "PC9, PC10",
        PROJECTS + "test_each_sharing_scope_decides_what_each_person_sees",
        "Owner, Contributor, Read-only and a non-member each see what their role and scope allow.",
    ),
    Case(
        "PCV-1.04",
        "projects-charts",
        "scope 1",
        "PC9",
        PROJECTS
        + "test_a_scope_change_hides_the_projects_conversations_but_not_an_individual_share",
        "Narrowing a scope hides the project's conversations but keeps an individual share.",
    ),
    Case(
        "PCV-1.05",
        "projects-charts",
        "scope 1",
        "PC9, PC16",
        PROJECTS + "test_a_conversation_in_a_project_is_shared_only_with_its_people",
        "A project conversation is shared only with the project's people (the picker limit).",
    ),
    Case(
        "PCV-1.05b",
        "projects-charts",
        "wave 33",
        "PC9",
        PROJECTS + "test_a_contributors_share_picker_offers_only_the_projects_people",
        "A Contributor's share picker offers only the project's people, by id, not a same-name outsider.",
    ),
    Case(
        "PCV-1.06",
        "projects-charts",
        "scope 1",
        "PC12",
        PROJECTS + "test_moves_warn_before_widening_or_narrowing_and_follow_the_rules",
        "Moves warn before widening or narrowing, go through no project, and only for the owner.",
    ),
    Case(
        "PCV-1.07",
        "projects-charts",
        "scope 1",
        "PC13",
        PROJECTS + "test_deleting_keeps_or_deletes_conversations_with_counts_and_notices",
        "Deleting keeps or deletes conversations, with counts, notices and mail.",
    ),
    Case(
        "PCV-1.08",
        "projects-charts",
        "scope 1",
        "PC14",
        PROJECTS + "test_transfer_moves_the_project_and_its_files_to_the_new_owner",
        "A transfer moves the tree, its files and their usage; the old owner stays a Contributor.",
    ),
    Case(
        "PCV-1.09",
        "projects-charts",
        "scope 1",
        "PC11, PC14, Q93",
        PROJECTS + "test_transfer_is_refused_when_the_new_owner_lacks_the_quota",
        "A transfer over the new owner's quota is refused.",
    ),
    Case(
        "PCV-1.10",
        "projects-charts",
        "scope 1",
        "PC2 to PC5",
        PROJECTS + "test_the_panel_lists_three_groups_and_renames_by_role",
        "The panel lists its three groups and renames by role, audited.",
    ),
    Case(
        "PCV-1.11",
        "projects-charts",
        "scope 1",
        "PC17",
        PROJECTS + "test_create_project_on_request_creates_it_and_refuses_without_one",
        "create_project creates on the user's request and refuses without one.",
    ),
    Case(
        "PCV-1.12",
        "projects-charts",
        "scope 1",
        "PC17",
        PROJECTS + "test_a_suggestion_is_a_card_dismissed_once_and_never_shown_again",
        "A suggestion is a card; after Dismiss no second suggestion is shown.",
    ),
    Case(
        "PCV-1.13",
        "projects-charts",
        "scope 1",
        "PC18",
        PROJECTS + "test_an_update_waits_for_the_owner_to_confirm_its_card",
        "An update changes nothing until its before-and-after card is accepted, once.",
    ),
    Case(
        "PCV-1.14",
        "projects-charts",
        "scope 1",
        "PC15",
        PERSONAL + "test_a_personal_bundle_v2_carries_its_projects_into_a_server_account",
        "A personal bundle version 2 imports its projects into a server account, unshared.",
        "both",
    ),
    Case(
        "PCV-2.01",
        "projects-charts",
        "scope 2",
        "PC5, PC19",
        CHARTS + "test_every_chart_type_is_drawn_from_inline_data_in_both_themes",
        "Every chart type is made from inline data and built for both themes.",
    ),
    Case(
        "PCV-2.02",
        "projects-charts",
        "scope 2",
        "PC19",
        CHARTS + "test_a_chart_reads_its_data_from_a_csv_and_from_an_excel_file",
        "A chart reads its data from a CSV file and from an Excel sheet.",
    ),
    Case(
        "PCV-2.03",
        "projects-charts",
        "scope 2",
        "PC20",
        CHARTS + "test_a_diagram_is_stored_with_its_title_and_served_as_its_source",
        "A Mermaid diagram is stored with its title and served as its source.",
    ),
    Case(
        "PCV-2.04",
        "projects-charts",
        "scope 2",
        "PC20, CS28",
        CHARTS + "test_a_member_of_the_shared_conversation_opens_a_chart_and_a_stranger_cannot",
        "A member of the shared conversation opens the charts and data; a stranger cannot.",
    ),
    Case(
        "PCV-2.05",
        "projects-charts",
        "scope 2",
        "PC19",
        CHARTS + "test_a_definition_the_validator_refuses_is_explained_to_the_model",
        "A refused definition is explained to the model and nothing is stored.",
    ),
    Case(
        "PCV-2.06",
        "projects-charts",
        "scope 2",
        "PC20",
        CHARTS + "test_charts_draw_in_the_message_and_the_pane_and_save_as_files",
        "In Chromium, cards draw in the message and pane in both themes; PNG, SVG and CSV save as files.",
    ),
    Case(
        "PCV-3.01",
        "projects-charts",
        "scope 3",
        "PC15",
        PERSONAL + "test_personal_projects_have_levels_resources_and_moves_without_sharing",
        "Personal projects have levels, resources and moves, and no sharing routes.",
        "personal",
    ),
    Case(
        "PCV-3.02",
        "projects-charts",
        "scope 3",
        "PC2 to PC5, PC19",
        PERSONAL + "test_personal_charts_and_the_panel",
        "Personal charts are listed in the panel with attachments and resources.",
        "personal",
    ),
    Case(
        "PCV-3.03",
        "projects-charts",
        "scope 3",
        "PC21, Q143",
        PERSONAL + "test_personal_mode_offers_the_built_in_skills",
        "Personal mode lists exactly the bundled skills (read from the bundled folder, Q143) read-only in System, offers each to the model and loads each.",
        "personal",
    ),
    Case(
        "PCV-4.01",
        "projects-charts",
        "scope 4",
        "PC21, Q143",
        SKILLS + "test_the_built_in_skills_are_offered_and_load",
        "Exactly the bundled skills (read from the bundled folder, Q143) are listed read-only in System, offered to every user and each loads.",
    ),
    Case(
        "PCV-4.02",
        "projects-charts",
        "scope 4",
        "PC21",
        SKILLS + "test_an_administrator_switches_a_built_in_skill_off_and_on_for_everyone",
        "An administrator switches a built-in skill off for everyone and on again.",
    ),
    Case(
        "PCV-5.00",
        "projects-charts",
        "scope 5",
        "PC16, PC20",
        SCREENS + "test_the_served_chat_page_starts_without_a_script_error",
        "The served chat page starts without a script error and draws the chart card.",
    ),
    Case(
        "PCV-5.01",
        "projects-charts",
        "scope 5",
        "PC4, PC16",
        SCREENS + "test_the_screens_in_both_themes_at_desktop_and_phone_width",
        "The projects, chat and skills screens draw in both themes at desktop and phone width.",
    ),
    # -- tables and buttons (wave 42) -------------------------------------------------
    Case(
        "TBV-1.01",
        "tables-buttons",
        "scope 1",
        "TB2, TB3, TB4, TB11",
        TABLES + "test_a_table_is_filled_from_a_search_and_read_by_role",
        "A table filled from the synthetic server's search; hidden id kept back; read by every member role, 404 to a non-member.",
        "server",
    ),
    Case(
        "TBV-1.02",
        "tables-buttons",
        "scope 1",
        "TB2, TB4, TB5",
        TABLES + "test_every_column_type_sorts_and_filters_on_the_server",
        "Sort both ways and a filter per cell type, run on the server over every row.",
        "server",
    ),
    Case(
        "TBV-1.03",
        "tables-buttons",
        "scope 1",
        "TB2, TB4, TB5",
        TABLES + "test_csv_and_excel_downloads_of_the_view_and_of_all_rows",
        "CSV and Excel of the view and of all rows opened as files: hidden columns on request, no formula, audited.",
        "server",
    ),
    Case(
        "TBV-1.04",
        "tables-buttons",
        "scope 1",
        "TB5",
        TABLES + "test_paging_and_the_row_limits_at_their_edge",
        "5,000 rows paged to the last row and 5,001 refused; 500 rows with buttons made and 501 refused.",
        "server",
    ),
    Case(
        "TBV-2.01",
        "tables-buttons",
        "scope 2",
        "TB7, Q115",
        TABLES + "test_the_mcp_hints_class_the_synthetic_tools",
        "MCP hints class the tools (strict xfail while conduit drops annotations, Q115).",
        "server",
    ),
    Case(
        "TBV-2.02",
        "tables-buttons",
        "scope 2",
        "TB7",
        TABLES + "test_a_tool_without_hints_is_refused_until_an_administrator_classes_it",
        "Tools without hints refused for buttons until an administrator classes them; Users cannot class.",
        "server",
    ),
    Case(
        "TBV-2.03",
        "tables-buttons",
        "scope 2",
        "TB12",
        TABLES + "test_open_buttons_show_the_native_file_and_the_pdf_rendition_and_keep_them",
        "View native and View PDF (a rendition job waited on) open in the preview pane, kept and reused.",
        "server",
    ),
    Case(
        "TBV-2.04",
        "tables-buttons",
        "scope 2",
        "TB9",
        TABLES + "test_tag_toggles_show_live_state_and_keep_the_other_tags",
        "Tag toggles read live state, keep other tags, and see a change made directly in the library.",
        "server",
    ),
    Case(
        "TBV-2.05",
        "tables-buttons",
        "scope 2",
        "TB8",
        TABLES + "test_a_bulk_tag_confirms_its_count_once",
        "A bulk tag over ticked rows, the view or all rows confirms its count once; the token works once.",
        "server",
    ),
    Case(
        "TBV-2.06",
        "tables-buttons",
        "scope 2",
        "TB11",
        TABLES + "test_each_role_clicks_as_itself_and_a_non_member_is_refused",
        "Read-only sees states and opens but cannot write; a Contributor toggles; a non-member gets 404.",
        "server",
    ),
    Case(
        "TBV-2.07",
        "tables-buttons",
        "scope 2",
        "TB7",
        TABLES + "test_a_destructive_tool_never_runs_from_a_button",
        "A destructive tool is refused on a button, and at the click once reclassed destructive.",
        "server",
    ),
    Case(
        "TBV-2.08",
        "tables-buttons",
        "scope 2",
        "TB7",
        TABLES + "test_a_tool_switched_off_for_buttons_is_refused_until_switched_on",
        "A tool switched off for buttons is shown disabled and refused until switched on.",
        "server",
    ),
    Case(
        "TBV-2.09",
        "tables-buttons",
        "scope 2",
        "TB10, TB11",
        TABLES + "test_reply_buttons_lock_after_one_choice_and_a_member_may_choose",
        "Reply buttons lock after one choice, multi-select, a Contributor chooses, older sets lock.",
        "server",
    ),
    Case(
        "TBV-3.01",
        "tables-buttons",
        "scope 3",
        "TB13",
        TABLES + "test_the_next_turn_is_told_what_the_clicks_did",
        "The next turn's context names the clicks since the last reply, once, with document ids.",
        "server",
    ),
    Case(
        "TBV-4.01",
        "tables-buttons",
        "scope 4",
        "TB2 to TB14",
        TABLES_PERSONAL + "test_personal_mode_codes_documents_from_a_table_and_offers_the_skill",
        "Personal mode: classes, the coding table, toggles, open, bulk, reply, the click note and the skill.",
        "personal",
    ),
    Case(
        "TBV-5.01",
        "tables-buttons",
        "scope 5",
        "TB14",
        TABLES + "test_the_skill_is_offered_switched_off_by_an_administrator_and_on_again",
        "The tables-and-buttons skill is offered and loads, switched off for everyone and on again.",
        "server",
    ),
    Case(
        "TBV-6.01",
        "tables-buttons",
        "scope 6",
        "TB2, TB6, TB9, TB10",
        TABLES + "test_a_coding_table_and_reply_buttons_in_both_themes_at_desktop_and_phone_width",
        "The coding table and reply buttons in Chromium in both themes at desktop and phone width.",
        "server",
    ),
    # -- managed plans (wave 49) -------------------------------------------------------
    Case(
        "MPV-1.01",
        "managed-plans",
        "scope 1",
        "MP6, MP7, MP14",
        PLANS + "test_the_worker_reads_the_documents_and_the_plan_view_shows_the_plan",
        "The worker alone reads the synthetic shared and per-client documents; the plan view shows the plan and the locked month.",
        "server",
    ),
    Case(
        "MPV-1.02",
        "managed-plans",
        "scope 1",
        "MP12, MP13",
        PLANS + "test_the_deployment_lock_holds_on_every_settings_route_for_an_administrator",
        "Every locked key refused (403) on every settings route for an administrator, audited; the mail test still goes through the SES sending role.",
        "server",
    ),
    Case(
        "MPV-1.03",
        "managed-plans",
        "scope 1",
        "MP14",
        PLANS + "test_the_managed_connection_is_locked_and_cannot_be_deleted",
        "The managed connection refuses edits, regions and delete (409) and keeps its flag when bootstrap runs again.",
        "server",
    ),
    Case(
        "MPV-1.04",
        "managed-plans",
        "scope 1",
        "MP4, MP5",
        PLANS + "test_calls_are_priced_and_the_plan_view_is_right_to_the_cent",
        "Two calls priced to the micro-unit against a hand-worked example, in the ledger and the plan view; a User cannot see the plan.",
        "server",
    ),
    Case(
        "MPV-1.05",
        "managed-plans",
        "scope 1",
        "MP10",
        PLANS + "test_the_alert_settings_are_set_from_the_plan_dialog_routes",
        "The alert settings set and read back through the Plan dialog's routes (wave 48); a User is refused both.",
        "server",
    ),
    Case(
        "MPV-1.06",
        "managed-plans",
        "scope 1",
        "MP10, Q141",
        PLANS + "test_the_alerts_at_50_75_and_90_percent_go_out_once_each",
        "The alerts at 50, 75 and 90% go to the administrators once each.",
        "server",
    ),
    Case(
        "MPV-1.07",
        "managed-plans",
        "scope 1",
        "MP9",
        PLANS + "test_a_turn_started_at_99_percent_finishes_and_the_next_is_refused",
        "A turn started at 99% finishes; the next is refused before any model call with the plan message, audited.",
        "server",
    ),
    Case(
        "MPV-1.08",
        "managed-plans",
        "scope 1",
        "MP10, Q141",
        PLANS + "test_the_100_percent_alert_goes_once_and_none_is_sent_twice",
        "The 100% alert goes once and no threshold is sent twice.",
        "server",
    ),
    Case(
        "MPV-1.09",
        "managed-plans",
        "scope 1",
        "MP11",
        PLANS + "test_a_top_up_request_is_emailed_applied_in_the_document_and_cleared",
        "A top-up request is emailed to the provider through SES, a second refused, the top-up read from the document and the plan open again.",
        "server",
    ),
    Case(
        "MPV-1.10",
        "managed-plans",
        "scope 1",
        "MP11, Q141",
        PLANS + "test_the_worker_marks_the_applied_request_and_tells_the_requester",
        "The worker marks the request applied, tells the requester and audits it.",
        "server",
    ),
    Case(
        "MPV-1.11",
        "managed-plans",
        "scope 1",
        "MP7",
        PLANS + "test_a_malformed_document_keeps_the_last_good_copy",
        "A malformed document is refused and audited; the last good copy stays in force and calls are still priced.",
        "server",
    ),
    Case(
        "MPV-1.12",
        "managed-plans",
        "scope 1",
        "MP15",
        PLANS + "test_bedrocks_refusal_shows_the_suspended_message",
        "Bedrock's access refusal shows the suspended message, audited; access restored, calls work again.",
        "server",
    ),
    Case(
        "MPV-1.13",
        "managed-plans",
        "scope 1",
        "MP3",
        PLANS + "test_an_instance_without_the_managed_flag_is_unchanged",
        "The stack's own instance, without the managed flag, is unchanged: no lock, no plan, no ledger row.",
        "server",
    ),
    Case(
        "SOV-1.01",
        "sharing-office",
        "scope 1",
        "SC6 to SC8",
        SHARING + "test_a_shared_skill_is_used_by_each_role_and_hidden_from_everyone_else",
        "A skill shared read-only and as modifier is used by each; the modifier edits, the reader gets 403, a stranger gets 404 everywhere.",
        "server",
    ),
    Case(
        "SOV-1.02",
        "sharing-office",
        "scope 1",
        "SC7, SC8",
        SHARING
        + "test_an_unshared_skill_is_gone_and_a_transfer_keeps_the_former_owner_as_modifier",
        "Unshared, a skill is gone (404, not loaded); transferred, the former owner keeps modifier; the page has three sections.",
        "server",
    ),
    Case(
        "SOV-1.03",
        "sharing-office",
        "scope 1",
        "D398",
        SHARING
        + "test_the_instance_skills_of_an_earlier_release_are_moved_and_shared_with_everyone",
        "The instance folder's skills move to the earliest administrator, shared read-only with everyone, the folder set aside.",
        "server",
    ),
    Case(
        "SOV-2.01",
        "sharing-office",
        "scope 1",
        "SC13, SC14",
        SHARING + "test_canned_prompts_in_folders_are_shared_transferred_and_hidden_like_skills",
        "Canned prompts in nested folders are shared by role, refused to a stranger (404), unshared and transferred.",
        "server",
    ),
    Case(
        "SOV-2.02",
        "sharing-office",
        "scope 1",
        "SC4, SC5, SC15",
        SHARING + "test_the_chat_drop_down_fills_the_box_without_sending_and_return_sends",
        "In Chromium the drop-down fills the box without sending and Return sends; the disclaimer is there and the box grows.",
        "server",
    ),
    Case(
        "SOV-3.01",
        "sharing-office",
        "scope 1",
        "SC16, D419",
        SHARING + "test_a_proposal_asks_for_approval_on_first_use_and_saves_nothing",
        "propose_canned_prompt asks for approval on its first use and saves nothing.",
        "server",
    ),
    Case(
        "SOV-3.02",
        "sharing-office",
        "scope 1",
        "SC16, D419",
        SHARING + "test_the_card_shows_while_streaming_and_after_a_reload_and_saves_only_on_save",
        "In Chromium the card shows while the reply streams and after a reload, and saves only on Save.",
        "server",
    ),
    Case(
        "SOV-3.03",
        "sharing-office",
        "scope 1",
        "SC17",
        SHARING + "test_recent_user_prompts_returns_only_the_callers_own_messages",
        "recent_user_prompts gives only the caller's own messages.",
        "server",
    ),
    Case(
        "SOV-3.04",
        "sharing-office",
        "scope 1",
        "SC17",
        SHARING + "test_suggestions_are_withheld_when_the_users_setting_is_off",
        "With suggestions off, unprompted proposals and recent_user_prompts are refused; a requested proposal still shows; one unprompted proposal per conversation.",
        "server",
    ),
    Case(
        "SOV-4.01",
        "sharing-office",
        "scope 1",
        "SC10, SC12, Q146",
        SHARING + "test_word_and_powerpoint_documents_carry_a_rendered_chart_a_diagram_and_a_table",
        "Word and PowerPoint documents carry a rendered chart, a diagram and a formatted table, opened and checked.",
        "server",
    ),
    Case(
        "SOV-4.02",
        "sharing-office",
        "scope 1",
        "SC11, SC12",
        SHARING + "test_a_report_skills_template_shapes_the_word_and_powerpoint_documents",
        "A report skill's synthetic templates shape a Word document and a deck; a user without the skill is refused.",
        "server",
    ),
    Case(
        "SOV-4.03",
        "sharing-office",
        "scope 1",
        "Q145, D413",
        SHARING + "test_a_refused_document_is_reported_to_the_model_as_an_error",
        "A refused document reaches the model as an error naming the block, is recorded as an error, and writes no file.",
        "server",
    ),
    Case(
        "SOV-4.04",
        "sharing-office",
        "scope 1",
        "SC10, D402",
        SHARING + "test_charts_and_diagrams_render_offline_inside_the_image",
        "The stack's image renders a chart and a diagram with no network, as its unprivileged user.",
        "server",
    ),
    Case(
        "SOV-5.01",
        "sharing-office",
        "scope 1",
        "D395, D421",
        SHARING + "test_a_used_up_plan_shows_the_top_up_hint_to_each_reader",
        "On a managed instance with the plan used up, a refused send shows a User the hint and an administrator the top-up link.",
        "server",
    ),
    Case(
        "SOV-5.02",
        "sharing-office",
        "scope 1",
        "D395, Q147",
        SHARING + "test_a_used_up_plan_shows_its_banner_when_the_chat_page_opens",
        "The used-up plan's banner on opening the chat page (strict xfail while the page's refresh reports credits only, Q147).",
        "server",
    ),
    Case(
        "SOV-6.01",
        "sharing-office",
        "scope 2",
        "SC6, SC9",
        SHARING_PERSONAL + "test_personal_skills_have_system_and_my_skills_only_and_no_sharing",
        "Personal mode: System and My Skills only, every skill sharing route 404, an imported skill loads.",
        "personal",
    ),
    Case(
        "SOV-6.02",
        "sharing-office",
        "scope 2",
        "SC13, SC14",
        SHARING_PERSONAL + "test_personal_canned_prompts_have_folders_and_no_sharing",
        "Personal mode: canned prompts in folders, no Shared section, every sharing route 404.",
        "personal",
    ),
    Case(
        "SOV-6.03",
        "sharing-office",
        "scope 2",
        "SC16, SC17",
        SHARING_PERSONAL
        + "test_personal_suggestions_propose_without_saving_and_follow_the_preference",
        "Personal mode: a proposal saves nothing, recent_user_prompts gives the user's words, the preference in config.yaml withholds both.",
        "personal",
    ),
    Case(
        "SOV-6.04",
        "sharing-office",
        "scope 2",
        "SC10, SC12",
        SHARING_PERSONAL + "test_personal_word_document_carries_a_rendered_chart_and_diagram",
        "Personal mode with a browser installed: a Word document with a rendered chart, a diagram and a table, in the allowed folder.",
        "personal",
    ),
)


def render() -> str:
    """The coverage document, from the registry."""
    lines = [
        "# Live Integration Coverage",
        "",
        "The live suite (`tests/live`) drives a running server-mode stack from `deploy/live`, "
        "and personal-mode SPARK on the same host, over HTTP and in a headless Chromium. Every "
        "test there is marked `integration` and skipped unless `SPARK_LIVE_STACK` names a "
        "stack, so CI and the wave gate deselect it; `deploy/live/RUNBOOK.md` says how to run "
        "it.",
        "",
        "This page is generated from the registry in `tests/live/coverage.py` with "
        "`python -m tests.live.coverage`. The default suite checks that every live test is "
        "registered and that this page matches the registry.",
        "",
        "## Suites",
        "",
    ]
    for name, what in SUITES.items():
        lines.append(f"- `{name}`: {what}")
    for name in SUITES:
        cases = [c for c in CASES if c.suite == name]
        lines += [
            "",
            f"## {name}",
            "",
            "| Case | Scope | Rulings | Mode | Proves | Test |",
            "|---|---|---|---|---|---|",
        ]
        for case in cases:
            test = case.test.split("::", 1)
            lines.append(
                f"| {case.id} | {case.scope} | {case.rulings} | {case.mode} | {case.proves} "
                f"| `{Path(test[0]).name}::{test[1]}` |"
            )
    return "\n".join(lines) + "\n"


def main() -> int:
    target = Path(__file__).resolve().parents[2] / DOCUMENT
    target.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
