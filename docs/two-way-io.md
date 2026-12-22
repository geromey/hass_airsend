# Two-way io-homecontrol (Somfy IO, VELUX)

[Back to the README](../README.md)

io-homecontrol is the radio protocol of Somfy IO, VELUX and other brands. The
official AirSend addon only uses it in one way: it sends a command, and nobody
knows whether the motor heard it. This fork also uses it in **two ways**: the motor
gives its real position, and can confirm an order.

> **Tested on two VELUX solar shutters and two VELUX roof windows, with one AirSend
> Duo.** No Somfy motor has been tested. DevMel, Somfy and VELUX do not support this
> work, which comes from observing the radio and from public projects such as
> [Home IO Control](https://github.com/laberning/home_io_control).

Contents: [how it works](#how-it-works) · [what it does to your devices](#what-it-does-to-your-devices) ·
[real position](#real-position-of-covers) ·
[connect a cover](#connect-a-cover-in-two-way-mode) · [pairing](#pairing-assistant) ·
[key of a remote](#use-the-key-of-a-two-way-remote) ·
[`airsend.yaml`](#addresses-in-airsendyaml) · [roof windows](#roof-windows)

See also [Somfy IO commands](somfy-io.md): every command, the bytes sent and what
was tested.

## How it works

```mermaid
flowchart LR
    HA["Home Assistant<br>this integration"] -->|"Commands, HTTP"| ADDON["Official AirSend addon"]
    ADDON -->|UDP| BOX["AirSend Duo"]
    HA <-->|"Two-way exchanges, UDP port 33863"| BOX
    BOX -->|"One-way commands"| M["Motor"]
    BOX <-->|"Position, rain, confirmed orders"| M
```

| | Sent in | Confirmation |
| --- | --- | --- |
| Shutter: open, close, stop, position | One-way by default | The position is read afterwards |
| Roof window: open, close, stop, position | Two-way, with one-way fallback at normal speed | By the motor, and the position is read afterwards |
| Silent movement | Two-way only | The position is read afterwards |
| Roof window: ventilation | Two-way only | By the motor |
| Position, rain, type and name | Two-way only | Not a command |

1. **Pairing**, once. The motor must accept a new controller, Home Assistant, and
   receive its secret key. The existing one-way remotes kept working on the motors
   tested.
2. **A question**, such as the position. The integration wakes the motor up, sends
   the request and waits for the answer. The motors tested do not ask for the key.
3. **An order**, for windows and shutters in silent mode. The motor answers with a challenge, and the
   integration proves that it holds the key. The motor then confirms the order.

## What it does to your devices

**On the AirSend Duo**

* The integration sends its own requests to the box, with the password of the
  `spurl`. They do not go through the addon, which cannot do this.
* During an exchange, it loads other radio settings in the box, then restores and
  checks the usual ones. It retries once if this fails, and writes it in the log.
  The next exchange restores them too.
* It reads the memory of the box to check that it knows the cover. It **never
  writes to it** and does not touch the firmware.
* The box cannot hear remotes or sensors during an exchange, which takes a few
  seconds. Commands from Home Assistant interrupt a reading.

**On the motor**

* [Pairing](#pairing-assistant) adds one controller to the motor. Using the
  [key of a remote](#use-the-key-of-a-two-way-remote) does not. The integration has no function to
  remove it: this requires a reset of the motor, described by its manufacturer.
* A reading cannot move a cover or change a setting.
* Each reading wakes the motor up. The effect on the battery of a solar product has
  not been measured.

**In Home Assistant**

| File | Content |
| --- | --- |
| `.storage/airsend.two_way` | Address and **secret key** of this controller, addresses of the paired motors, and the **key of a remote** when it differs |
| `.storage/airsend.shutter_keys` | Optional **secret keys** for shutters paired by another controller |
| `.storage/airsend.motors` | Type and name given by each motor |

* These files are not encrypted, and are part of the backups. Someone who has the
  key and is within radio range could control the paired windows and shutters.
* The log never contains the key.
* Two-way exchanges stay on the local network.

**What can go wrong**

* The answers of a motor are not authenticated: another transmitter could fake a
  position or the weather.
* Home Assistant can be late after a movement started from a remote, until the next
  reading.
* Another program that uses the box at the same time can interrupt an exchange.

## Real position of covers

Covers with two-way position tracking get a position slider automatically.
Open the cover details to choose an opening from 0% (closed) to 100% (open).
The slider sends a one-way `LEVEL` command, except for
[roof windows](#roof-windows) and [silent moves](#silence). The displayed position comes
from the motor over the two-way link. For example, a VELUX solar shutter
accepted a 62% opening and reported 38% closure at rest. Other motors may
report their position without accepting an absolute target.

## Connect a cover in two-way mode

A motor only obeys two-way orders from a controller that has its **secret key**. There
are two ways for Home Assistant to have the same key as the motor:

* **The remote gives its key to Home Assistant.** A two-way remote already shares a
  key with its motors. It copies this key to Home Assistant, as it would to a second
  remote. The motors do not change.
* **Home Assistant gives its key to the motor.** The motor must first accept a new
  controller. The one-way command that AirSend already has opens this pairing mode.

| | [Key of a two-way remote](#use-the-key-of-a-two-way-remote) | [Pairing through the one-way command](#pairing-assistant) |
| --- | --- | --- |
| Choose it if | A two-way remote, such as a VELUX KLR 200, controls the covers | You have no two-way remote |
| Covers | All those of the remote, together | One at a time |
| Key used | The one of the remote | The one of Home Assistant |
| Change in the motor | None | One more controller |
| Movement | None expected. A short one only if you allow it | The cover moves briefly |
| What you confirm | Which motor was found for each cover | What moved, then the position |
| Tested for real on | Two VELUX shutters and two VELUX windows | One VELUX shutter |

**In both cases, the cover must first work in one-way mode**: it is in `airsend.yaml`
and responds to its buttons in Home Assistant. In the first way, this command shows which
motor belongs to which cover. In the second one, it opens the pairing.

**A motor that already has a two-way key ignores the pairing assistant.** If it belongs
to a remote, use the key of this remote. A one-way remote or keypad, such as a VELUX
KLI 313, has no two-way key to share.

Both ways can be used in the same installation. Afterwards, the one-way remotes, the
two-way remote and the one-way commands of AirSend kept working on the tested covers.
Home Assistant reads the position in two-way mode. Shutters still receive their
commands in one-way mode, except for [silent moves](#silence). Roof windows use
two-way orders first.

## Pairing assistant

Without a two-way remote, Home Assistant gives its own key to the motor. The cover
must already respond to AirSend in one-way mode.

1. Open **Settings > Devices & services > AirSend > Configure**, then **Pair one
   cover, without a two-way remote**.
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
* Two VELUX solar shutters have been paired for real, one of them with this
  assistant. A VELUX window with a rain sensor was paired with a separate script,
  after this assistant had failed to find it. The assistant now searches the same
  way, but has not been tried again on a window. Other brands, including Somfy,
  have not been tested.
* A motor that already has a two-way controller does not answer. If this is a remote,
  [use its key](#use-the-key-of-a-two-way-remote) instead. The assistant never
  removes a controller and never resets a motor.
* The key is stored in `.storage/airsend.two_way`, which is part of the Home
  Assistant backups. It is not encrypted. Without it, motors must be paired again.

## Use the key of a two-way remote

If a two-way remote already controls the motors, Home Assistant can use the same key.
No motor is paired again, and the remote keeps working. On 22 December 2026, a VELUX
KLR 200 gave its key and the assistant connected its four products: two solar shutters
and two roof windows. Each one-way stop identified exactly one motor, and nothing moved.

1. Open **Settings > Devices & services > AirSend > Configure**, then **Use the key
   of a two-way remote**.
2. Start the copy on the remote, then submit at once. On a VELUX KLR 200: **New
   product > Copy control pad**. Never use **Control pad lost**, which changes the key.
3. The assistant receives the key and calls the motors that use it: only a motor
   with the same key answers. Search again if one is missing.
4. Choose the covers to identify. Nothing is saved until you confirm the result.

**How a motor is matched with a cover of `airsend.yaml`.** A motor does not know the
channels of AirSend, which can share one radio address. For each cover, the assistant:

1. makes Home Assistant the last controller of each motor, with a two-way stop,
2. sends a one-way stop on the channel of the cover, up to three times,
3. asks each motor who sent its last command. The one that changed belongs to this
   cover. If several changed, the cover is not connected.

Things to know:

* The KLR 200 shows that the copy is finished as soon as it has sent the key. Home
  Assistant still has to find the motors: follow its screen, not the remote.
* If the remote finds nothing to copy to, start the copy again on the remote, then
  submit again in Home Assistant.
* The two shutters did not acknowledge the first version of the two-way stop, which had
  no wake-up signal. It now has one, as silent moves do. This change passed the tests on
  a simulated motor, and has not been tried on real shutters yet.
* A stop sent to a motor at rest moves some motors to their favorite position. Stay
  where you can see the covers.
* If a motor does not record a stop at rest, tick **move a cover for a few seconds**:
  the assistant closes or opens it briefly, compares the positions, then brings it back.
* The covers must exist in `airsend.yaml` and respond in one-way mode. With several
  AirSend boxes, only the covers of the first one are used.
* If no motor was paired before, Home Assistant adopts the key of the remote. Otherwise,
  each motor keeps the key that it was found with.
* Addresses declared in `airsend.yaml` have priority: these covers are checked but
  never changed.
* If something fails, or if a cover is not identified, all the steps are written in
  one warning of the Home Assistant log, without key or radio address.

## Addresses in `airsend.yaml`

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
      rain_interval: 300                # seconds, optional, roof windows only
      manufacturer: VELUX               # shown in the device details, optional
```

* The tested shutter gives its position without asking for the two-way key, so the
  key is not needed here.
* The position is read 4 s after OPEN, CLOSE or a slider move with a known
  direction, and 6 s after STOP or a command with an unknown direction.
  While the motor reports a movement, the next reading is halfway when more
  than 30 s are left, else 3 s after the expected end. A reading without answer
  is tried again 2 s later, then the delay doubles up to 16 s, until 30 s after
  the expected end. A motor that does not report its movement is read every
  10 s until its position is stable. Then the position is read at each
  `interval`. A movement started from another remote is only seen at the next
  reading. `homeassistant.update_entity` reads it on demand.
* Each reading wakes the motor up. Its effect on the battery of a solar shutter
  has not been measured: avoid short intervals.
* On 19 December 2026, the two VELUX SSL shutters answered 64 to 79% of the
  readings during a silent movement, from the first second. At normal speed,
  they answered 18 to 45% of them, often only after 5 to 19 s. In both modes,
  the answers gave the real position during the movement.
* If a reading fails, the last position is kept and the attribute
  `position_stale` is `true`. `position_updated` gives the time of the last
  successful reading. The answer of the motor is not authenticated.
* The same answer gives other attributes, kept from the last successful
  reading. An attribute is absent when the motor does not give it.

  | Attribute | Content |
  | --- | --- |
  | `motor_moving` | `true` while the motor reports a movement |
  | `battery` | `full`, `normal` or `low`. This is a level, not a percentage. A motor powered by the mains gives none |
  | `remaining_time` | Seconds before the end of the movement |
  | `last_command_by` | `this_controller` or `other_controller`, such as a remote or a wall switch |
  | `last_command_origin` | Kind of controller of the last command, such as `user`, `rain`, `timer` or `motor` |

  On 19 December 2026, the two VELUX SSL shutters reported `full`, and the
  roof window gave no battery level. All three answers gave the last command.
* During a movement, `current_position` is estimated every second between two
  readings, and `position_estimated` is `true`. Each reading replaces the
  estimate. A reading that repeats the starting position of a motor that does
  not report its movement leaves the estimate going. If the readings fail, the
  last estimate stays, with `position_stale` and `position_estimated` at
  `true`, until the next successful reading. The details of the cover and the
  dashboard follow the estimate, and the icon shows the nearest opening level,
  every 10%.
  Four more attributes describe the estimated travel.

  | Attribute | Content |
  | --- | --- |
  | `travel_from` | Opening at `travel_start`, in percent |
  | `travel_to` | Opening at the end of the movement, in percent |
  | `travel_start` | Time of the command or of the last reading in motion |
  | `travel_end` | Expected end of the movement |

  The estimate starts with the command, at a default speed: 2.23%/s for a
  shutter at normal speed and 1.02%/s in silent mode, 3.8%/s for a roof window,
  1.74%/s in silent mode (assumed) and 2.05%/s towards ventilation. Two readings
  of the same movement measure the real speed of the device. Half of each
  measurement goes into a learned speed per device and mode, kept in
  `.storage/airsend.speeds`. A movement started elsewhere uses the
  `remaining_time` of the motor instead. At normal speed, this time was about
  15 to 20% too short on the tested shutters.
* `spurl` must contain the IPv4 address of the box (directly or with `rhost`),
  and Home Assistant must reach it on UDP port 33863 without address translation.
* `invert` does not apply to the position reported by the motor.

In the cover details, a fresh reading at rest highlights the matching button
in the same color as **Silence On**. The shortcuts are **Open** at 100%, **50%**
at 50%, **Ventilation** (window) or **7%** (shutter) at 7%, and **Close** at 0%.
Other readings, stale values and movement leave all position buttons unselected.
The Silence setting is independent.

## Silence

A tracked shutter has four shortcuts above **Stop** and **Silence**. **Open**,
**50%**, **7%** and **Close** use the shutter icons of these positions: open, 50%
level, ventilation and closed. The 7% shortcut requests
a small opening. Whether it leaves gaps between the slats depends on the shutter.
The stock 0/25/75/100% row is hidden outside the editor. Other favorite lists remain visible.

* **Silence** is a per-cover switch. It starts off and Home Assistant restores
  the last setting after restart. Changing it sends no radio command.
* When on, the next open, close or position request from Home Assistant uses
  two-way slow speed, including requests from automations. On one VELUX solar
  shutter, full travel took about 90 seconds instead of 45. There is no speed
  feedback. Other motors, including windows, may ignore or refuse the request.
* If the acknowledgement is lost, Home Assistant reads the motor once. A matching
  target confirms the request, even if the shutter is still moving. If the motor
  gives no target, its position must already match. Otherwise the integration
  reports an error and schedules a position check. It never repeats the movement
  at normal speed. **Stop** still has a one-way
  fallback. The window's native **Ventilation** command has no speed setting.
* A two-way key is required. The dialog shows **Silence —** when the switch is
  unavailable. Position readings alone do not enable it. For an independently
  paired shutter, the optional private Home Assistant store
  `.storage/airsend.shutter_keys` (version 1) maps each lowercase
  `controller:motor` address pair to its 16-byte key in hexadecimal.
  The integration only reads this store. It never uses these keys for pairing.

## Roof windows

A roof window that holds the two-way key **of this Home Assistant** gets more than
a position. There is nothing to configure: 40 s after the start, the integration
asks each such motor for its type, once. The type is kept in
`.storage/airsend.motors`, and the entities below appear after an automatic reload
of the integration.

| Entity | What it does |
| --- | --- |
| Cover | Open, close, stop and position are sent in two-way mode first |
| **Rain** binary sensor | `Wet` when the rain sensor keeps the window closed |
| **Ventilation** button | Goes to the ventilation position of the window, 7% open on the tested one |
| **Motor name** diagnostic sensor | The name that the motor gives itself, such as `Window operator` |

The cover details keep the native slider and show one line of positions, from open to
closed, each with the [icon of its state](../README.md#icons-of-the-covers): **Open**,
**50%**, **Ventilation** and **Close**. **Stop** and [**Silence**](#silence) share the next line.

The [dashboard row](profalux.md#optional-show-it-on-the-same-line-as-the-cover) shows the
**Ventilation** button before **Open**, **Stop** and **Close**. The same row can be used
for a tracked shutter. It highlights **Open** at 100%, **Close** at 0% and
the window's **Ventilation** at 7%. Other openings have no matching shortcut
on the row. The slider and additional shortcuts remain in the cover details.

The device details show `Roof window with rain sensor`, or `Roof window` without
a rain sensor.

* At normal speed, if the window does not confirm a movement, the integration
  retries in one-way mode. The same applies to Stop at either speed.
* The Ventilation button has no one-way fallback. An unconfirmed order is sent once
  more. Home Assistant then reads the position, for up to about a minute, and shows an
  error only if the window did not reach its ventilation position.
* If the window **refuses** an order, it did not move. The order is sent again, twice
  at most, for two codes that concern the exchange only: `18` (wrong proof) and `70`
  (interrupted session). Any other refusal, such as rain or a locked motor, is final:
  nothing else is sent and Home Assistant shows an error with the code. The log keeps
  the code of every refusal. The names of the codes come from
  [Home IO Control](https://github.com/laberning/home_io_control/blob/c3dcc201398647d15812308aded63024e0e033c9/components/home_io_control/proto_constants.h#L490).
* The integration never sends the order that opens a window in spite of the rain.
* **Rain** is read every 5 minutes, or every `rain_interval` seconds (60 at least).
  It can therefore be late: do not rely on it to protect your home. It is
  `Unknown` while the window does not answer.
* The window does not say that it rains, only the lowest closure that it accepts.
  Rain is deduced from a limit of 89% or more. Only dry weather has been observed
  on the tested window.
* A window paired with the key of another tool keeps its one-way commands and its
  position only.
* These orders were tested on one VELUX window. From Home Assistant, it also opened,
  closed, reached positions and went to ventilation. The position, the rain (in dry
  weather), the type and the name were read on this window. The one-way fallback has
  only been tested with a simulated box and motor.
* On that window, three orders out of eleven were refused, and the same orders worked
  less than a minute later. The code was not recorded at that time. A later order was
  refused with code `70`, then accepted when the integration sent it again.
