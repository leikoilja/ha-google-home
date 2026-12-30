"""Constants for Google Home."""

from typing import Final

from ghome_local_api import const as local_api

from homeassistant.util.dt import DATE_STR_FORMAT

# Base component constants
DOMAIN: Final = "google_home"
MANUFACTURER: Final = "Google Home"

CONF_UPDATE_INTERVAL: Final = "update_interval"
# Addresses of devices that mDNS can't find, for example on another network
CONF_KNOWN_HOSTS: Final = "known_hosts"
# IDs of the Google homes whose devices aren't added. Saved only when some are, so
# an entry without it, and a home the account joins later, has its devices added.
CONF_EXCLUDED_HOMES: Final = "excluded_homes"
# The form field that chooses the homes whose devices are added
CONF_HOMES: Final = "homes"
CONF_BLUETOOTH_TRACKING: Final = "bluetooth_tracking"
# Device IDs of speakers that don't scan for Bluetooth trackers
CONF_BLUETOOTH_EXCLUDED: Final = "bluetooth_excluded_speakers"
# Experimental: let Bermuda read which speakers hear the tags tracked by MAC address,
# and the phones tracked by IRK that are turned on below
CONF_BLUETOOTH_BERMUDA: Final = "bluetooth_bermuda"
CONF_IRK: Final = "irk"
# Whether Bermuda gets a device. One tracked by IRK is shared only if it's true. One
# tracked by MAC address is, unless it's false: that marks an address of such a phone.
CONF_SHARE_WITH_BERMUDA: Final = "share_with_bermuda"
CONF_ADDITIONAL_DEPARTURE_DELAY: Final = "additional_departure_delay"
DEPARTURE_DELAY_VALUES: Final = (0, 30, 60, 90, 120)
# The field that takes a tracked device's IRK or MAC address. It's saved as one of
# them.
CONF_IRK_OR_MAC: Final = "irk_or_mac"
# The field that copies the IRK of a phone in Home Assistant's Private BLE Device
CONF_PRIVATE_BLE_DEVICE: Final = "private_ble_device"
PRIVATE_BLE_DOMAIN: Final = "private_ble_device"
SUBENTRY_BLUETOOTH_DEVICE: Final = "bluetooth_device"

ALARM_AND_TIMER_ID_LENGTH: Final = 42

# Platforms
SENSOR: Final = "sensor"
SWITCH: Final = "switch"
NUMBER: Final = "number"
BUTTON: Final = "button"
BINARY_SENSOR: Final = "binary_sensor"
DEVICE_TRACKER: Final = "device_tracker"
EVENT: Final = "event"
TIMER_LIST: Final = "timer_list"
PLATFORMS: Final = [
    SENSOR,
    SWITCH,
    NUMBER,
    BUTTON,
    BINARY_SENSOR,
    DEVICE_TRACKER,
    EVENT,
    TIMER_LIST,
]

# Services
SERVICE_REBOOT: Final = "reboot_device"
SERVICE_DELETE_ALARM: Final = "delete_alarm"
SERVICE_DELETE_TIMER: Final = "delete_timer"
SERVICE_DELETE_ALL_ALARMS: Final = "delete_all_alarms"
SERVICE_DELETE_ALL_TIMERS: Final = "delete_all_timers"
SERVICE_REFRESH: Final = "refresh_devices"
SERVICE_ATTR_ALARM_ID: Final = "alarm_id"
SERVICE_ATTR_SKIP_REFRESH: Final = "skip_refresh"
SERVICE_ATTR_TIMER_ID: Final = "timer_id"

