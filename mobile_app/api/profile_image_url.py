"""Resolve stored profile attachments for display without persisting expiring links."""

import frappe
from botocore.exceptions import BotoCoreError, ClientError

from mobile_app.api.auth import require_app_token


def profile_image_url(doc):
	path = (doc.get("image") or "").strip()
	if not path:
		return None
	if not path.startswith("s3://"):
		return frappe.utils.get_url(path)

	from sriaas_clinic.api.s3.client import get_bucket, get_s3_client
	from sriaas_clinic.api.s3.access import source_key
	from sriaas_clinic.api.s3.presign import get_presigned_url

	if frappe.session.user != "Guest":
		return get_presigned_url(path, doctype=doc.doctype, docname=doc.name)

	# V1 calls use the trusted backend token, not a Frappe user session.
	# Only sign a File attached to this user; an arbitrary image field is insufficient.
	require_app_token()
	if doc.doctype != "Mobile App User" or not frappe.db.exists("File", {
		"file_url": path,
		"attached_to_doctype": doc.doctype,
		"attached_to_name": doc.name,
		"is_folder": 0,
	}):
		return None

	bucket = get_bucket()
	if not bucket:
		return None
	key = source_key(path, bucket, frappe.conf.get("aws_s3_region"))
	s3 = get_s3_client()
	if not s3:
		return None
	try:
		s3.head_object(Bucket=bucket, Key=key)
		return s3.generate_presigned_url(
			ClientMethod="get_object", Params={"Bucket": bucket, "Key": key}, ExpiresIn=900,
		)
	except (BotoCoreError, ClientError):
		# A missing photo must not prevent the user from signing in or syncing.
		frappe.log_error(title="Profile image unavailable", message="Unable to read profile image from S3.")
		return None
