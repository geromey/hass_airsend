/**
 * Entities card row: optional preset, open, stop and close on one line.
 *
 *   - type: custom:airsend-cover-row
 *     entity: cover.bedroom
 *
 * The button of the same device is found automatically: intermediate position of
 * a Profalux cover, or ventilation of a roof window.
 * Optional: "intermediate" (another button) and "intermediate_name" (label).
 */

// Icons of the covers, used by Home Assistant as "airsend:shutter-open".
const ICONS = {
  "shutter-open":
    "M3 2h18q1 0 1 1v3H2V3q0-1 1-1ZM3 7h2v13h14V7h2v14q0 1-1 1H4q-1 0-1-1Z",
  "shutter-partial":
    "M3 2h18q1 0 1 1v3H2V3q0-1 1-1ZM3 7h2v13h14V7h2v14q0 1-1 1H4q-1 0-1-1ZM6 7h12v2H6ZM6 10h12v2H6ZM6 13h12v2H6Z",
  "shutter-ventilation":
    "M3 2h18q1 0 1 1v3H2V3q0-1 1-1ZM3 7h2v13h14V7h2v14q0 1-1 1H4q-1 0-1-1ZM6 7h12v2H6ZM6 10h12v2H6ZM6 13h12v2H6ZM6 16h12v2H6Z",
  "shutter-closed":
    "M3 2h18q1 0 1 1v3H2V3q0-1 1-1ZM3 7h2v13h14V7h2v14q0 1-1 1H4q-1 0-1-1ZM6 7h12v2H6ZM6 10h12v2H6ZM6 13h12v2H6ZM6 16h12v2H6ZM6 19h12v1H6Z",
  "window-open":
    "M10 3H23L14 10H1ZM9.63 5L5.77 8h8.6L18.23 5ZM7.28 10H9.48L6 19H14.6L21 3H23L16 21H3Z",
  "window-partial":
    "M10 3H23L14 14H1ZM10.56 5L4.84 12h8.6L19.16 5ZM5.72 14H7.92L6 19H14.6L21 3H23L16 21H3Z",
  "window-ventilation":
    "M10 3H23L15 17H2ZM11.06 5L5.34 15h8.6L19.66 5ZM4.56 17H6.76L6 19H14.6L21 3H23L16 21H3ZM1 3C3 1 4 5 7 2V4C4 7 3 3 1 5ZM1 7C3 5 4 9 6 6V8C4 11 3 7 1 9Z",
  "window-closed":
    "M10 3H23L16 21H3ZM11.4 5L6 19H14.6L20 5ZM13 8h2l-3 4h-2ZM16 9h2l-5 6h-2Z",
};
window.customIcons = window.customIcons || {};
window.customIcons.airsend = {
  getIcon: async (name) => ({ path: ICONS[name], viewBox: "0 0 24 24" }),
  getIconList: async () => Object.keys(ICONS).map((name) => ({ name })),
};

const UNAVAILABLE = "unavailable";
const CHANNEL_AOK = 880;
const PRESET_KEY = "intermediate_position";
// Buttons added to the controls, with the label of the cover dialog.
const STORED = { [PRESET_KEY]: "Favorite", ventilation: "Ventilation" };

function findIntermediate(hass, cover) {
  const entities = hass?.entities;
  const entry = entities?.[cover];
  if (!entry?.device_id || entry.platform !== "airsend") return undefined;
  return Object.values(entities).find(
    (button) =>
      button.device_id === entry.device_id &&
      button.platform === "airsend" &&
      button.entity_id.startsWith("button.") &&
      Object.hasOwn(STORED, button.translation_key)
  )?.entity_id;
}

// Movement estimated by the integration between two motor readings.
function travelOf(attrs) {
  const start = Date.parse(attrs?.travel_start);
  const end = Date.parse(attrs?.travel_end);
  const from = attrs?.travel_from;
  const to = attrs?.travel_to;
  if (![start, end, from, to].every(Number.isFinite) || end <= start) return undefined;
  return { start, end, from, to };
}