# The repair shown while polling is turned off in the entry's system options, and
# the docs that its text links to. Home Assistant shows a fixable repair's fix
# straight away, without a learn_more_url.
ISSUE_POLLING_DISABLED: Final = "polling_disabled"
POLLING_DOCS_URL: Final = (
    "https://ha-google-home.pages.dev/configuration/#turn-off-polling"
)
# The repair shown while the update interval saved in the options is below 1 second,
# which earlier versions accepted, and the docs that its fix links to
ISSUE_INVALID_INTERVAL: Final = "invalid_update_interval"
INTERVAL_DOCS_URL: Final = (
    "https://ha-google-home.pages.dev/configuration/#change-the-update-interval"
)
# The repair shown while Google's home graph has no home whose devices are added: the
# account's homes are all deselected, or Google reports none. Its text links to the
# integration's page, where the entry's Configure and Reload are. When Google reports
# no home, its Learn more opens the troubleshooting that covers accounts that can't
# join a home, such as Google Workspace accounts. Setup links there too when it stops
# for an account without a home.
ISSUE_NO_ADDED_HOME: Final = "no_added_home"
INTEGRATION_PAGE_URL: Final = f"/config/integrations/integration/{DOMAIN}"
NO_DEVICES_DOCS_URL: Final = (
    "https://ha-google-home.pages.dev/troubleshooting/#no-devices-appear"
)
# The oldest Home Assistant release that this version sets up on, as (year, month).
# hacs.json declares it too. Its betas count: 2026.12.0b0 has what this version needs.
MIN_HA_VERSION: Final = (2026, 12)
# The repair shown when Home Assistant is older, and the docs that its text links to,
# which say how to install an earlier release with HACS or by hand
ISSUE_UNSUPPORTED_HA: Final = "unsupported_ha_version"
UNSUPPORTED_HA_DOCS_URL: Final = (
    "https://ha-google-home.pages.dev/troubleshooting/"
    "#the-integration-doesnt-load-after-an-update"
)

# Configuration and options
CONF_ANDROID_ID: Final = "android_id"
CONF_USERNAME: Final = "username"
CONF_PASSWORD: Final = "password"
CONF_MASTER_TOKEN: Final = "master_token"
CONF_OAUTH_TOKEN: Final = "oauth_token"

# Defaults
# Titles of entries whose Google account is unknown, by how they signed in
MASTER_TOKEN_TITLE: Final = f"{MANUFACTURER} (master_token)"
BROWSER_TITLE: Final = f"{MANUFACTURER} (browser)"
GOOGLE_HOME_ALARM_DEFAULT_VALUE: Final = 0

LABEL_ALARMS: Final = "alarms"
LABEL_ALARM_VOLUME: Final = "alarm volume"
LABEL_TIMERS: Final = "timers"
LABEL_TIMER_LIST: Final = "timer list"
LABEL_DEVICE: Final = "device"
LABEL_DO_NOT_DISTURB: Final = "Do Not Disturb"
LABEL_REBOOT: Final = "reboot"
LABEL_FIRMWARE_UPDATE: Final = "firmware update"
LABEL_UPTIME: Final = "uptime"
LABEL_WIFI_NETWORK: Final = "Wi-Fi network"
LABEL_WIFI_SIGNAL: Final = "Wi-Fi signal"

# The device's paths and headers, as the local API library sends them
API_ENDPOINT_ALARMS: Final = local_api.API_ENDPOINT_ALARMS
API_ENDPOINT_ALARM_DELETE: Final = local_api.API_ENDPOINT_ALARM_DELETE
API_ENDPOINT_ALARM_VOLUME: Final = local_api.API_ENDPOINT_ALARM_VOLUME
API_ENDPOINT_REBOOT: Final = local_api.API_ENDPOINT_REBOOT
API_ENDPOINT_DO_NOT_DISTURB: Final = local_api.API_ENDPOINT_DO_NOT_DISTURB
API_ENDPOINT_EUREKA_INFO: Final = local_api.API_ENDPOINT_EUREKA_INFO
API_ENDPOINT_BUILD_INFO: Final = local_api.API_ENDPOINT_BUILD_INFO
API_ENDPOINT_UPDATE_INFO: Final = local_api.API_ENDPOINT_UPDATE_INFO
HEADER_CAST_LOCAL_AUTH: Final = local_api.HEADER_CAST_LOCAL_AUTH

# A device's alarms and timers sensors, Do Not Disturb switch and alarm volume are
# unavailable once it hasn't answered this many updates in a row. In logs at a
# 10-second interval, speakers that restarted at night missed 2 or 3.
UNANSWERED_UPDATES: Final = 5

# TIMESTRINGS
TIME_STR_FORMAT: Final = "%H:%M:%S"
DATETIME_STR_FORMAT: Final = f"{DATE_STR_FORMAT} {TIME_STR_FORMAT}"

