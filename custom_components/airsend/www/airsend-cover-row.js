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

  _findIntermediate() {
    if (this._config.intermediate) return this._config.intermediate;
    const entities = this._hass.entities ?? {};
    const device = entities[this._config.entity]?.device_id;
    if (!device) return undefined;
    return Object.values(entities).find(
      (entry) =>
        entry.device_id === device &&
        entry.platform === "airsend" &&
        entry.translation_key === "intermediate_position"
    )?.entity_id;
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
    const intermediate = this._findIntermediate();
    if (!this._row || intermediate !== this._intermediate) {
      this._intermediate = intermediate;
      this._build(intermediate);
    }
    this._row.hass = this._hass;
    for (const { button, target } of this._buttons) {
      const state = this._hass.states[target];
      button.disabled = !state || state.state === UNAVAILABLE;
    }
  }
}

if (!customElements.get("airsend-cover-row")) {
  customElements.define("airsend-cover-row", AirSendCoverRow);
}