// Estimated opening at a time, in percent, never past the target.
function estimate(travel, now) {
  const share = Math.min(1, Math.max(0, (now - travel.start) / (travel.end - travel.start)));
  return travel.from + (travel.to - travel.from) * share;
}

// Same thresholds as the icons of the integration.
function positionIcon(shape, opening) {
  const state = opening >= 99.5 ? "open" : opening < 0.5 ? "closed" :
    opening <= 7 ? "ventilation" : "partial";
  return `airsend:${shape}-${state}`;
}

function storedIcon(hass, button) {
  return hass.states[button]?.attributes?.icon || "mdi:window-shutter-settings";
}

class AirSendCoverRow extends HTMLElement {
  disconnectedCallback() {
    this._stopTravel();
  }

  setConfig(config) {
    if (!config.entity?.startsWith("cover.")) {
      throw new Error("entity must be a cover");
    }
    if (config.intermediate && !config.intermediate.startsWith("button.")) {
      throw new Error("intermediate must be a button");
    }
    this._config = config;
    this._row = undefined;
    this.replaceChildren();
    if (this._hass) this._update();
  }

  set hass(hass) {
    this._hass = hass;
    if (this._config) this._update();
  }

  _build(intermediate, kind) {
    const { entity } = this._config;
    const intermediateName =
      this._config.intermediate_name || this._hass.entities?.[intermediate]?.name;
    const controls = document.createElement("div");
    controls.style.cssText = "display:flex;flex:none;white-space:nowrap";
    controls.style.cssText += ";--ha-icon-button-size:clamp(40px, 20vw - 36px, 48px)";
    const shape = kind && (kind === "window" ? "window" : "shutter");
    const open = shape ? `airsend:${shape}-open` : "mdi:arrow-up";
    const close = shape ? `airsend:${shape}-closed` : "mdi:arrow-down";
    const preset = kind === "profalux" ? "favorite" : kind === "window" ? "ventilation" : null;
    const icon = preset === "favorite" ? "airsend:shutter-partial" :
      preset === "ventilation" ? "airsend:window-ventilation" : storedIcon(this._hass, intermediate);
    this._buttons = [
      [null, "Intermediate position", icon, "button", "press", intermediate, preset],
      ["ui.card.cover.open_cover", "Open", open, "cover", "open_cover", entity, "open"],
      ["ui.card.cover.stop_cover", "Stop", "mdi:stop", "cover", "stop_cover", entity, null],
      ["ui.card.cover.close_cover", "Close", close, "cover", "close_cover", entity, "close"],
    ].filter(([, , , , , target]) => target).map(([key, fallback, icon, domain, service, target, action]) => {
      const button = document.createElement("ha-icon-button");
      button.label =
        (key ? this._hass.localize(key) : intermediateName) || fallback;
      button.title = button.label;
      if (target === intermediate) button.style.marginInlineEnd = "8px";
      const image = document.createElement("ha-icon");
      image.icon = icon;
      button.append(image);
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        if (!button.disabled) this._hass.callService(domain, service, { entity_id: target });
      });
      controls.append(button);
      return { button, image, target, action };
    });
    this._row = document.createElement("hui-generic-entity-row");
    this._row.setAttribute("no-secondary", "");
    this._row.config = this._config;
    this._row.append(controls);
    // Estimated opening during a movement. Dashed: it is not a measurement.
    this._bar = document.createElement("div");
    this._bar.dataset.airsendTravel = "";
    this._bar.style.cssText = "position:absolute;left:0;bottom:0;height:3px;width:0;" +
      "display:none;background:repeating-linear-gradient(90deg,var(--primary-color) 0 6px," +
      "transparent 6px 9px);pointer-events:none";
    this.style.position = "relative";
    this.style.display = "block";
    this.replaceChildren(this._row, this._bar);
    this._travelKey = undefined;
  }

  // Animate the bar towards the target and switch the icon as the cover moves.
  _showTravel(travel, shape) {
    const key = travel && `${travel.start}/${travel.end}/${travel.from}/${travel.to}`;
    if (key === this._travelKey) return;
    this._travelKey = key;
    this._stopTravel();
    const bar = this._bar;
    if (!travel) {
      bar.style.display = "none";
      bar.style.transition = "none";
      this._travelIcon = undefined;
      return;
    }
    const now = Date.now();
    bar.style.display = "block";
    bar.style.transition = "none";
    bar.style.width = `${estimate(travel, now)}%`;
    bar.getBoundingClientRect?.(); // start the transition from this width
    const left = Math.max(0, travel.end - now);
    bar.style.transition = `width ${left / 1000}s linear`;
    bar.style.width = `${travel.to}%`;
    bar.title = `${Math.round(travel.to)}%`;
    const tick = () => {
      const opening = estimate(travel, Date.now());
      this._travelIcon = shape && positionIcon(shape, opening);
      if (this._row && this._travelIcon && !this._config.icon &&
          this._row.config.icon !== this._travelIcon) {
        this._row.config = { ...this._config, icon: this._travelIcon };
      }
      if (Date.now() >= travel.end) this._stopTravel();
    };
    tick();
    if (Date.now() < travel.end) this._timer = setInterval(tick, 1000);
  }

  _stopTravel() {
    if (this._timer) clearInterval(this._timer);
    this._timer = undefined;
  }

  _update() {
    const intermediate = this._config.intermediate ||
      findIntermediate(this._hass, this._config.entity);
    const { entity } = this._config;
    const state = this._hass.states[entity];
    const button = this._hass.entities?.[intermediate];
    const key = button?.platform === "airsend" && button.translation_key;
    const attrs = state?.attributes;
    const kind = key === PRESET_KEY ? "profalux" : key === "ventilation" ? "window" :
      intermediate ? null : attrs?.device_class === "window" ? "window" :
      attrs?.channel?.id === CHANNEL_AOK && attrs.current_position == null ? "shade" : "shutter";
    if (!this._row || intermediate !== this._intermediate || kind !== this._kind) {
      this._intermediate = intermediate;
      this._kind = kind;
      this._build(intermediate, kind);
    }
    // A non-AirSend shade can report a position without our freshness attribute.
    const platform = this._hass.entities?.[entity]?.platform;
    const measured = platform && platform !== "airsend" && kind === "shutter" &&
      !attrs?.assumed_state && ["open", "closed"].includes(state?.state) &&
      Number.isFinite(attrs.current_position);
    const travel = kind === "shutter" || kind === "window" ? travelOf(attrs) : undefined;
    this._showTravel(travel, kind);
    if (!this._config.icon && travel && this._travelIcon) {
      if (this._row.config.icon !== this._travelIcon) {
        this._row.config = { ...this._config, icon: this._travelIcon };
      }
    } else if (!this._config.icon && measured) {
      const position = attrs.current_position;
      const suffix = position === 0 ? "closed" : position === 100 ? "open" : "partial";
      const icon = `airsend:shutter-${suffix}`;
      if (this._row.config.icon !== icon) this._row.config = { ...this._config, icon };
    } else if (this._row.config !== this._config) {
      this._row.config = this._config;
    }
    this._row.hass = this._hass;
    const current = kind && currentAction(state, kind, measured);
    for (const { button, image, target, action } of this._buttons) {
      button.disabled = !available(this._hass, target);
      const selected = !button.disabled && !!action && action === current;
      image.style.color = selected ? "var(--primary-color)" : "";
      if (selected) button.setAttribute("aria-current", "true");
      else button.removeAttribute("aria-current");
    }
  }
}

