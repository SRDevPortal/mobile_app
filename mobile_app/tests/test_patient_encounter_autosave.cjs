const test = require('node:test');
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const source = fs.readFileSync(__dirname + '/../public/js/patient_encounter_autosave.js', 'utf8');

function fixture(settings = {enabled: true, delay_seconds: 30}) {
    let finishManual;
    let now = 0, serial = 0, auto = 0, manual = 0, marker, handler, resolveSettings, rejectSettings;
    const timers = new Map(), events = {}, routes = [], alerts = [], calls = [];
    const frm = {
        doc: {name: 'PE-1', doctype: 'Patient Encounter', docstatus: 0, sr_encounter_type: 'Appointment'},
        is_new: () => false, is_dirty: () => Boolean(frm.doc.__unsaved),
        dirty() { frm.doc.__unsaved = 1; events['dirty.appointment_autosave'](); },
        async save() {
            manual++;
            if (frm.delayManual) await new Promise(resolve => { finishManual = resolve; });
            frm.doc.__unsaved = 0;
        },
        validate_and_save(action, callback, btn, onError, resolve) {
            assert.equal(action, 'Save'); auto++; marker = frm.doc.__opd_autosave; frm.doc.__unsaved = 0; resolve();
        },
        $wrapper: {on(names, ...args) { for (const name of names.split(' ')) events[name] = args.at(-1); }},
    };
    const frappe = {
        ui: {form: {on(doctype, events) { handler = events.refresh; }, close_grid_form() {}}},
        request: {ajax_count: 0}, router: {on(event, fn) { routes.push(fn); }},
        get_route: () => ['Form', 'Patient Encounter', frm.doc.name], show_alert: alert => alerts.push(alert),
        model: {get_all_docs: doc => [doc]}, meta: {docfield_list: {}},
        xcall(method) {
            calls.push(method);
            return new Promise((resolve, reject) => { resolveSettings = resolve; rejectSettings = reject; });
        },
    };
    const context = {frappe, window: {cur_frm: frm}, __: value => value,
        setTimeout(callback, ms) { const id = ++serial; timers.set(id, {at: now + ms, callback}); return id; },
        clearTimeout(id) { timers.delete(id); }};
    vm.createContext(context);
    vm.runInContext(`new Function(${JSON.stringify(source)})();`, context);
    handler(frm);
    if (settings !== null) resolveSettings(settings);
    return {frm, frappe, alerts, calls, finishManual: () => finishManual(), ready: frm._appointment_autosave.settings_ready,
        resolveSettings, rejectSettings, refresh: () => handler(frm), leave: () => routes.forEach(fn => fn()),
        input: () => events['input.appointment_autosave'](),
        get auto() { return auto; }, get manual() { return manual; }, get marker() { return marker; },
        async advance(ms) {
            now += ms;
            for (const [id, timer] of [...timers]) {
                if (timer.at <= now && timers.has(id)) { timers.delete(id); await timer.callback(); }
            }
        }};
}

