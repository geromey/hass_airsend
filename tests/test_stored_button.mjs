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
  append(...items) { this.insert(this.children.length, items); }
  prepend(...items) { this.insert(0, items); }
  after(item) { this.parent.insert(this.parent.children.indexOf(this) + 1, [item]); }
  insert(index, items) {
    for (const item of items) Object.assign(item, { parent: this, isConnected: true });
    this.children.splice(index, 0, ...items);
  }
  replaceChildren(...items) { this.children = items; }
  setAttribute(name, value) { this[name] = value; }
  removeAttribute(name) { delete this[name]; }
  remove() {
    this.isConnected = false;
    this.parent.children.splice(this.parent.children.indexOf(this), 1);
  }
  // Only the selectors used by the script: tag, class, data attributes, descendants.
  matches(selector) {
    const [, tag, name, data, value] =
      selector.match(/^([\w-]*)(?:\.([\w-]+))?(?:\[data-([\w-]+)(?:="(\w+)")?\])?$/);
    const key = data?.replace(/-(\w)/g, (_, letter) => letter.toUpperCase());
    return (!tag || tag === this.tag) && (!name || name === this.className) &&
      (!key || (key in this.dataset && (!value || value === this.dataset[key])));
  }
  querySelectorAll(selectors) {
    const all = this.children.flatMap((child) => [child, ...child.querySelectorAll("*")]);
    if (selectors === "*") return all;
    return all.filter((element) => selectors.split(", ").some((selector) => {
      const [last, ...ancestors] = selector.split(" ").reverse();
      let node = element.parent;
      return element.matches(last) && ancestors.every((part) => {
        while (node && !node.matches(part)) node = node.parent;
        return node;
      });
    }));
  }
  querySelector(selectors) { return this.querySelectorAll(selectors)[0] ?? null; }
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
  test(`${key}: the row puts the preset before the aligned open, stop and close controls`, () => {
    const { calls, cover, button, hass } = home(key, name, icon);
    const row = new (load("\nAirSendCoverRow"))();
    row.setConfig({ entity: cover });
    row.hass = hass;
    const buttons = row.children[0].children[0].children;
    assert.deepEqual(buttons.map((b) => b.children[0].icon), presets ?
      ["airsend:shutter-partial", "airsend:shutter-open", "mdi:stop", "airsend:shutter-closed"] :
      ["airsend:window-ventilation", "airsend:window-open", "mdi:stop", "airsend:window-closed"]);
    assert.equal(buttons[0].title, name);
    assert.equal(buttons[0].style.marginInlineEnd, "8px");
    for (const control of buttons) control.dispatchEvent(new Event("click"));
    assert.deepEqual(calls, [
      ["button", "press", button], ["cover", "open_cover", cover],
      ["cover", "stop_cover", cover], ["cover", "close_cover", cover],
    ]);
  });

  test(`${key}: the dialog shows its button after stop`, () => {
    const { calls, button, state, hass } = home(key, name, icon);
    const { draw, stored, sliders, press } = dialog(hass, state);
    draw();
    draw();
    const [content] = stored().children;
    assert.equal(content.children[0].icon, presets ? "airsend:shutter-partial" : "airsend:window-ventilation");
    assert.equal(content.children[1].textContent, label);
    // The three-position slider is only for covers without a real position.
    assert.equal(new Set(sliders).size, presets);
    press(stored());
    assert.deepEqual(calls, [["button", "press", button]]);
  });
}

// Native buttons of the dialog, in the order of Home Assistant.
function dialog(hass, state) {
  const root = new Element("root");
  for (const action of ["open", "stop", "close"]) {
    const button = new Element("ha-control-button");
    button.dataset.action = action;
    const content = new Element("div");
    content.className = "content";
    content.append(new Element("ha-svg-icon"), new Element("span"));
    button.append(content);
    root.append(button);
  }
  const bar = { stateObj: state, mode: "position", shadowRoot: root };
  const sliders = [];
  const update = load(
    "\ncoverButtons = () => bar;" +
    "updatePresetSlider = (d, b, c, target) => { if (target) sliders.push(target); };" +
    "updateIntermediate", { bar, sliders });
  return {
    root, bar, sliders,
    draw: () => update({ hass }),
    stored: () => root.querySelector("[data-airsend-intermediate]"),
    press: (button) => button.dispatchEvent(new Event("click")),
  };
}

