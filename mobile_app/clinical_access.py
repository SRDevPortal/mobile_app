"""Shared policy for Doctor Clinical's three operational roles."""
import frappe

AGENT = "Appointment Agent"
DOCTOR = "Appointment Manager"
RECEPTIONIST = "Appointment Receptionist"
ROLES = {AGENT, DOCTOR, RECEPTIONIST}


def can_settings(user=None, roles=None):
    user = user or frappe.session.user
    roles = set(frappe.get_roles(user)) if roles is None else set(roles)
    return user == "Administrator" or ROLES.issubset(roles)


def require_settings():
    if not can_settings():
        frappe.throw("Settings requires Appointment Agent, Appointment Manager and Appointment Receptionist together.", frappe.PermissionError)


def settings_has_permission(doc, user=None, permission_type=None):
    return can_settings(user)


def full_calendar(roles):
    return bool(set(roles) & {AGENT, RECEPTIONIST})
