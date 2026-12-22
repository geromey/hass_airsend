# AirSend Duo for Home Assistant

This unofficial fork of the [DevMel integration](https://github.com/devmel/hass_airsend)
adds **real position feedback for Somfy IO 2W** and a **favorite position button
for Profalux**.

> **All new features in this fork require an AirSend Duo.** Somfy IO and
> Profalux use 868 MHz. The standard AirSend only supports 433 MHz and cannot
> control either protocol. It retains the features of the official integration.

[Install this fork](#installation) · [First-time setup](#requirements) · [Return to the official integration](#going-back-to-the-official-integration)

![Home Assistant controls for five Profalux shutters, two VELUX shutters and two VELUX roof windows with rain sensors](img/screenshot.png)

## Somfy IO 2W (io-homecontrol) and VELUX

The official integration sends one-way commands and assumes the position.
With two-way communication (2W), **the motor reports its actual position**.

* **Shutters** — Set the opening with a **0–100% slider**. Home Assistant
  estimates the position during travel and reads it from the motor afterwards.
* **[VELUX roof windows](docs/two-way-io.md#roof-windows) use Somfy IO 2W**.
  With the Home Assistant two-way key, the window can confirm commands.
  You also get a **Ventilation** button and, on equipped windows, a **Rain** sensor.
* **[Silence](docs/two-way-io.md#silence)** — Request slower movement on compatible
  motors. This requires the two-way key.

### Connect your covers in two-way mode

AirSend must already control the covers in one-way mode. Then open **Settings >
Devices & services > AirSend > Configure** and choose one of two ways:

| Your situation | Choose | What happens |
| --- | --- | --- |
| A two-way touch remote, such as a VELUX KLR 200, controls the covers | [**Use the key of a two-way remote**](docs/two-way-io.md#use-the-key-of-a-two-way-remote) | The remote shares its key once. Home Assistant finds all its products. No motor is paired again |
| You have no two-way remote | [**Pair one cover, without a two-way remote**](docs/two-way-io.md#pairing-assistant) | The one-way command opens the pairing. The cover moves briefly and receives the key of Home Assistant. Repeat for each cover |

[Compare the two ways](docs/two-way-io.md#connect-a-cover-in-two-way-mode) and read
[what they do to your devices](docs/two-way-io.md#what-it-does-to-your-devices) first.

**Tested on two VELUX solar shutters and two VELUX roof windows. No Somfy-branded
motor has been tested yet.**

## Profalux favorite position

**Recall the position stored in the motor** with the **Favorite** button or
the center position of the **Open / Favorite / Close** slider. These controls
appear automatically on existing Profalux covers. No extra pairing or setup
is needed.

The favorite can be at any height. Profalux motors do not report their position,
so Home Assistant shows the last command it sent.
[See the Profalux controls and dashboard options](docs/profalux.md).

## About this fork

DevMel, Somfy, VELUX and Profalux do not support this fork.

### What it does to your devices

A custom integration runs with all the rights of Home Assistant, so here is what
this one does beyond the official version:

* **It talks directly to the AirSend Duo** over your local network, without the
  addon, for everything that is two-way. It changes the radio settings of the box
  for a few seconds, then restores them. It does not change its firmware and never
  writes to its memory.
* **It adds a controller to a motor**, only if you pair a cover and confirm what
  moved. Using the key of a remote adds nothing to the motors. It never removes a
  controller and never resets a motor.
* **It stores a secret key** in the Home Assistant configuration, unencrypted.
* **It loads a script in your dashboards**, which changes the dialog of Profalux
  covers and two-way roof windows.
* **It adds no Internet connection.** As in the official version, a command that
  fails locally goes through airsend.cloud if the device has an `apiKey`.

### Tested versions

| Component | Version |
| --- | --- |
| Home Assistant | Marketplace installation verified on 2026.12.3. Tests passed on 2026.12.2 and 2026.10.4 |
| Python | 3.14 |
| AirSend addon | 1.3, with AirSendWebService 0.2 for ARM64 |
| Box | AirSend Duo |

The minimum Home Assistant version in [`hacs.json`](hacs.json) is **2026.10.4**.

### Versions of this fork

This fork is based on the official version **4.1.1**. The DevMel betas 4.2.0b1 to
4.2.0b3 are not included. Version `4.1.1+position.32` is build 32 of this fork.
The changes of each version are listed on
the [releases page](https://github.com/geromey/hass_airsend/releases).

## About AirSend

This is a Home Assistant integration for AirSend boxes, which can capture and control more than 350 devices (remote switches, lights, shutters, gates...) from 50 brands (Dio, Faac, Nice, Somfy...) by RF433 or RF868 radio commands.

**Supported boxes**

- [AirSend](https://devmel.com/fr/airsend.html) (433 MHz) — original features only
- [AirSend Duo](https://devmel.com/fr/airsend-duo.html) (433 and 868 MHz) — required for Somfy IO and Profalux

Each AirSend device is represented as a proper **Home Assistant device** with its associated entities (cover, switch, button, light, sensor).

## Requirements

If you already use the official 4.x integration, keep the AirSend addon running
and keep your existing configuration. Skip to [installation](#installation).

### 1. Install the AirSend addon

[![Add AirSend addon repository](https://my.home-assistant.io/badges/supervisor_add_addon_repository.svg)](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdevmel%2Fhass_airsend-addon)

Install and start the official **AirSend** addon. This fork still needs it.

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

  Volet salon:        # Profalux cover (channel 25455): gets the favorite position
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

An io-homecontrol cover (channel 26848) needs nothing more in `airsend.yaml` to
read its real position: the [pairing assistant](docs/two-way-io.md#pairing-assistant)
stores what it needs. Only a motor paired with another tool is declared with the
`position` option, as described in [Addresses in `airsend.yaml`](docs/two-way-io.md#addresses-in-airsendyaml).

## Installation

This fork and the official integration use the same `airsend` folder and domain.
**Only one can be installed at a time.** Back up Home Assistant before switching.

If this is your first AirSend installation, [start with the addon and device export](#requirements).

**Switching from another AirSend installation?** Keep the addon running and keep
the AirSend entry in **Settings → Devices & services**. Uninstall the old package
in the store that manages it. For a manual installation, move the old
`/config/custom_components/airsend` folder outside `custom_components` before
installing the fork. Keep `airsend.yaml`, `secrets.yaml` and all `.storage/airsend.*`
files. They include the two-way keys. Protect your backups.

### Home Assistant 2026.11 and later

Home Assistant includes the [Marketplace](https://www.home-assistant.io/integrations/marketplace/).
You no longer need to install HACS separately.

1. Sign in to Home Assistant as an administrator and open the fork with this button.

   [![Open geromey/hass_airsend in the Home Assistant Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=geromey&repository=hass_airsend&category=integration)

   You can also go to **Settings → Marketplace → Add from link** and enter
   `https://github.com/geromey/hass_airsend`.
2. Connect your GitHub account if prompted. Confirm **Add** for
   **`geromey/hass_airsend`**. If asked for the type, choose **Integration**.
3. Select **Install** and confirm. The Marketplace may show a short commit ID
   as the version.
4. **Restart Home Assistant** and [check the configuration](#configuration).

### Home Assistant 2026.10.4 through 2026.10.x

1. In [HACS](https://www.hacs.xyz/), open **⋮ → Custom repositories**.
2. Add `https://github.com/geromey/hass_airsend` as an **Integration**.
3. Find **AirSend**, check that the repository is **`geromey/hass_airsend`**
   and select **Download**.
4. **Restart Home Assistant** and [check the configuration](#configuration).

### Install manually

1. Copy `custom_components/airsend` from this repository to
   `/config/custom_components/airsend`.
2. **Restart Home Assistant** and [check the configuration](#configuration).

### Going back to the official integration

1. Uninstall the fork in the Marketplace or HACS. For a manual installation,
   move `/config/custom_components/airsend` outside `custom_components`.
   Keep the AirSend entry in **Settings → Devices & services**.
2. Install the [official integration](https://github.com/devmel/hass_airsend)
   from `devmel/hass_airsend` and **restart Home Assistant**. The entities shared
   with the official version keep their identifiers.
3. The entities that only this fork creates, such as **Favorite**, **Rain**,
   **Ventilation** or **Silence**, become unavailable. Delete them in their settings.
4. Replace the `custom:airsend-cover-row` rows in your dashboards, if you added any.
5. Keep the `.storage/airsend.*` files if you might return to this fork.
   The official integration ignores the two-way keys. Uninstalling the fork
   leaves the controller registered on the motor. Deleting the keys can
   require pairing again. Existing backups still contain the keys.

## Configuration

**Switching from DevMel 4.x or reinstalling this fork** — Open **Settings → Devices & services → AirSend**
and check that your devices and entity IDs are still there. For previously
paired covers, check that the position updates and `position_stale` is `false`.
If the position is up to date, do not pair the cover again.

**First installation** — Open **Settings → Devices & services → Add integration**
and search for **AirSend**. Confirm the detected addon URL to import the devices
from `airsend.yaml`.

Use **Reconfigure** to reload `airsend.yaml` after editing it.
Use **Configure** to start [Somfy IO 2W pairing](docs/two-way-io.md#pairing-assistant),
or to [use the key of a two-way remote](docs/two-way-io.md#use-the-key-of-a-two-way-remote).

## Device options reference

| Option | Description |
|--------|-------------|
| `type` | Device type (see [Supported device types](#supported-device-types)) |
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

Shutters and roof windows use one series of icons: closed, ventilation, nine opening
levels from 10 to 90%, and open.

![Closed, ventilation, opening levels from 10 to 90% and open, for a shutter and a roof window](img/cover-levels.svg)

Home Assistant names them `airsend:` followed by the kind and the state, such as
`airsend:shutter-closed`, `airsend:window-ventilation`, `airsend:shutter-40` or
`airsend:window-open`.

* With a [two-way position](docs/two-way-io.md), the icon follows the motor: closed at
  0%, ventilation up to 7%, then the nearest opening level from 10 to 90%, then open
  at 100%. During a movement, the level follows the position estimated every second,
  from the first percent.
* Profalux covers follow the last command. The favorite position and **Stop** show the
  50% level: the motor does not report its position.
* AOK shades without position feedback (channel 880, type 4098) also use the shutter
  icons. The [dashboard row](docs/profalux.md#optional-show-it-on-the-same-line-as-the-cover)
  highlights **Open** or **Close** based on the last command sent by Home Assistant.
  Until the first command after upgrading, it uses the previous assumed state.
  **Stop** shows the 50% level and clears the highlight. A separate remote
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

## Local connection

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

## Reporting a problem

Open an issue in [the tracker of this fork](https://github.com/geromey/hass_airsend/issues),
not in the official one.

1. Turn on the debug log: **Settings → Devices & services → AirSend → ⋮ → Enable
   debug logging**, or add this to `configuration.yaml` and restart:

   ```yaml
   logger:
     logs:
       airsend: debug
   ```

2. Reproduce the problem, then turn the debug log off. Home Assistant offers the
   log file to download.
3. In the issue, give the version of this fork, of Home Assistant and of the
   AirSend addon, the model of the box, the type and channel `id` of the device,
   what you did, what you expected and the relevant lines of the log.

**Never post** your `spurl`, your `apiKey`, your `secrets.yaml` or the content of
`.storage/airsend.*`. The log never contains the two-way key, but read the lines
before posting them and replace anything that starts with `sp://`.

## License and credits

This fork is distributed under the [GNU General Public License v3.0](LICENSE), like
the official integration.

* The original integration is by [DevMel](https://github.com/devmel/hass_airsend).
* It includes changes by yohanim and Mathieu Ruellan that are not in the official
  `master` branch.
* The io-homecontrol exchanges were checked against
  [Home IO Control](https://github.com/laberning/home_io_control).

AirSend, Somfy, VELUX and Profalux are trademarks of their owners. This fork is not
affiliated with them.