const added = (root) => root.querySelectorAll("[data-airsend-half], [data-airsend-position]");

test("a window has its positions in order, then stop", () => {
  const { cover, state, hass } = home("ventilation", "Ventilation", "mdi:air-filter");
  const { root, draw } = dialog(hass, state);
  draw();
  draw();
  const css = root.querySelector("style").textContent;
  const order = (selector) => Number(css.match(`\\[${selector}\\] { order: (\\d)`)[1]);
  const selectors = ['data-action="open"', "data-airsend-half", "data-airsend-intermediate",
    'data-action="close"', 'data-action="stop"'];
  assert.deepEqual(selectors.map(order), [1, 2, 3, 4, 5]);
  const icons = selectors.map((selector) =>
    root.querySelectorAll(`[${selector}] ha-icon`).map((icon) => icon.icon));
  assert.deepEqual(icons, [["airsend:window-open"], ["airsend:window-partial"],
    ["airsend:window-ventilation"], ["airsend:window-closed"], []]);
  assert.equal(added(root).length, 4);  // Style, half and two icons, only once
  assert.equal(root.querySelector("[data-airsend-half]").dataset.airsendHalf, cover);
});

test("the half button sends one position, only for its own cover", () => {
  const { calls, cover, state, hass } = home("ventilation", "Ventilation", "mdi:air-filter");
  const sent = [];
  hass.callService = (domain, service, data) => sent.push([domain, service, { ...data }]);
  const { root, bar, draw, press } = dialog(hass, state);
  draw();
  const half = root.querySelector("[data-airsend-half]");
  press(half);
  assert.deepEqual(sent.splice(0), [["cover", "set_cover_position", { entity_id: cover, position: 50 }]]);
  bar.stateObj = { entity_id: "cover.other" };
  press(half);
  bar.stateObj = state;
  state.state = "unavailable";
  press(half);
  draw();
  assert.equal(half.disabled, true);
  assert.deepEqual([sent, calls], [[], []]);
});

test("another cover gets the native buttons back", () => {
  for (const key of ["intermediate_position", "none"]) {
    const { button, state, hass } = home("ventilation", "Ventilation", "mdi:air-filter");
    const { root, draw } = dialog(hass, state);
    draw();
    hass.entities[button].translation_key = key;
    draw();
    assert.equal(added(root).length, key === "none" ? 0 : 3);
    assert.equal(root.querySelectorAll("ha-svg-icon").length, 3);
    assert.equal(root.querySelector("[data-airsend-half]"), null);
    assert.equal(root.querySelector("[data-airsend-silence]"), null);
  }
});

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

test("tracked shutter uses shutter icons and percentage commands, even while moving", () => {
  const { cover, state, hass } = home("none");
  const commands = [];
  hass.callService = (domain, service, data) => commands.push([domain, service, data.entity_id, data.position]);
  state.attributes.position_stale = false;
  const { root, draw, press, bar } = dialog(hass, state);
  draw();
  state.state = "opening";
  state.attributes.position_stale = true;
  draw();
  const selectors = ['data-action="open"', "data-airsend-half", "data-airsend-gap", 'data-action="close"'];
  assert.deepEqual(selectors.flatMap((s) => root.querySelectorAll(`[${s}] ha-icon`).map((i) => i.icon)),
    ["airsend:shutter-open", "airsend:shutter-partial", "airsend:shutter-ventilation", "airsend:shutter-closed"]);
  const gap = root.querySelector("[data-airsend-gap]");
  press(root.querySelector("[data-airsend-half]"));
  press(gap);
  bar.stateObj = { entity_id: "cover.another" };
  press(gap);
  draw();
  assert.equal(root.querySelector("[data-airsend-silence]"), null);
  assert.deepEqual(commands, [
    ["cover", "set_cover_position", cover, 50], ["cover", "set_cover_position", cover, 7],
  ]);
});

