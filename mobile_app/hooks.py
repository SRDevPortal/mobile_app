app_name = "mobile_app"
app_title = "MobileApp"
app_publisher = "SRIAAS"
app_description = "Mobile app data storage"
app_email = "admin@example.com"
app_license = "mit"

before_install = "mobile_app.install.refresh_module_map"
before_migrate = "mobile_app.install.refresh_module_map"

after_install = [
    "mobile_app.install.refresh_module_map",
    "mobile_app.install.ensure_workspace",
    "mobile_app.diet_chart_setup.after_migrate",
    "mobile_app.calendar_setup.after_migrate",
    "mobile_app.opd_setup.after_migrate",
    "mobile_app.practitioner_setup.setup_practitioner_diseases",
    "mobile_app.autosave_settings.after_migrate",
    "mobile_app.consultation_settings.migrate",
]
after_migrate = [
    "mobile_app.install.ensure_workspace",
    "mobile_app.diet_chart_setup.after_migrate",
    "mobile_app.calendar_setup.after_migrate",
    "mobile_app.opd_setup.after_migrate",
    "mobile_app.practitioner_setup.setup_practitioner_diseases",
    "mobile_app.autosave_settings.after_migrate",
    "mobile_app.consultation_settings.migrate",
]
boot_session = "mobile_app.realtime.boot_session"

# Apps
# ------------------

# required_apps = []

# Each item in the list will be shown as an app in the apps page
# add_to_apps_screen = [
# 	{
# 		"name": "mobile_app",
# 		"logo": "/assets/mobile_app/logo.png",
# 		"title": "MobileApp",
# 		"route": "/mobile_app",
# 		"has_permission": "mobile_app.api.permission.has_app_permission"
# 	}
# ]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
app_include_css = [
	"/assets/mobile_app/css/mobile_app_clinical.css?v=20260525_dashboard_blank_fix",
	"/assets/mobile_app/css/doctor_clinical_layout.css",
]
app_include_js = [
	"/assets/mobile_app/js/doctor_clinical_guard.js",
	"/assets/mobile_app/js/mobile_app_desk_utils.js",
	"/assets/mobile_app/js/mobile_app_realtime.js?v=20260929_events",
	"/assets/mobile_app/js/mobile_app_workspace.js?v=20261014_compact_cards",
]
# app_include_js = "/assets/mobile_app/js/mobile_app.js"

doctype_js = {
    "Patient Encounter": "public/js/patient_encounter_autosave.js",
    "Support Ticket": "public/js/support_ticket.js",
    "Diet Chart": "public/js/diet_chart.js",
	"Mobile App User": [
		"public/js/mobile_app_clinical_ui.js",
		"public/js/mobile_app_user_form.js",
		"public/js/patient_file_links.js",
	],
	"Mobile App Appointment": "public/js/mobile_app_appointment.js",
}

doctype_list_js = {
    "Support Ticket": "public/js/support_ticket_list.js",
	"Mobile App User": "public/js/mobile_app_user_list.js",
	"Mobile App Appointment": "public/js/mobile_app_appointment_list.js",
	"App Support Ticket": "public/js/app_support_ticket_list.js",
}

override_whitelisted_methods = {
    'frappe.integrations.doctype.google_calendar.google_calendar.authorize_access':
        'mobile_app.google_consultation_oauth.authorize_access',
}

has_permission = {
    "Online Consultation Settings": "mobile_app.clinical_access.settings_has_permission",
	"Mobile App User": "mobile_app.mobileapp.doctype.mobile_app_user.mobile_app_user.has_permission",
    "Mobile App Appointment": "mobile_app.online_permissions.has_permission",
    "Patient Encounter": "mobile_app.online_permissions.has_permission",
    "Healthcare Practitioner": "mobile_app.online_permissions.practitioner_has_permission",
    "Practitioner Schedule": "mobile_app.online_permissions.schedule_has_permission",
    "Doctor Availability Exception": "mobile_app.online_permissions.exception_has_permission",
}

# include js, css files in header of web template
# web_include_css = "/assets/mobile_app/css/mobile_app.css"
# web_include_js = "/assets/mobile_app/js/mobile_app.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "mobile_app/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
# doctype_js = {"doctype" : "public/js/doctype.js"}
# doctype_list_js = {"doctype" : "public/js/doctype_list.js"}
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "mobile_app/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "mobile_app.utils.jinja_methods",
# 	"filters": "mobile_app.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "mobile_app.install.before_install"
# after_install = "mobile_app.install.after_install"

