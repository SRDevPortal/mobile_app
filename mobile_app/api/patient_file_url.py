"""Renew private mobile uploads for staff who can read the owning patient."""

import json
from urllib.parse import unquote, urlsplit

import frappe
from botocore.exceptions import BotoCoreError, ClientError


def owned_upload_key(value, doc, bucket, region, profile_prefix):
	if not isinstance(value, str) or not bucket:
		return None
	try:
		url = urlsplit(value)
		if url.scheme != "https" or url.netloc not in {
			f"{bucket}.s3.{region}.amazonaws.com", f"{bucket}.s3.amazonaws.com",
			f"{bucket}.s3-{region}.amazonaws.com",
		}:
			return None
		key = unquote(url.path.lstrip("/"))
	except ValueError:
		return None
	if "\\" in key or any(p in ("", ".", "..") for p in key.split("/")):
		return None
	owners = [str(doc.get(k) or "").strip() for k in ("name", "external_id", "supabase_user_id")]
	prefixes = ("prescriptions", "reports", "profile-pics", profile_prefix)
	if any(key.startswith(f"{prefix}/{owner}/") for prefix in prefixes if prefix
		for owner in owners if owner and "/" not in owner and "\\" not in owner):
		return key
	return None


def stored_urls(doc):
	"""Only fields still visible after field-level permissions establish a reference."""
	yield doc.get("image")
	def strings(value):
		if isinstance(value, str):
			yield value
		elif isinstance(value, list):
			for item in value:
				yield from strings(item)
		elif isinstance(value, dict):
			for item in value.values():
				yield from strings(item)
	for row in doc.get("health_entries") or []:
		value = row.get("data_json")
		if isinstance(value, str):
			try:
				value = json.loads(value)
			except ValueError:
				continue
		yield from strings(value)


@frappe.whitelist()
def get_patient_file_url(docname, file_url):
	if frappe.session.user == "Guest":
		raise frappe.PermissionError("Login is required.")
	doc = frappe.get_doc("Mobile App User", docname)
	doc.check_permission("read")
	doc.apply_fieldlevel_read_permissions()
	from sriaas_clinic.api.s3.client import get_bucket, get_s3_client
	bucket = get_bucket()
	region = frappe.conf.get("aws_s3_region")
	prefix = frappe.conf.get("mobile_app_s3_profile_prefix") or frappe.conf.get("aws_s3_prefix")
	key = owned_upload_key(file_url, doc, bucket, region, prefix)
	if not key or not any(owned_upload_key(v, doc, bucket, region, prefix) == key for v in stored_urls(doc)):
		raise frappe.PermissionError("You cannot access this attachment.")
	# Preserve the site's additional attachment restrictions for privacy-limited staff.
	if frappe.conf.get("privacy_shield_desk_enabled"):
		from privacy_shield.import_access import restricted, check_import_urls
		if restricted():
			from privacy_shield.report_outputs import check_attachment_urls
			from privacy_shield.desk import SCOPE
			from sriaas_clinic.api.s3.access import source_aliases
			aliases = source_aliases(file_url, key, bucket, region)
			check_import_urls(aliases)
			check_attachment_urls(aliases)
			if "Mobile App User" in SCOPE:
				raise frappe.PermissionError("Attachments for this record require privacy review.")
	s3 = get_s3_client()
	if not s3:
		raise frappe.ValidationError("Attachment storage is unavailable.")
	try:
		s3.head_object(Bucket=bucket, Key=key)
		return s3.generate_presigned_url("get_object", Params={
			"Bucket": bucket, "Key": key, "ResponseCacheControl": "private, no-store",
		}, ExpiresIn=900)
	except (BotoCoreError, ClientError):
		raise frappe.ValidationError("Attachment storage could not provide a download link.") from None