# Access token only lives about 1 hour
# Update often to fetch timers in timely manner
UPDATE_INTERVAL: Final = 15  # sec
MIN_UPDATE_INTERVAL: Final = 1  # sec
# Around an alarm's or timer's fire time, its device is updated sooner than the update
# interval, if that's longer. First this many seconds after its fire time, also after a
# snooze. An update can start up to a second early. It still starts after the fire time
# rounded to the second, so up to half a second before the speaker's own; then the
# updates every ONSET_INTERVAL seconds follow.
FIRE_TIME_DELAY: Final = 1  # sec
# Then, while it still isn't ringing, every ONSET_INTERVAL seconds, until an update
# that starts at least ONSET_WINDOW seconds after its fire time. Rings were seen at the
# first update after the fire time, 2 to 9 seconds after it at a 10-second interval.
ONSET_INTERVAL: Final = 5  # sec
ONSET_WINDOW: Final = 30  # sec
# While it rings, every RINGING_INTERVAL seconds, until an update that starts at least
# RINGING_WINDOW seconds after its fire time. On one speaker that was tested, an alarm
# that nobody stopped rang for about an hour, and a timer for about 10 minutes.
RINGING_INTERVAL: Final = 10  # sec
RINGING_WINDOW: Final = 65 * 60  # sec
# Fetch Google's device list again this long after the last fetch, however often
# the devices are updated, to find devices added in or removed from the Google Home
# app and the address of a device that was offline. It's a request to Google, so not
# on every update.
FETCH_DEVICES_INTERVAL: Final = 20 * 60  # sec
# Remove a device from Home Assistant, with its entities, once this many home graphs
# in a row that Google answered with have lacked it. One home graph may miss a device
# that Google still has.
HOME_GRAPHS_BEFORE_REMOVAL: Final = 2
# While Google's device list is unknown, wait at least this many seconds after the start
# of a fetch that failed before fetching it again: the first value after one failure,
# the next after two in a row, and so on, staying at the last. It's never longer than
# the fetch interval, so a retry is never due later than the scheduled fetch would be.
FETCH_RETRY_DELAYS: Final = (1 * 60, 2 * 60, 5 * 60, 10 * 60, FETCH_DEVICES_INTERVAL)
# The mDNS service that Google Cast devices announce themselves with
CAST_SERVICE_TYPE: Final = "_googlecast._tcp.local."
# At setup, wait at most this long after Google's list arrives for mDNS to give its
# devices addresses, before asking them and the known hosts. As long as glocaltokens'
# scan took, which the integration used to wait for at every fetch.
CAST_SETUP_WAIT: Final = 2  # sec
# Fetch Google's device list this long after mDNS first finds a Cast device that the
# list doesn't have, as the device may have just been added in the Google Home app.
# Devices found meanwhile share the fetch, and a new device gets time to appear in the
# list.
FOUND_DEVICE_FETCH_DELAY: Final = 30  # sec
# Fetch the list for devices that mDNS found at most this often, counted from the
# start of the last such fetch. Other fetches don't count, and don't wait for it.
FOUND_DEVICE_FETCH_GAP: Final = 5 * 60  # sec
# A device's alarms must still answer "not found" this long after they first did
# before its device info can show that it has none: a device that is starting
# answers "not found" for a while. Also the least time between device info requests
# to a device whose alarms keep answering "not found" but which reports Google
# Assistant or gives no clear answer.
SUPPORT_CHECK_DELAY: Final = 10 * 60  # sec
# Ask a device for its firmware version and whether it has an update at most this
# often, counted from the start of the last check. Firmware changes rarely.
FIRMWARE_CHECK_INTERVAL: Final = 20 * 60  # sec

