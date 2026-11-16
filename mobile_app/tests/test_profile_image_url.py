from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from botocore.exceptions import ClientError
from mobile_app.api import profile_image_url as urls


class TestProfileImageUrl(TestCase):
	def setUp(self):
		self.path = "s3://sriaas/mobile-app-user/20261104/acd3d83699_joint-pain.jpg"
		self.doc = frappe._dict(doctype="Mobile App User", name="user-1", image=self.path)
		self.context = Mock()
		self.context.session.user = "Guest"
		self.context.conf.get.return_value = "ap-south-1"
		self.context.db.exists.return_value = True
		self.s3 = Mock()
		self.s3.generate_presigned_url.return_value = "https://bucket.s3.amazonaws.com/photo?signature=fresh"
		self.auth = Mock()
		for target, value in (
			("mobile_app.api.profile_image_url.frappe", self.context),
			("mobile_app.api.profile_image_url.require_app_token", self.auth),
			("sriaas_clinic.api.s3.client.get_bucket", Mock(return_value="bucket")),
			("sriaas_clinic.api.s3.client.get_s3_client", Mock(return_value=self.s3)),
		):
			patcher = patch(target, value)
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_existing_s3_photo_is_signed_without_changing_storage(self):
		url = urls.profile_image_url(self.doc)
		self.assertTrue(url.startswith("https://"))
		self.assertEqual(self.doc.image, self.path)
		self.auth.assert_called_once_with()
		self.context.db.exists.assert_called_once_with("File", {
			"file_url": self.path, "attached_to_doctype": "Mobile App User",
			"attached_to_name": "user-1", "is_folder": 0,
		})
		self.s3.generate_presigned_url.assert_called_once_with(
			ClientMethod="get_object", Params={"Bucket": "bucket", "Key": self.path[5:]}, ExpiresIn=900,
		)

	def test_missing_or_foreign_attachment_is_not_signed(self):
		self.context.db.exists.return_value = False
		self.assertIsNone(urls.profile_image_url(self.doc))
		self.s3.generate_presigned_url.assert_not_called()

	def test_invalid_backend_token_cannot_sign(self):
		self.auth.side_effect = frappe.AuthenticationError
		with self.assertRaises(frappe.AuthenticationError):
			urls.profile_image_url(self.doc)
		self.s3.head_object.assert_not_called()

	def test_session_requests_use_existing_permission_checked_signer(self):
		self.context.session.user = "desk-user"
		with patch("sriaas_clinic.api.s3.presign.get_presigned_url", return_value="https://signed") as sign:
			self.assertEqual(urls.profile_image_url(self.doc), "https://signed")
			sign.assert_called_once_with(self.path, doctype="Mobile App User", docname="user-1")
		self.auth.assert_not_called()

	def test_missing_s3_object_does_not_break_user_lookup(self):
		self.s3.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
		self.assertIsNone(urls.profile_image_url(self.doc))
		self.s3.generate_presigned_url.assert_not_called()

	def test_local_and_https_photos_keep_existing_behavior(self):
		for path in ("/files/photo.jpg", "https://example.com/photo.jpg"):
			self.doc.image = path
			self.context.utils.get_url.return_value = "https://example.com/photo.jpg"
			self.assertEqual(urls.profile_image_url(self.doc), "https://example.com/photo.jpg")
			self.context.utils.get_url.assert_called_with(path)
		self.s3.head_object.assert_not_called()

	def test_no_image_returns_none(self):
		self.doc.image = None
		self.assertIsNone(urls.profile_image_url(self.doc))
		self.s3.head_object.assert_not_called()

	def test_api_payload_refreshes_url_and_preserves_stored_reference(self):
		from mobile_app.api.v1 import _mobile_app_user_api_payload
		self.s3.generate_presigned_url.side_effect = ["https://signed/first", "https://signed/next"]
		with patch("mobile_app.api.v1._doc_payload", side_effect=lambda doc: dict(doc)):
			first = _mobile_app_user_api_payload(self.doc)
			second = _mobile_app_user_api_payload(self.doc)
		self.assertEqual(first["profile_image_url"], "https://signed/first")
		self.assertEqual(second["avatar_display_url"], "https://signed/next")
		self.assertEqual(second["image"], self.path)