if (!customElements.get("airsend-cover-row")) {
  customElements.define("airsend-cover-row", AirSendCoverRow);
}

// Home Assistant 2026.12 renders the actions in nested shadow roots.
// Leave the native controls alone if the frontend layout changes.
function coverButtons(dialog) {
  return ["ha-more-info-info", "more-info-content", "more-info-cover",
    "ha-more-info-cover-buttons"].reduce(
    (host, tag) => host?.shadowRoot?.querySelector(tag), dialog
  );
}

// Keep the native open, stop and close actions for both types of slider.
const positionStyle = (profalux) => `
  :host(:not([hidden])) { display: grid; grid-template-columns: repeat(${profalux ? 3 : 4}, minmax(0, 1fr)); gap: 8px; }
  [data-action="open"] { order: 1; }
  [data-airsend-half] { order: 2; }
  [data-airsend-intermediate] { order: 3; }
  [data-airsend-gap] { order: 3; }
  [data-action="close"] { order: 4; }
  [data-action="stop"] { order: 5; grid-column: ${profalux ? "1 / -1" : "span 2"}; }
  [data-airsend-silence] { order: 6; grid-column: span 2; }
  :host ha-control-button { width: 100%; max-width: none; --control-button-padding: 0; }
  [data-action="stop"], [data-airsend-silence] { height: 48px; }
  [data-action="stop"] .content, [data-airsend-silence] .content { flex-direction: row; }
  [data-airsend-silence][aria-pressed="true"], [data-airsend-current] {
    --control-button-icon-color: var(--primary-color);
    --control-button-background-color: var(--primary-color);
  }
  [data-airsend-intermediate] span { font-size: min(12px, 3vw); }
  [data-action="open"] ha-svg-icon, [data-action="close"] ha-svg-icon { display: none; }
`;