# Bluetooth tracking, in seconds unless noted. Each update asks every speaker for
# a scan of up to this long, and the next update reads its results and starts the
# next scan.
BLUETOOTH_SCAN_INTERVAL: Final = 30
# Results read later than this after their scan started are discarded
BLUETOOTH_MAX_RESULT_AGE: Final = 45
# A longer gap between scans breaks a speaker's unbroken coverage
BLUETOOTH_MAX_SCAN_GAP: Final = 15
# How long a speaker has to answer a Bluetooth request. A scan is read one interval
# after it started, plus up to half a second that Home Assistant adds, plus up to
# three requests: the slowest speaker's results and scan requests in the update that
# started it, which the next update waits for, and its own results request in the
# next. Three must fit in the 15 seconds the limits above leave after a scan, with
# time to spare. aiohttp would round a timeout of 5 seconds or more up to the next
# whole second.
BLUETOOTH_TIMEOUT: Final = 4
# A tracked device is home this long after the start of a scan that heard it,
# and away once every speaker has scanned this long without hearing it
BLUETOOTH_PRESENCE_WINDOW: Final = 90
# Weaker sightings are ignored: a phone away from home was once heard at -83
BLUETOOTH_MIN_RSSI: Final = -80  # dBm
# While the speakers can't tell whether a tracked device is home, its tracker
# keeps its last state this long, then shows unavailable. A speaker that has
# kept trackers from showing away this long is named in a warning.
BLUETOOTH_CONFIRMATION_LEASE: Final = 300
# Source participation uses original reply age, independently of the confirmation
# lease above, even though the matched-source timeout currently has the same value.
BLUETOOTH_MATCHED_SOURCE_TIMEOUT: Final = 300
BLUETOOTH_UNMATCHED_SOURCE_TIMEOUT: Final = 90
# A tracker shows each speaker's median signal strength over windows this long,
# for the speakers that heard the device in at least this many scans
BLUETOOTH_RSSI_WINDOW: Final = 300
BLUETOOTH_RSSI_MIN_SCANS: Final = 2
# A speaker that starts up can answer a scan request with HTTP 404, as one that doesn't
# support scans always does. Ask it again after the first pause, after the next one if it
# still does, and so on, then not until reload. Normal and short scans count separately.
BLUETOOTH_RETRY_PAUSES: Final = (30, 90, 180, 300)

# Short scans, which speakers run back to back while they share with Bermuda, as it
# needs sightings a few seconds old. In seconds.
BLUETOOTH_SHORT_SCAN: Final = 2
# Also how long after a request that failed the next scan starts, at the earliest
BLUETOOTH_SHORT_TIMEOUT: Final = 2
# The longest that a retry of short scans puts off the next normal scan: a start and a
# read that each take the timeout, and the scan. It must fit in BLUETOOTH_MAX_SCAN_GAP.
BLUETOOTH_SHORT_RETRY: Final = BLUETOOTH_SHORT_SCAN + 2 * BLUETOOTH_SHORT_TIMEOUT
# A speaker covers the presence window with this much finished listening in it. That
# leaves no gap longer than BLUETOOTH_MAX_SCAN_GAP, as normal scans need too.
BLUETOOTH_SHORT_LISTENING: Final = 75
# A speaker that finished no short scan for this long goes back to normal scans
BLUETOOTH_SHORT_SILENCE: Final = 90
# So do all speakers, until reload, once away couldn't be confirmed for this long. Time
# in which a speaker that counts is silent for as long as above is left out: an unplugged
# speaker blocks away until its lease ends, which must not be enough.
BLUETOOTH_SHORT_RETURN: Final = 6 * 60
# The same with that time, as speakers that fall silent in turn could leave it all out.
# One outage and the time to cover again normally take less.
BLUETOOTH_SHORT_RETURN_LIMIT: Final = 10 * 60
# Bermuda sees a scan until this long after its start: older ones would look current
BERMUDA_RECORD_AGE: Final = 4
# Before it, one scanner without a network MAC address, as ours, keeps Bermuda from
# adding the sensors of all other scanners. It's the first pre-release of 0.9.0, though
# others, such as 0.9.0-beta1, sort before it.
BERMUDA_MIN_VERSION: Final = "0.9.0-pre1"

# JSON parameter values when retrieving information from devices
JSON_ALARM: Final = local_api.JSON_ALARM
JSON_TIMER: Final = local_api.JSON_TIMER
JSON_NOTIFICATIONS_ENABLED: Final = local_api.JSON_NOTIFICATIONS_ENABLED
JSON_ALARM_VOLUME: Final = local_api.JSON_ALARM_VOLUME
