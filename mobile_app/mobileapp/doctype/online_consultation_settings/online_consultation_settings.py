from urllib.parse import urlsplit

import frappe
from frappe.model.document import Document
from frappe.utils import cint, validate_email_address


class OnlineConsultationSettings(Document):
    def validate(self):
        self.public_url = (self.public_url or '').strip().rstrip('/')
        self.google_account = (self.google_account or '').strip().lower()
        if self.public_url:
            url = urlsplit(self.public_url)
            if (url.scheme != 'https' or not url.netloc or url.username or url.password
                    or url.path or url.query or url.fragment):
                frappe.throw('Public site URL must be an HTTPS origin, for example https://clinic.example.com.')
        if self.google_account:
            validate_email_address(self.google_account, throw=True)
        if self.access_type not in ('OPEN', 'TRUSTED'):
            frappe.throw('Choose Open or Trusted meeting access.')
        if not 5 <= cint(self.duration_minutes) <= 480:
            frappe.throw('Meeting duration must be between 5 and 480 minutes.')
        if self.enabled and not all((self.public_url, self.google_account, self.client_id,
                                     self.get_password('client_secret', raise_exception=False))):
            frappe.throw('Enter the public site URL, Google account, Client ID and Client Secret before enabling Google Meet.')
        previous = self.get_doc_before_save()
        if previous and not self.flags.saving_google_authorization:
            changed = any(self.get(key) != previous.get(key) for key in ('google_account','client_id','public_url'))
            changed = changed or bool(self.client_secret and not self.is_dummy_password(self.client_secret)
                and self.client_secret != previous.get_password('client_secret',raise_exception=False))
            if changed:
                self.clear_authorization()
                self.whatsapp_enabled = 0
        if self.whatsapp_enabled:
            from mobile_app.consultation_settings import connected
            if not connected(self):
                frappe.throw('Enable and connect Google Meet before enabling consultation WhatsApp.')
            if not self.whatsapp_channel or not self.whatsapp_template or not self.whatsapp_language:
                frappe.throw('Select the WhatsApp account, approved template and language.')
        from mobile_app.meeting_recordings import validate_settings
        validate_settings(self)
        self.configured = 1

    def clear_authorization(self):
        from frappe.utils.password import remove_encrypted_password
        remove_encrypted_password(self.doctype, self.name, 'refresh_token')
        self.refresh_token = ''
        self.authorized_account = ''
        self.authorized_client_id = ''
        self.authorized_scopes = ''