function controlButton(icon, text) {
  const button = document.createElement("ha-control-button");
  const content = document.createElement("div");
  content.className = "content";
  const image = document.createElement("ha-icon");
  image.icon = icon;
  const label = document.createElement("span");
  label.textContent = text;
  content.append(image, label);
  button.append(content);
  return button;
}

function silenceSwitch(hass, cover) {
  const entry = hass.entities?.[cover];
  if (!entry?.device_id || entry.platform !== "airsend") return undefined;
  return Object.values(hass.entities).find((entity) =>
    entity.device_id === entry.device_id && entity.platform === "airsend" &&
    entity.entity_id.startsWith("switch.") && entity.translation_key === "silence"
  )?.entity_id;
}

// One-way covers remember a command, never a measured opening percentage.
function currentAction(state, kind, measured = false) {
  if (!state || !["open", "closed"].includes(state.state)) return undefined;
  const attrs = state.attributes;
  if (kind === "profalux") return attrs.last_command;
  if (kind === "shade") {
    // Older versions only saved the assumed open/closed state.
    return attrs.last_command ?? (state.state === "closed" ? "close" : "open");
  }
  if (!measured && attrs.position_stale !== false) return undefined;
  switch (attrs.current_position) {
    case 100: return "open";
    case 50: return "half";
    case 7: return "ventilation";
    case 0: return "close";
  }
}

function highlightPosition(root, action) {
  const selectors = {
    open: '[data-action="open"]',
    close: '[data-action="close"]',
    half: "[data-airsend-half]",
    ventilation: "[data-airsend-gap], [data-airsend-intermediate]",
    favorite: "[data-airsend-intermediate]",
  };
  const button = Object.hasOwn(selectors, action) && root.querySelector(selectors[action]);
  const previous = root.querySelector("[data-airsend-current]");
  if (previous && previous !== button) {
    delete previous.dataset.airsendCurrent;
    previous.removeAttribute("aria-current");
  }
  if (button && button !== previous) {
    button.dataset.airsendCurrent = "";
    button.setAttribute("aria-current", "true");
  }
}

