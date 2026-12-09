/*
 * LiveFeed: the live data behind a page's video overlay (detections, trackers,
 * paths). It comes from MQTT over the browser's WebSocket when the browser
 * reaches the broker and the camera is on the broker, and otherwise from
 * polling the camera's objectdetections endpoint over HTTP. Nothing is
 * fetched while the page's publish flag is off: the camera then publishes
 * nothing for it, and the page hides the overlay.
 *
 * The feed follows the camera while the page is open: its broker connection,
 * the publish flag and the broker settings, read every DEVICE_CHECK_MS from
 * status, settings and mqtt (not app, which copies the status tree without
 * the status lock). The browser's WebSocket can stay up while the camera has
 * lost the broker (network path, changed credentials), and settings can
 * change from another tab or the API; either way no messages would arrive.
 *
 *   LiveFeed(app, {
 *       publish:    'detections',   // the app.settings.publish flag the page shows
 *       topic:      'detections',   // subscribes to <preTopic>/<topic>/<serial>
 *       what:       'detections',   // in messages: "Showing <what> via HTTP polling"
 *       clientId:   'WS-Det-',      // WebSocket client id prefix
 *       toggle:     element,        // the page's publish switch
 *       setVisible: function (on) {},           // show or hide the overlay
 *       pollUrl:    function () { return 'objectdetections?list=1'; },
 *       pollMs:     250,
 *       onPoll:     function (data) {},         // a poll response
 *       onMessage:  function (payload) {},      // a WebSocket message, parsed
 *       onSource:   function (source) {},       // now 'ws', 'poll' or 'off'
 *       onPollLost: function () {},             // polls keep failing
 *       lens:       function () { return 1; }   // optional: the lens shown (multilens cameras)
 *   }).start();
 *
 * With opts.lens, WebSocket messages of other lenses are dropped (payloads
 * number lenses from 0: lens N is "lens": N-1, and a payload without "lens"
 * is lens 1) and poll URLs get &lens=N. After the page changes
 * the lens, reset() drops polls in flight and starts polling the new lens.
 *
 * onSource runs before the new source delivers anything. The new source may
 * never send what clears the old source's overlay (the camera publishes an
 * empty detection list only once, and a tracker exit only once). Nor does it
 * repeat what the camera published before the switch: for 'ws', that is
 * anything after the last poll, which a page keeping history must fetch.
 */