test('settings control the delay and input restarts it', async () => {
    const f = fixture({enabled: true, delay_seconds: 60}); await f.ready; f.frm.dirty();
    await f.advance(59000); assert.equal(f.auto, 0);
    f.input(); await f.advance(59000); assert.equal(f.auto, 0);
    await f.advance(1000); assert.equal(f.auto, 1); assert.equal(f.marker, 1);
    assert.equal(f.frm.doc.__opd_autosave, undefined);
});
test('default settings wait thirty seconds, not one second', async () => {
    const f = fixture(); await f.ready; f.frm.dirty();
    await f.advance(1000); assert.equal(f.auto, 0);
    await f.advance(29000); assert.equal(f.auto, 1);
});
test('disabled autosave keeps manual Save immediate', async () => {
    const f = fixture({enabled: false, delay_seconds: 30}); await f.ready; f.frm.dirty();
    await f.advance(60000); assert.equal(f.auto, 0);
    await f.frm.save('Save'); assert.equal(f.manual, 1);
    await f.frm.save('Save'); assert.equal(f.manual, 2);
});
test('manual Save cancels scheduled autosave', async () => {
    const f = fixture(); await f.ready; f.frm.dirty(); await f.frm.save('Save');
    await f.advance(30000); assert.equal(f.auto, 0); assert.equal(f.manual, 1);
});
test('settings load before any autosave is scheduled', async () => {
    const f = fixture(null); f.frm.dirty(); await f.advance(60000); assert.equal(f.auto, 0);
    f.resolveSettings({enabled: true, delay_seconds: 10}); await f.ready;
    await f.advance(9999); assert.equal(f.auto, 0);
    await f.advance(1); assert.equal(f.auto, 1);
});
test('failed or invalid settings stop autosave and leave manual Save available', async () => {
    for (const settings of [null, {enabled: true, delay_seconds: 0}, {enabled: true, delay_seconds: 1.5},
        {enabled: true, delay_seconds: 3601}, {enabled: 'false', delay_seconds: 30}]) {
        const f = fixture(settings);
        if (settings === null) f.rejectSettings(new Error('offline'));
        await f.ready; f.frm.dirty(); await f.advance(60000); assert.equal(f.auto, 0);
        assert.match(f.alerts[0].message, /Use Save/);
        await f.frm.save('Save'); assert.equal(f.manual, 1);
    }
});
test('navigation cancels timers and refreshing does not add more requests', async () => {
    const f = fixture(); await f.ready; f.refresh(); f.refresh();
    assert.deepEqual(f.calls, ['mobile_app.autosave_settings.get_settings']);
    f.frm.dirty(); f.leave(); await f.advance(30000); assert.equal(f.auto, 0);
});
test('only existing draft appointments autosave', async () => {
    for (const change of [{docstatus: 1}, {docstatus: 2}, {sr_encounter_type: 'Order'}, {sr_encounter_type: 'Followup'}]) {
        const f = fixture(); await f.ready; Object.assign(f.frm.doc, change);
        f.frm.dirty(); await f.advance(30000); assert.equal(f.auto, 0);
    }
    const f = fixture(); await f.ready; f.frm.is_new = () => true;
    f.frm.dirty(); await f.advance(30000); assert.equal(f.auto, 0);
});
test('outstanding requests defer saves without changing the configured delay', async () => {
    const f = fixture(); await f.ready; f.frappe.request.ajax_count = 1; f.frm.dirty();
    await f.advance(30000); assert.equal(f.auto, 0);
    f.frappe.request.ajax_count = 0; await f.advance(29999); assert.equal(f.auto, 0);
    await f.advance(1); assert.equal(f.auto, 1);
});
test('mandatory fields still block autosave', async () => {
    const f = fixture(); await f.ready;
    f.frappe.meta.docfield_list['Patient Encounter'] = [{fieldname: 'patient'}];
    f.frappe.meta.get_docfield = () => ({fieldname: 'patient', reqd: 1});
    f.frappe.model.has_value = () => false;
    f.frm.dirty(); await f.advance(30000); assert.equal(f.auto, 0);
    assert.match(f.alerts[0].message, /required fields/);
});

test('manual validation blocks an autosave even before the AJAX request starts', async () => {
    const f = fixture(); await f.ready;
    f.frm.delayManual = true;
    f.frm.dirty();
    const save = f.frm.save('Save');
    await f.advance(30000);
    assert.equal(f.auto, 0);
    f.finishManual(); await save;
    await f.advance(30000);
    assert.equal(f.auto, 0);
    f.frm.dirty(); await f.advance(30000);
    assert.equal(f.auto, 1);
});

test('an in-flight autosave cleans up its original draft and schedules the next draft', async () => {
    const f = fixture(); await f.ready;
    const original = f.frm.doc, validate = f.frm.validate_and_save;
    let finish;
    f.frm.validate_and_save = (action, callback, btn, error, resolve) => { finish = resolve; };
    f.frm.dirty();
    const pending = f.advance(30000);
    assert.equal(original.__opd_autosave, 1);
    f.leave();
    f.frm.doc = {...original, name: 'PE-2', __opd_autosave: undefined};
    f.frm.dirty();
    finish(); await pending;
    assert.equal(original.__opd_autosave, undefined);
    f.frm.validate_and_save = validate;
    await f.advance(30000);
    assert.equal(f.auto, 1);
});