function updatePositionButtons(dialog, bar, cover, kind) {
  const root = bar?.shadowRoot;
  if (!root) return;
  const favorites = bar.getRootNode?.().querySelector("ha-more-info-cover-favorite-positions");
  if (favorites) {
    // Hide only the default shortcuts. Keep custom favorites and the editor usable.
    const items = favorites.shadowRoot?.querySelector("ha-more-info-favorites")?.items;
    if (kind && !favorites.editMode && items?.join(",") === "0,25,75,100") {
      favorites.dataset.airsendHidden = "";
      favorites.style.display = "none";
    } else if ("airsendHidden" in favorites.dataset) {
      delete favorites.dataset.airsendHidden;
      favorites.style.removeProperty("display");
    }
  }
  const profalux = kind === "profalux";
  let style = root.querySelector("style[data-airsend-position]");
  if (style && (!kind || style.dataset.airsendPosition !== cover || style.dataset.kind !== kind)) {
    highlightPosition(root, undefined);
    root.querySelectorAll("[data-airsend-half], [data-airsend-position], [data-airsend-gap], [data-airsend-silence]")
      .forEach((element) => element.remove());
    style = undefined;
  }
  if (!kind) return;
  if (!style) {
    style = document.createElement("style");
    style.dataset.airsendPosition = cover;
    style.dataset.kind = kind;
    style.textContent = positionStyle(profalux);
    root.append(style);
  }
  for (const [action, suffix] of [["open", "open"], ["close", "closed"]]) {
    const content = root.querySelector(`[data-action="${action}"] .content`);
    if (!content || content.querySelector("[data-airsend-position]")) continue;
    const icon = document.createElement("ha-icon");
    icon.dataset.airsendPosition = "";
    icon.icon = `airsend:${profalux ? "shutter" : kind}-${suffix}`;
    content.prepend(icon);
  }
  if (profalux) return;

  function active(button) {
    return !button.disabled && button.isConnected && coverButtons(dialog) === bar &&
      bar.stateObj?.entity_id === cover && bar.mode === "position" && available(dialog.hass, cover);
  }

  function positionButton(icon, position) {
    const button = controlButton(`airsend:${kind}-${icon}`, `${position}%`);
    button.label = `${position}%`;
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      if (active(button)) {
        dialog.hass.callService("cover", "set_cover_position", { entity_id: cover, position });
      }
    });
    return button;
  }

  let half = root.querySelector("[data-airsend-half]");
  if (!half) {
    half = positionButton("partial", 50);
    half.dataset.airsendHalf = cover;
    root.append(half);
    if (kind === "shutter") {
      // A shutter has no known native ventilation command.
      const gap = positionButton("ventilation", 7);
      gap.dataset.airsendGap = "";
      root.append(gap);
    }
    const silence = controlButton("", "");
    silence.dataset.airsendSilence = "";
    silence.addEventListener("click", (event) => {
      event.stopPropagation();
      const hass = dialog.hass;
      const target = silenceSwitch(hass, cover);
      const state = hass.states[target]?.state;
      if (!active(silence) || !target || target !== silence.dataset.airsendSilence ||
          !["on", "off"].includes(state)) return;
      hass.callService("switch", state === "on" ? "turn_off" : "turn_on", { entity_id: target });
    });
    root.append(silence);
  }
  const hass = dialog.hass;
  half.disabled = !available(hass, cover);
  const gap = root.querySelector("[data-airsend-gap]");
  if (gap) gap.disabled = half.disabled;
  const silence = root.querySelector("[data-airsend-silence]");
  const target = silenceSwitch(hass, cover);
  const state = hass.states[target]?.state;
  const on = state === "on";
  const known = on || state === "off";
  silence.dataset.airsendSilence = target || "";
  silence.disabled = half.disabled || !known;
  silence.label = known ? `Silence ${on ? "On" : "Off"}` : "Silence unavailable";
  silence.setAttribute("aria-pressed", String(on));
  silence.querySelector("span").textContent = known ? silence.label : "Silence —";
  silence.querySelector("ha-icon").icon = on ? "mdi:volume-off" : "mdi:volume-medium";
}