for (const key of ["ventilation", "none"]) {
  test(`${key}: Silence only changes the switch of this cover`, () => {
    const { cover, state, hass, calls } = home(key);
    state.attributes.position_stale = false;
    const { root, draw, press, bar } = dialog(hass, state);
    const id = "switch.renamed";
    hass.entities[id] = { ...hass.entities[cover], entity_id: id, translation_key: "silence", device_id: "other" };
    hass.states[id] = { state: "off" };
    draw();
    const button = root.querySelector("[data-airsend-silence]");
    assert.equal(button.disabled, true);
    press(button);
    hass.entities[id].device_id = "mezzanine";
    draw();
    assert.equal(button.label, "Silence Off");
    press(button);
    hass.states[id].state = "on";
    draw();
    assert.equal(button.label, "Silence On");
    assert.equal(button.querySelector("ha-icon").icon, "mdi:volume-off");
    press(button);
    hass.states[id].state = "unavailable";
    press(button);
    draw();
    assert.equal(button.disabled, true);
    hass.states[id].state = "on";
    draw();
    bar.stateObj = { entity_id: "cover.another" };
    press(button);
    assert.deepEqual(calls, [["switch", "turn_on", id], ["switch", "turn_off", id]]);
  });
}

test("untracked and non-AirSend covers keep the standard controls", () => {
  const { cover, state, hass } = home("none");
  const { root, draw } = dialog(hass, state);
  draw();
  assert.equal(added(root).length, 0);
  state.attributes.position_stale = false;
  hass.entities[cover].platform = "other";
  draw();
  assert.equal(added(root).length, 0);
});

function checkCurrent(root, expected) {
  const active = root.querySelectorAll("[data-airsend-current]");
  assert.deepEqual(active.map(b => b.querySelector("ha-icon").icon), expected ? [expected] : []);
  assert.equal(root.querySelectorAll("ha-control-button").filter(b => b["aria-current"] === "true").length,
    expected ? 1 : 0);
}

for (const kind of ["shutter", "window"]) {
  test(`${kind}: highlight only an exact, fresh position at rest`, () => {
    const { state, hass, calls } = home(kind === "window" ? "ventilation" : "none");
    state.attributes.position_stale = false;
    const { root, draw } = dialog(hass, state);
    for (const [position, icon] of [[100, "open"], [50, "partial"], [7, "ventilation"],
      [0, "closed"], [1], [6], [8], [49], [51], [99], [null], [undefined]]) {
      state.state = position === 0 ? "closed" : "open";
      state.attributes.current_position = position;
      draw();
      draw();
      checkCurrent(root, icon && `airsend:${kind}-${icon}`);
    }
    state.attributes.current_position = 50;
    state.attributes.position_stale = true;
    draw();
    checkCurrent(root);
    state.attributes.position_stale = false;
    for (state.state of ["unknown", "opening", "closing", "unavailable"]) {
      draw();
      checkCurrent(root);
    }
    assert.deepEqual(calls, []);
  });
}

