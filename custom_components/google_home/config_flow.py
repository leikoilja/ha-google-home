"""Adds config flow for Google Home."""

from collections import Counter
from collections.abc import Mapping
import ipaddress
import logging
import re
from typing import NamedTuple, NotRequired, TypedDict, cast, override

from aiohttp import ClientError, ClientResponseError
from glocaltokens.exceptions import AuthenticationError
import probatio

from homeassistant import data_entry_flow
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
    UnknownSubEntry,
)
from homeassistant.const import CONF_MAC, CONF_NAME, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from . import const, unsupported_ha_version
from .account import master_token_format_error
from .api import GlocaltokensApiClient
from .bluetooth import IRK_LENGTH, parse_irk, parse_mac
from .const import (
    BLUETOOTH_PRESENCE_WINDOW,
    BROWSER_TITLE,
    CONF_ADDITIONAL_DEPARTURE_DELAY,
    CONF_ANDROID_ID,
    CONF_BLUETOOTH_BERMUDA,
    CONF_BLUETOOTH_EXCLUDED,
    CONF_BLUETOOTH_TRACKING,
    CONF_EXCLUDED_HOMES,
    CONF_HOMES,
    CONF_IRK,
    CONF_IRK_OR_MAC,
    CONF_KNOWN_HOSTS,
    CONF_MASTER_TOKEN,
    CONF_OAUTH_TOKEN,
    CONF_PASSWORD,
    CONF_PRIVATE_BLE_DEVICE,
    CONF_SHARE_WITH_BERMUDA,
    CONF_UPDATE_INTERVAL,
    CONF_USERNAME,
    DEPARTURE_DELAY_VALUES,
    DOMAIN,
    MASTER_TOKEN_TITLE,
    NO_DEVICES_DOCS_URL,
    PRIVATE_BLE_DOMAIN,
    SUBENTRY_BLUETOOTH_DEVICE,
)
from .exceptions import InvalidMasterToken
from .types import GoogleHomeConfigEntry, OptionsFlowDict

_LOGGER: logging.Logger = logging.getLogger(__package__)

STEP_BROWSER = "browser"
STEP_HOMES = "homes"
# The section of the options form with the Bluetooth options
SECTION_BLUETOOTH = "bluetooth"
STEP_MASTER_TOKEN = "master_token"
STEP_REAUTH_CONFIRM = "reauth_confirm"
CONF_SIGN_IN_METHOD = "sign_in_method"

OAUTH_TOKEN_PREFIX = "oauth2_4/"

# Finds whatever this form or the one of Private BLE Device takes as an IRK, in a phone's
# name: 32 hex digits, or 22 base64 characters before an equals sign. Anything may
# separate them, as Private BLE Device skips what isn't base64.
IRK_IN_NAME = re.compile(
    r"(?:[0-9a-fA-F][\W_]*){32}|(?:[0-9a-zA-Z+/][^0-9a-zA-Z+/]*){22}="
)

# Domains where Google ignores dots before the @, and which are the same accounts
GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}

DESCRIPTION_PLACEHOLDERS = {
    "docs_url": "https://ha-google-home.pages.dev/installation/",
    "browser_docs_url": "https://ha-google-home.pages.dev/installation/#browser-sign-in",
    "embedded_setup_url": "https://accounts.google.com/EmbeddedSetup",
}
BLUETOOTH_DOCS_URL = "https://ha-google-home.pages.dev/bluetooth/"
BERMUDA_DOCS_URL = f"{BLUETOOTH_DOCS_URL}#share-a-phone-with-bermuda"