function updateIntermediate(dialog) {
  const bar = coverButtons(dialog);
  const root = bar?.shadowRoot;
  const stop = root?.querySelector('ha-control-button[data-action="stop"]');
  const cover = bar?.stateObj?.entity_id;
  const hass = dialog.hass;
  const target = stop && bar.mode === "position" && findIntermediate(hass, cover);
  const key = target && hass.entities[target].translation_key;
  // A window reports its position: its native slider is right.
  updatePresetSlider(dialog, bar, cover, key === PRESET_KEY && target);
  const attrs = bar?.stateObj?.attributes;
  const shutter = stop && bar.mode === "position" && !target &&
    hass.entities?.[cover]?.platform === "airsend" && attrs?.position_stale !== undefined &&
    (!attrs.device_class || attrs.device_class === "shutter");
  const kind = key === PRESET_KEY ? "profalux" :
    key === "ventilation" ? "window" : shutter ? "shutter" : null;
  updatePositionButtons(dialog, bar, cover, kind);
  let button = root?.querySelector("[data-airsend-intermediate]");
  if (!target) {
    button?.remove();
    if (kind) highlightPosition(root, currentAction(hass.states[cover], kind));
    return;
  }
  if (!button || button.dataset.airsendIntermediate !== target) {
    button?.remove();
    button = key === PRESET_KEY ?
      controlButton("airsend:shutter-partial", STORED[key]) :
      controlButton("airsend:window-ventilation", hass.entities[target].name || STORED[key]);
    button.dataset.airsendIntermediate = target;
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const current = dialog.hass;
      if (button.disabled || !button.isConnected || coverButtons(dialog) !== bar ||
          bar.stateObj?.entity_id !== cover || bar.mode !== "position" ||
          findIntermediate(current, cover) !== target ||
          !available(current, cover) || !available(current, target)) return;
      current.callService("button", "press", { entity_id: target });
    });
    stop.after(button);
  }
  button.label = hass.entities[target].name || STORED[key];
  button.disabled = !available(hass, cover) || !available(hass, target);
  highlightPosition(root, currentAction(hass.states[cover], kind));
}

const PRESETS = { close: 0, favorite: 50, open: 100 };
const LABELS = { close: "Close", favorite: "Favorite", open: "Open", stop: "Stop" };

function nearestPreset(value) {
  if (!Number.isFinite(value) || value < 0 || value > 100) return undefined;
  if (value < 25) return "close";
  if (value > 75) return "open";
  return "favorite";
}