test("Profalux uses shutter icons and highlights only the last known preset", () => {
  const { state, hass, calls, button } = home("intermediate_position");
  const { root, draw } = dialog(hass, state);
  for (const [command, icon] of [["open", "open"], ["favorite", "partial"], ["stop"],
    ["close", "closed"], [undefined], ["favorite", "partial"]]) {
    state.state = command === "close" ? "closed" : "open";
    state.attributes.last_command = command;
    draw();
    checkCurrent(root, icon && "airsend:shutter-" + icon);
  }
  assert.equal(root.querySelectorAll("ha-control-button").length, 4);
  assert.match(root.querySelector("style").textContent, /repeat\(3,/);
  hass.entities[button].translation_key = "none";
  draw();
  checkCurrent(root);
  assert.equal(root.querySelector("style"), null);
  assert.equal(root.querySelector("ha-icon"), null);
  assert.deepEqual(calls, []);
});

test("an explicit button uses Profalux icons only when identified as an AirSend preset", () => {
  const { cover, button, hass, calls } = home("intermediate_position", "Favorite", "mdi:star");
  const row = new (load("\nAirSendCoverRow"))();
  row.setConfig({ entity: cover, intermediate: button });
  const entry = hass.entities[button];
  delete hass.entities[button];
  const icons = () => row.children[0].children[0].children.map(b => b.children[0].icon);
  row.hass = hass;
  assert.deepEqual(icons(), ["mdi:star", "mdi:arrow-up", "mdi:stop", "mdi:arrow-down"]);
  hass.entities[button] = entry;
  row.hass = hass;
  assert.deepEqual(icons(), ["airsend:shutter-partial", "airsend:shutter-open", "mdi:stop", "airsend:shutter-closed"]);
  entry.platform = "other";
  row.hass = hass;
  assert.deepEqual(icons(), ["mdi:star", "mdi:arrow-up", "mdi:stop", "mdi:arrow-down"]);
  assert.deepEqual(calls, []);
});

for (const key of ["intermediate_position", "ventilation", "none"]) {
  test(`${key}: the dashboard highlights only the matching position, never Stop`, () => {
    const { cover, state, hass, calls } = home(key);
    const profalux = key === "intermediate_position";
    const row = new (load("\nAirSendCoverRow"))();
    row.setConfig({ entity: cover });
    const check = (expected) => {
      row.hass = hass;
      const buttons = row.children[0].children[0].children;
      const blue = buttons.filter(b => b.children[0].style.color === "var(--primary-color)");
      assert.deepEqual(blue.map(b => b.children[0].icon), expected ? [expected] : []);
      assert.deepEqual(buttons.filter(b => b["aria-current"] === "true"), blue);
    };
    const shape = key === "ventilation" ? "window" : "shutter";
    for (const [command, value, suffix] of [
      ["open", 100, "open"], ["close", 0, "closed"], ["stop", 35, null],
      ["favorite", 50, profalux ? "partial" : null],
      [undefined, 7, key === "ventilation" ? "ventilation" : null],
    ]) {
      state.state = value === 0 ? "closed" : "open";
      state.attributes = profalux ? { last_command: command } :
        { current_position: value, position_stale: false };
      check(suffix && `airsend:${shape}-${suffix}`);
    }
    if (!profalux) {
      state.attributes = { current_position: 100, position_stale: true };
      check(null);
      state.attributes.position_stale = false;
      state.state = "closing";
      check(null);
    }
    state.state = "unavailable";
    check(null);
    assert.deepEqual(calls, []);
  });
}

test("shade rows show the last direction, with no selection after stop or on error", () => {
  const { cover, state, hass, calls } = home("none");
  const row = new (load("\nAirSendCoverRow"))();
  row.setConfig({ entity: cover });
  state.attributes = { channel: { id: 880 } };
  for (const [status, command, selected] of [
    ["closed", undefined, "closed"], ["open", "open", "open"], ["closed", "close", "closed"],
    ["open", "stop", null], ["error_261", "open", null], ["unknown", "close", null],
    ["unavailable", "open", null],
  ]) {
    state.state = status;
    state.attributes.last_command = command;
    row.hass = hass;
    const buttons = row.querySelectorAll("ha-icon-button");
    assert.deepEqual(buttons.map(b => b.children[0].icon),
      ["airsend:shutter-open", "mdi:stop", "airsend:shutter-closed"]);
    assert.deepEqual(buttons.filter(b => b.children[0].style.color).map(b => b.children[0].icon),
      selected ? ["airsend:shutter-" + selected] : []);
  }
  for (const b of row.querySelectorAll("ha-icon-button")) {
    assert.equal(b.disabled, true);
    b.dispatchEvent(new Event("click"));
  }
  assert.deepEqual(calls, []);
});

test("one-way windows keep window controls without a measured highlight or a preset", () => {
  const { cover, state, hass } = home("none");
  const row = new (load("\nAirSendCoverRow"))();
  row.setConfig({ entity: cover });
  state.attributes = { device_class: "window" };
  row.hass = hass;
  const icons = row.querySelectorAll("ha-icon");
  assert.deepEqual(icons.map(i => i.icon), ["airsend:window-open", "mdi:stop", "airsend:window-closed"]);
  assert.ok(icons.every(i => !i.style.color));
});

test("a non-AirSend shade shows a reported position and clears it when unavailable", () => {
  const { cover, state, hass } = home("none");
  hass.entities[cover].platform = "zha";
  const row = new (load("\nAirSendCoverRow"))();
  row.setConfig({ entity: cover });
  for (const [status, value, suffix] of [
    ["closed", 0, "closed"], ["open", 40, "partial"], ["open", 100, "open"],
    ["unavailable", 100, null],
  ]) {
    state.state = status;
    state.attributes.current_position = value;
    row.hass = hass;
    const icon = suffix ? "airsend:shutter-" + suffix : undefined;
    assert.equal(row.children[0].config.icon, icon);
    const blue = row.querySelectorAll("ha-icon").filter(i => i.style.color);
    assert.deepEqual(blue.map(i => i.icon), suffix && value !== 40 ? [icon] : []);
  }
});

test("a tracked shutter shows its estimated travel in the row, then the measurement", () => {
  const { cover, state, hass } = home("none");
  const timers = [];
  const now = Date.now();
  const row = new (load("\nAirSendCoverRow", {
    setInterval: (tick) => timers.push(tick) && timers.length, clearInterval: () => timers.splice(0),
  }))();
  row.setConfig({ entity: cover });
  Object.assign(state.attributes, {
    position_stale: true, travel_from: 0, travel_to: 100,
    travel_start: new Date(now - 10000).toISOString(), travel_end: new Date(now + 30000).toISOString(),
  });
  state.state = "opening";
  row.hass = hass;
  const [entityRow, bar] = row.children;
  // A quarter of the way: the bar starts there and slides to the target until the end.
  assert.ok(Math.abs(parseFloat(bar.style.width) - 100) < 0.01);
  assert.match(bar.style.transition, /^width (29|30)\.\d+s linear$/);
  assert.equal(bar.style.display, "block");
  assert.equal(entityRow.config.icon, "airsend:shutter-partial");
  assert.equal(timers.length, 1);
  // The same travel does not restart the animation.
  row.hass = hass;
  assert.equal(timers.length, 1);
  // Reading at rest: no estimate any more.
  for (const key of ["travel_from", "travel_to", "travel_start", "travel_end"]) delete state.attributes[key];
  Object.assign(state, { state: "open" });
  Object.assign(state.attributes, { current_position: 100, position_stale: false });
  row.hass = hass;
  assert.equal(bar.style.display, "none");
  assert.equal(timers.length, 0);
  assert.equal(entityRow.config.icon, undefined);
});

test("the estimate stays between the start and the target", () => {
  const { estimate, travelOf, positionIcon } = load("\n({ estimate, travelOf, positionIcon })");
  const travel = travelOf({ travel_from: 80, travel_to: 20, travel_start: "2026-12-19T11:00:00Z",
    travel_end: "2026-12-19T11:00:30Z" });
  const start = Date.parse("2026-12-19T11:00:00Z");
  assert.equal(estimate(travel, start - 5000), 80);
  assert.equal(estimate(travel, start + 15000), 50);
  assert.equal(estimate(travel, start + 60000), 20);
  assert.equal(travelOf({ travel_from: 0, travel_to: 100 }), undefined);
  assert.deepEqual([100, 50, 7, 0].map((o) => positionIcon("window", o)),
    ["airsend:window-open", "airsend:window-partial", "airsend:window-ventilation", "airsend:window-closed"]);
});
