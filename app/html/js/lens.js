/*
 * DataQLens: the lens (video channel) of a multilens camera that a page
 * shows and edits. Each lens has its own video, its own overlay data (MQTT
 * payloads carry "lens" from 0: lens N is N-1, missing means lens 1) and its
 * own scene, anomaly, stitch
 * and geospace settings, read and saved through the camera's lens endpoint.
 * A single-lens camera has lens 1 only: the page shows no lens selector, and
 * saves still go through lens?id=1, which applies them through Lens.c and not
 * Settings_Updated_Callback in main.c. Only a DataQ without app.device.lenses
 * (one from before multilens support) saves to settings.
 *
 *   DataQLens.init(app, { holder: element, onChange: function (lens) {} });
 *   if (await DataQLens.load(app))    // app.settings.scene etc. = the lens's
 *       render();                     // null: superseded, or nothing to show
 *   '<media-stream-player' + DataQLens.cameraAttr() + ...
 *   DataQLens.save({ scene: app.settings.scene }).done(...).fail(...);
 *   if (!DataQLens.matches(payload)) return;
 *
 * The selected lens comes from the page URL (?lens=N), else the one last
 * chosen on any page (localStorage), else the first lens.
 */
var DataQLens = (function () {
    var STORAGE_KEY = 'dataq.lens';
    /* The settings each lens has its own copy of, and what a lens without one has */
    var LENS_KEYS = { scene: {}, anomaly: {}, stitch: {}, markers: [], matrix: [] };

    var lenses   = [{ lens: 1, aspect: '16:9' }];
    var perLens  = false;   /* the camera has the lens endpoint */
    var selected = 1;
    var loaded   = true;    /* app.settings holds the selected lens's settings */
    var held     = 0;       /* the lens whose settings app.settings holds, 0 if none listed */
    var selectElement = null;
    var loadGeneration = 0;

    function readStored() {
        try { return parseInt(localStorage.getItem(STORAGE_KEY), 10); } catch (e) { return NaN; }
    }

    function store(lens) {
        try { localStorage.setItem(STORAGE_KEY, String(lens)); } catch (e) { /* private mode */ }
    }

    function fromUrl() {
        var m = /[?&]lens=(\d+)/.exec(location.search);
        return m ? parseInt(m[1], 10) : NaN;
    }

    /* Keep ?lens= in the address in step with the selector, so a reload shows the same lens */
    function updateUrl(lens) {
        if (!/[?&]lens=\d+/.test(location.search) || !window.history || !history.replaceState) return;
        try {
            history.replaceState(history.state, '',
                location.pathname + location.search.replace(/([?&]lens=)\d+/, '$1' + lens) + location.hash);
        } catch (e) { /* not allowed here */ }
    }

    function clamp(lens) {
        for (var i = 0; i < lenses.length; i++)
            if (lenses[i].lens === lens) return lens;
        return lenses[0].lens;
    }

    function toast(message, type) {
        if (typeof window.showToast === 'function') window.showToast(message, type);
        else console.warn(message);
    }

    function init(app, opts) {
        opts = opts || {};
        var device = (app && app.device) || {};
        var fallbackAspect = device.aspect || '16:9';
        var list = Array.isArray(device.lenses) ? device.lenses : null;
        perLens = !!list;
        lenses = (list || [])
            .map(function (l) {
                return { lens: parseInt(l && l.lens, 10), aspect: (l && l.aspect) || fallbackAspect };
            })
            .filter(function (l) { return l.lens >= 1; })
            .sort(function (a, b) { return a.lens - b.lens; });
        if (!lenses.length) lenses = [{ lens: 1, aspect: fallbackAspect }];

        var wanted = fromUrl();
        if (isNaN(wanted)) wanted = readStored();
        selected = clamp(wanted);
        /* GET app gives lens 1's settings at the top level */
        held = clamp(1) === 1 ? 1 : 0;
        selectElement = null;

        var holder = opts.holder;
        if (typeof holder === 'string') holder = document.querySelector(holder);
        if (holder && holder.jquery) holder = holder[0];
        if (!holder) return;
        holder.innerHTML = '';
        holder.style.display = lenses.length > 1 ? '' : 'none';
        if (lenses.length < 2) return;

        var select = document.createElement('select');
        select.className = 'form-select form-select-sm';
        select.style.width = 'auto';
        select.setAttribute('aria-label', 'Lens');
        select.title = 'The lens this page shows and edits';
        lenses.forEach(function (l) {
            var option = document.createElement('option');
            option.value = String(l.lens);
            option.textContent = 'Lens ' + l.lens;
            select.appendChild(option);
        });
        select.value = String(selected);
        select.addEventListener('change', function () {
            var lens = clamp(parseInt(select.value, 10));
            if (lens === selected) return;
            selected = lens;
            store(lens);
            updateUrl(lens);
            if (typeof opts.onChange === 'function') opts.onChange(lens);
        });
        holder.appendChild(select);
        selectElement = select;
    }

    /* Selects a lens without calling onChange */
    function reselect(lens) {
        selected = lens;
        store(lens);
        updateUrl(lens);
        if (selectElement) selectElement.value = String(lens);
    }

    function current() { return selected; }

    function count() { return lenses.length; }

    function aspect() {
        for (var i = 0; i < lenses.length; i++)
            if (lenses[i].lens === selected) return lenses[i].aspect;
        return lenses[0].aspect;
    }

    /* For <media-stream-player>: nothing on a single-lens camera, as before */
    function cameraAttr() {
        return selected !== 1 || lenses.length > 1 ? ' camera="' + selected + '"' : '';
    }

    /* An MQTT payload of the selected lens. Payloads number lenses from 0
     * (lens N is "lens": N-1); one without "lens" is lens 1. */
    function matches(payload) {
        return !!payload && (parseInt(payload.lens, 10) || 0) + 1 === selected;
    }

    /* An item polled for the selected lens: the camera filtered it already,
     * so only one that names another lens is left out */
    function polled(item) {
        return !!item && (item.lens === undefined || item.lens === null || matches(item));
    }

    function withLens(url) {
        return url + (url.indexOf('?') < 0 ? '?' : '&') + 'lens=' + selected;
    }

    /* Puts the selected lens's own settings in app.settings (scene, anomaly,
     * stitch, markers, matrix). Resolves to app when app.settings holds the
     * selected lens's settings, so the page can show that lens. If the request
     * fails, the selection goes back to the lens app.settings still holds and
     * the page shows that one; current() tells which. Resolves to null if a
     * newer load superseded this one, or the request failed with no lens to
     * go back to: then the page should show nothing new. */
    function load(app) {
        var lens = selected;
        var generation = ++loadGeneration;
        if (!perLens) { loaded = true; held = lens; return Promise.resolve(app); }
        loaded = false;
        return new Promise(function (resolve) {
            $.ajax({ type: 'GET', url: 'lens?id=' + lens, dataType: 'json', cache: false, timeout: 5000 })
                .done(function (data) {
                    if (generation !== loadGeneration || lens !== selected) return resolve(null);
                    Object.keys(LENS_KEYS).forEach(function (key) {
                        var none = LENS_KEYS[key];
                        app.settings[key] = (data && data[key] !== undefined && data[key] !== null)
                            ? data[key] : (Array.isArray(none) ? [] : {});
                    });
                    loaded = true;
                    held = lens;
                    resolve(app);
                })
                .fail(function () {
                    if (generation !== loadGeneration || lens !== selected) return resolve(null);
                    if (!held || clamp(held) !== held) {
                        toast('Could not read the settings of lens ' + lens, 'danger');
                        return resolve(null);
                    }
                    /* app.settings still holds the settings of lens held: show that lens */
                    if (held !== lens) {
                        toast('Could not read the settings of lens ' + lens + '; showing lens ' + held, 'danger');
                        reselect(held);
                    }
                    loaded = true;
                    resolve(app);
                });
        });
    }

    /* Saves any of scene, anomaly, stitch, markers, matrix for the selected
     * lens. Returns the request (a jQuery promise). */
    function save(obj) {
        if (!loaded) {
            toast('The settings of lens ' + selected + ' were not read; reload the page before saving', 'danger');
            return $.Deferred().reject().promise();
        }
        return $.ajax({ type: 'POST', url: perLens ? 'lens?id=' + selected : 'settings',
                        contentType: 'application/json', data: JSON.stringify(obj) });
    }

    return {
        init: init, current: current, count: count, aspect: aspect, cameraAttr: cameraAttr,
        matches: matches, polled: polled, withLens: withLens, load: load, save: save
    };
})();
