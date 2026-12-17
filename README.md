[![airsend](https://img.shields.io/github/release/devmel/hass_airsend/all.svg?style=plastic&label=Current%20release)](https://github.com/devmel/hass_airsend) [![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=plastic)](https://github.com/hacs/integration) [![downloads](https://img.shields.io/github/downloads/devmel/hass_airsend/total?style=plastic&label=Total%20downloads)](https://github.com/devmel/hass_airsend)

# AirSend
This is a Home Assistant integration for AirSend boxes, which can capture and control more than 350 equipements (Remote Switchs, Lights, Shutters, Gate... ) from 50 brands (Dio, Faac, Nice, Somfy...) by RF433 or RF868 radio commands.

### Supported boxes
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

### Manual installation (until the repository is available in HACS)


1. In HACS, go to **Integrations** → click the three-dot menu → **Custom repositories**.
2. Add the repository URL: `https://github.com/devmel/hass_airsend` and select **Integration** as the category.
3. Search for **AirSend** in HACS and click **Install**.
4. **Restart** Home Assistant.
5. Go to **Settings → Integrations → Add integration** and search for `AirSend`.

### HACS (recommended)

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
| `position` | Read the real position of a two-way io-homecontrol cover, see below |

## Real position of io-homecontrol covers

See [Somfy IO commands](docs/somfy-io.md) for every command, what was tested and
the planned stop button.

AirSendWebService only sends one-way io-homecontrol commands, so Home Assistant
has to assume where a cover is. Once the motor is also paired in two-way mode
through the AirSend Duo, the integration asks the motor for its real position.

Covers with two-way position tracking get a position slider automatically.
Open the cover details to choose an opening from 0% (closed) to 100% (open).
The slider sends a one-way `LEVEL` command. The displayed position comes
from the motor over the two-way link. For example, a VELUX solar shutter
accepted a 62% opening and reported 38% closure at rest. Other motors may
report their position without accepting an absolute target.

### Pairing assistant

The cover must already respond to AirSend in one-way mode. No other remote is
needed.

1. Open **Settings > Devices & services > AirSend > Configure**.
2. Choose the cover, and stay where you can see it. The assistant uses the one-way
   command to ask the motor to accept a new controller: the cover moves briefly.
3. Say what moved. No key is sent unless **only** the chosen cover moved.
4. The assistant finds the motor, gives it the key of this Home Assistant, checks
   that it holds it and shows its position. Confirm that it is right.

Things to know:

* Pair one cover at a time. If an attempt fails after the cover moved, start again
  at once: the motor stays in pairing mode for a while, and the assistant
  continues without moving it again. It stops if several motors answer, or if the
  type is not the expected one.
* One-way commands kept working on the VELUX solar shutter used to develop this.
  This is not guaranteed for other motors: keep access to the motor button.
* Only that shutter has been paired for real, with the tool this assistant was
  ported from. Windows and other brands, including Somfy, have not been tested.
* A motor that already has a two-way controller does not answer. The assistant
  never removes a controller and never resets a motor.
* The key is stored in `.storage/airsend.two_way`, which is part of the Home
  Assistant backups. It is not encrypted. Without it, motors must be paired again.

### Addresses in `airsend.yaml`

A motor paired with another tool can be declared by hand. These addresses have
priority over the assistant:

```yaml
devices:
  Bedroom shutter:
    type: 4098
    spurl: !secret spurl
    channel:
      id: 26848
      source: 123456789
    position:
      controller: !secret io_controller # six hexadecimal digits, between quotes
      motor: !secret io_motor           # six hexadecimal digits, between quotes
      interval: 1800                    # seconds, optional
```

* The tested shutter gives its position without asking for the two-way key, so the
  key is not needed here.
* The position is read 10 s after OPEN, CLOSE or a slider move with a known
  direction, and 6 s after STOP or a command with an unknown direction,
  then every 10 s until it is stable, then at each `interval`. A movement started from another remote is only
  seen at the next reading. `homeassistant.update_entity` reads it on demand.
* Each reading wakes the motor up. Its effect on the battery of a solar shutter
  has not been measured: avoid short intervals.
* If a reading fails, the last position is kept and the attribute
  `position_stale` is `true`. `position_updated` gives the time of the last
  successful reading. The answer of the motor is not authenticated.
* `spurl` must contain the IPv4 address of the box (directly or with `rhost`),
  and Home Assistant must reach it on UDP port 33863 without address translation.
* `invert` does not apply to the position reported by the motor.

## Intermediate position of Profalux covers

Every Profalux cover (channel `id: 25455`) automatically gets an **Intermediate
position** button, without any option. It sends the cover to the position stored
in its motor. It uses the same radio channel as the cover, always through the
local connection.

The cover details dialog automatically provides a three-position slider.
Drag the handle and release it when the desired command appears. The top
quarter selects **Open**, the middle half selects **Favorite** and the bottom
quarter selects **Close**. Crossing the middle during a drag sends no command.
You can also tap the drawing or use the arrow keys.

**Favorite** recalls the position stored in the motor. The **Favorite** button
between **Stop** and **Close** does the same thing. Neither changes the stored
position. The center mark is a shortcut, not a 50% opening measurement.

Profalux motors do not report position. The slider follows the last command
sent through this integration, including commands sent from another dashboard.
After **Stop**, the position is unknown. A separate remote can move the cover
without updating Home Assistant.

The extra controls use the Home Assistant 2026.12 cover dialog layout.
If a frontend update changes the layout, the separate **Intermediate
position** button remains available.

### Optional: show it on the same line as the cover

Home Assistant shows the button on its own line. The integration also provides a
row that puts it next to STOP. There is no file to copy and no resource to add:
use the row in an **Entities** card.

```yaml
type: entities
entities:
  - type: custom:airsend-cover-row
    entity: cover.bedroom
```

The button of the same cover is found automatically. `intermediate` selects
another button and `intermediate_name` changes the text shown on hover.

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

![Screenshot](https://raw.githubusercontent.com/devmel/hass_airsend/master/img/screenshot.png)