class GoogleHomeFlowHandler(ConfigFlow, domain=DOMAIN):
    """Config flow for GoogleHome."""

    VERSION = 1
    # 2: app passwords that older versions saved are cleared
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Start without an entry to create."""
        # The entry that the homes step creates, and the account's homes by ID, with
        # their names
        self._title = ""
        self._data: dict[str, str] = {}
        self._homes: dict[str, str] = {}
        self._token_diagnostics: dict[str, str] = {}

    @override
    async def async_step_user(
        self,
        user_input: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        """Ask how to sign in, unless Home Assistant is too old to set up the entry.

        Discovery starts here too, so a discovered device isn't offered then either.
        """
        if versions := unsupported_ha_version():
            return self.async_abort(
                reason="unsupported-ha-version", description_placeholders=versions
            )
        return self.async_show_menu(
            step_id="user",
            menu_options=[STEP_BROWSER, STEP_MASTER_TOKEN],
            description_placeholders=DESCRIPTION_PLACEHOLDERS,
        )

    async def async_step_reauth(
        self, _entry_data: Mapping[str, object]
    ) -> ConfigFlowResult:
        """Ask how to sign in again when Google rejects the saved master token."""
        if versions := unsupported_ha_version():
            return self.async_abort(
                reason="unsupported-ha-version", description_placeholders=versions
            )
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Sign in again with the method selected on the form."""
        if (
            user_input is not None
            and user_input[CONF_SIGN_IN_METHOD] == STEP_MASTER_TOKEN
        ):
            return await self.async_step_master_token(user_input)
        return await self.async_step_browser(user_input)

    async def async_step_browser(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Sign in with the oauth_token cookie from a browser sign-in."""
        errors: dict[str, str] = {}
        if user_input is not None:
            oauth_token = user_input[CONF_OAUTH_TOKEN].strip()
            if not oauth_token.startswith(OAUTH_TOKEN_PREFIX):
                errors[CONF_OAUTH_TOKEN] = "oauth-token-format"
            else:
                client = GlocaltokensApiClient(
                    hass=self.hass,
                    session=async_get_clientsession(self.hass),
                    oauth_token=oauth_token,
                    android_id=self._saved_android_id(),
                )
                # Getting the master token exchanges the cookie for it
                error = await self._sign_in(client, "oauth-token-invalid")
                if error is None:
                    username = await client.async_get_email() or ""
                    if not self._is_other_account(username):
                        return await self._create_entry(
                            client, username, username or BROWSER_TITLE
                        )
                    error = "other-account"
                errors["base"] = error
        return self._show_form(STEP_BROWSER, CONF_OAUTH_TOKEN, errors)

    async def async_step_master_token(
        self, user_input: dict[str, str] | None = None
    ) -> ConfigFlowResult:
        """Sign in with an existing master token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            master_token = user_input[CONF_MASTER_TOKEN].strip()
            if format_error := master_token_format_error(master_token):
                self._token_diagnostics = format_error.placeholders
                errors[CONF_MASTER_TOKEN] = format_error.reason
            else:
                client = GlocaltokensApiClient(
                    hass=self.hass,
                    session=async_get_clientsession(self.hass),
                    username="",
                    password="",
                    master_token=master_token,
                    android_id=self._saved_android_id(),
                )
                error = await self._sign_in(client, "master-token-invalid")
                if error is None:
                    username = await client.async_get_email() or ""
                    if not self._is_other_account(username):
                        return await self._create_entry(
                            client, username, username or MASTER_TOKEN_TITLE
                        )
                    error = "other-account"
                errors["base"] = error
        return self._show_form(STEP_MASTER_TOKEN, CONF_MASTER_TOKEN, errors)

    async def _create_entry(
        self,
        client: GlocaltokensApiClient,
        username: str,
        title: str,
    ) -> ConfigFlowResult:
        """Save the master token that every sign-in method ends with.

        Signing in again saves it in the existing entry instead.
        """
        data = {
            CONF_MASTER_TOKEN: await client.async_get_master_token(),
            CONF_USERNAME: username,
            # Older versions saved an app password here
            CONF_PASSWORD: "",
            CONF_ANDROID_ID: client.get_android_id(),
        }
        if self.source != SOURCE_REAUTH:
            homes = await client.async_get_homes()
            # Stop rather than add an entry without devices, and not with a form
            # error: a browser cookie works only once, so it couldn't be submitted
            # again.
            if homes is None:
                return self.async_abort(
                    reason="no-home",
                    description_placeholders={"docs_url": NO_DEVICES_DOCS_URL},
                )
            # Without a choice, or the homes, every home's devices are added
            if len(homes) > 1:
                self._title, self._data, self._homes = title, data, homes
                return await self.async_step_homes()
            return self.async_create_entry(title=title, data=data)
        entry = self._get_reauth_entry()
        # Keep the saved address when Google doesn't give one
        data[CONF_USERNAME] = username or entry.data.get(CONF_USERNAME, "")
        result = self.async_update_and_abort(entry, data_updates=data)
        # Not async_update_reload_and_abort(), which Home Assistant warns will stop
        # working in 2026.12 for an entry with an update listener. This entry's
        # listener reloads it only when known hosts, homes, Bluetooth options or
        # tracked Bluetooth devices change, never for new sign-in details. An entry
        # that failed setup has no listener at all.
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return result

    async def async_step_homes(
        self, user_input: dict[str, list[str]] | None = None
    ) -> ConfigFlowResult:
        """Choose the homes whose devices are added, when the account has several."""
        errors: dict[str, str] = {}
        selected = list(self._homes)
        if user_input is not None:
            selected = user_input[CONF_HOMES]
            if selected:
                excluded = sorted(self._homes.keys() - set(selected))
                return self.async_create_entry(
                    title=self._title,
                    data=self._data,
                    options={CONF_EXCLUDED_HOMES: excluded} if excluded else None,
                )
            errors[CONF_HOMES] = "no-home-selected"
        return self.async_show_form(
            step_id=STEP_HOMES,
            data_schema=probatio.Schema(
                {
                    probatio.Required(CONF_HOMES, default=selected): _homes_selector(
                        self._homes
                    )
                }
            ),
            errors=errors,
        )

    def _saved_android_id(self) -> str | None:
        """Return the entry's Android ID when signing in again, to save it unchanged.

        Without one, glocaltokens makes up a new Android ID.
        """
        if self.source != SOURCE_REAUTH:
            return None
        return cast(str | None, self._get_reauth_entry().data.get(CONF_ANDROID_ID))

    def _is_other_account(self, username: str) -> bool:
        """Return whether signing in again gives another account than the entry's.

        An address that Google doesn't give, or an entry without a known address,
        can't be compared, so it counts as the same account.
        """
        if self.source != SOURCE_REAUTH or not username:
            return False
        accounts = _get_accounts(self._get_reauth_entry())
        return bool(accounts) and _account_id(username) not in accounts

    def _show_form(
        self,
        step_id: str,
        credential: str,
        errors: dict[str, str],
    ) -> ConfigFlowResult:
        """Show the form of one sign-in method."""
        placeholders = DESCRIPTION_PLACEHOLDERS | self._token_diagnostics
        self._token_diagnostics.clear()
        if self.source == SOURCE_REAUTH:
            placeholders["name"] = self._get_reauth_entry().title
            schema = probatio.Schema(
                {
                    probatio.Required(
                        CONF_SIGN_IN_METHOD, default=step_id
                    ): SelectSelector(
                        SelectSelectorConfig(
                            options=[STEP_BROWSER, STEP_MASTER_TOKEN],
                            mode=SelectSelectorMode.LIST,
                            translation_key=CONF_SIGN_IN_METHOD,
                        )
                    ),
                    data_entry_flow.Required(
                        CONF_OAUTH_TOKEN,
                        visible={"field": CONF_SIGN_IN_METHOD, "value": STEP_BROWSER},
                    ): str,
                    data_entry_flow.Required(
                        CONF_MASTER_TOKEN,
                        visible={
                            "field": CONF_SIGN_IN_METHOD,
                            "value": STEP_MASTER_TOKEN,
                        },
                    ): str,
                }
            )
            step_id = STEP_REAUTH_CONFIRM
            if "base" in errors:
                errors = {credential: errors["base"]}
        else:
            schema = probatio.Schema({probatio.Required(credential): str})
        return self.async_show_form(
            step_id=step_id,
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    @staticmethod
    @callback
    @override
    def async_get_options_flow(
        config_entry: GoogleHomeConfigEntry,
    ) -> GoogleHomeOptionsFlowHandler:
        """Handle options flow."""
        return GoogleHomeOptionsFlowHandler()

    @classmethod
    @callback
    @override
    def async_get_supported_subentry_types(  # type: ignore[explicit-any]
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Return the subentries this integration supports.

        Always offered: Home Assistant keeps this until it restarts, so it
        wouldn't follow the Bluetooth tracking option.
        """
        return {SUBENTRY_BLUETOOTH_DEVICE: BluetoothDeviceSubentryFlow}

    async def _sign_in(
        self, client: GlocaltokensApiClient, rejected: str
    ) -> str | None:
        """Return the form error saying why Google gives no master or access token.

        None means that Google gives both. rejected is the form's error for the cookie
        or master token that Google refuses.
        """
        try:
            await client.async_get_master_token()
            await client.async_get_access_token()
        except (InvalidMasterToken, ClientError, TimeoutError) as error:
            # The form shows the error, so a traceback would only look like a bug.
            # A timeout has no message of its own.
            _LOGGER.warning("Failed to sign in: %s", str(error) or type(error).__name__)
            return _sign_in_error(error, rejected)
        return None


class GoogleHomeOptionsFlowHandler(OptionsFlow):
    """Config flow options handler for GoogleHome."""

    def __init__(self) -> None:
        """Start without offering homes."""
        # The homes that the form offers, by ID, with their names. A home that the
        # integration finds while the form is open is neither offered nor excluded.
        self._homes: dict[str, str] = {}

    async def async_step_init(
        self, user_input: OptionsFlowDict | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        errors: dict[str, str] = {}
        options: dict[str, object] = dict(self.config_entry.options)
        saved = set(cast(list[str], options.get(CONF_EXCLUDED_HOMES, [])))
        excluded = saved
        if user_input is not None:
            submitted: dict[str, object] = dict(user_input)
            # The Bluetooth options are saved with the others, not in their section
            submitted |= cast(dict[str, object], submitted.pop(SECTION_BLUETOOTH, {}))
            # Keep the order, which decides between hosts that report the same device
            known_hosts = list(
                dict.fromkeys(
                    host.strip()
                    for host in user_input.get(CONF_KNOWN_HOSTS, [])
                    if host.strip()
                )
            )
            if not all(_is_ip_address(host) for host in known_hosts):
                errors[CONF_KNOWN_HOSTS] = "known-host-not-ip"
            # A home that the form didn't offer keeps its choice
            offered = self._homes.keys()
            excluded = (saved - offered) | (
                offered - set(user_input.get(CONF_HOMES, []))
            )
            # Choosing no home is refused, unless none of them was added before
            if offered and offered <= excluded and not offered <= saved:
                errors[CONF_HOMES] = "no-home-selected"
            if not errors:
                data: dict[str, object] = {
                    **submitted,
                    CONF_KNOWN_HOSTS: known_hosts,
                }
                data.pop(CONF_HOMES, None)
                if excluded:
                    data[CONF_EXCLUDED_HOMES] = sorted(excluded)
                return self.async_create_entry(data=data)
            options = {**options, **submitted}

        entry = self.config_entry
        homes = (
            entry.runtime_data.client.homes
            if entry.state is ConfigEntryState.LOADED
            else {}
        )
        # Offer the homes when there's a choice, or a home to add again
        self._homes = dict(homes) if len(homes) > 1 or homes.keys() & excluded else {}
        schema: dict[probatio.Marker, object] = {
            probatio.Optional(
                CONF_UPDATE_INTERVAL,
                default=options.get(CONF_UPDATE_INTERVAL, const.UPDATE_INTERVAL),
            ): probatio.All(int, probatio.Range(min=const.MIN_UPDATE_INTERVAL)),
            probatio.Optional(
                CONF_KNOWN_HOSTS,
                default=options.get(CONF_KNOWN_HOSTS, []),
            ): SelectSelector(
                SelectSelectorConfig(custom_value=True, options=[], multiple=True)
            ),
        }
        if self._homes:
            schema[
                probatio.Required(
                    CONF_HOMES,
                    default=[home for home in self._homes if home not in excluded],
                )
            ] = _homes_selector(self._homes)
        bluetooth: dict[str, object] = {
            CONF_BLUETOOTH_TRACKING: options.get(CONF_BLUETOOTH_TRACKING, False),
            CONF_BLUETOOTH_EXCLUDED: options.get(CONF_BLUETOOTH_EXCLUDED, []),
            CONF_BLUETOOTH_BERMUDA: options.get(CONF_BLUETOOTH_BERMUDA, False),
        }
        # Under a heading of their own, so they don't run on from the homes. The
        # frontend shows a section's default, not the defaults of its fields.
        schema[probatio.Optional(SECTION_BLUETOOTH, default=bluetooth)] = (
            data_entry_flow.section(
                probatio.Schema(
                    {
                        probatio.Optional(
                            CONF_BLUETOOTH_TRACKING,
                            default=bluetooth[CONF_BLUETOOTH_TRACKING],
                        ): bool,
                        probatio.Optional(
                            CONF_BLUETOOTH_EXCLUDED,
                            default=bluetooth[CONF_BLUETOOTH_EXCLUDED],
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=self._speaker_options(
                                    bluetooth[CONF_BLUETOOTH_EXCLUDED]
                                ),
                                multiple=True,
                            )
                        ),
                        probatio.Optional(
                            CONF_BLUETOOTH_BERMUDA,
                            default=bluetooth[CONF_BLUETOOTH_BERMUDA],
                        ): bool,
                    }
                )
            )
        )
        return self.async_show_form(
            step_id="init",
            data_schema=probatio.Schema(schema),
            errors=errors,
            description_placeholders={"default_interval": str(const.UPDATE_INTERVAL)},
        )

    def _speaker_options(self, excluded: object) -> list[SelectOptionDict]:
        """Return the entry's speakers to choose from, by name.

        Excluded speakers that Google no longer lists stay, so saving the form
        doesn't silently drop them.
        """
        entry = self.config_entry
        devices = (
            entry.runtime_data.account.data or {}
            if entry.state is ConfigEntryState.LOADED
            else {}
        )
        names = {device_id: device.name for device_id, device in devices.items()}
        for device_id in excluded if isinstance(excluded, list) else []:
            names.setdefault(str(device_id), str(device_id))
        return [
            SelectOptionDict(value=device_id, label=name)
            for device_id, name in sorted(
                names.items(), key=lambda item: item[1].casefold()
            )
        ]


class BluetoothDeviceInput(TypedDict):
    """Submitted Bluetooth identity and optional departure timing."""

    name: str
    private_ble_device: NotRequired[str]
    irk_or_mac: NotRequired[str]
    additional_departure_delay: NotRequired[str]


class BluetoothDeviceSettings(TypedDict):
    """Submitted settings of a tracked device. Only a phone tracked by IRK has a switch."""

    additional_departure_delay: str
    share_with_bermuda: NotRequired[bool]


class PrivateBlePhone(NamedTuple):
    """A phone in Private BLE Device, by what the form calls it, and its IRK."""

    name: str
    irk: str


class DepartureDelaySelector(SelectSelector):
    """Translate invalid selections from either Bluetooth device form."""

    @override
    def __call__(self, data: object) -> str:
        try:
            return cast(str, super().__call__(data))
        except probatio.Invalid as err:
            raise probatio.Invalid("departure-delay-invalid") from err


def _departure_delay_selector() -> DepartureDelaySelector:
    """Provide policy-derived fallbacks for localized radio labels."""
    return DepartureDelaySelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(
                    value=str(seconds), label=f"{seconds} {UnitOfTime.SECONDS}"
                )
                for seconds in DEPARTURE_DELAY_VALUES
            ],
            mode=SelectSelectorMode.LIST,
            translation_key="departure_delay",
        )
    )


class BluetoothDeviceSubentryFlow(ConfigSubentryFlow):
    """Add a tracked Bluetooth device or change its settings."""

    def __init__(self) -> None:
        """Start without offering phones."""
        # The phones that the form offers, by entry ID in Private BLE Device. One that
        # has changed by the time it's submitted may not be the one the user means.
        self._phones: dict[str, PrivateBlePhone] = {}

    async def async_step_user(
        self, user_input: BluetoothDeviceInput | None = None
    ) -> SubentryFlowResult:
        """Ask for the device's name, and its IRK or MAC address in one field.

        They're told apart by their format: a MAC address is six hex pairs, an IRK
        16 bytes. An IRK is saved as {"irk": hex}, a MAC address as
        {"mac": "AA:BB:CC:DD:EE:FF"}.

        If Private BLE Device has phones to choose from, another field offers to copy
        the IRK of one instead. It's saved like an entered one, without a link. While
        a phone is chosen, Home Assistant hides the field for the IRK or MAC address.
        """
        entry = self._get_entry()
        if not entry.options.get(CONF_BLUETOOTH_TRACKING):
            return self.async_abort(reason="bluetooth-tracking-off")
        phones = _private_ble_phones(self.hass)
        tracked = {
            subentry.data.get(CONF_IRK)
            for subentry in entry.get_subentries_of_type(SUBENTRY_BLUETOOTH_DEVICE)
        }
        offered = {
            entry_id: phone
            for entry_id, phone in phones.items()
            if phone.irk not in tracked
        }
        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input[CONF_NAME].strip()
            delay = int(user_input.get(CONF_ADDITIONAL_DEPARTURE_DELAY, "0"))
            data: dict[str, str | int] = {}
            if not name:
                errors[CONF_NAME] = "name-empty"
            else:
                data, errors = self._identify(user_input, phones)
            if data and any(
                (subentry.data.get(CONF_IRK), subentry.data.get(CONF_MAC))
                == (data.get(CONF_IRK), data.get(CONF_MAC))
                for subentry in entry.get_subentries_of_type(SUBENTRY_BLUETOOTH_DEVICE)
            ):
                errors["base"] = "already-tracked"
            elif data and not errors:
                if delay:
                    data[CONF_ADDITIONAL_DEPARTURE_DELAY] = delay
                return self.async_create_entry(title=name, data=data)
        schema: dict[probatio.Marker, object] = {probatio.Required(CONF_NAME): str}
        if offered:
            schema[probatio.Optional(CONF_PRIVATE_BLE_DEVICE)] = SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=entry_id, label=phone.name)
                        for entry_id, phone in sorted(
                            offered.items(), key=lambda item: item[1].name.casefold()
                        )
                    ],
                    # Radio buttons, the default for a few options, can't be cleared
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        schema[
            data_entry_flow.Required(
                CONF_IRK_OR_MAC,
                # Importing the operator's enum would fail in Home Assistant 2026.10, before
                # this flow can say that it needs a newer one
                visible={  # type: ignore[arg-type]
                    "field": CONF_PRIVATE_BLE_DEVICE,
                    "operator": "not_exists",
                },
            )
        ] = str
        schema[probatio.Optional(CONF_ADDITIONAL_DEPARTURE_DELAY, default="0")] = (
            _departure_delay_selector()
        )
        # The user must choose again if the phone changed. Home Assistant would even
        # refuse one that is no longer offered, with an error that isn't translated.
        unchanged = {
            entry_id
            for entry_id, phone in offered.items()
            if phone == self._phones.get(entry_id)
        }
        suggested = {
            key: value
            for key, value in (user_input or {}).items()
            if key != CONF_PRIVATE_BLE_DEVICE or value in unchanged
        }
        self._phones = offered
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema), suggested
            ),
            errors=errors,
            description_placeholders={
                "docs_url": BLUETOOTH_DOCS_URL,
                "presence_window": str(BLUETOOTH_PRESENCE_WINDOW),
                "irk_bytes": str(IRK_LENGTH),
                "irk_hex_length": str(IRK_LENGTH * 2),
            },
        )

    def _identify(
        self, user_input: BluetoothDeviceInput, phones: dict[str, PrivateBlePhone]
    ) -> tuple[dict[str, str | int], dict[str, str]]:
        """Return the submitted IRK or MAC address as it's saved, and the form's errors.

        phones are those in Private BLE Device now, also ones that are tracked already.
        """
        if phone := user_input.get(CONF_PRIVATE_BLE_DEVICE):
            current = phones.get(phone)
            if current is None or current != self._phones.get(phone):
                return {}, {"base": "phone-not-copied"}
            return {CONF_IRK: current.irk}, {}
        value = user_input[CONF_IRK_OR_MAC].strip()
        data: dict[str, str | int] = {}
        errors: dict[str, str] = {}
        if not value:
            errors[CONF_IRK_OR_MAC] = "irk-or-mac"
        elif (address := parse_mac(value)) is not None:
            data = {CONF_MAC: address}
        elif (irk := parse_irk(value)) is not None:
            data = {CONF_IRK: irk.hex()}
        else:
            # Up to 17 characters, the length of a MAC address with separators, was
            # probably meant as one
            errors[CONF_IRK_OR_MAC] = (
                "mac-invalid" if len(value) <= 17 else "irk-invalid"
            )
        return data, errors

    async def async_step_reconfigure(
        self, user_input: BluetoothDeviceSettings | None = None
    ) -> SubentryFlowResult:
        """Change timing, and whether Bermuda gets a phone, retaining its identity."""
        entry = self._get_entry()
        try:
            subentry = self._get_reconfigure_subentry()
        except UnknownSubEntry:
            return self.async_abort(reason="device-removed")
        if user_input is not None:
            settings: dict[str, int | bool] = {
                CONF_ADDITIONAL_DEPARTURE_DELAY: int(
                    user_input[CONF_ADDITIONAL_DEPARTURE_DELAY]
                )
            }
            if CONF_SHARE_WITH_BERMUDA in user_input:
                settings[CONF_SHARE_WITH_BERMUDA] = user_input[CONF_SHARE_WITH_BERMUDA]
            return self.async_update_and_abort(entry, subentry, data_updates=settings)
        schema: dict[probatio.Marker, object] = {
            probatio.Required(
                CONF_ADDITIONAL_DEPARTURE_DELAY,
                default=str(subentry.data.get(CONF_ADDITIONAL_DEPARTURE_DELAY, 0)),
            ): _departure_delay_selector(),
        }
        if subentry.data.get(CONF_IRK):
            schema[
                probatio.Required(
                    CONF_SHARE_WITH_BERMUDA,
                    default=subentry.data.get(CONF_SHARE_WITH_BERMUDA) is True,
                )
            ] = bool
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(schema), user_input
            ),
            description_placeholders={
                "docs_url": BERMUDA_DOCS_URL,
                "presence_window": str(BLUETOOTH_PRESENCE_WINDOW),
            },
        )


def _private_ble_irk(entry: ConfigEntry[None], device: dr.DeviceEntry) -> str | None:
    """Return the IRK of an enabled phone in Private BLE Device, or None.

    That integration saves the IRK twice, but promises neither to others. If it changed
    one of them, copying it could save a wrong key: the tracker would show not_home, or
    follow another phone. So both must be the same 32 hex digits.
    """
    # The user can also turn a phone off there by disabling only its device
    if entry.disabled_by is not None or device.disabled:
        return None
    irk = entry.unique_id
    if irk is None or irk != entry.data.get(CONF_IRK):
        return None
    parsed = parse_irk(irk)
    return irk if parsed is not None and parsed.hex() == irk else None


def _private_ble_phones(hass: HomeAssistant) -> dict[str, PrivateBlePhone]:
    """Return the phones in Private BLE Device that can be copied, by entry ID.

    Phones with the same name also get the integration's name for them, which has the
    start of the IRK. If they still can't be told apart, they're left out. So is one
    whose name has an IRK in it, which would send that to the browser.
    """
    registry = dr.async_get(hass)
    # Also phones that can't be copied: else the user could take one for the other
    found = [
        (entry, device)
        for entry in hass.config_entries.async_entries(PRIVATE_BLE_DOMAIN)
        for device in dr.async_entries_for_config_entry(registry, entry.entry_id)
    ]
    names = [device.name_by_user or device.name or "" for _, device in found]
    same = Counter(names)
    names = [
        f"{name} ({device.name})" if same[name] > 1 else name
        for name, (_, device) in zip(names, found, strict=True)
    ]
    same = Counter(names)
    return {
        entry.entry_id: PrivateBlePhone(name, irk)
        for name, (entry, device) in zip(names, found, strict=True)
        if (irk := _private_ble_irk(entry, device)) is not None
        and same[name] == 1
        and not IRK_IN_NAME.search(name)
    }


def _homes_selector(homes: Mapping[str, str]) -> SelectSelector:
    """Return a checkbox for each home, by name."""
    return SelectSelector(
        SelectSelectorConfig(
            options=[
                SelectOptionDict(value=home_id, label=name or home_id)
                for home_id, name in sorted(homes.items(), key=lambda home: home[1])
            ],
            multiple=True,
            mode=SelectSelectorMode.LIST,
        )
    )


def _sign_in_error(
    error: InvalidMasterToken | ClientError | TimeoutError, rejected: str
) -> str:
    """Return the form error for why Google gave no master token or access token."""
    # glocaltokens raises ClientResponseError for Google's 5xx or 429 answers, and
    # aiohttp for an answer that it can't read
    if isinstance(error, ClientResponseError):
        return "google-busy"
    if isinstance(error, ClientError | TimeoutError):
        return "google-unreachable"
    # Google refuses a used or expired cookie and a revoked master token with
    # BadAuthentication. Other reasons don't say that a new one would help.
    cause = error.__cause__
    if isinstance(cause, AuthenticationError) and cause.error == "BadAuthentication":
        return rejected
    return "google-rejected"


def _get_accounts(entry: GoogleHomeConfigEntry) -> set[str]:
    """Return the known email addresses of the entry's Google account.

    Older versions saved the address that the user typed, and gave master token
    entries a generic title, which has no @ until it's renamed after the address
    that Google gives.
    """
    return {
        _account_id(account)
        for account in (entry.data.get(CONF_USERNAME), entry.title)
        if account and "@" in account
    }


def _account_id(email: str) -> str:
    """Return an email address in a form that is the same for one Google account.

    Case doesn't matter, and Gmail addresses are the same with or without dots and
    with either domain.
    """
    local, _, domain = email.strip().casefold().rpartition("@")
    if domain in GMAIL_DOMAINS:
        return f"{local.replace('.', '')}@gmail.com"
    return f"{local}@{domain}"


def _is_ip_address(host: str) -> bool:
    """Return whether a known host is an IP address, which requests need."""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True
