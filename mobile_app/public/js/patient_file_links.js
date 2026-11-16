// Stored mobile links may have expired. Resolve them at display/open time;
// never rewrite medical records just to refresh a download signature.
(() => {
	const method = "mobile_app.api.patient_file_url.get_patient_file_url";
	const is_mobile_upload = (value) => {
		try {
			const url = new URL(value);
			return url.protocol === "https:" && url.hostname.endsWith(".amazonaws.com");
		} catch (_) { return false; }
	};
	const resolve = async (frm, source) => {
		const result = await frappe.call({method, args: {docname: frm.doc.name, file_url: source}});
		if (typeof result.message !== "string" || !result.message.startsWith("https://")) {
			throw new Error("Attachment link unavailable");
		}
		return result.message;
	};
	frappe.ui.form.on("Mobile App User", {
		async refresh(frm) {
			if (frm.is_new()) return;
			const wrapper = $(frm.wrapper)[0];
			if (frm._patient_file_click) wrapper.removeEventListener("click", frm._patient_file_click, true);
			frm._patient_file_click = async (event) => {
				const link = event.target.closest("a[href]");
				if (!link || !is_mobile_upload(link.href)) return;
				event.preventDefault();
				event.stopImmediatePropagation();
				const popup = window.open("about:blank", "_blank");
				if (popup) popup.opener = null;
				try {
					const url = await resolve(frm, link.href);
					if (popup) popup.location.replace(url);
					else frappe.msgprint(__("Allow pop-ups to open this attachment."));
				} catch (_) {
					popup?.close();
					frappe.msgprint(__("Could not open this attachment. Please try again."));
				}
			};
			wrapper.addEventListener("click", frm._patient_file_click, true);
			const image = frm.doc.image;
			if (!is_mobile_upload(image)) return;
			try {
				const url = await resolve(frm, image);
				if (frm.doc.image !== image) return;
				frm.sidebar?.image_section?.find(".sidebar-image").attr("src", url).removeClass("hide");
			} catch (_) {
				// Keep the normal form usable if storage or permissions are unavailable.
			}
		},
	});
})();