// Only the drawing gets a percentage. Keep the actual entity and its services
// unchanged so other cards and automations never see a made-up measurement.
function updatePresetSlider(dialog, bar, cover, target) {
  const root = bar?.getRootNode();
  const native = root?.querySelector(".main-control > ha-state-control-cover:not([data-airsend-preset])");
  if (!native) return;
  const originalHeader = root.querySelector("ha-more-info-state-header:not([data-airsend-header])");
  let header = root.querySelector("[data-airsend-header]");
  const state = dialog.hass.states[cover];
  let slider = root.querySelector("[data-airsend-preset]");
  const enabled = target && originalHeader && native.mode === "position" &&
    native.stateObj?.entity_id === cover && available(dialog.hass, cover) &&
    available(dialog.hass, target) && customElements.get("ha-state-control-cover");
  if (slider && (!enabled || slider.dataset.airsendPreset !== cover)) {
    slider.remove();
    header?.remove();
    originalHeader?.style.removeProperty("display");
    native.style.removeProperty("display");
    slider = undefined;
  }
  if (!enabled) return;
  if (!slider) {
    // Keep Lit in control of the original header when switching to another cover.
    header = document.createElement("ha-more-info-state-header");
    header.dataset.airsendHeader = cover;
    originalHeader.before(header);
    originalHeader.style.display = "none";
    slider = document.createElement("ha-state-control-cover");
    slider.dataset.airsendPreset = cover;
    slider.mode = "position";
    let preview;
    function showCommand() {
      if (!slider.isConnected) return;
      const command = slider.stateObj.attributes.last_command;
      header.stateOverride = LABELS[preview] || LABELS[command] ||
        dialog.hass.formatEntityState(header.stateObj);
      header.changedTextOverride = preview ? "Release to select" :
        command === "stop" ? "Position unknown" :
        command ? "Last command" : undefined;
      const handle = slider.shadowRoot?.querySelector('[role="slider"]');
      if (handle) handle.setAttribute("aria-valuetext", header.stateOverride);
    }
    slider.addController({ hostUpdated: showCommand });
    slider.addEventListener("cover-drag-changed", (event) => {
      event.stopPropagation();
      if (!slider.isConnected) return;
      preview = nearestPreset(event.detail.drag?.value);
      showCommand();
    });
    function select(command) {
      const current = dialog.hass;
      if (!command || !slider.isConnected || coverButtons(dialog) !== bar ||
          bar.stateObj?.entity_id !== cover || bar.mode !== "position" ||
          findIntermediate(current, cover) !== target ||
          !available(current, cover) || !available(current, target)) return;
      if (command === "favorite") {
        current.callService("button", "press", { entity_id: target });
      } else {
        current.callService("cover", command + "_cover", { entity_id: cover });
      }
    }
    slider.addEventListener("cover-command", (event) => {
      event.stopPropagation();
      const { action, mode, value } = event.detail;
      if (action === "set" && mode === "position") select(nearestPreset(value));
    });
    // Move by one preset per keypress instead of one percentage point.
    slider.addEventListener("keydown", (event) => {
      const value = slider.stateObj.attributes.current_position ?? 0;
      const keys = {
        ArrowUp: value + 50, ArrowRight: value + 50, PageUp: value + 50,
        ArrowDown: value - 50, ArrowLeft: value - 50, PageDown: value - 50,
        Home: 0, End: 100,
      };
      if (!Object.hasOwn(keys, event.key)) return;
      event.stopPropagation();
      event.preventDefault();
      if (!event.repeat) select(nearestPreset(keys[event.key]));
    }, true);
    native.before(slider);
    native.style.display = "none";
  }
  header.stateObj = state;
  const attrs = state.attributes;
  // STOP gives no information about where the motor stopped.
  const unknown = attrs.last_command === "stop" || state.state === "unknown";
  const value = PRESETS[attrs.last_command] ?? (state.state === "closed" ? 0 : 100);
  slider.stateObj = {
    ...state,
    state: unknown ? "unknown" : state.state,
    attributes: {
      ...attrs,
      current_position: unknown ? undefined : value,
      supported_features: attrs.supported_features | 4, // SET_POSITION for dragging
    },
  };
}

function available(hass, entity) {
  const state = hass.states[entity];
  return !!state && state.state !== UNAVAILABLE;
}

// Follow the dialog's own updates, including switching covers without closing.
// Only watch direct children of the app for a newly mounted dialog.
customElements.whenDefined("ha-more-info-cover-buttons").then(() => {
  const root = document.querySelector("home-assistant")?.shadowRoot;
  if (!root) return;
  const attached = new WeakSet();
  function attach() {
    const dialog = root.querySelector("ha-more-info-dialog");
    if (!dialog?.addController || attached.has(dialog)) return;
    attached.add(dialog);
    let frame;
    function schedule() {
      if (frame || !dialog.shadowRoot?.querySelector("ha-more-info-info")) return;
      frame = requestAnimationFrame(() => {
        frame = undefined;
        updateIntermediate(dialog);
      });
    }
    dialog.addController({ hostUpdated: schedule });
    schedule();
  }
  new MutationObserver(attach).observe(root, { childList: true });
  attach();
});
