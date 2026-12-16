/**
 * Entities card row: up, stop, intermediate position and down on one line.
 *
 *   - type: custom:airsend-cover-row
 *     entity: cover.bedroom
 *
 * The intermediate position button of the same device is found automatically.
 * Optional: "intermediate" (another button) and "intermediate_name" (label).
 */
const UNAVAILABLE = "unavailable";

function findIntermediate(hass, cover) {
  const entities = hass?.entities;
  const entry = entities?.[cover];
  if (!entry?.device_id || entry.platform !== "airsend") return undefined;
  return Object.values(entities).find(
    (button) =>
      button.device_id === entry.device_id &&
      button.platform === "airsend" &&
      button.entity_id.startsWith("button.") &&
      button.translation_key === "intermediate_position"
  )?.entity_id;
}

class AirSendCoverRow extends HTMLElement {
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

  _build(intermediate) {
    const { entity } = this._config;
    const intermediateName =
      this._config.intermediate_name || this._hass.entities?.[intermediate]?.name;
    const controls = document.createElement("div");
    controls.style.cssText = "display:flex;flex:none;white-space:nowrap";
    this._buttons = [
      ["ui.card.cover.open_cover", "Open", "mdi:arrow-up", "cover", "open_cover", entity],
      ["ui.card.cover.stop_cover", "Stop", "mdi:stop", "cover", "stop_cover", entity],
      [null, "Intermediate position", "mdi:window-shutter-settings", "button", "press", intermediate],
      ["ui.card.cover.close_cover", "Close", "mdi:arrow-down", "cover", "close_cover", entity],
    ].filter(([, , , , , target]) => target).map(([key, fallback, icon, domain, service, target]) => {
      const button = document.createElement("ha-icon-button");
      button.label =
        (key ? this._hass.localize(key) : intermediateName) || fallback;
      button.title = button.label;
      const image = document.createElement("ha-icon");
      image.icon = icon;
      button.append(image);
      button.addEventListener("click", (event) => {
        event.stopPropagation();
        this._hass.callService(domain, service, { entity_id: target });
      });
      controls.append(button);
      return { button, target };
    });
    this._row = document.createElement("hui-generic-entity-row");
    this._row.setAttribute("no-secondary", "");
    this._row.config = this._config;
    this._row.append(controls);
    this.replaceChildren(this._row);
  }

  _update() {
    const intermediate = this._config.intermediate ||
      findIntermediate(this._hass, this._config.entity);
    if (!this._row || intermediate !== this._intermediate) {
      this._intermediate = intermediate;
      this._build(intermediate);
    }
    this._row.hass = this._hass;
    for (const { button, target } of this._buttons) {
      button.disabled = !available(this._hass, target);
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

function updateIntermediate(dialog) {
  const bar = coverButtons(dialog);
  const root = bar?.shadowRoot;
  const stop = root?.querySelector('ha-control-button[data-action="stop"]');
  const cover = bar?.stateObj?.entity_id;
  const hass = dialog.hass;
  const target = stop && bar.mode === "position" && findIntermediate(hass, cover);
  let button = root?.querySelector("[data-airsend-intermediate]");
  if (!target) {
    button?.remove();
    return;
  }
  if (!button || button.dataset.airsendIntermediate !== target) {
    button?.remove();
    button = document.createElement("ha-control-button");
    button.dataset.airsendIntermediate = target;
    const content = document.createElement("div");
    content.className = "content";
    const icon = document.createElement("ha-icon");
    icon.icon = "mdi:window-shutter-settings";
    const label = document.createElement("span");
    label.textContent = "Favorite";
    content.append(icon, label);
    button.append(content);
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
  button.label = hass.entities[target].name || "Intermediate position";
  button.disabled = !available(hass, cover) || !available(hass, target);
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
