// Run with node --test tests/test_preset_slider.mjs. No browser or radio needed.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { runInNewContext } from "node:vm";

const source = readFileSync(
  new URL("../custom_components/airsend/www/airsend-cover-row.js", import.meta.url), "utf8"
);

function fixture() {
  const calls = [];
  const cover = "cover.bedroom";
  const button = "button.bedroom_favorite";
  const device = { platform: "airsend", device_id: "bedroom" };
  const state = { entity_id: cover, state: "closed", attributes: { supported_features: 11 } };
  const hass = {
    entities: {
      [cover]: { ...device, entity_id: cover },
      [button]: { ...device, entity_id: button, translation_key: "intermediate_position" },
    },
    states: { [cover]: state, [button]: { state: "unknown" } },
    callService: (domain, service, data) => calls.push([domain, service, data.entity_id]),
    formatEntityState: (entity) => entity.state,
  };
  const slots = {};
  function element(slot) {
    return Object.assign(new EventTarget(), {
      dataset: {}, isConnected: true, style: { removeProperty(key) { delete this[key]; } },
      before(el) { slots[slot] = el; },
      remove() { this.isConnected = false; },
      addController(controller) { this.render = controller.hostUpdated; },
    });
  }
  const header = element("header");
  const native = Object.assign(element("slider"), { stateObj: state, mode: "position" });
  const root = {
    querySelector(selector) {
      if (selector.startsWith(".main-control")) return native;
      if (selector.startsWith("ha-more-info-state-header")) return header;
      return selector === "[data-airsend-header]" ? slots.header : slots.slider;
    },
  };
  const bar = { stateObj: state, mode: "position", getRootNode: () => root };
  const update = runInNewContext(source + "\ncoverButtons = () => bar; updatePresetSlider", {
    bar, window: {}, HTMLElement: class {}, document: { createElement: element },
    customElements: { get: () => true, whenDefined: () => new Promise(() => {}) },
  });
  const draw = () => update({ hass }, bar, cover, button);
  draw();
  function send(value) {
    slots.slider.dispatchEvent(new CustomEvent("cover-command", {
      detail: { mode: "position", action: "set", value },
    }));
  }
  return { calls, cover, button, hass, slots, bar, native, draw, send };
}

test("dragging previews a preset, releasing sends exactly one command", () => {
  const { calls, slots, send, button, cover, hass } = fixture();
  for (const value of [0, 24, 25, 50, 75, 76, 100]) {
    slots.slider.dispatchEvent(new CustomEvent("cover-drag-changed", {
      detail: { drag: { value } },
    }));
    assert.equal(calls.length, 0);
    const label = value < 25 ? "Close" : value > 75 ? "Open" : "Favorite";
    assert.equal(slots.header.stateOverride, label);
    send(value);
    assert.deepEqual(calls.splice(0), [label === "Favorite" ?
      ["button", "press", button] : ["cover", label.toLowerCase() + "_cover", cover]]);
  }
  assert.deepEqual(hass.states[cover].attributes, { supported_features: 11 });
});

test("no command for a stale dialog, unavailable button or invalid value", () => {
  const { calls, bar, hass, button, send, draw, native, slots } = fixture();
  for (const value of [-1, 101, NaN, undefined]) send(value);
  bar.stateObj = { entity_id: "cover.other" };
  send(50);
  bar.stateObj = native.stateObj;
  hass.states[button].state = "unavailable";
  send(50);
  draw();
  assert.equal(slots.slider.isConnected, false);
  assert.equal(native.style.display, undefined);
  hass.states[button].state = "unknown";
  send(50);
  assert.deepEqual(calls, []);
});

test("a favorite is centered and STOP clears the assumed position", () => {
  const { calls, slots, draw, hass, cover } = fixture();
  for (const [command, value] of [["open", 100], ["favorite", 50], ["stop", undefined], ["close", 0]]) {
    hass.states[cover].attributes.last_command = command;
    draw();
    slots.slider.render();
    assert.equal(slots.slider.stateObj.attributes.current_position, value);
    assert.equal(slots.header.stateOverride.toLowerCase(), command);
  }
  assert.deepEqual(calls, []);
});