function LiveFeed(app, opts) {
    var DEVICE_CHECK_MS = 5000;   /* how often the camera's broker state and settings are read */
    var POLL_TIMEOUT_MS = 2000;
    var WS_RETRY_MIN_MS = 5000;
    var WS_RETRY_MAX_MS = 10 * 60000;
    var WS_STABLE_MS    = 60000;  /* a connection that lasted this long resets the backoff */

    var key        = opts.publish;
    var toggle     = opts.toggle;
    var setVisible = opts.setVisible || function () {};
    var onPoll     = opts.onPoll     || function () {};
    var onMessage  = opts.onMessage  || function () {};
    var onSource   = opts.onSource   || function () {};
    var onPollLost = opts.onPollLost || function () {};
    var toast      = opts.toast      || function (message, type) { showToast(message, type); };

    var wsConnected    = false;
    var deviceOnBroker = true;    /* camera's MQTT state, from the status endpoint */
    var source         = null;    /* 'ws' | 'poll' | 'off' */
    var polling        = false;
    var pollGen        = 0;       /* bumped on start/stop; older responses are ignored */
    var pollTimer      = null;
    var pollFailures   = 0;
    var pollSucceeded  = false;

    var deviceCheckTimer = null;
    var deviceCheckBusy  = false;
    var wsStarted        = false; /* connect() has run */
    var publishChanges   = 0;     /* bumped when this page changes the publish flag */

    var client         = null;
    var wsRetryMs      = WS_RETRY_MIN_MS;
    var wsRetryTimer   = null;
    var wsConnectedAt  = 0;
    var wsFailureShown = false;

    function visible() {
        return !!(app && app.settings.publish[key]);
    }

    function wsActive() {
        return wsConnected && deviceOnBroker && visible();
    }

    /* For messages: what the overlay falls back to without the WebSocket */
    function pollingNote() {
        return visible() ? '. Showing ' + opts.what + ' via HTTP polling' : '';
    }

    function start() {
        toggle.checked = visible();
        setVisible(visible());
        toggle.addEventListener('change', function () { changePublish(this.checked); });

        deviceOnBroker = !!(app.status && app.status.mqtt && app.status.mqtt.connected);
        update();
        startDeviceCheck();
        if (deviceOnBroker) {
            connect();
        } else {
            setTimeout(function () {
                toast('DataQ is not connected to a broker'
                      + (visible() ? pollingNote() : '. Go to MQTT Settings'), 'warning');
            }, 100);
        }
    }

    function update() {
        var next = !visible() ? 'off' : wsActive() ? 'ws' : 'poll';
        if (next !== source) {
            source = next;
            onSource(next);
        }
        if (next === 'poll') {
            startPolling();
        } else {
            stopPolling();
            updateConnectionStatus(next === 'ws' ? 'connected' : 'off');
        }
    }

    /* app.settings only changes once the camera has the new value, so the
     * overlay never waits on messages the camera is not publishing */
    function changePublish(enabled) {
        var publish = null;
        /* One change at a time, so an older response cannot undo a newer toggle */
        toggle.disabled = true;
        publishChanges++;   /* device checks sent before this must not undo it */
        setVisible(enabled);
        /* The camera replaces the whole publish object, so start from its current
         * flags, not this page's copy: flags changed elsewhere since page load stay */
        $.ajax({ type: 'GET', url: 'settings', dataType: 'json', cache: false, timeout: 5000 })
            .then(function (current) {
                var base = (current && current.publish) || app.settings.publish;
                publish = Object.assign({}, base);
                publish[key] = enabled;
                return $.ajax({ type: 'POST', url: 'settings', contentType: 'application/json',
                                data: JSON.stringify({ publish: publish }) });
            })
            .done(function () {
                app.settings.publish = publish;
                update();
                toast('Settings updated', 'info');
            })
            .fail(function () {
                toggle.checked = visible();
                setVisible(toggle.checked);
                toast('Settings update failed', 'danger');
            })
            .always(function () { toggle.disabled = false; });
    }

    /* ── HTTP polling ──────────────────────────────────────────────── */
    function startPolling() {
        if (polling) return;
        polling = true;
        pollGen++;
        pollFailures = 0;
        pollSucceeded = false;
        updateConnectionStatus('connecting');
        poll();
    }

    function stopPolling() {
        polling = false;
        pollGen++;
        if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
    }

    function schedulePoll() {
        if (polling) pollTimer = setTimeout(poll, opts.pollMs);
    }

    /* The lens shown changed: polls in flight are for the old one */
    function reset() {
        if (!polling) return;
        stopPolling();
        startPolling();
    }

    function pollUrl() {
        var url = opts.pollUrl();
        if (!opts.lens || /[?&]lens=/.test(url)) return url;
        return url + (url.indexOf('?') < 0 ? '?' : '&') + 'lens=' + opts.lens();
    }

    function poll() {
        pollTimer = null;
        if (!polling) return;
        if (document.hidden) { schedulePoll(); return; }   /* no load while tab is hidden */
        var gen = pollGen;   /* a request from before a stop/start must not arm a second loop */
        $.ajax({ type: 'GET', url: pollUrl(), dataType: 'json', cache: false, timeout: POLL_TIMEOUT_MS,
            success: function (data) {
                if (gen !== pollGen) return;
                if (pollFailures || !pollSucceeded) updateConnectionStatus('polling');
                pollFailures = 0;
                pollSucceeded = true;
                onPoll(data);
            },
            error: function () {
                if (gen !== pollGen) return;
                if (++pollFailures === 3) {
                    updateConnectionStatus('disconnected');
                    onPollLost();
                }
            },
            complete: function () {
                if (gen === pollGen) schedulePoll();
            }
        });
    }

    /* ── Camera state ──────────────────────────────────────────────── */
    function startDeviceCheck() {
        if (!deviceCheckTimer) deviceCheckTimer = setInterval(checkDevice, DEVICE_CHECK_MS);
    }

    function checkDevice() {
        if (deviceCheckBusy || document.hidden) return;
        deviceCheckBusy = true;
        var changes = publishChanges;
        function get(url) {
            return $.ajax({ type: 'GET', url: url, dataType: 'json', cache: false, timeout: 4000 });
        }
        $.when(get('status'), get('settings'), get('mqtt'))
            .done(function (status, settings, mqtt) {
                applyDeviceState(status[0], settings[0], mqtt[0], changes === publishChanges);
            })
            .always(function () { deviceCheckBusy = false; });
    }

    /* The settings a WebSocket connection is made with */
    function brokerKey() {
        var m = app.mqtt || {}, s = app.settings;
        return JSON.stringify([m.address, m.preTopic, m.user, !!m.passwordSet, s.tls, s.WS_Port, s.WSS_Port]);
    }

    function applyDeviceState(status, settings, mqtt, publishCurrent) {
        /* The publish flag changed elsewhere; left alone while (or since) this page changed it */
        if (publishCurrent && settings && settings.publish && !toggle.disabled &&
            !!settings.publish[key] !== visible()) {
            app.settings.publish[key] = !!settings.publish[key];
            toggle.checked = app.settings.publish[key];
            setVisible(toggle.checked);
        }

        var before = brokerKey();
        if (mqtt) app.mqtt = mqtt;
        if (settings) ['tls', 'WS_Port', 'WSS_Port'].forEach(function (k) {
            if (k in settings) app.settings[k] = settings[k];
        });
        var cameraMqtt = status && status.mqtt;
        deviceOnBroker = !(cameraMqtt && cameraMqtt.connected === false);

        /* Connect the first time once the camera is on a broker, and again at once
         * (not after the backoff) when the broker settings change */
        if (wsStarted ? brokerKey() !== before : !!(cameraMqtt && cameraMqtt.connected === true)) {
            wsRetryMs = WS_RETRY_MIN_MS;
            wsFailureShown = false;
            connect();
        }
        update();
    }

    /* ── MQTT over WebSocket ───────────────────────────────────────── */
    function connect() {
        wsStarted = true;
        if (wsRetryTimer) { clearTimeout(wsRetryTimer); wsRetryTimer = null; }
        /* Drop the earlier client; its callbacks are ignored from here on */
        var old = client;
        client = null;
        wsConnected = false;
        wsConnectedAt = 0;
        if (old) { try { old.disconnect(); } catch (e) { /* it was not connected */ } }
        try {
            var cid  = opts.clientId + app.device.serial + '-' + Math.floor(Math.random() * 10000);
            var tls  = (location.protocol === 'https:') || app.settings.tls;
            var port = tls ? app.settings.WSS_Port : app.settings.WS_Port;
            var c = new Paho.MQTT.Client(app.mqtt.address, port, cid);
            client = c;
            c.onConnectionLost = function (resp) { if (c === client) onConnectionLost(resp); };
            c.onMessageArrived = function (message) { if (c === client) onMessageArrived(message); };
            var connectOpts = { useSSL: tls, timeout: 3,
                onSuccess: function () { if (c === client) onConnect(); },
                onFailure: function (msg) { if (c === client) onFailure(msg); } };
            if (app.mqtt.user && app.mqtt.user.length)         connectOpts.userName = app.mqtt.user;
            if (app.mqtt.password && app.mqtt.password.length) connectOpts.password = app.mqtt.password;
            c.connect(connectOpts);
        } catch (e) {
            /* Unusable broker settings (no address, no port): retry with the backoff */
            client = null;
            onFailure({ errorCode: -1, errorMessage: e.message });
        }
    }

    /* Reconnect with exponential backoff, so a permanent failure (bad credentials,
     * WebSocket port off) does not hit the broker every few seconds all night. */
    function scheduleReconnect() {
        if (wsRetryTimer) return;
        wsRetryTimer = setTimeout(function () { wsRetryTimer = null; connect(); }, wsRetryMs);
        wsRetryMs = Math.min(wsRetryMs * 2, WS_RETRY_MAX_MS);
    }

    /* The WebSocket takes over only once the broker has the subscription, and
     * polling goes on until then: anything published before that cannot come
     * over the WebSocket. */
    function onConnect() {
        var c = client;
        wsConnectedAt = Date.now();
        wsFailureShown = false;   /* a later failure is news again */
        c.subscribe(app.mqtt.preTopic + '/' + opts.topic + '/' + app.device.serial, {
            onSuccess: function () {
                if (c !== client) return;
                wsConnected = true;
                update();
            },
            /* The broker refused the topic (its ACL): retrying gets the same answer,
             * so polling stays until the connection or the broker settings change */
            onFailure: function () {
                if (c !== client || wsFailureShown) return;
                wsFailureShown = true;
                toast('The broker refused the WebSocket subscription' + pollingNote(), 'warning');
            }
        });
    }

    function onFailure(msg) {
        wsConnected = false;
        update();
        /* Paho code 6: the broker refused the login. A broker password never reaches
         * the browser (the app and mqtt endpoints blank it), so retrying cannot help;
         * the device check connects again once the broker settings change. */
        var noPassword = app.mqtt.passwordSet && !(app.mqtt.password && app.mqtt.password.length);
        if (msg.errorCode === 6 && noPassword) {
            if (!wsFailureShown) {
                wsFailureShown = true;
                toast('The broker refused the WebSocket login: DataQ does not give the broker password to the browser'
                      + pollingNote(), 'warning');
            }
            return;
        }
        if (!wsFailureShown) {
            wsFailureShown = true;
            toast(msg.errorMessage + ' — Check WebSocket in MQTT Settings' + pollingNote(), 'warning');
        }
        scheduleReconnect();
    }

    function onConnectionLost(resp) {
        if (wsConnectedAt && Date.now() - wsConnectedAt >= WS_STABLE_MS) wsRetryMs = WS_RETRY_MIN_MS;
        wsConnectedAt = 0;
        wsConnected = false;
        update();
        if (resp.errorCode !== 0) {
            scheduleReconnect();
        }
    }

    function onMessageArrived(message) {
        if (!wsActive()) return;   /* polling owns the overlay */
        var payload;
        try { payload = JSON.parse(message.payloadString); } catch (e) { return; }
        if (!payload) return;
        if (opts.lens && (parseInt(payload.lens, 10) || 0) + 1 !== opts.lens()) return;   /* another lens */
        onMessage(payload);
    }

    function updateConnectionStatus(status) {
        var el  = document.getElementById('connectionStatus');
        var msg = document.getElementById('statusMessage');
        el.className = 'connection-status';
        el.style.display = status === 'off' ? 'none' : '';   /* no overlay, nothing to report */
        switch (status) {
            case 'off':          break;
            case 'connected':    msg.textContent = 'Connected'; break;
            case 'polling':      msg.textContent = 'Connected (HTTP polling)'; break;
            case 'disconnected': el.classList.add('status-disconnected'); msg.textContent = 'Disconnected'; break;
            default:             el.classList.add('status-connecting');   msg.textContent = status.charAt(0).toUpperCase() + status.slice(1);
        }
    }

    return { start: start, reset: reset, source: function () { return source; } };
}
