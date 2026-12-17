# Somfy IO (io-homecontrol) commands

[Back to the README](../README.md) · [How the two-way link works](two-way-io.md)

AirSend calls this protocol `IOU`, channel `id: 26848`. Somfy, VELUX and other
brands use it. This page lists the commands, what they do, and how far each one
has been tested.

> **Tested on two VELUX solar shutters and one VELUX roof window.** No Somfy motor has been tested.
> The radio protocol is the same, but a motor may react differently.

## One-way and two-way

| | One-way (1W) | Two-way (2W) |
| --- | --- | --- |
| Who speaks | The box sends, the motor never answers | The box and the motor talk to each other |
| Sent by | AirSendWebService (the addon) | This integration, directly to the AirSend Duo over UDP |
| What you learn | `SENT`: the box transmitted the command | The motor heard the order, accepted it, and where the cover is |
| Needs | The cover already works with AirSend | The motor is also [paired in two-way mode](two-way-io.md#pairing-assistant) |

A two-way order takes four messages:

1. The box sends the **order**.
2. The motor answers with a **challenge**. It heard the order but has not accepted it.
3. The box sends a **proof**, computed with the two-way key.
4. The motor sends an **acknowledgement**. It accepted the order.

Reading the position takes two messages, a question and an answer. The tested
motors do not ask for the key. The same goes for the name, product number and
type on one shutter and one window, and for the rain limit on the window.

## Commands that work

"In Home Assistant" tells what the integration uses today. Roof windows holding
the key of this Home Assistant use 2W first, then 1W if the order is not confirmed.
The table shows normal operation. With [Silence](two-way-io.md#silence) enabled,
both shutters and windows use 2W for movement (speed byte `05` instead of `06`).
Only Stop retains the 1W fallback in this mode.

| Command | 1W | 2W | In Home Assistant |
| --- | --- | --- | --- |
| **Open** | `UP` | Move to 100% | 1W, windows 2W |
| **Close** | `DOWN` | Move to 0%, tested on one shutter and one window | 1W, windows 2W |
| **Go to a position** | `LEVEL`, 0 (closed) to 100 (open) | Move to 0-100% | 1W, windows 2W |
| **Stop** | `STOP` | Stop order | 1W, windows 2W |
| **Ventilation position of a window** | None known | Tested on one window | Windows |
| **Slow, silent move** | None known | Measured on one shutter | Silence switch |
| **Read the position and the target** | Not possible | Position request | 2W |
| **Read the name, product number and type** | Not possible | Tested on one shutter and one window | Type of each motor, name of the windows |
| **Read the rain limit of a window** | Not possible | Tested on one window, in dry weather | Windows |

The 2W orders are in [`move.py`](../custom_components/airsend/move.py), the
information requests in [`info.py`](../custom_components/airsend/info.py) and their
use for windows in [`window.py`](../custom_components/airsend/window.py).

### Open, close and go to a position

`UP` sends the same order as `LEVEL 100`, and `DOWN` the same order as `LEVEL 0`.
`ON` and `OFF` are other names for `UP` and `DOWN`.

A 2W acknowledgement is often missed when a move starts: 6 times out of 10 in one
series, although all 10 moves were executed. Only a position reading at rest
proves that the cover arrived.

While the cover moves, a reading can still give the **old position**. Look at the
**target** too: it already shows where the cover is going.

### Stop

| | 1W | 2W |
| --- | --- | --- |
| Stops while moving | 4 out of 4, on one shutter | 4 out of 4 and 12 out of 12, on two shutters |
| Duration of the call | 1.8 to 2.2 s | 2.0 to 4.9 s |
| If the motor does not hear it | Nothing tells you | No acknowledgement, so the order is repeated |

In these trials, every acknowledged 2W stop did stop the cover. After a stop, the
motor reports an unknown target.

> **Do not repeat a 1W stop blindly.** Some motors go to their favorite position
> when they receive a stop at rest. The integration never repeats it.

### Read the position

The motor reports two values, its position and its target:

| Position | Target | Meaning |
| --- | --- | --- |
| Same twice | Equal to the position | The cover arrived |
| Same twice | Unknown | The cover was stopped on its way |
| Any | Different from the position | The cover is moving, or could not finish |

See [Real position of covers](two-way-io.md#real-position-of-covers)
for the attributes and reading intervals in Home Assistant.

### Read the name, product number and type

Tested on one resting VELUX solar shutter: 6 requests, 6 direct answers, and each
answer was the same twice. The shutter did not move.

| Request | Answer | What the shutter gave |
| --- | --- | --- |
| `0x50` | `0x51` | The name `Shutter`, after a null byte |
| `0x54` | `0x55` | No product number: nine zeros and no text |
| `0x56` | `0x57` | Type 2, subtype 0: a roller shutter. No model text |

The last two answers also hold a few bytes whose meaning is unknown. [Another VELUX solar
shutter](https://github.com/laberning/home_io_control/blob/c3dcc201398647d15812308aded63024e0e033c9/tests/corpus/captures/discovery/velux_ssl_discovery_tahoma_pairing.yaml)
gave the same name and type, so these answers do not identify a commercial model.

The VELUX window gave the name `Window operator` after a `0C` byte, no product
number, and type 4, subtype 1: a window with a rain sensor. None of these answers
tells the brand.

A motor may ask for the key first, and `info.py` then sends the proof. This has
only been tested on a simulated motor. An answer `0xFE` followed by `08` means
that the motor does not know the request.

### Roof windows: rain and ventilation

Request `0x25` with three null bytes asks for the **lowest closure** that the motor
accepts now. Its answer `0x26` holds this limit in its second and third bytes:

| Limit | Meaning | Source |
| --- | --- | --- |
| `0000`, 0% | No restriction | Read on the tested window, in dry weather |
| `BA00`, 93% | Rain: only the ventilation position is left | [Another VELUX window](https://github.com/laberning/home_io_control/blob/c3dcc201398647d15812308aded63024e0e033c9/tests/corpus/captures/probe/velux_window_probe_limitation_rain_sx1262.yaml) |
| `C800`, 100% | Rain: the window stays closed | [VELUX CVP flat roof window](https://github.com/laberning/home_io_control/issues/272) |

The integration reports rain from 89%. Something else than rain could raise this
limit, such as another controller: this has not been observed.

Order `0xD803` sends the window to its ventilation position. The tested window went
to 93% closure and then reported an unknown target.

While moving, the window reported its real position, unlike the shutters. One 2W
series gave: 30% and 100% open, closed, ventilation, and two stops on the way, in
2.0 and 2.3 s. All were acknowledged.

## Commands not tested on a motor

AirSendWebService `0.2` and `0.22` accept the 1W commands below on a simulated
box. Nobody has checked what a real motor does with them.

| Command | Mode | What we know |
| --- | --- | --- |
| `USERPOSITION` | 1W | Asks for the favorite position, called "My" by Somfy |
| `PEDESTRIAN`, `MIDDLE` | 1W | Both send the same order, the pedestrian position of a gate. **Not a 50% opening** |
| `TOGGLE` | 1W | Sends another kind of order. Effect unknown, not recommended |
| Favorite position | 2W | Same code as in 1W, not written yet |

## Commands refused by AirSendWebService

`OPEN`, `CLOSE`, `LEFT`, `RIGHT`, `PING` and `RESET` return `262` (`UNSUPPORTED`).
Use `UP` and `DOWN` instead of `OPEN` and `CLOSE`. Position requests sent through
the service return `262` too, which is why the integration talks to the box
directly.

`PROG` and `UNPROG` change which remotes control the motor. Never send them as a
test.

## Which mode to use

Suggested for a cover paired in both modes:

| Action | Mode | Why |
| --- | --- | --- |
| Open, close, go to a position of a shutter | 1W | Shorter call. The position reading confirms the arrival |
| Stop | 2W, then 1W as a fallback | The acknowledgement tells within seconds that the order was accepted |
| Read the position | 2W | The only way |

Without a two-way key, the stop stays in 1W.

A window uses 2W for everything: it answers while moving, and says when it refuses
an order.

## Proposed algorithm for the stop button

**Partly implemented for windows and shutters with Silence on.** a 2W stop for 5 s at most, then a 1W stop,
then position readings until it is stable, without the single retry. For shutters with Silence off,
Home Assistant sends a 1W stop, then reads the position.

![STOP button: 2W stop first, 1W stop as a fallback, then two position readings](../img/somfy-io-stop.png)

Still to be tested on a real cover:

- a 2W stop after a move started in 1W
- the 1W fallback, and the 5 s limit before using it
- the single retry when the cover is still moving
- a stop received at rest by a motor other than the tested VELUX shutters

The diagram source is [`somfy-io-stop.svg`](../img/somfy-io-stop.svg).

## Wire values

Orders `0x00` carry a 16-bit value. Positions count the **closure**, so 62% open
is 38% closed, or `0x4C00`.

| Value | Meaning |
| --- | --- |
| `0x0000` to `0xC800` | Fully open to fully closed, 512 per percent. A reported value above is shown as unknown |
| `0xD200` | Stop |
| `0xD800` | Favorite position |
| `0xD803` | Ventilation position of a window |
| `0xD807` | Pedestrian position |

The names of `0xD800` and `0xD807` come from
[Home IO Control](https://github.com/laberning/home_io_control/blob/c3dcc201398647d15812308aded63024e0e033c9/components/home_io_control/proto_constants.h).
