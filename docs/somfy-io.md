# Somfy IO (io-homecontrol) commands

AirSend calls this protocol `IOU`, channel `id: 26848`. Somfy, VELUX and other
brands use it. This page lists the commands, what they do, and how far each one
has been tested.

> **Tested on two VELUX solar shutters only.** No Somfy motor has been tested.
> The radio protocol is the same, but a motor may react differently.

## One-way and two-way

| | One-way (1W) | Two-way (2W) |
| --- | --- | --- |
| Who speaks | The box sends, the motor never answers | The box and the motor talk to each other |
| Sent by | AirSendWebService (the addon) | This integration, directly to the AirSend Duo over UDP |
| What you learn | `SENT`: the box transmitted the command | The motor heard the order, accepted it, and where the cover is |
| Needs | The cover already works with AirSend | The motor is also [paired in two-way mode](../README.md#pairing-assistant) |

A two-way order takes four messages:

1. The box sends the **order**.
2. The motor answers with a **challenge**. It heard the order but has not accepted it.
3. The box sends a **proof**, computed with the two-way key.
4. The motor sends an **acknowledgement**. It accepted the order.

Reading the position takes two messages, a question and an answer. The tested
shutters do not ask for the key.

## Commands that work

"In Home Assistant" tells what the integration uses today.

| Command | 1W | 2W | In Home Assistant |
| --- | --- | --- | --- |
| **Open** | `UP` | Move to 100% | 1W |
| **Close** | `DOWN` | Move to 0%, tested on one shutter | 1W |
| **Go to a position** | `LEVEL`, 0 (closed) to 100 (open) | Move to 0-100% | 1W |
| **Stop** | `STOP` | Stop order | 1W |
| **Slow, silent move** | None known | Tested on one shutter, no function for it yet | No |
| **Read the position and the target** | Not possible | Position request | 2W |

The 2W moves and the 2W stop exist in
[`move.py`](../custom_components/airsend/move.py), which is experimental. No
cover uses it yet.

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

See [Real position of io-homecontrol covers](../README.md#real-position-of-io-homecontrol-covers)
for the attributes and reading intervals in Home Assistant.

## Commands not tested on a motor

AirSendWebService `0.2` and `0.22` accept the 1W commands below on a simulated
box. Nobody has checked what a real motor does with them.

| Command | Mode | What we know |
| --- | --- | --- |
| `USERPOSITION` | 1W | Asks for the favorite position, called "My" by Somfy |
| `PEDESTRIAN`, `MIDDLE` | 1W | Both send the same order, the pedestrian position of a gate. **Not a 50% opening** |
| `TOGGLE` | 1W | Sends another kind of order. Effect unknown, not recommended |
| Favorite position | 2W | Same code as in 1W, not written yet |
| Read the name, product number or type | 2W | Requests `0x50`, `0x54` and `0x56`, not written yet. [Another VELUX solar shutter](https://github.com/laberning/home_io_control/blob/c3dcc201398647d15812308aded63024e0e033c9/tests/corpus/captures/discovery/velux_ssl_discovery_tahoma_pairing.yaml) gave the name "Shutter" and no model |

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
| Open, close, go to a position | 1W | Shorter call. The position reading confirms the arrival |
| Stop | 2W, then 1W as a fallback | The acknowledgement tells within seconds that the order was accepted |
| Read the position | 2W | The only way |

Without a two-way key, the stop stays in 1W.

## Proposed algorithm for the stop button

**Not implemented yet.** Home Assistant sends a 1W stop, then reads the position
until it is stable.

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
| `0xD807` | Pedestrian position |

The names of the last two come from
[Home IO Control](https://github.com/laberning/home_io_control/blob/c3dcc201398647d15812308aded63024e0e033c9/components/home_io_control/proto_constants.h).
