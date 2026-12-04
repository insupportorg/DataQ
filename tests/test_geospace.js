// Run with node --test tests/test_geospace.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const htmlDir = path.resolve(__dirname, '../app/html');
const lensJs = fs.readFileSync(path.join(htmlDir, 'js/lens.js'), 'utf8');
const html = fs.readFileSync(path.join(htmlDir, 'geospace.html'), 'utf8');
const script = html.match(/<script>([\s\S]*?)<\/script>/)[1];

function page() {
    const requests = [], rendered = [], notices = [];
    const holder = { style: {}, appendChild(select) { this.select = select; } };
    const widgets = { ready() {}, css() {}, prop() { return this; }, text() {}, html() {} };
    const $ = () => widgets;
    $.ajax = options => {
        const request = {
            options,
            done(fn) { this.success = fn; return this; },
            fail(fn) { this.failure = fn; return this; },
            always(fn) { this.complete = fn; return this; }
        };
        requests.push(request);
        return request;
    };
    const document = {
        createElement() {
            return { style: {}, setAttribute() {}, appendChild() {},
                addEventListener(event, fn) { this[event] = fn; } };
        },
        getElementById() { return { getContext: () => ({ clearRect() {} }) }; }
    };
    const c = vm.createContext({ $, document, location: {search: ''}, holder, rendered, notices,
        localStorage: { getItem() {}, setItem() {} }, window: {} });
    vm.runInContext(lensJs + '\n' + script, c);
    vm.runInContext([
        'App = {device:{lenses:[{lens:1},{lens:2},{lens:3}]}, settings:{markers:[]}};',
        'DataQLens.init(App, { holder });',
        'initializeVideo = () => {};',
        'initializeSavedMarkers = markers => rendered.push(...markers);',
        'setMode = () => {};',
        'showToast = window.showToast = message => notices.push(message);'
    ].join('\n'), c);
    return { c, requests, rendered, notices, select(lens) {
        holder.select.value = String(lens);
        holder.select.change();
    }};
}

test('marker and click coordinates round-trip at both lens orientations', () => {
    const { c } = page();
    for (const [width, height] of [[450, 800], [800, 450], [600, 800]]) {
        const view = { getBoundingClientRect: () => ({width, height}) };
        for (const [x, y] of [[0, 0], [500, 500], [250, 750], [1000, 1000]]) {
            const pos = c.normalizedToViewCoords(x, y, view);
            assert.equal(pos.x, width * x / 1000);
            assert.equal(pos.y, height * y / 1000);
            const point = c.viewToNormalizedCoords(pos.x, pos.y, view);
            assert.equal(point.x, x);
            assert.equal(point.y, y);
        }
    }
});

test('only the latest load renders, including when a lens is selected again', async () => {
    const { c, select, requests, rendered } = page();
    select(2);
    const first = c.changeLens();
    select(3);
    const second = c.changeLens();
    select(2);
    const latest = c.changeLens();
    requests[1].success({markers: ['lens 3']});
    requests[2].success({markers: ['current lens 2']});
    requests[0].success({markers: ['old lens 2']});
    await Promise.all([first, second, latest]);
    assert.deepEqual(rendered, ['current lens 2']);
    assert.equal(c.App.settings.markers[0], 'current lens 2');

    const draft = { normalizedX: 123, normalizedY: 456 };
    vm.runInContext('AppState.markers', c).set(1, draft);
    select(1);
    const failed = c.changeLens();
    c.onMessageArrived({ destinationName: 'tracker/serial', payloadString: '{"id":"other","active":true,"lens":0}' });
    assert.equal(vm.runInContext('detections.other', c), undefined);
    requests[3].failure();
    await failed;
    assert.equal(c.DataQLens.current(), 2);
    assert.equal(vm.runInContext('AppState.markers.get(1)', c), draft);
    assert.deepEqual(rendered, ['current lens 2']);
});

test('calibration saves the exact marker set and matrix in a single lens request', () => {
    const { c, select, requests } = page();
    vm.runInContext([
        "AppState.currentMode = 'editMarkers';",
        'for (let i=0; i<4; ++i) AppState.markers.set(i, { normalizedX:i+0.2, normalizedY:i+0.8,',
        '    mapMarker:{ getLatLng:() => ({lat:i+10,lng:i+20}) } });'
    ].join('\n'), c);
    c.calculateHomography = () => { throw new Error('Invalid marker geometry'); };
    c.saveMarkers();
    assert.equal(requests.length, 0);

    c.calculateHomography = points => {
        assert.equal(points[0].video.y, 1);
        return [1,0,0,0,1,0,0,0,1];
    };
    c.saveMarkers();
    const post = requests[0];
    assert.equal(post.options.url, 'lens?id=1');
    const payload = JSON.parse(post.options.data);
    assert.deepEqual(payload.markers[0], [0,1,10,20]);
    assert.equal(payload.markers.length, 4);
    assert.equal(payload.matrix.length, 9);
    select(2);
    post.success();
    post.complete();
    assert.equal(requests.length, 1);
    assert.equal(c.App.settings.markers.length, 0);
});
