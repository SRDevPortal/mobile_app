import json
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from mobile_app.api import patient_file_url as urls


class TestPatientFileUrl(TestCase):
	def setUp(self):
		previous_flags = getattr(frappe.local, "flags", None)
		frappe.local.flags = frappe._dict(in_test=True)
		self.addCleanup(lambda: setattr(frappe.local, "flags", previous_flags))
		self.url = "https://bucket.s3.ap-south-1.amazonaws.com/prescriptions/user-1/scan.pdf?X-Amz-Signature=expired"
		self.data = {"name": "erp-1", "external_id": "user-1", "health_entries": [
			{"data_json": json.dumps([{"file_url": self.url}])},
		]}
		self.doc = Mock()
		self.doc.get.side_effect = self.data.get
		self.context = Mock()
		self.context.session.user = "doctor@example.test"
		self.context.conf.get.side_effect = {"aws_s3_region": "ap-south-1", "aws_s3_prefix": "sriaas-test"}.get
		self.context.get_doc.return_value = self.doc
		self.context.PermissionError = frappe.PermissionError
		self.context.ValidationError = frappe.ValidationError
		self.s3 = Mock()
		self.s3.generate_presigned_url.return_value = "https://fresh.example.test"
		for target, value in (
			("mobile_app.api.patient_file_url.frappe", self.context),
			("sriaas_clinic.api.s3.client.get_bucket", Mock(return_value="bucket")),
			("sriaas_clinic.api.s3.client.get_s3_client", Mock(return_value=self.s3)),
		):
			patcher = patch(target, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_expired_stored_link_is_renewed_after_read_permission(self):
		self.assertEqual(urls.get_patient_file_url("erp-1", self.url), "https://fresh.example.test")
		self.doc.check_permission.assert_called_once_with("read")
		self.doc.apply_fieldlevel_read_permissions.assert_called_once()
		self.s3.head_object.assert_called_once_with(Bucket="bucket", Key="prescriptions/user-1/scan.pdf")
		self.assertIn("expired", self.data["health_entries"][0]["data_json"])

	def test_guest_and_unreadable_patient_cannot_sign(self):
		self.context.session.user = "Guest"
		with self.assertRaises(frappe.PermissionError):
			urls.get_patient_file_url("erp-1", self.url)
		self.context.session.user = "unauthorized"
		self.doc.check_permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			urls.get_patient_file_url("erp-1", self.url)
		self.s3.head_object.assert_not_called()

	def test_foreign_owner_bucket_unstored_file_and_hidden_fields_cannot_sign(self):
		for source in (self.url.replace("user-1", "other-user"), self.url.replace("bucket.s3", "other.s3"),
			self.url.replace("scan.pdf", "not-stored.pdf")):
			with self.assertRaises(frappe.PermissionError):
				urls.get_patient_file_url("erp-1", source)
		self.doc.apply_fieldlevel_read_permissions.side_effect = lambda: self.data.pop("health_entries", None)
		with self.assertRaises(frappe.PermissionError):
			urls.get_patient_file_url("erp-1", self.url)
		self.s3.head_object.assert_not_called()

	def test_copied_foreign_url_in_readable_record_still_does_not_grant_access(self):
		foreign = self.url.replace("user-1", "user-10")
		self.data["health_entries"] = [{"data_json": json.dumps([{"file_url": foreign}])}]
		with self.assertRaises(frappe.PermissionError):
			urls.get_patient_file_url("erp-1", foreign)
		self.s3.head_object.assert_not_called()

	def test_profile_links_use_the_configured_prefix(self):
		self.data["image"] = self.url.replace("prescriptions", "sriaas-test")
		self.assertEqual(urls.get_patient_file_url("erp-1", self.data["image"]), "https://fresh.example.test")
