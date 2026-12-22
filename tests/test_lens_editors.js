// Run with node --test tests/test_lens_editors.js.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const htmlDir = path.resolve(__dirname, '../app/html');
const lensJs = fs.readFileSync(path.join(htmlDir, 'js/lens.js'), 'utf8');

for (const [page, contentId] of [['occupancy', 'locationContent'], ['advanced', 'lensSettings']]) {
    test(page + ' enables editing only after rendering the loaded lens', async () => {
        const html = fs.readFileSync(path.join(htmlDir, page + '.html'), 'utf8');
        assert.match(html, new RegExp('<div id="' + contentId + '"[^>]* inert>'));
        const content = { inert: true };
        const holder = { style: {}, appendChild(select) { this.select = select; } };
        const document = {
            getElementById(id) { assert.equal(id, contentId); return content; },
            createElement() {
                return { style: {}, setAttribute() {}, appendChild() {},
                    addEventListener(event, fn) { this[event] = fn; } };
            }
        };
        const requests = [], rendered = [];
        let visibility;
        const $ = () => ({ ready() {}, css(key, value) { visibility = value; } });
        $.ajax = () => {
            const request = {
                done(fn) { this.success = fn; return this; },
                fail(fn) { this.failure = fn; return this; }
            };
            requests.push(request);
            return request;
        };
        const context = vm.createContext({ $, document, location: {search: ''},
            window: { addEventListener() {}, showToast() {} }, holder,
            record(lens, rotation) {
                assert.equal(content.inert, true);
                assert.equal(visibility, 'hidden');
                rendered.push([lens, rotation]);
            }
        });
        const source = html.match(/<script>([\s\S]*?)<\/script>/)[1];
        vm.runInContext(lensJs + '\n' + source, context);
        const setup = page === 'occupancy'
            ? 'app = model; updateHint = renderAreaList = () => {}; PlayVideo = (_, r) => record(DataQLens.current(), r);'
            : 'appData = model; areaSelector = {hideAreas() {}}; DrawPaths = () => {}; showLensSettings = () => record(DataQLens.current(), model.settings.scene.rotation);';
        vm.runInContext('const model = {device:{lenses:[{lens:1},{lens:2},{lens:3}]}, settings:{scene:{}}};'
            + setup + 'DataQLens.init(model, {holder});', context);

        function select(lens) {
            holder.select.value = String(lens);
            holder.select.change();
            const loading = context.changeLens();
            assert.equal(content.inert, true);
            assert.equal(visibility, 'hidden');
            return loading;
        }

        const first = select(1);
        requests[0].success({scene:{rotation:0}});
        await first;
        assert.equal(content.inert, false);
        const superseded = select(2);
        const latest = select(3);
        requests[1].success({scene:{rotation:90}});
        await superseded;
        assert.equal(content.inert, true);
        requests[2].success({scene:{rotation:180}});
        await latest;
        const failed = select(1);
        requests[3].failure();
        await failed;
        assert.deepEqual(rendered, [[1, 0], [3, 180], [3, 180]]);
        assert.equal(content.inert, false);
        assert.equal(visibility, 'visible');
    });
}

test('detections preserves a zero still threshold on save and defaults a missing one', () => {
    const html = fs.readFileSync(path.join(htmlDir, 'detections.html'), 'utf8');
    const source = html.match(/<script>([\s\S]*?)<\/script>/)[1];
    const values = new Map(), clicks = new Map();
    const $ = selector => ({
        ready() {},
        click(fn) { clicks.set(selector, fn); },
        val(value) {
            if (!arguments.length) return values.get(selector);
            values.set(selector, String(value));
        }
    });
    let saved;
    const context = vm.createContext({ $, document: { addEventListener() {} }, window: { addEventListener() {} },
        DataQLens: {
            aspect() {},
            save({ scene }) { saved = scene.stillThreshold; return { done() { return this; }, fail() {} }; }
        }
    });
    vm.runInContext(source + '\n' +
        'selectSetting = (selector, value) => $(selector).val(value);' +
        'PlayVideo = initPolyEditor = switchTab = updateAoiStatus = renderExclList = () => {};', context);
    for (const [threshold, expected] of [[0, 0], [7, 7], [undefined, 2]]) {
        context.scene = { stillThreshold: threshold };
        vm.runInContext('app = { settings: { scene } }; showLensSettings();', context);
        assert.equal(values.get('#scene-stillThreshold'), String(expected));
        clicks.get('#btn-save')();
        assert.equal(saved, expected);
    }
});

test('a sole active secondary lens selects its own camera channel', () => {
    const c = vm.createContext({window: {}, location: {search: ''}});
    vm.runInContext(lensJs, c);
    c.DataQLens.init({device: {lenses: [{lens: 2}]}});
    assert.equal(c.DataQLens.cameraAttr(), ' camera="2"');
});