# Uninstallation
# ------------

# before_uninstall = "mobile_app.uninstall.before_uninstall"
# after_uninstall = "mobile_app.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "mobile_app.utils.before_app_install"
# after_app_install = "mobile_app.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "mobile_app.utils.before_app_uninstall"
# after_app_uninstall = "mobile_app.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "mobile_app.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

permission_query_conditions = {
    "Mobile App Appointment": "mobile_app.online_permissions.appointment_query",
    "Patient Encounter": "mobile_app.online_permissions.encounter_query",
    "Healthcare Practitioner": "mobile_app.online_permissions.practitioner_query",
    "Practitioner Schedule": "mobile_app.online_permissions.schedule_query",
    "Doctor Availability Exception": "mobile_app.online_permissions.exception_query",
}
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

# override_doctype_class = {
# 	"ToDo": "custom_app.overrides.CustomToDo"
# }

# Document Events
# ---------------
# Hook on document methods and events

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------

# scheduler_events = {
# 	"all": [
# 		"mobile_app.tasks.all"
# 	],
# 	"daily": [
# 		"mobile_app.tasks.daily"
# 	],
# 	"hourly": [
# 		"mobile_app.tasks.hourly"
# 	],
# 	"weekly": [
# 		"mobile_app.tasks.weekly"
# 	],
# 	"monthly": [
# 		"mobile_app.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "mobile_app.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "mobile_app.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Mobile App User": "mobile_app.mobileapp.doctype.mobile_app_user.mobile_app_user_dashboard.get_data",
# }
# Dashboard connections: mobile_app_user_dashboard.py (next to mobile_app_user.json) — get_data must accept data=None for meta loader and data=dict from hooks if used.

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["mobile_app.utils.before_request"]
# after_request = ["mobile_app.utils.after_request"]

# Job Events
# ----------
# before_job = ["mobile_app.utils.before_job"]
# after_job = ["mobile_app.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"mobile_app.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }

# Translation
# ------------
# List of apps whose translatable strings should be excluded from this app's translations.
# ignore_translatable_strings_from = []

# Appointment operations status is maintained independently of clinical/billing status.
doc_events = {
    "Clinic Appointment": {
        "before_validate": "mobile_app.api.appointment_calendar.normalize_clinic_appointment_status",
        "before_update_after_submit": "mobile_app.api.appointment_calendar.normalize_clinic_appointment_status",
    },
    "Diet Chart": {
        "validate": "mobile_app.diet_chart_setup.validate_pdf",
    },
    "Patient Encounter": {
        "before_validate": ["mobile_app.api.appointment_calendar.sync_encounter_status",
                            "mobile_app.api.appointment_calendar.protect_reschedule_date"],
        "before_update_after_submit": "mobile_app.api.appointment_calendar.protect_reschedule_date",
        "on_cancel": "mobile_app.api.appointment_calendar.sync_encounter_status",
    }
}

for _doctype in (
    "Mobile App User", "Mobile App Appointment", "App Support Ticket",
    "Support Ticket", "Support Ticket Message", "App Support Ticket Message",
    "Patient Encounter", "Healthcare Practitioner", "Patient",
    "Mobile Appointment Workflow", "Clinic Appointment", "Practitioner Schedule", "Doctor Availability Exception",
):
    doc_events.setdefault(_doctype, {}).update({
        "on_change": "mobile_app.realtime.notify_change",
        "after_delete": "mobile_app.realtime.notify_change",
    })


for _message_doctype in ("Support Ticket Message", "App Support Ticket Message"):
    doc_events.setdefault(_message_doctype, {})["after_insert"] = "mobile_app.realtime.touch_support_ticket"


doc_events.setdefault("Clinic Appointment", {})["before_validate"] = [
    "mobile_app.api.opd_queue.preserve_clinic_progress",
    "mobile_app.api.appointment_calendar.normalize_clinic_appointment_status",
]

doc_events.setdefault("Healthcare Settings", {})["validate"] = [
    "mobile_app.opd_store.protect_settings",
    "mobile_app.autosave_settings.validate",
]
doc_events.setdefault("Mobile Appointment Workflow", {})["validate"] = "mobile_app.opd_store.protect_workflow"

# Durable token outbox and delivery reconciliation.
scheduler_events = {"cron": {"* * * * *": ["mobile_app.token_notifications.process_pending", "mobile_app.consultation_notifications.process_pending", "mobile_app.opd_day_close.process_pending", "mobile_app.meeting_recordings.process_pending"]}}

# Manual encounter finalization after OPD route completion.
