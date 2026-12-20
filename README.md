# AirSend, with two-way io-homecontrol and the Profalux favorite position

> **This is an unofficial fork** of the [DevMel integration](https://github.com/devmel/hass_airsend)
> for Home Assistant. It is not supported by DevMel, Somfy, VELUX or Profalux. It
> keeps every feature of the official version, and adds the two below.

## What this fork adds

| | Official integration | This fork |
| --- | --- | --- |
| **Somfy IO / VELUX covers** (io-homecontrol) | Sends commands and assumes the position | Reads the **real position** from the motor, with a 0-100% slider and a [Silence switch](docs/two-way-io.md#silence) when the key is available |
| **VELUX roof windows** | Same | Also a **Rain** sensor, a **Ventilation** button, and confirmed orders |
| **Profalux covers** | Up, stop, down | Also the **intermediate position** stored in the motor, as a button and a three-position slider |

### [Two-way io-homecontrol: how it works](docs/two-way-io.md)

The motor is paired once more, with Home Assistant this time, by an assistant. It
then answers questions and confirms orders. The official addon is still needed,
and existing one-way remotes kept working on the motors tested. Needs an
**AirSend Duo**.

**Tested on two VELUX solar shutters and one VELUX roof window. No Somfy motor has
been tested**, although the protocol is the same. Silent speed was measured on one shutter. Its effect on roof windows is unknown.

### [Profalux intermediate position: how it works](docs/profalux.md)

Nothing to pair and nothing to configure. The official addon sends the command, and
the motor still does not report its position.

### What it does to your devices

A custom integration runs with all the rights of Home Assistant, so here is what
this one does beyond the official version:

* **It talks directly to the AirSend Duo** over your local network, without the
  addon, for everything that is two-way. It changes the radio settings of the box
  for a few seconds, then restores them. It does not change its firmware and never
  writes to its memory.
* **It adds a controller to a motor**, only if you start the pairing assistant and
  confirm what moved. It never removes a controller and never resets a motor.
* **It stores a secret key** in the Home Assistant configuration, unencrypted.
* **It loads a script in your dashboards**, which changes the dialog of Profalux
  covers and two-way roof windows.
* **It adds no Internet connection.** As in the official version, a command that
  fails locally goes through airsend.cloud if the device has an `apiKey`.

Each page above gives the details, the limits and what has not been tested.

## About AirSend

This is a Home Assistant integration for AirSend boxes, which can capture and control more than 350 equipements (Remote Switchs, Lights, Shutters, Gate... ) from 50 brands (Dio, Faac, Nice, Somfy...) by RF433 or RF868 radio commands.

**Supported boxes**

- [AirSend](https://devmel.com/fr/airsend.html) (RF433)
- [AirSend Duo](https://devmel.com/fr/airsend-duo.html) (RF433 & RF868)


Each AirSend device is represented as a proper **Home Assistant device** with its associated entities (cover, switch, button, light, sensor).


## Requirements

### 1. Install the AirSend addon

[![Add AirSend addon repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdevmel%2Fhass_airsend-addon)

Install and start the **AirSend** addon.

### 2. Create `airsend.yaml`

Export your devices from [airsend.cloud](https://airsend.cloud) → Import/Export → Export YAML (select `spurl` for local connection).

Place the exported `airsend.yaml` in your `/config` folder.

Add your AirSend local connection string to `secrets.yaml`:

```yaml
spurl: sp://**************@[fe80::xxxx:xxxx:xxxx:xxxx]?gw=0&rhost=192.168.xxx.xxx
```

Example `airsend.yaml`:

```yaml
devices:
  AirSend box:
    type: 0
    spurl: !secret spurl
    sensors: true      # enables temperature and illuminance sensors
    bind: 1
    refresh: 300

  Volet salon:
    id: 12345
    type: 4098
    invert: true      # add this option for covers where open/close logic is reversed (e.g. shade sails, projector screens)
    apiKey: !secret apiKey
    spurl: !secret spurl
    channel:
      id: 25455
      source: 94311

  Lumiere pergola:
    id: 65838
    type: 4100         # dimmable light
    apiKey: !secret apiKey
    spurl: !secret spurl
    wait: true
    channel:
      id: 26848
      source: 1442421508
```

## Installation

### This fork

This fork and the official integration share the `airsend` folder and domain:
only one of them can be installed. The HACS links further down install the
**official** integration, without the features of this fork. Report problems
with this fork in [its issue tracker](https://github.com/geromey/hass_airsend/issues),
not to DevMel.

**With HACS**

1. If the official integration was installed with HACS, remove it in HACS
   first. Do not delete the AirSend integration in **Settings → Integrations**.
2. In HACS, open the three-dot menu → **Custom repositories**.
3. Add `https://github.com/geromey/hass_airsend` with the **Integration** type.
4. Search for **AirSend** in HACS, check that it comes from `geromey/hass_airsend`,
   and click **Download**.
5. **Restart** Home Assistant.
6. Go to **Settings → Integrations → Add integration** and search for `AirSend`,
   unless it is already there. Entities created by version 4 of the official
   integration keep their identifiers.

**Manually**

1. Copy `custom_components/airsend` from this repository to
   `/config/custom_components/airsend`, in place of the official version if it is
   installed. Keep a copy of the former folder to go back.
2. Follow steps 5 and 6 above.

### Official integration: manual installation (until the repository is available in HACS)


1. In HACS, go to **Integrations** → click the three-dot menu → **Custom repositories**.
2. Add the repository URL: `https://github.com/devmel/hass_airsend` and select **Integration** as the category.
3. Search for **AirSend** in HACS and click **Install**.
4. **Restart** Home Assistant.
5. Go to **Settings → Integrations → Add integration** and search for `AirSend`.

### Official integration: HACS

[![airsend](https://img.shields.io/github/release/devmel/hass_airsend/all.svg?style=plastic&label=Current%20release)](https://github.com/devmel/hass_airsend) [![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=plastic)](https://github.com/hacs/integration) [![downloads](https://img.shields.io/github/downloads/devmel/hass_airsend/total?style=plastic&label=Total%20downloads)](https://github.com/devmel/hass_airsend)

1. Ensure [HACS](https://hacs.xyz) is installed.
2. Search for `AirSend` in HACS and install it, or use the button below.
3. **Restart** Home Assistant.
4. Go to **Settings → Integrations → Add integration** and search for `AirSend`.

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Devmel&repository=hass_airsend)



## Configuration

After the integration added, the internal URL of the addon will be auto-detected. Confirm and your devices will appear automatically.

To reload devices after modifying `airsend.yaml`, use the **Reconfigure** option on the integration.

## Device options reference

| Option | Description |
|--------|-------------|
| `type` | Device type (see table above) |
| `id` | AirSend cloud device ID |
| `apiKey` | AirSend cloud API key |
| `spurl` | Local connection string |
| `channel` | RF channel definition (`id`, `source`, `mac`, `seed`) |
| `wait` | Wait for RF confirmation before returning (`true`/`false`) |
| `sensors` | Enable temperature and illuminance sensors for AirSend box (`true`/`false`) |
| `bind` | Channel ID to bind for incoming RF messages |
| `refresh` | Poll interval in seconds (default: 300). Covers also use it to re-check reachability, and retry every 30 s while the bridge looks down so entities recover on their own |
| `invert` | Give possibility to reverse command UP/DOWN as DOWN/UP |
| `device_class` | Kind of cover, such as `shutter`, `window` or `awning`. Covers that use Profalux, AOK or io-homecontrol get [shutter icons](#icons-of-the-covers) without it |
| `position` | Read the real position of a [two-way io-homecontrol cover](docs/two-way-io.md#addresses-in-airsendyaml) |

## Icons of the covers

Shutters and roof windows have an icon for each state:

![Open, partly open, ventilation and closed, for a shutter and a roof window](img/cover-icons.svg)

* With a [two-way position](docs/two-way-io.md), the icon follows the motor: closed at
  0%, ventilation up to 7%, then the nearest of nine opening levels from 10 to 90%,
  then open at 100%. During a movement, the level follows the position estimated
  every second, from the first percent.

  ![Opening levels from 0 to 100%, for a shutter and a roof window](img/cover-levels.svg)
* Profalux covers follow the last command. The favorite position and **Stop** show the
  partly open icon.
* AOK shades without position feedback (channel 880, type 4098) also use the shutter
  icons. The [dashboard row](docs/profalux.md#optional-show-it-on-the-same-line-as-the-cover)
  highlights **Open** or **Close** based on the last command sent by Home Assistant.
  Until the first command after upgrading, it uses the previous assumed state.
  **Stop** shows the partly open icon and clears the highlight. A separate remote
  can move the shade without updating Home Assistant.
* Other covers are only open or closed.

Profalux and io-homecontrol covers get the shutter icons, and two-way roof windows the
window icons. For another window, add `device_class: window` in `airsend.yaml`. Any
other `device_class` keeps the icon of Home Assistant, and so does an icon chosen in
the settings of the entity.

The icons are in the script loaded in the dashboards. An application that does not load
it, such as a mobile widget, may show no icon.

## One conversation at a time

An AirSend box has a single radio. Local commands sent to the same box are
queued instead of being sent in parallel, and UP, DOWN, ON, OFF and level commands
are repeated up to twice if the box answers 500. STOP and TOGGLE are never
repeated, because sending them twice can have another effect. A command
interrupts a position reading in progress.

## Informations

This integration requires the [AirSend addon](https://github.com/devmel/hass_airsend-addon) to communicate with your AirSend hardware locally.
For local connection, the AirSend IPv4 address is required, you can find it in your router or [Airsend App for Windows](https://apps.microsoft.com/detail/9nblggh40m8w).
If you `DO NOT` provide ?gw=0&rhost=... then you may face unexpected `HTTP/500` status code or `HTTP/262` status code at Home Assistant level.

## Supported device types

| Type | Value | Description |
|------|-------|-------------|
| AirSend box | `0` | The AirSend hardware box (state, temperature, illuminance) |
| Sensor | `1` | Generic RF sensor |
| Cover | `4098` | Roller shutter, blind (open/close/stop) |
| Cover with position | `4099` | Roller shutter with position control (0-100%) |
| Switch | `4097` | On/Off switch |
| Button | `4096` | Single-action button (toggle) |
| Light | `4100` | Dimmable light (0-100%) |

## Preview

![Screenshot](https://raw.githubusercontent.com/geromey/hass_airsend/HEAD/img/screenshot.png)
