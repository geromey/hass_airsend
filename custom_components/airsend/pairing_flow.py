"""Assistant that pairs an io-homecontrol cover in two-way mode."""
import logging

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_INTERNAL_URL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
)

from . import DOMAIN, io2w, pairing
from .box import get_box
from .device import CHANNEL_IO, Device
from .remote_flow import RemoteImport
from .two_way import TwoWayStore

_LOGGER = logging.getLogger(DOMAIN)

# The first discovery after the preparation may remain unanswered.
DISCOVERIES = 3
# Attempts to get them, as the box sometimes fails to prepare the radio.
DISCOVERY_ATTEMPTS = 6


class _Stopped(Exception):
    """The pairing cannot continue. Holds the reason shown to the user."""


class PairingFlow(RemoteImport, config_entries.OptionsFlow):
    """Open the pairing with the one-way command, then pair the motor found.

    The user stays in control of the one thing the radio cannot tell: whether
    the cover that moved is the right one, and the only one.
    """

    def __init__(self) -> None:
        super().__init__()
        self._device: Device | None = None
        self._store: TwoWayStore | None = None
        self._kind = pairing.Kind.SHUTTER
        self._task = None
        self._reason: str | None = None
        self._motor: pairing.Motor | None = None
        self._closed: float | None = None
        self._waiting = False
        self._confirmed = False

    @property
    def _placeholders(self) -> dict[str, str]:
        return {"name": self._device.name}

    def _covers(self) -> dict[str, Device]:
        """Return the io-homecontrol covers whose position is not read yet."""
        return {
            name: device for name, device in self._io_covers(any_box=True).items()
            if device.position_config is None
        }

    def _in_yaml(self, name: str) -> bool:
        """Return True if airsend.yaml gives the addresses, which have priority."""
        return "position" in self.config_entry.data["devices"][name]

    def _io_covers(self, any_box: bool = False) -> dict[str, Device]:
        """Return the local io-homecontrol covers, of the first box by default."""
        data = self.config_entry.data
        url = data.get(CONF_INTERNAL_URL, "")
        session = async_get_clientsession(self.hass)
        covers = {}
        for name, options in data.get("devices", {}).items():
            device = Device(name, self._store.with_position(options), url, session)
            if (
                device.is_cover and device.spurl
                and device.channel.get("id") == CHANNEL_IO and device.channel.get("source")
                and (any_box or not covers or get_box(device.spurl)
                     is get_box(next(iter(covers.values())).spurl))
            ):
                covers[name] = device
        return covers

    async def _run(self, function, *args, **kwargs):
        """Run a blocking exchange while holding the box."""
        address, key = io2w.parse_locator(self._device.spurl)
        hub, _ = await self._store.async_controller()
        channel = (int(self._device.channel["id"]), int(self._device.channel["source"]))
        return await get_box(self._device.spurl).read(
            lambda stop: function(address, key, hub, *args, channel=channel, stop=stop, **kwargs)
        )

    @callback
    def _progress(self, step: str, action: str, job, following: str):
        """Show a spinner until ``job`` ends, then go to the following step."""
        if self._task is None:
            self._task = self.hass.async_create_task(self._guard(job()), f"{DOMAIN} {action}")
        if not self._task.done():
            return self.async_show_progress(
                step_id=step,
                progress_action=action,
                progress_task=self._task,
                description_placeholders=self._placeholders,
            )
        self._task = None
        if self._reason and self._journal:
            self._journal.write(logging.WARNING, f"stopped ({self._reason})")
        return self.async_show_progress_done(next_step_id="stopped" if self._reason else following)

    @staticmethod
    def _stop(reason: str) -> None:
        raise _Stopped(reason)

    async def _guard(self, job) -> None:
        try:
            await job
        except _Stopped as err:
            self._reason = str(err)
        except io2w.Interrupted:
            self._reason = "interrupted"
        except io2w.Io2wError as err:
            _LOGGER.warning("Two-way pairing of '%s': %s", self._device.name, err)
            self._reason = "box_error"
        except Exception:
            _LOGGER.exception("Two-way pairing of '%s'", self._device.name)
            self._reason = "box_error"

    async def async_step_stopped(self, user_input=None):
        """Explain why the pairing stopped."""
        return self.async_abort(reason=self._reason, description_placeholders=self._placeholders)

    async def async_step_init(self, user_input=None):
        """Choose between one cover and all those of a remote."""
        self._store = await TwoWayStore.async_load(self.hass)
        return self.async_show_menu(step_id="init", menu_options=["remote", "cover"])

    async def async_step_cover(self, user_input=None):
        """Choose the cover."""
        covers = self._covers()
        if not covers:
            return self.async_abort(reason="no_covers")
        errors = {}
        if user_input is not None:
            if user_input["watching"]:
                self._device = covers[user_input["cover"]]
                self._kind = pairing.Kind[user_input["kind"].upper()]
                return await self.async_step_prepare()
            errors["watching"] = "not_watching"
        schema = vol.Schema({
            vol.Required("cover"): SelectSelector(SelectSelectorConfig(
                options=[SelectOptionDict(value=name, label=name) for name in covers]
            )),
            vol.Required("kind", default="shutter"): SelectSelector(SelectSelectorConfig(
                options=["shutter", "window"], translation_key="kind"
            )),
            vol.Required("watching", default=False): bool,
        })
        return self.async_show_form(
            step_id="cover",
            data_schema=self.add_suggested_values_to_schema(schema, user_input),
            errors=errors,
        )

    async def async_step_prepare(self, user_input=None):
        """Make the motor accept a new controller."""
        return self._progress("prepare", "prepare", self._prepare, "moved")

    async def _prepare(self) -> None:
        # The key may already be in the motor: do not prepare it again.
        if await self._finish_pending():
            return
        # A motor that answers now is another one, or this one after an attempt
        # that failed: only the user can tell. Never prepare a second motor.
        if found := await self._discover(1):
            motor = self._expected(found)
            # Saved only after the user said that this cover alone had moved
            self._confirmed = motor.address == self._store.pending(self._device.channel)
            self._waiting = True
            return
        if not await self._device.async_open_pairing(self._kind.category):
            raise _Stopped("not_sent")

    async def _finish_pending(self) -> bool:
        """Use the motor of a previous attempt if it holds the key."""
        address = self._store.pending(self._device.channel)
        if not address or not await self._verify(address):
            return False
        self._motor = pairing.Motor(address, 0, 0)
        return True

    async def async_step_moved(self, user_input=None):
        """Ask what moved."""
        if self._motor:
            return await self.async_step_check()
        if self._confirmed:
            return await self.async_step_pair()
        if self._waiting:
            return self.async_show_menu(
                step_id="waiting",
                menu_options=["already_moved", "not_moved"],
                description_placeholders=self._placeholders,
            )
        return self.async_show_menu(
            step_id="moved",
            menu_options=["pair", "nothing_moved", "other_moved"],
            description_placeholders=self._placeholders,
        )

    async def async_step_waiting(self, user_input=None):
        """Show the question about the previous attempt again."""
        return await self.async_step_moved()

    async def async_step_nothing_moved(self, user_input=None):
        """Stop: the motor is not ready, or is not visible."""
        return self.async_abort(reason="nothing_moved", description_placeholders=self._placeholders)

    async def async_step_other_moved(self, user_input=None):
        """Stop: the key could go to the wrong motor."""
        return self.async_abort(reason="other_moved", description_placeholders=self._placeholders)

    async def async_step_already_moved(self, user_input=None):
        """Finish the previous attempt, without preparing the motor again."""
        return await self.async_step_pair()

    async def async_step_not_moved(self, user_input=None):
        """Stop: the waiting motor is another one."""
        return self.async_abort(
            reason="other_device_waiting", description_placeholders=self._placeholders
        )

    async def async_step_pair(self, user_input=None):
        """Find the motor and give it the key."""
        return self._progress("pair", "pair", self._pair, "check")

    async def _pair(self) -> None:
        found = await self._discover(DISCOVERIES)
        # A motor that holds a key no longer answers a discovery
        if not found and await self._finish_pending():
            return
        motor = self._expected(found)
        _, key = await self._store.async_controller()
        # Saved first: the motor may keep the key even if its answer is lost
        await self._store.async_set_motor(self._device.channel, motor.address, paired=False,
                                          manufacturer=pairing.MANUFACTURERS[motor.manufacturer])
        try:
            outcome = await self._run(pairing.install_key, motor.address, system_key=key)
        except io2w.Interrupted:
            raise
        except io2w.Io2wError as err:
            _LOGGER.warning("Key exchange with '%s': %s", self._device.name, err)
            outcome = pairing.Outcome.UNCONFIRMED
        if outcome in (pairing.Outcome.SILENT, pairing.Outcome.REFUSED):
            raise _Stopped(outcome.value)
        if not await self._verify(motor.address):
            raise _Stopped("unconfirmed")
        self._motor = motor

    async def _discover(self, count: int) -> set[pairing.Motor]:
        """Return the motors that answered one of ``count`` discoveries."""
        found: set[pairing.Motor] = set()
        for attempt in range(DISCOVERY_ATTEMPTS):
            try:
                found |= await self._run(pairing.discover)
            except (io2w.Interrupted, io2w.Unrestored):
                raise
            except io2w.Io2wError as err:
                if attempt == DISCOVERY_ATTEMPTS - 1:
                    raise
                _LOGGER.info("Discovery for '%s': %s", self._device.name, err)
                continue
            count -= 1
            if not count:
                break
        return found

    def _expected(self, found: set[pairing.Motor]) -> pairing.Motor:
        """Return the only motor found, if it has the expected type."""
        if not found:
            raise _Stopped("no_answer")
        if len(found) > 1:
            raise _Stopped("several_answers")
        motor, = found
        # The last six bits of the type are a variant, such as a rain sensor
        if motor.type >> 6 != self._kind.value or motor.manufacturer not in pairing.MANUFACTURERS:
            raise _Stopped("wrong_type")
        return motor

    async def _verify(self, address: bytes) -> bool:
        """Return True if the motor holds the key, and keep its position."""
        _, key = await self._store.async_controller()
        holds, self._closed = await self._run(pairing.verify, address, system_key=key)
        return holds

    async def async_step_check(self, user_input=None):
        """Let the user compare the position with the real cover."""
        if self._closed is None:
            return self.async_abort(
                reason="no_position", description_placeholders=self._placeholders
            )
        return self.async_show_menu(
            step_id="check",
            menu_options=["save", "wrong_position"],
            description_placeholders={
                **self._placeholders, "position": str(round(100 - self._closed))
            },
        )

    async def async_step_wrong_position(self, user_input=None):
        """Do not use a motor that is not the expected one."""
        await self._store.async_forget_motor(self._device.channel)
        return self.async_abort(
            reason="wrong_position", description_placeholders=self._placeholders
        )

    async def async_step_save(self, user_input=None):
        """Use the motor from now on."""
        await self._store.async_set_motor(self._device.channel, self._motor.address, paired=True)
        self.hass.config_entries.async_schedule_reload(self.config_entry.entry_id)
        return self.async_create_entry(data=dict(self.config_entry.options))
