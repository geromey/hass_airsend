"""Steps of the assistant that connects the covers of a two-way remote.

A motor gives its two-way address, but nothing in it names the one-way channel
of ``airsend.yaml``: AirSend uses the same radio address for several channels,
and only the signature differs. The assistant therefore sends a one-way stop on
one channel, then asks each motor who sent its last command. If the motors do
not tell, a short movement does, when the user allowed it.
"""
import asyncio
from collections import deque
import logging

import voluptuous as vol

from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)
from homeassistant.util import dt as dt_util

from . import DOMAIN, box, io2w, move, pairing, remote

_LOGGER = logging.getLogger(DOMAIN)

# The copy stays open for two minutes on a KLR 200.
SHARING_TIME = 115
# Each search calls the motors several times, but some of them stay silent.
SEARCHES = 5
QUIET_SEARCHES = 2
READINGS = 3
READING_PAUSE = 1
STOPS = 3
MOVE_TIME = 3
# Difference of closure that a movement must cause, in percent.
MOVED = 1

KINDS = {
    "en": {2: "shutter", 3: "awning", 4: "window"},
    "fr": {2: "volet", 3: "store", 4: "fenêtre"},
}
WORDS = {
    "en": {
        "connected": "already connected", "new": "new", "open": "{}% open",
        "unknown": "position unknown", "same": "already connected, confirmed",
        "changed": "replaces the motor used until now", "yaml": "declared in airsend.yaml, "
        "not changed", "yaml_other": "**another motor is declared in airsend.yaml**, not changed",
        "none": "no motor reacted", "several": "several motors reacted, not connected",
        "motor": "motor", "not_sent": "the box did not send the command",
    },
    "fr": {
        "connected": "déjà connecté", "new": "nouveau", "open": "ouvert à {} %",
        "unknown": "position inconnue", "same": "déjà connecté, confirmé",
        "changed": "remplace le moteur utilisé jusqu'ici", "yaml": "déclaré dans airsend.yaml, "
        "inchangé", "yaml_other": "**un autre moteur est déclaré dans airsend.yaml**, inchangé",
        "none": "aucun moteur n'a réagi", "several": "plusieurs moteurs ont réagi, non connecté",
        "motor": "moteur", "not_sent": "le boîtier n'a pas envoyé la commande",
    },
}


class Journal:
    """Steps of one import, written at once in the log if something fails.

    Home Assistant hides informative messages by default. It contains neither
    keys nor radio addresses: motors are numbered.
    """

    def __init__(self) -> None:
        self._lines: deque[str] = deque(maxlen=400)

    def __call__(self, message: str) -> None:
        """Add a line. Also called from the thread that uses the box."""
        self._lines.append(f"{dt_util.now():%H:%M:%S} {message}")
        _LOGGER.info("Remote import: %s", message)

    def write(self, level: int, result: str) -> None:
        _LOGGER.log(level, "Remote import, %s. Steps:\n%s", result, "\n".join(self._lines))


