"""Tests for tracking a phone by the IRK that Private BLE Device already has.

They run in simulated time with invented keys; see speaker_home.py. Private BLE Device is
Home Assistant's own, with a Bluetooth proxy that hears the phones.
"""

import base64
from collections.abc import Mapping
import json
import logging
import re
from time import monotonic

from habluetooth import BaseHaRemoteScanner
import probatio
import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import ClientSessionGenerator, WebSocketGenerator

from custom_components.google_home.diagnostics import async_get_config_entry_diagnostics

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.components import bluetooth
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryDisabler,
    SubentryFlowResult,
)
from homeassistant.data_entry_flow import FlowResultType, InvalidData
from homeassistant.helpers import (
    config_validation as cv,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.setup import async_setup_component

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import KITCHEN, Home, fixture_home  # noqa: F401
from .test_bluetooth import IRK, rpa, subentry

# pylint: enable=wrong-import-order

pytestmark = [
    pytest.mark.virtual_time,
    pytest.mark.usefixtures("two_speakers"),
]

OTHER_IRK = bytes(range(16, 32))
# Starts with the same six digits as IRK, so Private BLE Device names it the same
SIMILAR_IRK = IRK[:3] + bytes(13)
# As macOS shows it, in reverse byte order, and in the other order
REVERSED = base64.b64encode(IRK[::-1]).decode()
BASE64 = base64.b64encode(IRK).decode()
# Private BLE Device takes this too
GROUPED = f"{REVERSED[:12]} {REVERSED[12:]}"
# Mostly the two characters of base64 that aren't letters or digits
SYMBOLS = base64.b64encode(bytes.fromhex("fbff" * 8)).decode()
NAME = "Private BLE Device 000102"
OTHER_NAME = "Private BLE Device 101112"
TRACKER = "device_tracker.alex_s_phone"
TRACKING: dict[str, object] = {"bluetooth_tracking": True}
PROXY = "AA:BB:CC:00:00:01"


class Proxy(BaseHaRemoteScanner):
    """A Bluetooth proxy, without which Private BLE Device refuses a phone."""

    def hear(self, irk: bytes) -> None:
        """Hear a phone now."""
        self._async_on_advertisement(
            rpa(irk), -60, "", [], {}, {1: irk}, None, {}, monotonic()
        )


async def add_phone(
    home: Home, irk: bytes = IRK, name: str | None = None
) -> ConfigEntry[None]:
    """Add a phone with the form of Private BLE Device, and rename its device."""
    hass = home.hass
    proxy = bluetooth.async_scanner_by_source(hass, PROXY)
    if proxy is None:
        proxy = Proxy(PROXY, "Proxy", None, False)
        bluetooth.async_register_scanner(hass, proxy)
    assert isinstance(proxy, Proxy)
    proxy.hear(irk)
    flow = hass.config_entries.flow
    form = await flow.async_init("private_ble_device", context={"source": "user"})
    result = await flow.async_configure(form["flow_id"], {"irk": irk.hex()})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    entry: ConfigEntry[None] = result["result"]
    if name is not None:
        rename(home, entry, name)
    return entry


def rename(home: Home, phone: ConfigEntry[None], name: str) -> None:
    """Rename the device of a phone in Private BLE Device."""
    registry = dr.async_get(home.hass)
    (device,) = dr.async_entries_for_config_entry(registry, phone.entry_id)
    registry.async_update_device(device.id, name_by_user=name)


def disable_device(home: Home) -> None:
    """Disable only the device of the phone in Private BLE Device, not its entry."""
    registry = dr.async_get(home.hass)
    (device,) = registry.async_get_devices(
        identifiers={("private_ble_device", IRK.hex())}
    )
    registry.async_update_device(device.id, disabled_by=dr.DeviceEntryDisabler.USER)


async def open_form(home: Home) -> SubentryFlowResult:
    """Open the form that adds a tracked device."""
    home.hass.config_entries.async_update_entry(home.entry, options=TRACKING)
    return await home.hass.config_entries.subentries.async_init(
        (home.entry.entry_id, "bluetooth_device"), context={"source": "user"}
    )


async def submit(
    home: Home, form: SubentryFlowResult, **user_input: str
) -> SubentryFlowResult:
    """Submit the form for Alex's phone."""
    return await home.hass.config_entries.subentries.async_configure(
        form["flow_id"], {"name": "Alex's phone", **user_input}
    )


def fields(form: SubentryFlowResult) -> dict[str, tuple[bool, object]]:
    """Return whether each field is required, and the value it starts with, as sent."""
    schema = form["data_schema"]
    assert schema is not None
    sent = probatio.to_field_list(schema, custom_serializer=cv.custom_serializer)
    assert isinstance(sent, list)
    return {
        field["name"]: (
            field.get("required", False),
            field.get("description", {}).get("suggested_value", field.get("default")),
        )
        for field in sent
    }


def offered(form: SubentryFlowResult) -> list[tuple[str, str]]:
    """Return the entry ID and the name of each phone to choose from, in order."""
    schema = form["data_schema"]
    assert schema is not None
    selector = schema.schema.get("private_ble_device")
    if selector is None:
        return []
    # Radio buttons can't be cleared once one is selected
    assert selector.config["mode"] == "dropdown"
    return [(option["value"], option["label"]) for option in selector.config["options"]]


def saved(home: Home) -> list[tuple[str, dict[str, object], str | None]]:
    """Return what is saved for each tracked device."""
    return [
        (tracked.title, dict(tracked.data), tracked.unique_id)
        for tracked in home.entry.subentries.values()
    ]


async def test_saves_the_same_as_an_entered_irk(home: Home) -> None:
    """Offer the phone unselected, and save its IRK without a link to its entry."""
    phone = await add_phone(home)
    form = await open_form(home)
    assert offered(form) == [(phone.entry_id, NAME)]
    assert fields(form) == {
        "name": (True, None),
        "private_ble_device": (False, None),
        "irk_or_mac": (True, None),
        "additional_departure_delay": (False, "0"),
    }

    result = await submit(home, form, private_ble_device=phone.entry_id)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    # What test_add_device in test_bluetooth_setup.py expects of an entered IRK
    assert saved(home) == [("Alex's phone", {"irk": IRK.hex()}, None)]


async def test_saves_the_departure_delay(home: Home) -> None:
    """Keep the delay selected on the form together with the phone."""
    phone = await add_phone(home)
    form = await open_form(home)
    await submit(
        home,
        form,
        private_ble_device=phone.entry_id,
        additional_departure_delay="60",
    )
    assert saved(home) == [
        ("Alex's phone", {"irk": IRK.hex(), "additional_departure_delay": 60}, None)
    ]


@pytest.mark.parametrize("case", ["none", "disabled", "device disabled", "tracked"])
async def test_nothing_to_choose(home: Home, case: str) -> None:
    """Show only the field for an IRK or MAC address, which is then required."""
    if case == "disabled":
        phone = await add_phone(home)
        await home.hass.config_entries.async_set_disabled_by(
            phone.entry_id, ConfigEntryDisabler.USER
        )
    if case == "device disabled":
        await add_phone(home)
        disable_device(home)
    if case == "tracked":
        await add_phone(home)
        home.hass.config_entries.async_add_subentry(
            home.entry, subentry({"irk": IRK.hex()})
        )
    before = saved(home)
    form = await open_form(home)
    assert fields(form) == {
        "name": (True, None),
        "irk_or_mac": (True, None),
        "additional_departure_delay": (False, "0"),
    }
    form = await submit(home, form, irk_or_mac=" ")
    assert form["errors"] == {"irk_or_mac": "irk-or-mac"}
    assert saved(home) == before


async def test_asks_for_an_irk_or_mac_address_only_without_a_phone(home: Home) -> None:
    """Hide the field while a phone is chosen, and require it otherwise."""
    phone = await add_phone(home)
    form = await open_form(home)
    schema = form["data_schema"]
    assert schema is not None
    # Home Assistant's frontend evaluates this each time a field changes
    assert {
        str(field): field.visible
        for field in schema.schema
        if getattr(field, "visible", None) is not None
    } == {"irk_or_mac": {"field": "private_ble_device", "operator": "not_exists"}}

    with pytest.raises(InvalidData) as refused:
        await submit(home, form)
    assert list(refused.value.schema_errors) == ["irk_or_mac"]
    form = await submit(home, form, irk_or_mac=" ", additional_departure_delay="60")
    assert form["errors"] == {"irk_or_mac": "irk-or-mac"}
    # What was filled in stays
    assert [value for _, value in fields(form).values()] == [
        "Alex's phone",
        None,
        " ",
        "60",
    ]
    assert not saved(home)
    # An IRK that was typed before the user chose a phone is dropped
    await submit(
        home, form, private_ble_device=phone.entry_id, irk_or_mac=OTHER_IRK.hex()
    )
    assert saved(home) == [("Alex's phone", {"irk": IRK.hex()}, None)]


async def test_enters_an_irk_although_a_phone_is_offered(home: Home) -> None:
    """Keep the way to track another phone."""
    await add_phone(home)
    await submit(home, await open_form(home), irk_or_mac=OTHER_IRK.hex())
    assert saved(home) == [("Alex's phone", {"irk": OTHER_IRK.hex()}, None)]


async def test_missing_name_keeps_the_phone(home: Home) -> None:
    """Point out only the missing name, with the phone still selected."""
    phone = await add_phone(home)
    form = await submit(
        home, await open_form(home), name=" ", private_ble_device=phone.entry_id
    )
    assert form["errors"] == {"name": "name-empty"}
    assert fields(form)["private_ble_device"] == (False, phone.entry_id)
    assert not saved(home)


OPAQUE = OTHER_IRK.hex()


@pytest.mark.parametrize(
    ("irk", "unique_id"),
    [
        (None, IRK.hex()),
        (IRK.hex(), None),
        # An ID that only looks like a key proves nothing, on either side
        (IRK.hex(), OPAQUE),
        (OPAQUE, IRK.hex()),
        (None, None),
        ("", ""),
        # The same twice, but not as Private BLE Device writes a key
        (IRK.hex()[2:], IRK.hex()[2:]),
        (OPAQUE.upper(), OPAQUE.upper()),
        ("irk:" + IRK.hex(), "irk:" + IRK.hex()),
        (base64.b64encode(IRK).decode(), base64.b64encode(IRK).decode()),
        ("z" * 32, "z" * 32),
    ],
)
async def test_refuses_a_key_that_may_be_wrong(
    home: Home, irk: str | None, unique_id: str | None
) -> None:
    """Copy nothing unless both places have the same well-formed key. An IRK still works."""
    phone = await add_phone(home)
    form = await open_form(home)
    home.hass.config_entries.async_update_entry(
        phone, data={} if irk is None else {"irk": irk}, unique_id=unique_id
    )

    form = await submit(home, form, private_ble_device=phone.entry_id)

    assert form["type"] is FlowResultType.FORM
    assert form["errors"] == {"base": "phone-not-copied"}
    assert not saved(home)
    # A form opened now doesn't offer it either
    assert not offered(form)
    await submit(home, form, irk_or_mac=IRK.hex())
    assert saved(home) == [("Alex's phone", {"irk": IRK.hex()}, None)]


@pytest.mark.parametrize(
    "change",
    [
        "deleted",
        "disabled",
        "device disabled",
        "replaced",
        "renamed",
        "key changed",
        "tracked",
    ],
)
async def test_phone_changes_while_the_form_is_open(home: Home, change: str) -> None:
    """Refuse the phone until the user chooses it as it is now, or another one."""
    phone = await add_phone(home)
    other = await add_phone(home, OTHER_IRK)
    form = await open_form(home)
    entries = home.hass.config_entries
    expected = [(other.entry_id, OTHER_NAME)]
    # What the user chooses in the form after the refusal: the phone itself, if listed
    choice, key = other.entry_id, OTHER_IRK
    if change == "deleted":
        await entries.async_remove(phone.entry_id)
    if change == "disabled":
        await entries.async_set_disabled_by(phone.entry_id, ConfigEntryDisabler.USER)
    if change == "device disabled":
        disable_device(home)
    if change == "replaced":
        # Adding it again there gives it a new entry
        again = await add_phone(home)
        assert again.entry_id != phone.entry_id
        expected.insert(0, (again.entry_id, NAME))
        choice, key = again.entry_id, IRK
    if change == "renamed":
        rename(home, phone, "Sam")
        expected.append((phone.entry_id, "Sam"))
        choice, key = phone.entry_id, IRK
    if change == "key changed":
        # Both places at once, as if the entry were now for another phone
        entries.async_update_entry(
            phone, data={"irk": SIMILAR_IRK.hex()}, unique_id=SIMILAR_IRK.hex()
        )
        expected.insert(0, (phone.entry_id, NAME))
        choice, key = phone.entry_id, SIMILAR_IRK
    if change == "tracked":
        entries.async_add_subentry(home.entry, subentry({"irk": IRK.hex()}))
    before = saved(home)

    form = await submit(home, form, private_ble_device=phone.entry_id)

    assert form["type"] is FlowResultType.FORM
    assert form["errors"] == {
        "base": "already-tracked" if change == "tracked" else "phone-not-copied"
    }
    assert saved(home) == before
    assert offered(form) == expected
    assert fields(form)["private_ble_device"] == (False, None)
    # Submitting the form as it is now doesn't add the changed phone either
    with pytest.raises(InvalidData):
        await submit(home, form)
    assert saved(home) == before
    await submit(home, form, private_ble_device=choice)
    assert saved(home) == [*before, ("Alex's phone", {"irk": key.hex()}, None)]


async def test_name_that_no_longer_tells_the_phone_apart(home: Home) -> None:
    """Refuse the phone once another one looks the same, also by its default name."""
    phone = await add_phone(home, IRK, "Alex")
    other = await add_phone(home, SIMILAR_IRK, "Sam")
    form = await open_form(home)
    assert offered(form) == [(phone.entry_id, "Alex"), (other.entry_id, "Sam")]
    rename(home, other, "Alex")

    form = await submit(home, form, private_ble_device=phone.entry_id)

    assert form["errors"] == {"base": "phone-not-copied"}
    assert not offered(form)
    assert not saved(home)


async def test_missing_name_drops_a_phone_that_changed(home: Home) -> None:
    """Don't keep a phone selected that isn't the one the user chose."""
    phone = await add_phone(home, IRK, "Alex")
    form = await open_form(home)
    rename(home, phone, "Sam")
    form = await submit(home, form, name=" ", private_ble_device=phone.entry_id)
    assert form["errors"] == {"name": "name-empty"}
    assert offered(form) == [(phone.entry_id, "Sam")]
    assert fields(form)["private_ble_device"] == (False, None)


async def test_refuses_an_entry_of_another_integration(home: Home) -> None:
    """Accept only what the form offered, also if the other entry looks the same."""
    await add_phone(home)
    foreign = MockConfigEntry(
        domain="other", data={"irk": OTHER_IRK.hex()}, unique_id=OTHER_IRK.hex()
    )
    foreign.add_to_hass(home.hass)
    form = await open_form(home)
    with pytest.raises(InvalidData):
        await submit(home, form, private_ble_device=foreign.entry_id)
    assert not saved(home)


@pytest.mark.parametrize(
    ("phones", "labels"),
    [
        # By name, whatever the case
        ({OTHER_IRK: "Sam", IRK: "alex"}, ["alex", "Sam"]),
        ({IRK: "Alex", OTHER_IRK: "Alex"}, [f"Alex ({NAME})", f"Alex ({OTHER_NAME})"]),
        # Nothing tells the first two apart
        ({IRK: "Alex", SIMILAR_IRK: "Alex", OTHER_IRK: None}, [OTHER_NAME]),
        ({IRK: None, SIMILAR_IRK: None, OTHER_IRK: None}, [OTHER_NAME]),
        ({IRK: "Alex", SIMILAR_IRK: "Sam"}, ["Alex", "Sam"]),
        # Named like a phone once that has its default name added
        (
            {IRK: "Alex", OTHER_IRK: "Alex", SIMILAR_IRK: f"Alex ({NAME})"},
            [f"Alex ({OTHER_NAME})"],
        ),
        # The name would send a key to the browser, its own or another one
        ({IRK: f"Alex {IRK.hex().upper()}", OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: f"Alex {OTHER_IRK.hex()}", OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: f"Alex 0x{IRK.hex()}", OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: f"{IRK.hex(':')} Alex", OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: IRK.hex("_", 4), OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: f"Alex {BASE64}", OTHER_IRK: f"Sam({REVERSED})"}, []),
        ({IRK: f"Alex {GROUPED}", OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: "-".join(re.findall("..?", REVERSED)), OTHER_IRK: "Sam"}, ["Sam"]),
        ({IRK: SYMBOLS, OTHER_IRK: "Sam"}, ["Sam"]),
        # These have no whole key
        ({IRK: "Alex AA:BB:CC:DD:EE:FF"}, ["Alex AA:BB:CC:DD:EE:FF"]),
        ({IRK: IRK.hex()[:31]}, [IRK.hex()[:31]]),
        (
            {IRK: "Alexandra's old telephone in the kitchen", OTHER_IRK: "Sam = Alex"},
            ["Alexandra's old telephone in the kitchen", "Sam = Alex"],
        ),
    ],
)
async def test_names(
    home: Home, phones: dict[bytes, str | None], labels: list[str]
) -> None:
    """Tell phones with the same name apart, or leave them out."""
    for irk, name in phones.items():
        await add_phone(home, irk, name)
    assert [label for _, label in offered(await open_form(home))] == labels


@pytest.mark.parametrize("change", ["disabled", "tracked"])
async def test_name_of_a_phone_that_is_not_offered(home: Home, change: str) -> None:
    """Tell a phone apart from one with the same name that the form leaves out."""
    phone = await add_phone(home, IRK, "Alex")
    await add_phone(home, OTHER_IRK, "Alex")
    if change == "disabled":
        await home.hass.config_entries.async_set_disabled_by(
            phone.entry_id, ConfigEntryDisabler.USER
        )
    else:
        home.hass.config_entries.async_add_subentry(
            home.entry, subentry({"irk": IRK.hex()})
        )
    form = await open_form(home)
    assert [label for _, label in offered(form)] == [f"Alex ({OTHER_NAME})"]


@pytest.mark.parametrize("change", ["disabled", "deleted", "replaced"])
async def test_tracker_goes_on_without_private_ble_device(
    home: Home, change: str
) -> None:
    """Keep the tracker and its state, also after a reload, as the copy is its own."""
    # Its address changes at 150 seconds
    seconds = [at / 2 for at in range(1400)]
    home.radio.hear(KITCHEN, [at for at in seconds if at < 150], -50, rpa(IRK))
    home.radio.hear(
        KITCHEN, [at for at in seconds if at >= 150], -50, rpa(IRK, b"\x63\x01\x02")
    )
    phone = await add_phone(home)
    await submit(home, await open_form(home), private_ble_device=phone.entry_id)
    await home.start(TRACKING)
    await home.until(100)
    registry = er.async_get(home.hass)
    before = registry.async_get(TRACKER)
    assert before is not None
    assert home.hass.states.is_state(TRACKER, "home")

    entries = home.hass.config_entries
    if change == "disabled":
        await entries.async_set_disabled_by(phone.entry_id, ConfigEntryDisabler.USER)
    if change == "deleted":
        await entries.async_remove(phone.entry_id)
    if change == "replaced":
        assert (await add_phone(home)).entry_id != phone.entry_id
    states = set()
    while home.hass.loop.time() < 640:
        await home.until(home.hass.loop.time() + 10)
        if 330 < home.hass.loop.time() < 341:
            await entries.async_reload(home.entry.entry_id)
        state = home.hass.states.get(TRACKER)
        assert state is not None
        states.add(state.state)

    assert states == {"home"}
    after = registry.async_get(TRACKER)
    assert after is not None
    assert (after.id, after.unique_id) == (before.id, before.unique_id)
    assert saved(home) == [("Alex's phone", {"irk": IRK.hex()}, None)]


@pytest.mark.parametrize("source", ["copied", "entered"])
async def test_saved_state_expires_like_that_of_an_entered_irk(
    home: Home, source: str
) -> None:
    """Start with the state from 4 minutes before, but not from 6 minutes before."""
    home.radio.hear(KITCHEN, [at / 2 for at in range(200)], -50, rpa(IRK))
    phone = await add_phone(home)
    form = await open_form(home)
    if source == "copied":
        await submit(home, form, private_ble_device=phone.entry_id)
    else:
        await submit(home, form, irk_or_mac=IRK.hex())
    await home.start(TRACKING)
    await home.until(99)
    entries = home.hass.config_entries
    for off, state in ((240, "home"), (360, "unknown")):
        assert await entries.async_unload(home.entry.entry_id)
        unloaded = home.hass.loop.time()
        await home.until(unloaded + off)
        await home.set_up()
        assert home.hass.states.is_state(TRACKER, state)
        # Only the first one starts with a state that is still recent
        if state == "home":
            home.radio.hear(
                KITCHEN,
                [home.hass.loop.time() + at / 2 for at in range(200)],
                -50,
                rpa(IRK),
            )
            await home.until(home.hass.loop.time() + 99)


async def test_no_key_for_the_browser_or_in_logs_and_diagnostics(
    home: Home,
    hass_client: ClientSessionGenerator,
    hass_ws_client: WebSocketGenerator,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Send only the phone's entry ID and name through Home Assistant's own API."""
    caplog.set_level(logging.DEBUG)
    phone = await add_phone(home)
    # Its name has a key that the form could give away
    named = await add_phone(home, OTHER_IRK, f"Sam {GROUPED}")
    await home.start(TRACKING)
    assert await async_setup_component(home.hass, "config", {})
    client = await hass_client()
    url = "/api/config/config_entries/subentries/flow"
    replies = []

    async def post(path: str, body: Mapping[str, object]) -> dict[str, object]:
        response = await client.post(path, json=body)
        replies.append(await response.text())
        reply: dict[str, object] = json.loads(replies[-1])
        return reply

    form = await post(url, {"handler": [home.entry.entry_id, "bluetooth_device"]})
    flow = f"{url}/{form['flow_id']}"
    chosen = {"name": "Alex's phone", "private_ble_device": phone.entry_id}
    refused = await post(flow, {**chosen, "name": " "})
    assert refused["errors"] == {"name": "name-empty"}
    assert phone.entry_id in replies[-1]
    assert named.entry_id not in replies[-1]
    assert NAME in replies[-1]
    created = await post(flow, chosen)
    assert created["type"] == "create_entry"
    websocket = await hass_ws_client(home.hass)
    await websocket.send_json_auto_id(
        {"type": "config_entries/subentries/list", "entry_id": home.entry.entry_id}
    )
    replies.append(json.dumps(await websocket.receive_json()))
    assert "Alex's phone" in replies[-1]
    await home.hass.async_block_till_done()
    assert ("Alex's phone", {"irk": IRK.hex()}, None) in saved(home)

    diagnostics = await async_get_config_entry_diagnostics(home.hass, home.entry)
    ours = [
        record.getMessage()
        for record in caplog.records
        if record.name.startswith("custom_components.google_home")
    ]
    assert ours
    for text in (*replies, *ours, json.dumps(diagnostics)):
        for key in (IRK.hex(), BASE64, REVERSED, GROUPED, OTHER_IRK.hex()):
            assert key.lower() not in text.lower()
