/* Doctor details, recurring schedules and date-specific availability. */
frappe.provide("mobile_app");
(() => {
    const API = "mobile_app.api.doctor_directory";
    const esc = value => frappe.utils.escape_html(String(value ?? ""));
    const avatar = (doctor, className) => {
        const initials = doctor.name.replace(/^Dr\.?\s*/i, '').split(/\s+/).filter(Boolean).slice(0,2).map(part=>part[0]).join('');
        let photo = String(doctor.image || '');
        if (photo.startsWith('/') && !photo.startsWith('//')) {
            const url = new URL(photo, location.origin);
            url.searchParams.set('v', doctor.modified || '');
            photo = url.pathname + url.search;
        }
        const valid = /^(https?:\/\/|\/(?!\/))/.test(photo);
        return `<span class="${className}" aria-hidden="true"><span>${esc(initials)}</span>${valid?`<img src="${esc(photo)}" alt="" loading="lazy">`:''}</span>`;
    };
    const days = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
    const time = value => String(value || "").split(":").map(v => v.padStart(2, "0")).join(":").slice(0, 5);

    mobile_app.DoctorDirectory = class {
        constructor(owner, root) {
            this.owner = owner; this.$root = root; this.date = owner.date.format("YYYY-MM-DD");
            root[0].addEventListener('error', event => {
                if (event.target.matches('.dd-avatar img, .dd-profile-avatar img')) event.target.remove();
            }, true);
            this.serial = 0; this.doctors = []; this.mode = "weekly"; this.dirty = false;
            root.html(`<header class="ac-topbar"><div><h1>Doctors</h1><span class="ac-subtitle">Doctor details and availability</span></div>
                <button class="ac-btn" data-dd="refresh">Refresh doctors</button></header>
                <div class="dd-body"><aside class="dd-sidebar"><label for="dd-search">Find a doctor</label>
                    <input id="dd-search" class="ac-search" type="search" placeholder="Name, disease or phone">
                    <label for="dd-disease" class="dd-disease-label">Filter by disease</label>
                    <select id="dd-disease" class="ac-search"><option value="">All diseases</option></select>
                    <div class="dd-list" aria-label="Doctors"></div></aside>
                <section class="dd-content" aria-label="Doctor details"><p class="dd-message" role="status">Select a doctor to view availability.</p>
                    <div class="dd-detail" hidden></div></section></div>`);
            root.on("input", "#dd-search", () => this.renderList());
            root.on("change", "#dd-disease", () => this.renderList());
            root.on("click", "[data-practitioner]", e => this.leaveDraft(() => {
                this.selected = $(e.currentTarget).attr("data-practitioner"); this.scheduleId = null; this.leaveStart = null; this.leaveEnd = null; this.load();
            }));
            root.on("click", "[data-dd]", e => this.action($(e.currentTarget).attr("data-dd")));
            root.on("change", ".dd-date", e => {
                const value = e.target.value;
                if (moment(value, "YYYY-MM-DD", true).isValid()) this.leaveDraft(() => {this.date = value; this.load();});
            });
            root.on("change", ".dd-opd-enabled, .dd-online-enabled", () => this.updatePriceRequirements());
            root.on("change", ".dd-leave-mode", e => {
                this.leaveRange = e.target.value === "range";
                this.$root.find(".dd-leave-end-label").prop("hidden", !this.leaveRange);
            });
            root.on("input change", ".dd-editor input, .dd-editor select", e => {
                this.dirty = true;
                if ($(e.target).closest(".dd-hours-builder").length) {
                    this.hoursChanged = true;
                    this.$root.find('.dd-schedule-state').text('Unsaved changes. Save working hours to update the calendar.');
                }
            });
        }
        leaveDraft(fn) {
            if (this.saving) return;
            if (this.dirty) frappe.confirm("Discard unsaved availability changes?", () => {this.dirty = false; fn();}, () => {
                this.$root.find(".dd-date").val(this.date);
            });
            else fn();
        }
        async show() { if (!this.saving && !this.dirty) await this.refresh(); }
        async refresh() {
            if (!this.owner.checkSessionUser()) return;
            const serial = ++this.serial;
            this.$root.find(".dd-message").prop("hidden", false).text("Loading doctors...");
            try {
                const data = await frappe.xcall(`${API}.list_doctors`);
                if (!this.owner.checkSessionUser(data.user)) return;
                if (serial !== this.serial) return;
                this.doctors = data.doctors;
                this.$root.find(".ac-topbar h1").text(data.own_profile_only ? "My profile" : "Doctors");
                this.$root.find(".ac-topbar .ac-subtitle").text(data.own_profile_only ? "Your doctor details and availability" : "Doctor details and availability");
                this.renderDiseaseFilter();
                if (!this.doctors.some(d => d.id === this.selected)) this.selected = this.doctors[0]?.id;
                this.renderList();
                if (this.selected) await this.load();
                else {this.$root.find(".dd-detail").prop("hidden", true); this.$root.find(".dd-message").text("No doctors are available to your account.");}
            } catch (e) {if (serial === this.serial) this.$root.find(".dd-message").text("Could not load doctors. Check your connection and access, then refresh.");}
        }
        renderDiseaseFilter() {
            const $filter = this.$root.find("#dd-disease");
            const selected = $filter.val();
            const diseases = [...new Set(this.doctors.flatMap(d => d.diseases || []))]
                .filter(Boolean).sort((a, b) => a.localeCompare(b));
            $filter.html('<option value="">All diseases</option>' + diseases.map(disease =>
                `<option value="${esc(disease)}">${esc(disease)}</option>`).join(""));
            $filter.val(diseases.includes(selected) ? selected : "");
        }
        renderList() {
            const query = this.$root.find("#dd-search").val().trim().toLowerCase();
            const disease = this.$root.find("#dd-disease").val();
            const doctors = this.doctors.filter(d => (!disease || (d.diseases || []).includes(disease)) &&
                [d.name, ...(d.diseases || []), d.phone].join(" ").toLowerCase().includes(query));
            this.$root.find(".dd-list").html(doctors.length ? doctors.map(d => `<button class="dd-person ${d.id === this.selected ? "selected" : ""}" data-practitioner="${esc(d.id)}" aria-pressed="${d.id === this.selected}">
                ${avatar(d, "dd-avatar")}
                <span><strong>${esc(d.name)}</strong><small>${esc(d.status)}</small></span></button>`).join("") : '<p class="dd-empty">No matching doctors.</p>');
        }
        async load() {
            if (!this.owner.checkSessionUser()) return;
            if (!this.selected) return;
            const serial = ++this.serial;
            this.$root.find(".dd-message").prop("hidden", false).text("Loading doctor availability...");
            this.$root.find(".dd-detail").prop("hidden", true);
            try {
                const period = moment(this.date);
                const start = this.mode === "date" ? period.clone().startOf("month").startOf("isoWeek") : period.clone().startOf("isoWeek");
                const end = this.mode === "date" ? start.clone().add(41,"days") : period.clone().endOf("isoWeek");
                const data = await frappe.xcall(`${API}.get_doctor`, {practitioner_id: this.selected, date: this.date,
                    range_start: start.format("YYYY-MM-DD"), range_end: end.format("YYYY-MM-DD")});
                if (!this.owner.checkSessionUser(data.user)) return;
                if (!Array.isArray(data.calendar_days)) throw new Error('Calendar response missing saved working hours');
                if (serial !== this.serial) return;
                this.data = data; this.dirty = false;
                this.renderList(); this.renderDetail();
                this.$root.find(".dd-message").prop("hidden", true);
            } catch (e) {if (serial === this.serial) this.$root.find(".dd-message").text("Could not load availability. Refresh to try again.");}
        }
        renderDetail() {
            const d = this.data.doctor;
            this.$root.find(".dd-calendar").fullCalendar("destroy");
            this.$root.find(".dd-detail").prop("hidden", false).html(`<section class="dd-profile-card"><div class="dd-profile">${avatar(d, "dd-profile-avatar")}<div><h2>${esc(d.name)}</h2>
                <p>${esc([d.qualification, d.hospital].filter(Boolean).join(" · ") || "Healthcare practitioner")}</p>
                <div class="dd-specialties" aria-label="Diseases">${(d.diseases || []).length ? d.diseases.map(disease => `<span>${esc(disease)}</span>`).join("") : '<span>No diseases selected</span>'}</div></div>
                ${d.can_edit ? '<button class="ac-btn" data-dd="edit-diseases">Select diseases</button>' : ""}<span class="dd-status">${esc(d.status)}</span><button class="ac-btn" data-dd="profile">${d.can_edit ? "Edit doctor details" : "View doctor details"}</button></div>
                <div class="dd-contact"><span>Phone: ${esc(d.phone || "Not provided")}</span><span>Email: ${esc(d.email || "Not provided")}</span></div></section>
                <div class="dd-summary">
                <section class="dd-about" aria-labelledby="dd-about-title">
                    <div class="dd-about-heading"><h3 id="dd-about-title">About Doctor</h3>
                        ${d.can_edit ? '<button class="ac-btn" data-dd="edit-about">Edit About Doctor</button>' : ""}</div>
                    <p class="dd-about-text" ${d.about_doctor ? "" : 'data-empty="true"'}>${esc(d.about_doctor || "No information added yet.")}</p>
                </section>
                <section class="dd-about" aria-labelledby="dd-experience-title">
                    <h3 id="dd-experience-title">Experience &amp; rating</h3>
                    <dl class="dd-charge-list">
                        <div><dt>Experience</dt><dd data-metric="experience">${esc(d.experience_years)} years</dd></div>
                        <div><dt>Rating</dt><dd data-metric="rating">${esc(d.doctor_rating)} / 5</dd></div>
                    </dl>
                    ${d.can_edit ? '<button class="ac-btn" data-dd="edit-metrics">Edit experience &amp; rating</button>' : ""}
                </section>
                </div>
                <fieldset class="dd-online-setting" ${d.can_edit ? "" : "disabled"}>
                    <legend style="font-size:16px">Appointment types, prices &amp; availability</legend>
                    <p class="dd-note">Enable OPD, Online, or both, and set the charge for each consultation.</p>
                    <div class="dd-appointment-settings">
                        <section class="dd-appointment-card" aria-label="OPD appointment settings">
                            <label class="dd-appointment-toggle"><input type="checkbox" class="dd-opd-enabled" ${d.accepts_opd_appointments ? "checked" : ""}> OPD (in-person)</label>
                            <p class="dd-note">Allow in-person appointments.</p>
                            <label class="dd-price-label" for="dd-opd-price">OPD consultation charge</label>
                            <input id="dd-opd-price" class="form-control" type="number" min="0" step="0.01" value="${esc(d.op_consulting_charge)}">
                        </section>
                        <section class="dd-appointment-card" aria-label="Online appointment settings">
                            <label class="dd-appointment-toggle"><input type="checkbox" class="dd-online-enabled" ${d.accepts_online_appointments ? "checked" : ""}> Online</label>
                            <p class="dd-note">Allow online consultations in the mobile app.</p>
                            <label class="dd-price-label" for="dd-online-price">Online consultation charge</label>
                            <input id="dd-online-price" class="form-control" type="number" min="0" step="0.01" value="${esc(d.online_consulting_charge)}">
                        </section>
                    </div>
                    <button class="ac-btn ac-primary" data-dd="save-appointment-modes">Save appointment settings</button>
                    <div class="dd-online-error" role="alert"></div>
                </fieldset>
                <section class="dd-online-setting dd-google-setting" aria-label="Doctor Google co-host setup" ${d.accepts_online_appointments?'':'hidden'}>
                    <h3>Google account for online meetings</h3>
                    <p class="dd-note">Enter the Google email this doctor will use for meetings, then verify it with Google. It can differ from the clinic login email. The app configures co-host access and automatic recording when approving each consultation.</p>
                    <label for="dd-google-email">Google co-host email</label>
                    <input id="dd-google-email" class="form-control" type="email" required autocomplete="off" value="${esc(d.google_setup?.email || '')}" ${d.can_edit?'':'disabled'}>
                    <div class="dd-google-actions">
                        ${d.google_setup?.can_verify?'<button class="ac-btn ac-primary" data-dd="google-verify">Verify with Google</button>':'<small>Profile edit permission is required to verify this Google account.</small>'}
                    </div>
                    <p role="status" class="dd-google-state ${d.google_setup?.ready?'text-success':'text-warning'}"><strong>${esc(d.google_setup?.verified ? 'Google email verified' : 'Email verification needed')}</strong><br>${esc(d.google_setup?.message || '')}</p>
                    <div class="dd-google-error text-danger" role="alert"></div>
                </section>
                <div class="dd-mode" role="group" aria-label="Availability editing mode">
                    <button class="ac-btn dd-setting" data-dd="weekly"><strong>Working Schedule</strong><span>Set weekly days and working hours</span></button>
                    <button class="ac-btn dd-setting" data-dd="date"><strong>Leave / Holiday</strong><span>Mark a single day or a date range</span></button>
                </div>
                <div class="dd-editor"></div>
                <div class="dd-toolbar"><div><h2>${this.mode === "date" ? `Leave & availability · ${esc(moment(this.date).format("MMMM YYYY"))}` : "Working schedule calendar"}</h2><small>${esc(this.data.timezone)} · ${this.mode === "date" ? "Click a day or drag across dates to select leave" : "Saved weekly working hours"}</small></div>
                    <div class="dd-date-actions"><button class="ac-btn" data-dd="prev" aria-label="Previous ${this.mode === "date" ? "month" : "week"}">‹</button><input class="dd-date ac-queue-date" type="date" value="${this.date}" aria-label="Availability date">
                    <button class="ac-btn" data-dd="next" aria-label="Next ${this.mode === "date" ? "month" : "week"}">›</button><button class="ac-btn" data-dd="today">Today</button></div></div>
                ${d.status !== "Active" ? '<p class="dd-note">This doctor is inactive. Their time slots cannot be booked.</p>' : ""}
                <div class="dd-calendar"></div><div class="dd-key"><span>Available</span><span class="dd-leave-key">Leave / Holiday</span><span class="dd-off-key">Weekly off</span></div>
                ${!this.data.schedules.some(s => !s.disabled && s.slots.length) && !this.data.week_exceptions.some(e => e.slots.length) ? '<p class="dd-note">No working hours configured. Add a working schedule above.</p>' : ""}`);
            this.updatePriceRequirements();
            const events = this.data.calendar_days.map(day => ({
                title: day.status === 'working' ? 'Available' : day.status === 'leave' ? 'Leave / Holiday' : day.status === 'inactive' ? 'Inactive' : 'Weekly off',
                start: day.date, allDay: true,
                color: day.status === 'working' ? '#11665e' : day.status === 'leave' ? '#9f2d49' : '#526278'
            }));
            const choose = (value, last=value) => this.leaveDraft(() => {
                this.date = value.format("YYYY-MM-DD"); this.leaveStart = this.date; this.leaveEnd = last.format("YYYY-MM-DD");
                this.leaveRange = this.leaveStart !== this.leaveEnd; this.mode = "date"; this.load();
            });
            this.$root.find(".dd-calendar").fullCalendar({header: false, defaultView: this.mode === "date" ? "month" : "basicWeek", defaultDate: this.date, firstDay: 1,
                height: this.mode === "date" ? 520 : 230, editable: false, displayEventTime: false,
                selectable: this.mode === "date", select: (first,last)=>choose(first,last.clone().subtract(1,"day")),
                columnFormat: this.mode === "date" ? "ddd" : "ddd D MMM", timeFormat: "h:mm A", events,
                dayClick: this.mode === "date" ? undefined : value=>choose(value), eventClick: e => choose(e.start),
                dayRender: (date, cell) => {
                    const value=date.format("YYYY-MM-DD"), day=this.data.calendar_days.find(item=>item.date===value);
                    const event=events.find(item=>item.start===value);
                    if (day && event) {
                        cell.addClass(`dd-status-${day.status}`).attr({tabindex:0,role:'button',
                            'aria-label':`${event.title}, ${date.format('D MMM YYYY')}`});
                        $('<span class="dd-date-status" aria-hidden="true"></span>').text(event.title).appendTo(cell);
                        cell.on('keydown',e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();choose(date);}});
                    }
                    if (this.mode === "date" && this.leaveStart ? value>=this.leaveStart && value<=(this.leaveRange?this.leaveEnd:this.leaveStart) : value===this.date) cell.addClass("dd-selected-day");
                },
                // Status belongs to the whole date cell, not a slot/event bar.
                eventRender: () => false});
            // Month date numbers sit in a separate layer above the coloured cells.
            for (const day of this.data.calendar_days) {
                this.$root.find(`.dd-calendar .fc-day-top[data-date="${day.date}"]`).addClass(`dd-status-${day.status}`);
            }
            this.renderEditor();
        }
        renderEditor() {
            if (this.mode === "date") return this.renderLeaveEditor();
            const data = this.data;
            this.hoursChanged = false;
            if (!data.schedules.some(s => s.id === this.scheduleId)) {
                this.scheduleId = (data.schedules.find(s => !s.disabled) || data.schedules[0])?.id;
            }
            const schedule = data.schedules.find(s => s.id === this.scheduleId);
            const pattern = this.workingHours(schedule);
            const canEdit = schedule ? schedule.can_edit : data.can_create_schedule;
            this.draftSlots = schedule?.slots || [];
            this.draftDisabled = schedule?.disabled || 0;
            this.$root.find(".dd-mode .ac-btn").removeClass("ac-primary").filter('[data-dd="weekly"]').addClass("ac-primary");
            this.$root.find(".dd-editor").html(`<fieldset ${canEdit ? "" : "disabled"}>
                <div class="dd-hours-builder"><h4>Set working days and hours</h4>
                    <p class="dd-note dd-schedule-state">${pattern.custom ? 'Saved hours include breaks or vary by day, as shown in the calendar. Enter new hours below only to replace them.' : schedule?.slots.length ? 'Saved working hours are shown in the calendar.' : 'No working schedule saved yet. Choose your hours and save to update the calendar.'}</p>
                    <div class="dd-working-days" role="group" aria-label="Working days">${days.map(day => `<label><input type="checkbox" class="dd-working-day" value="${day}" ${pattern.days.includes(day) ? "checked" : ""}>${day.slice(0, 3)}</label>`).join("")}</div>
                    <div class="dd-hours-fields"><label>Start time<input type="time" class="dd-hours-from" value="${pattern.from}" required></label>
                        <label>End time<input type="time" class="dd-hours-to" value="${pattern.to}" required></label>
                        <label>Appointment length<select class="dd-slot-minutes">${[...new Set([10, 15, 20, 30, 60, pattern.minutes])].sort((a,b)=>a-b).map(n => `<option value="${n}" ${n === pattern.minutes ? "selected" : ""}>${n} minutes</option>`).join("")}</select></label>
                    </div>
                </div></fieldset>
                ${canEdit ? "" : '<p class="dd-note">You have view-only access to this availability.</p>'}
                <p class="dd-note">Availability changes affect new bookings; existing appointments are kept.</p>
                <div class="dd-error" role="alert"></div><div class="dd-save-actions">${canEdit ? '<button class="ac-btn ac-primary" data-dd="save">Save weekly schedule</button>' : ""}
                <button class="ac-btn" data-dd="reset">Reset changes</button></div>`);
        }
        renderLeaveEditor() {
            const today = frappe.datetime.get_today(), start = this.leaveStart || (this.date < today ? today : this.date);
            this.$root.find(".dd-mode .ac-btn").removeClass("ac-primary").filter('[data-dd="date"]').addClass("ac-primary");
            this.$root.find(".dd-editor").html(`<h3>Leave / Holiday</h3><p class="dd-note">Select dates below or mark them on the calendar. This doctor will be unavailable for the entire selected period.</p>
                <fieldset ${this.data.can_manage_leave ? "" : "disabled"}><div class="dd-hours-fields">
                    <label>Leave period<select class="dd-leave-mode"><option value="single" ${!this.leaveRange?"selected":""}>Single day</option><option value="range" ${this.leaveRange?"selected":""}>Date range</option></select></label>
                    <label>Date / From<input class="dd-leave-start" type="date" min="${today}" value="${start}" required></label>
                    <label class="dd-leave-end-label" ${!this.leaveRange?"hidden":""}>To (inclusive)<input class="dd-leave-end" type="date" min="${today}" value="${this.leaveEnd || start}" required></label>
                    <button class="ac-btn ac-primary" data-dd="save-leave">Mark Leave / Holiday</button>
                    <button class="ac-btn" data-dd="remove-leave">Remove leave</button>
                </div></fieldset><p class="dd-note">Leave overrides working hours. Existing appointments are kept. Removing leave restores the regular schedule.</p>
                ${this.data.can_manage_leave?"":'<p class="dd-note">You have view-only access to leave settings.</p>'}<div class="dd-error" role="alert"></div>`);
        }
        async saveLeave(remove=false) {
            if (this.saving) return;
            const inputs=this.$root.find('.dd-leave-start, .dd-leave-end:visible').toArray();
            if (!inputs.every(input=>input.reportValidity())) return;
            const start=this.$root.find('.dd-leave-start').val(), end=this.leaveRange?this.$root.find('.dd-leave-end').val():start;
            if(end<start){this.$root.find('.dd-error').text('End date must be on or after start date.');return;}
            this.saving=true; this.$root.find('button, input, select').prop('disabled',true);
            try {
                const range={practitioner_id:this.selected,start_date:start,end_date:end};
                const preview=await frappe.xcall(`${API}.get_leave_range`,range);
                await frappe.xcall(`${API}.save_leave_range`,{...range,doctor_modified:preview.doctor_modified,expected_versions:preview.versions,remove:remove?1:0});
                this.date=start; this.leaveStart=start; this.leaveEnd=end; this.dirty=false;
                frappe.show_alert({message:remove?'Leave removed':'Leave / holiday saved',indicator:'green'});
                await this.load();
            } catch(e){this.$root.find('.dd-error').text('Leave was not saved. Review the error and try again.');}
            finally{this.saving=false;this.$root.find('button, input, select').prop('disabled',false);}
        }
        workingHours(schedule) {
            const fallback = {days: days.slice(0, 5), from: "10:00", to: "17:00", minutes: 30};
            if (!schedule?.slots.length) return fallback;
            const minutes = value => {const [h,m] = time(value).split(":").map(Number); return h*60+m;};
            const groups = days.map(day => schedule.slots.filter(row => row.day === day).sort((a,b)=>time(a.from_time).localeCompare(time(b.from_time)))).filter(rows=>rows.length);
            const first = groups[0], step = minutes(first[0].to_time)-minutes(first[0].from_time);
            if (step < 5 || step > 240 || groups.some(rows =>
                time(rows[0].from_time) !== time(first[0].from_time) || time(rows.at(-1).to_time) !== time(first.at(-1).to_time) ||
                rows.some((row,i) => minutes(row.to_time)-minutes(row.from_time) !== step ||
                    (row.maximum_appointments || 1) !== 1 || (i && time(rows[i-1].to_time) !== time(row.from_time))))) return {
                        days:groups.map(rows=>rows[0].day),from:'',to:'',minutes:30,custom:true};
            return {days: groups.map(rows=>rows[0].day), from: time(first[0].from_time), to: time(first.at(-1).to_time), minutes: step};
        }
        async applyHours() {
            if (this.saving) return;
            const $builder = this.$root.find(".dd-hours-builder");
            if (!$builder.find("input[type=time]").toArray().every(input => input.reportValidity())) return;
            const weekdays = $builder.find(".dd-working-day:checked").toArray().map(input => input.value);
            if (!weekdays.length) {this.$root.find(".dd-error").text("Select at least one working day."); return;}
            this.saving = true;
            this.$root.find("button, input, select").prop("disabled", true);
            try {
                const result = await frappe.xcall(`${API}.preview_weekly`, {practitioner_id: this.selected, weekdays,
                    from_time: $builder.find(".dd-hours-from").val(), to_time: $builder.find(".dd-hours-to").val(),
                    slot_minutes: Number($builder.find(".dd-slot-minutes").val())});
                this.draftSlots = result.slots;
                this.draftDisabled = 0;
                this.$root.find(".dd-error").text("");
                this.hoursChanged = false;
                this.dirty = true;
                return true;
            } catch (e) {this.$root.find(".dd-error").text("Could not prepare weekly hours. Check that the hours fit complete appointments and no more than 350 slots."); return false;}
            finally {this.saving = false; this.$root.find("button, input, select").prop("disabled", false);}
        }
        action(action) {
            if (action.startsWith('google-')) return this.googleSetup(action);
            if (this.saving) return;
            if (action === "edit-diseases") return this.editDiseases();
            if (action === "edit-about") return this.editAbout();
            if (action === "edit-metrics") return this.editMetrics();
            if (action === "save-appointment-modes") return this.leaveDraft(() => this.saveAppointmentModes());
            if (action === "refresh") return this.leaveDraft(() => this.refresh());
            if (action === "profile") return this.leaveDraft(() => {
                const doctor = this.data.doctor;
                if (doctor.can_open_profile) return frappe.set_route("Form", "Healthcare Practitioner", this.selected);
                const dialog = new frappe.ui.Dialog({title: "Doctor details", fields: [
                    ["name", "Name"], ["qualification", "Qualification"], ["department", "Department"],
                    ["hospital", "Hospital"], ["phone", "Phone"], ["email", "Email"], ["status", "Status"],
                ].map(([key, label]) => ({fieldname:key, label, fieldtype:"Data", read_only:1, default:doctor[key] || ""}))});
                dialog.show();
            });
            if (["prev", "next", "today"].includes(action)) return this.leaveDraft(() => {
                this.date = action === "today" ? frappe.datetime.get_today() : moment(this.date).add(action === "next" ? 1 : -1, this.mode === "date" ? "months" : "weeks").format("YYYY-MM-DD"); this.load();
            });
            if (["weekly", "date"].includes(action)) return this.leaveDraft(() => {this.mode = action; this.load();});
            if (action === "save-leave") return this.saveLeave();
            if (action === "remove-leave") return this.saveLeave(true);
            if (action === "reset") return this.leaveDraft(() => this.load());
            if (action === "save") return this.save();
        }
        editMetrics() {
            const doctor = this.data.doctor;
            if (!doctor.can_edit) return;
            const dialog = new frappe.ui.Dialog({
                title: "Doctor experience & rating",
                fields: [
                    {fieldname: "experience_years", label: "Experience (years)", fieldtype: "Float", default: doctor.experience_years, reqd: 1},
                    {fieldname: "doctor_rating", label: "Rating (0–5)", fieldtype: "Float", default: doctor.doctor_rating, reqd: 1,
                        description: "Manually managed rating from 0 to 5."},
                    {fieldname: "save_error", fieldtype: "HTML", options: '<div role="alert" class="text-danger"></div>'}
                ],
                primary_action_label: "Save",
                primary_action: async values => {
                    if (this.saving) return;
                    const $error = dialog.fields_dict.save_error.$wrapper.find('[role="alert"]');
                    const fields = ['experience_years', 'doctor_rating'];
                    if (fields.some(field => !Number.isFinite(Number(values[field])) || Number(values[field]) < 0) || Number(values.doctor_rating) > 5) {
                        $error.text("Enter non-negative experience and a rating between 0 and 5.");
                        return;
                    }
                    this.saving = true;
                    $error.text("");
                    dialog.get_primary_btn().prop("disabled", true);
                    try {
                        const result = await frappe.xcall(`${API}.set_profile_metrics`, {
                            practitioner_id: doctor.id, doctor_modified: doctor.modified,
                            metrics_modified: doctor.metrics_modified,
                            op_consulting_charge: doctor.op_consulting_charge, online_consulting_charge: doctor.online_consulting_charge,
                            ...Object.fromEntries(fields.map(field => [field, values[field]]))
                        });
                        Object.assign(doctor, result);
                        const listed = this.doctors.find(item => item.id === doctor.id);
                        if (listed) Object.assign(listed, result);
                        if (this.data.doctor.id === doctor.id) {
                            this.$root.find('[data-metric="experience"]').text(`${result.experience_years} years`);
                            this.$root.find('[data-metric="rating"]').text(`${result.doctor_rating} / 5`);
                        }
                        dialog.hide();
                        frappe.show_alert({message: "Doctor experience and rating saved", indicator: "green"});
                    } catch (e) {
                        $error.text("Changes were not saved. Review the error, or refresh doctor details if they changed, then try again.");
                    } finally {
                        this.saving = false;
                        dialog.get_primary_btn().prop("disabled", false);
                    }
                }
            });
            dialog.show();
        }
        async editDiseases() {
            const doctor = this.data.doctor;
            if (!doctor.can_edit) return;
            const catalogue = await frappe.xcall("mobile_app.disease_settings.get_settings");
            const rows = catalogue.names.map(name=>({name}));
            const dialog = new frappe.ui.Dialog({title:"Select diseases", fields:[{
                fieldname:"diseases", label:"Diseases", fieldtype:"MultiCheck",
                options:rows.map(row=>({label:row.name, value:row.name, checked:doctor.diseases.includes(row.name)}))
            }], primary_action_label:"Save", primary_action:async values=>{
                dialog.disable_primary_action();
                try {
                    const result = await frappe.xcall(`${API}.set_diseases`, {practitioner_id:doctor.id, doctor_modified:doctor.modified, diseases:values.diseases || []});
                    Object.assign(doctor,result);
                    const listed=this.doctors.find(item=>item.id===doctor.id);
                    if(listed) Object.assign(listed,result);
                    this.$root.find('.dd-specialties').html(result.diseases.map(name=>`<span>${esc(name)}</span>`).join('') || '<span>No diseases selected</span>');
                    this.renderDiseaseFilter(); this.renderList(); dialog.hide();
                    frappe.show_alert({message:"Diseases saved",indicator:"green"});
                } finally {dialog.enable_primary_action();}
            }});
            dialog.show();
        }
        editAbout() {
            const doctor = this.data.doctor;
            if (!doctor.can_edit) return;
            const dialog = new frappe.ui.Dialog({
                title: "About Doctor",
                fields: [{fieldname: "about_doctor", label: "About Doctor", fieldtype: "Small Text",
                    default: doctor.about_doctor || "", description: "Introduce the doctor, their experience, and areas of expertise."},
                    {fieldname: "save_error", fieldtype: "HTML", options: '<div role="alert" class="text-danger"></div>'}],
                primary_action_label: "Save",
                primary_action: async values => {
                    if (this.saving) return;
                    this.saving = true;
                    dialog.fields_dict.save_error.$wrapper.find('[role="alert"]').text("");
                    dialog.get_primary_btn().prop("disabled", true);
                    try {
                        const result = await frappe.xcall(`${API}.set_about_doctor`, {
                            practitioner_id: doctor.id, doctor_modified: doctor.modified,
                            about_doctor: values.about_doctor || ""
                        });
                        Object.assign(doctor, result);
                        const listed = this.doctors.find(item => item.id === doctor.id);
                        if (listed) Object.assign(listed, result);
                        // Update only the profile text so unsaved schedule edits remain intact.
                        if (this.data.doctor.id === doctor.id) {
                            this.$root.find(".dd-about-text").text(result.about_doctor || "No information added yet.")
                                .attr("data-empty", result.about_doctor ? null : "true");
                        }
                        dialog.hide();
                        frappe.show_alert({message: "About Doctor saved", indicator: "green"});
                    } catch (e) {
                        dialog.fields_dict.save_error.$wrapper.find('[role="alert"]').text(
                            "About Doctor was not saved. Refresh doctor details if they changed, then try again.");
                    } finally {
                        this.saving = false;
                        dialog.get_primary_btn().prop("disabled", false);
                    }
                }
            });
            dialog.show();
        }
        async googleSetup(action) {
            if(this.googleBusy || this.saving || action!=='google-verify')return;
            const doctor=this.data.doctor, setup=doctor.google_setup || {};
            const input=this.$root.find('#dd-google-email')[0];
            if(!input?.reportValidity())return;
            const email=String(input.value || '').trim().toLowerCase();
            this.updatePriceRequirements();
            if(!this.$root.find('.dd-online-enabled').prop('checked')) {
                this.$root.find('.dd-google-error').text('Enable Online to verify this Google email.');return;
            }
            if(!this.$root.find('#dd-opd-price, #dd-online-price').toArray().every(field=>field.reportValidity()))return;
            const appointmentSettings={doctor_modified:doctor.modified,
                opd_enabled:this.$root.find('.dd-opd-enabled').prop('checked')?1:0,online_enabled:1,
                op_consulting_charge:this.$root.find('#dd-opd-price').val(),
                online_consulting_charge:this.$root.find('#dd-online-price').val(),
                metrics_modified:doctor.metrics_modified};
            clearTimeout(this.googleTimer);
            const epoch=this.googleVerificationEpoch=(this.googleVerificationEpoch || 0)+1;
            const popup=window.open('about:blank','_blank');
            if(popup){popup.opener=null;popup.document.body.textContent='Preparing Google verification...';}
            this.googleBusy=true;
            let waiting=false;
            this.$root.find('fieldset.dd-online-setting').prop('disabled',true);
            this.$root.find('.dd-google-actions button').prop('disabled',true);
            this.$root.find('.dd-google-error').empty();
            const api='mobile_app.doctor_google_account';
            try {
                const saved=await frappe.xcall(`${api}.save_email`,{practitioner:doctor.id,email,expected_revision:setup.revision || ''});
                doctor.google_setup=saved;
                this.showGoogleState(saved);
                const result=await frappe.xcall(`${api}.verify`,{practitioner:doctor.id,expected_revision:saved.revision,
                    appointment_settings:JSON.stringify(appointmentSettings)});
                if(result?.url) {
                    if(popup && !popup.closed) {
                        popup.location.href=result.url;
                        waiting=true;
                        this.$root.find('.dd-google-state').removeClass('text-success').addClass('text-warning').text('Finish verification in the Google window. Appointment settings will save automatically after verification.');
                        this.waitForGoogleVerification(doctor.id,saved.revision,email,popup,epoch);
                    } else window.location.href=result.url;
                }
            } catch(error) {
                if(popup && !popup.closed)popup.close();
                this.$root.find('.dd-google-error').text('Google verification could not finish. Review the error and retry.');
            } finally {
                if(!waiting)this.finishGoogleVerification();
            }
        }
        finishGoogleVerification() {
            this.googleBusy=false;
            this.$root.find('.dd-google-actions button').prop('disabled',false);
            this.$root.find('fieldset.dd-online-setting').prop('disabled',!this.data.doctor.can_edit);
        }
        showGoogleState(setup) {
            this.$root.find('.dd-google-state').toggleClass('text-success',!!setup.verified).toggleClass('text-warning',!setup.verified)
                .html(`<strong>${esc(setup.verified?'Google email verified':'Email verification needed')}</strong><br>${esc(setup.message || '')}`);
        }
        waitForGoogleVerification(practitioner,revision,email,popup,epoch) {
            const deadline=Date.now()+10*60*1000;
            const poll=async()=>{
                if(epoch!==this.googleVerificationEpoch)return;
                if(this.selected!==practitioner || !this.$root.is(':visible') || !this.owner.checkSessionUser()) {
                    this.finishGoogleVerification();return;
                }
                try {
                    const result=await frappe.xcall('mobile_app.doctor_google_account.get_status',{practitioner});
                    if(epoch!==this.googleVerificationEpoch)return;
                    if(this.selected!==practitioner){this.finishGoogleVerification();return;}
                    if(result.email!==email) {
                        this.$root.find('.dd-google-error').text('The saved email changed. Refresh this profile before verifying again.');
                        this.finishGoogleVerification();
                        return;
                    }
                    if(result.verified && result.revision!==revision) {
                        this.data.doctor.google_setup=result;
                        Object.assign(this.data.doctor,result.appointment_settings || {});
                        this.showGoogleState(result);
                        this.$root.find('.dd-online-error').empty();
                        this.finishGoogleVerification();
                        frappe.show_alert({message:'Google email verified and appointment settings saved',indicator:'green'});
                        return;
                    }
                    if(popup.closed || Date.now()>deadline) {
                        this.data.doctor.google_setup=result;
                        this.showGoogleState(result);
                        this.$root.find('.dd-google-error').text('Verification was not completed. Click Verify with Google to retry.');
                        this.finishGoogleVerification();
                        return;
                    }
                } catch(error) {
                    this.$root.find('.dd-google-error').text('Could not check verification. Refresh the doctor profile to see its saved status.');
                    this.finishGoogleVerification();
                    return;
                }
                this.googleTimer=setTimeout(poll,5000);
            };
            this.googleTimer=setTimeout(poll,3000);
        }
        updatePriceRequirements() {
            this.$root.find('.dd-google-setting').prop('hidden', !this.$root.find('.dd-online-enabled').prop('checked'));
            for (const mode of ['opd', 'online']) {
                const required = this.$root.find(`.dd-${mode}-enabled`).prop('checked');
                this.$root.find(`#dd-${mode}-price`).prop('required', required).attr('aria-required', String(required));
            }
        }
        async saveAppointmentModes() {
            if (this.saving || !this.data.doctor.can_edit) return;
            this.updatePriceRequirements();
            const prices = this.$root.find('#dd-opd-price, #dd-online-price').toArray();
            if (!prices.every(input => input.reportValidity())) return;
            const opdPrice = this.$root.find('#dd-opd-price').val();
            const onlinePrice = this.$root.find('#dd-online-price').val();
            const onlineEnabled = this.$root.find('.dd-online-enabled').prop('checked');
            const opdEnabled = this.$root.find('.dd-opd-enabled').prop('checked');
            this.saving = true;
            this.$root.find('.dd-online-setting').prop('disabled', true);
            try {
                await frappe.xcall(`${API}.set_appointment_modes`, {
                    practitioner_id: this.selected, doctor_modified: this.data.doctor.modified,
                    opd_enabled: opdEnabled ? 1 : 0, online_enabled: onlineEnabled ? 1 : 0,
                    op_consulting_charge: opdPrice, online_consulting_charge: onlinePrice,
                    metrics_modified: this.data.doctor.metrics_modified
                });
                await this.load();
                frappe.show_alert({message: 'Appointment settings saved', indicator: 'green'});
            } catch (e) {
                this.$root.find('.dd-online-error').text('Appointment settings were not saved. Refresh doctor details and try again.');
            } finally {
                this.saving = false;
                this.$root.find('.dd-online-setting').prop('disabled', !this.data.doctor.can_edit);
            }
        }
        async save() {
            if (this.saving || this.mode !== "weekly") return;
            const schedule = this.data.schedules.find(s => s.id === this.scheduleId);
            if ((this.hoursChanged || !schedule) && !(await this.applyHours())) return;
            this.$root.find(".dd-error").text("");
            this.saving = true;
            this.$root.find("button, input, select").prop("disabled", true);
            try {
                const args = {practitioner_id: this.selected, doctor_modified: this.data.doctor.modified,
                    slots: this.draftSlots, schedule_id: schedule?.id, schedule_modified: schedule?.modified, disabled: this.draftDisabled};
                const result = await frappe.xcall(`${API}.save_weekly`, args);
                this.scheduleId = result.schedule_id;
                this.dirty = false;
                frappe.show_alert({message: "Doctor availability saved", indicator: "green"});
                await this.load();
            } catch (e) {this.$root.find(".dd-error").text("Availability was not saved. Review the error and try again. Refresh if another user changed this schedule.");}
            finally {
                this.saving = false;
                this.$root.find("button, input, select").prop("disabled", false);
                // A failed request must retain the unsaved form; fieldsets preserve read-only access.
            }
        }
    };
})();
