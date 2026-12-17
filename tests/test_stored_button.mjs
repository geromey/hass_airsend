// Run with node --test tests/test_stored_button.mjs. No browser or radio needed.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(
  new URL("../custom_components/airsend/www/airsend-cover-row.js", import.meta.url), "utf8"
);

class Element extends EventTarget {
  constructor(tag) {
    super();
    Object.assign(this, { tag, children: [], dataset: {}, style: {}, isConnected: true });
  }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  setAttribute() {}
  after(item) { this.next = item; }
  remove() { this.isConnected = false; }
}

function home(key, name, icon) {
  const calls = [];
  const cover = "cover.mezzanine";
  const button = "button.mezzanine";
  const device = { platform: "airsend", device_id: "mezzanine" };
  const state = { entity_id: cover, state: "closed", attributes: { current_position: 0 } };
  return { calls, cover, button, state, hass: {
    entities: {
      "binary_sensor.rain": { ...device, entity_id: "binary_sensor.rain", translation_key: "rain" },
      [cover]: { ...device, entity_id: cover },
      [button]: { ...device, entity_id: button, translation_key: key, name },
    },
    states: { [cover]: state, [button]: { state: "unknown", attributes: { icon } } },
    localize: () => "",
    callService: (domain, service, data) => calls.push([domain, service, data.entity_id]),
  } };
}

function load(extra, context = {}) {
  return runInNewContext(source + extra, {
    ...context, window: {}, HTMLElement: Element, document: { createElement: (tag) => new Element(tag) },
    customElements: { get: () => undefined, define() {}, whenDefined: () => new Promise(() => {}) },
  });
}

const CASES = [
  ["ventilation", "Aération", "mdi:air-filter", "Aération", 0],
  ["intermediate_position", "Position", "mdi:window-shutter-settings", "Favorite", 1],
];

for (const [key, name, icon, label, presets] of CASES) {
  test(`${key}: the row shows its button between stop and down`, () => {
    const { calls, cover, button, hass } = home(key, name, icon);
    const row = new (load("\nAirSendCoverRow"))();
    row.setConfig({ entity: cover });
    row.hass = hass;
    const buttons = row.children[0].children[0].children;
    assert.deepEqual(buttons.map((b) => b.children[0].icon),
      ["mdi:arrow-up", "mdi:stop", icon, "mdi:arrow-down"]);
    assert.equal(buttons[2].title, name);
    buttons[2].dispatchEvent(new Event("click"));
    assert.deepEqual(calls, [["button", "press", button]]);
  });

  test(`${key}: the dialog shows its button after stop`, () => {
    const { calls, button, state, hass } = home(key, name, icon);
    const stop = new Element("stop");
    const bar = { stateObj: state, mode: "position", shadowRoot: {
      querySelector: (selector) => selector.includes("stop") ? stop : stop.next,
    } };
    const sliders = [];
    const update = load(
      "\ncoverButtons = () => bar;" +
      "updatePresetSlider = (d, b, c, target) => { if (target) sliders.push(target); };" +
      "updateIntermediate", { bar, sliders });
    update({ hass });
    update({ hass });
    const [content] = stop.next.children;
    assert.equal(content.children[0].icon, icon);
    assert.equal(content.children[1].textContent, label);
    // The three-position slider is only for covers without a real position.
    assert.equal(new Set(sliders).size, presets);
    stop.next.dispatchEvent(new Event("click"));
    assert.deepEqual(calls, [["button", "press", button]]);
  });
}

test("the icons are given to Home Assistant", async () => {
  const window = {};
  runInNewContext(source, {
    window, HTMLElement: Element,
    customElements: { get: () => true, whenDefined: () => new Promise(() => {}) },
  });
  const { getIcon, getIconList } = window.customIcons.airsend;
  const names = (await getIconList()).map((icon) => icon.name);
  assert.equal(names.length, 8);
  const paths = await Promise.all(names.map(async (name) => (await getIcon(name)).path));
  assert.equal(new Set(paths).size, 8);
  for (const path of paths) assert.match(path, /^M[-\d .A-Za-z]+Z$/);
});