class RemoteImport:
    """Mixed into the options flow, which provides the box and the store."""

    def __init__(self) -> None:
        super().__init__()
        self._journal: Journal | None = None
        self._key: bytes | None = None
        self._proved = False
        self._motors: list[pairing.Motor] = []
        self._status: dict[bytes, io2w.Position | None] = {}
        self._selected: list[str] = []
        self._may_move = False
        self._matches: dict[str, pairing.Motor | str] = {}

    # Helpers

    def _words(self) -> tuple[dict, dict]:
        language = "fr" if (self.hass.config.language or "").startswith("fr") else "en"
        return WORDS[language], KINDS[language]

    def _number(self, motor: pairing.Motor) -> str:
        return f"motor {self._motors.index(motor) + 1}"

    def _linked(self) -> dict[bytes, str]:
        """Return the cover that already uses each motor."""
        linked = {}
        for name, device in self._import_covers.items():
            if isinstance(device.position_config, dict):
                try:
                    linked[io2w.parse_address(device.position_config.get("motor"))] = name
                except io2w.Io2wError as err:
                    self._journal(f"'{name}' has invalid addresses: {err}")
        return linked

    def _describe(self, motor: pairing.Motor) -> str:
        """Describe a motor for the user."""
        words, kinds = self._words()
        brand = pairing.MANUFACTURERS.get(motor.manufacturer, "io-homecontrol")
        status = self._status.get(motor.address)
        opening = words["unknown"]
        if status is not None and status.closed is not None:
            opening = words["open"].format(round(100 - status.closed))
        return f"{brand}, {kinds.get(motor.type >> 6, words['motor'])}, {opening}"

    # Steps

    async def async_step_remote(self, user_input=None):
        """Explain how to start the copy on the remote."""
        self._import_covers = self._io_covers()
        if not self._import_covers:
            return self.async_abort(reason="no_io_covers")
        if user_input is not None:
            self._journal = Journal()
            self._device = next(iter(self._import_covers.values()))
            linked = sum(d.position_config is not None for d in self._import_covers.values())
            self._journal(f"{len(self._import_covers)} io covers, {linked} already two-way")
            return await self.async_step_receive()
        return self.async_show_form(step_id="remote", data_schema=vol.Schema({}))

    async def async_step_receive(self, user_input=None):
        """Receive the key."""
        return self._progress("receive", "receive", self._receive, "search")

    async def _receive(self) -> None:
        deadline = self.hass.loop.time() + SHARING_TIME
        attempt = errors = 0
        address = pairing.new_controller()
        while self.hass.loop.time() < deadline:
            attempt += 1
            self._journal(f"key reception, attempt {attempt}")
            try:
                copy = await self._run(
                    remote.receive_key, hub=address, report=self._journal
                )
            except (io2w.Interrupted, io2w.Unrestored) as err:
                # The next conversation with the box restores its radio
                self._journal(f"attempt {attempt}: {type(err).__name__}, {err}")
                errors += 1
            except io2w.Io2wError as err:
                self._journal(f"attempt {attempt}: {type(err).__name__}, {err}")
                errors += not isinstance(err, remote.NotShared)
            else:
                errors = 0
                if copy is not None:
                    self._key, self._proved = copy
                    _, own = await self._store.async_controller()
                    self._journal(
                        "the key is " + ("already" if self._key == own else "not") + " the one used here"
                    )
                    return
            if errors >= 5:
                self._stop("box_error")
            await asyncio.sleep(READING_PAUSE)
        self._stop("no_remote")

    async def async_step_search(self, user_input=None):
        """Find the motors."""
        return self._progress("search", "search", self._search, "found")

    async def _search(self) -> None:
        known = set(self._motors)
        found = set(known)
        quiet = errors = 0
        for number in range(1, SEARCHES + 1):
            self._journal(f"motor search {number}")
            try:
                new = await self._run(
                    remote.find_motors, system_key=self._key, report=self._journal
                ) - found
            except io2w.Io2wError as err:
                self._journal(f"motor search {number}: {type(err).__name__}, {err}")
                errors += 1
                continue
            found |= new
            quiet = 0 if new else quiet + 1
            if found and quiet >= QUIET_SEARCHES:
                break
        self._motors += sorted(found - known, key=lambda motor: motor.address)
        # A motor that is already used may have missed every call.
        for address, name in self._linked().items():
            if address in {motor.address for motor in self._motors}:
                continue
            try:
                holds, _ = await self._run(pairing.verify, address, system_key=self._key)
            except io2w.Io2wError as err:
                self._journal(f"motor of '{name}' not checked: {type(err).__name__}, {err}")
                continue
            self._journal(f"motor of '{name}' {'has' if holds else 'did not prove'} this key")
            if holds:
                self._motors.append(pairing.Motor(address, 0, 0))
        if not self._motors:
            self._stop(
                "box_error" if errors == SEARCHES
                else "no_motors" if self._proved else "unproved"
            )
        linked = self._linked()
        for motor in self._motors:
            self._status[motor.address] = await self._read(motor)
            use = linked.get(motor.address)
            self._journal(
                f"{self._number(motor)}: {remote.describe(motor)}, "
                + (f"used by '{use}'" if use else "not used yet")
            )

    async def _read(self, motor: pairing.Motor) -> io2w.Position | None:
        """Read the state of a motor, and note who sent its last command."""
        for attempt in range(READINGS):
            if attempt:
                await asyncio.sleep(READING_PAUSE)
            try:
                status = await self._run(io2w.read_position, motor.address)
            except io2w.Io2wError as err:
                self._journal(f"{self._number(motor)} not read: {type(err).__name__}, {err}")
                continue
            hub, _ = await self._store.async_controller()
            last = "not given" if status.last is None else (
                "this controller" if status.last == hub else "another controller"
            )
            self._journal(
                f"{self._number(motor)}: closed {status.closed}, target {status.target}, "
                f"moving {status.moving}, last command {last} ({status.origin})"
            )
            return status
        return None

    async def async_step_found(self, user_input=None):
        """Show the motors and choose the covers to identify."""
        words, _ = self._words()
        linked = self._linked()
        if user_input is not None:
            if user_input["again"]:
                return await self.async_step_search()
            self._selected = user_input["covers"]
            self._may_move = user_input["may_move"]
            if self._selected:
                return await self.async_step_identify()
            self._journal.write(logging.INFO, "closed without a cover to identify")
            return self.async_abort(reason="nothing_selected")
        lines = [
            f"- {self._describe(motor)} : "
            + (f"**{linked[motor.address]}**, {words['connected']}"
               if motor.address in linked else words["new"])
            for motor in self._motors
        ]
        options, default = [], []
        for name, device in self._import_covers.items():
            used = device.position_config is not None
            label = f"{name} ({words['connected']})" if used else name
            options.append(SelectOptionDict(value=name, label=label))
            if not used:
                default.append(name)
        return self.async_show_form(
            step_id="found",
            data_schema=vol.Schema({
                vol.Optional("covers", default=default): SelectSelector(
                    SelectSelectorConfig(options=options, multiple=True, mode="list")
                ),
                vol.Required("may_move", default=False): bool,
                vol.Required("again", default=False): bool,
            }),
            description_placeholders={
                "count": str(len(self._motors)), "motors": "\n".join(lines),
            },
        )

    async def async_step_identify(self, user_input=None):
        """Find which motor belongs to each cover."""
        return self._progress("identify", "identify", self._identify, "result")

    async def _identify(self) -> None:
        self._matches = {}
        others = {
            address for address, name in self._linked().items() if name not in self._selected
        }
        candidates = [motor for motor in self._motors if motor.address not in others]
        self._journal(f"{len(self._selected)} covers to identify, {len(candidates)} motors")
        for name in self._selected:
            if not candidates:
                self._matches[name] = "none"
                self._journal(f"'{name}': no motor left")
                continue
            device = self._import_covers[name]
            await self._mark(candidates)
            changed = await self._try_stop(device, candidates)
            if changed == [] and self._may_move:
                changed = await self._try_move(device, candidates)
            if changed is None:
                self._matches[name] = "not_sent"
            elif len(changed) == 1:
                self._matches[name] = changed[0]
                candidates.remove(changed[0])
            else:
                self._matches[name] = "several" if changed else "none"
            match = self._matches[name]
            self._journal(
                f"'{name}': " + (match if isinstance(match, str) else self._number(match))
            )

    async def _mark(self, candidates: list[pairing.Motor]) -> None:
        """Make this controller the last one that each motor obeyed.

        A two-way stop does not move a motor at rest.
        """
        hub, _ = await self._store.async_controller()
        for motor in candidates:
            status = self._status.get(motor.address)
            if status is None:
                status = await self._read(motor)
            if status is not None and status.last not in (None, hub):
                try:
                    attempt = await self._run(
                        move.halt_at_rest, motor.address, system_key=self._key
                    )
                    self._journal(
                        f"{self._number(motor)}: two-way stop {attempt.outcome.value} "
                        + " ".join(attempt.codes)
                    )
                except io2w.Io2wError as err:
                    self._journal(
                        f"{self._number(motor)}: two-way stop, {type(err).__name__}, {err}"
                    )
                status = await self._read(motor) or status
            self._status[motor.address] = status

    async def _send(self, device, value: str) -> bool:
        sent = await device.async_send_local(value)
        self._journal(f"'{device.name}': one-way {value} {'sent' if sent else 'NOT sent'}")
        return sent

    async def _try_stop(self, device, candidates) -> list[pairing.Motor] | None:
        """Send one-way stops. Return the motors that heard, or None if never sent."""
        sent = False
        for _ in range(STOPS):
            if not await self._send(device, "STOP"):
                continue
            sent = True
            if changed := await self._changed(candidates):
                return changed
        return [] if sent else None

    async def _try_move(self, device, candidates) -> list[pairing.Motor]:
        """Move the cover for a few seconds, then bring it back."""
        before = dict(self._status)
        closures = [s.closed for s in before.values() if s is not None and s.closed is not None]
        for value, useful in (
            ("DOWN", any(c < 100 for c in closures)), ("UP", any(c > 0 for c in closures))
        ):
            if not useful or not await self._send(device, value):
                continue
            await asyncio.sleep(MOVE_TIME)
            if not await self._send(device, "STOP"):
                await self._send(device, "STOP")
            changed = await self._changed(candidates)
            for motor in changed:
                await self._bring_back(motor, before.get(motor.address))
            if changed:
                return changed
        return []

    async def _bring_back(self, motor: pairing.Motor, before: io2w.Position | None) -> None:
        if before is None or before.closed is None:
            return
        try:
            attempt = await self._run(
                move.move, motor.address, system_key=self._key, opening=round(100 - before.closed)
            )
            self._journal(f"{self._number(motor)}: back to its position, {attempt.outcome.value}")
            self._status[motor.address] = before
        except io2w.Io2wError as err:
            self._journal(f"{self._number(motor)}: not brought back, {type(err).__name__}, {err}")

    async def _changed(self, candidates: list[pairing.Motor]) -> list[pairing.Motor]:
        """Read all motors and return those that reacted since the last reading."""
        # The addon may still be sending after its answer
        await asyncio.sleep(box.TWO_WAY_GAP)
        hub, _ = await self._store.async_controller()
        changed = []
        for motor in candidates:
            old, new = self._status.get(motor.address), await self._read(motor)
            if new is None:
                continue
            self._status[motor.address] = new
            if old is None:
                continue
            moved = None not in (old.closed, new.closed) and abs(old.closed - new.closed) >= MOVED
            # The two-way stop of _mark may only be seen now: it proves nothing
            commanded = new.last not in (old.last, hub)
            if commanded or moved or (new.moving and not old.moving):
                self._journal(f"{self._number(motor)} reacted")
                changed.append(motor)
        return changed

    async def async_step_result(self, user_input=None):
        """Show which motor was found for each cover."""
        words, _ = self._words()
        linked = self._linked()
        lines = []
        for name, match in self._matches.items():
            if isinstance(match, str):
                lines.append(f"- **{name}** : {words[match]}")
                continue
            text = self._describe(match)
            if self._in_yaml(name):
                same = linked.get(match.address) == name
                text += f", {words['yaml' if same else 'yaml_other']}"
            elif self._import_covers[name].position_config is not None:
                text += f", {words['same' if linked.get(match.address) == name else 'changed']}"
            lines.append(f"- **{name}** : {text}")
        complete = all(not isinstance(match, str) for match in self._matches.values())
        self._journal.write(
            logging.INFO if complete else logging.WARNING,
            "all covers identified" if complete else "some covers were not identified",
        )
        return self.async_show_menu(
            step_id="result",
            menu_options=["connect", "found", "discard"]
            if any(not isinstance(match, str) for match in self._matches.values())
            else ["found", "discard"],
            description_placeholders={"covers": "\n".join(lines)},
        )

    async def async_step_discard(self, user_input=None):
        """Forget the key and change nothing."""
        return self.async_abort(reason="discarded")

    async def async_step_connect(self, user_input=None):
        """Use the motors from now on."""
        found = {
            name: motor for name, motor in self._matches.items()
            if not isinstance(motor, str) and not self._in_yaml(name)
        }
        hub, own = await self._store.async_controller()
        used = any(
            str((device.position_config or {}).get("controller")).lower() == hub.hex()
            for device in self._import_covers.values()
        )
        if found and self._key != own and not self._store.has_motors and not used:
            # Later pairings will then share the key of the remote
            await self._store.async_adopt_key(self._key)
        for name, motor in found.items():
            await self._store.async_set_motor(
                self._import_covers[name].channel, motor.address, paired=True,
                manufacturer=pairing.MANUFACTURERS.get(motor.manufacturer), key=self._key,
            )
        _LOGGER.info("Remote import: %d covers saved", len(found))
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return self.async_create_entry(data=dict(self.config_entry.options))
