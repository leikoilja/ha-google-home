"""Tests for trying short scans again after a speaker answered one with 404.

They run in simulated time; see bermuda_home.py. The updates run every 30 seconds at half
past the second. Most tests use a speaker that refuses its first short scan at 30.53.
Its first normal scan after that doesn't count, so it covers from the one that the update
at 60.5 starts, and the retries follow once that has lasted 90 seconds and the pauses of
30, 90, 180 and 300 seconds are over.

The tests about normal scans that need Home Assistant's own timing are here too. The others
are in test_bluetooth_retries.py.
"""

from datetime import timedelta
from itertools import pairwise

import pytest

from custom_components.google_home.bermuda import scanner_id
from custom_components.google_home.bluetooth import (
    BluetoothScanError,
    BluetoothScanUnsupported,
)

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
from homeassistant.components import bluetooth

# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .bermuda_home import (
    BEDROOM,
    KITCHEN,
    NEW_ADDRESS,
    QUICK,
    SHARING,
    WALL,
    Home,
    Reply,
    fixture_home,  # noqa: F401
    tag,
)
from .conftest import SPEAKER_ID
from .test_bermuda import Proxy
from .test_bermuda_scans import confirmed, coordinator_of
from .test_coordinators import runtime
from .virtual_time import VirtualTimeLoop

# pylint: enable=wrong-import-order

pytestmark = pytest.mark.virtual_time

REFUSED = (QUICK, BluetoothScanUnsupported("404"))
SILENT = 10.0
# When the first short scan and the retries start if the speaker refuses all of them
FIRST, *RETRIES = REFUSED_STARTS = [30.53, 150.53, 270.53, 480.53, 810.53]


def short_starts(home: Home, since: float = 0.0) -> list[float]:
    """Return when the kitchen was asked to start short scans."""
    return [at for at, what in home.radio.sent(KITCHEN, since) if what == 2]


async def start(home: Home, *, sharing: bool = True, delay: int = 0) -> None:
    """Start a home whose kitchen refuses every short scan, and run it until 61 seconds.

    The tag may have an additional departure delay.
    """
    home.radio.delays[KITCHEN, 2] = REFUSED
    home.hass.config_entries.async_add_subentry(home.entry, tag(delay))
    await home.add_bermuda()
    await home.start({**SHARING, "bluetooth_bermuda": sharing})
    # A little quicker than later reads, so that the update at 150.5 surely comes 90
    # seconds after the scan starts at 60.52
    await reply(home, 60.5, 0.02)
    await home.until(61)


async def reply(
    home: Home, update: float, *replies: Reply, speaker: str = KITCHEN
) -> None:
    """Set what a speaker does with its requests from an update on, the first a read."""
    await home.until(update - 0.1)
    home.radio.script[speaker] = [*replies]


async def test_every_short_scan_refused(home: Home) -> None:
    """Try four more times, then keep the normal scans, which work all the time."""
    await start(home)
    await home.until(2400)

    assert short_starts(home) == REFUSED_STARTS
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is False
    assert home.covers(KITCHEN) is True
    assert home.status(KITCHEN)["not_sharing_because"] == "short_scans_not_supported"
    assert home.shown(KITCHEN) is None


async def test_short_and_normal_scan_refused(home: Home) -> None:
    """Recover both kinds of scan when a speaker refuses the normal one as well."""
    await home.add_bermuda()
    await home.start()
    await reply(home, 30.5, QUICK, REFUSED, REFUSED)
    # The 404 to the normal scan came at 30.59, so its pause isn't over at 60.5
    await home.until(60.55)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True
    await home.until(125)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is False
    await home.until(185)
    assert home.radio.sent(KITCHEN, 30.52)[:4] == [
        (30.53, 2),
        (30.56, 30),
        (90.5, 30),
        (120.5, None),
    ]
    assert home.status(KITCHEN)["sharing"] is True


async def test_each_retry_counts_once(home: Home) -> None:
    """Count a retry when it starts, and the pause from when normal scans go on.

    Whatever ends the retry, a normal scan follows at once.
    """
    await start(home)
    # The start isn't answered until its timeout of 4 seconds
    await reply(home, 150.5, QUICK, SILENT)
    # Coverage starts over here, in time for the update at 270.5
    await reply(home, 180.5, 0.02)
    # The read isn't answered within 2 seconds
    await reply(home, 270.5, QUICK, QUICK, SILENT)
    # The second short scan is refused
    await reply(home, 480.5, QUICK, QUICK, QUICK, REFUSED)
    # Too slow for short scans. It was the last retry.
    await reply(home, 810.5, QUICK, 3.0)
    await home.until(2400)

    assert short_starts(home) == [30.53, 150.53, 270.53, 480.53, 482.59, 810.53]
    sent = home.radio.sent(KITCHEN)
    after = [
        following
        for (_, what), following in pairwise(sent)
        if following[1] == 30 and what != 30 and following[0] % 30 > 0.6
    ]
    assert after == [(154.53, 30), (274.56, 30), (482.62, 30), (813.53, 30)]


@pytest.mark.usefixtures("two_speakers")
async def test_short_scans_that_fail_after_one_success(home: Home) -> None:
    """Give up after four retries that each worked once, and leave the other speaker alone."""
    home.hass.config_entries.async_add_subentry(home.entry, tag())
    await home.add_bermuda()
    await home.start()
    for now in range(1, 1500):
        await home.until(now)
        # The first scan is over within 2.1 seconds, and then the next one is refused
        short = home.status(KITCHEN)["short_scans"]
        home.radio.delays[KITCHEN, 2] = REFUSED if short else QUICK
        if now > 130:
            assert home.covers(BEDROOM) is True
            assert home.status(BEDROOM)["sharing"] is True

    # Two in each of five attempts
    assert len(short_starts(home)) == 10
    assert home.status(KITCHEN)["not_sharing_because"] == "short_scans_not_supported"
    bedroom = [at for at, what in home.radio.sent(BEDROOM, 31) if what == 2]
    assert max(b - a for a, b in pairwise(bedroom)) < 2.1


@pytest.mark.parametrize(
    ("errors", "refused", "starts"),
    [
        # The retry at 150.53 covered the window, so four more follow this first refusal
        (0, 260, 5),
        # 84 seconds are too short, so only the three that are left
        (0, 235, 4),
        # Long enough, but without 20 of the 90 seconds
        (20, 250, 4),
    ],
)
async def test_count_starts_over_after_full_window(
    home: Home, errors: float, refused: float, starts: int
) -> None:
    """Forget earlier 404s once short scans covered the whole window."""
    await start(home)
    home.radio.delays[KITCHEN, 2] = QUICK
    if errors:
        await home.until(165)
        home.radio.delays[KITCHEN, 2] = BluetoothScanError("refused")
        await home.until(165 + errors)
        home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(refused)
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2400)
    assert len(short_starts(home, refused)) == starts


async def fill_window_between_reads(home: Home, retry: float, *, late: bool) -> None:
    """Let a retry work until its window is full, 90 seconds after it starts.

    That's between two reads. The update due 0.03 seconds before confirms away with the full
    window only if it runs late.
    """
    await home.until(retry - 0.1)
    home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(retry + 89.9)
    if late:
        loop = home.hass.loop
        assert isinstance(loop, VirtualTimeLoop)
        loop.stall(0.2)
    await home.until(retry + 90.2)
    assert (confirmed(home) > retry + 90) is late
    assert [what for _, what in home.radio.sent(KITCHEN, retry + 90)] == []


@pytest.mark.parametrize("retry", [RETRIES[0], RETRIES[3]], ids=["first", "last"])
@pytest.mark.parametrize("late", [True, False], ids=["confirmed", "not confirmed"])
async def test_window_full_between_reads(home: Home, late: bool, retry: float) -> None:
    """Forget earlier 404s once the window is full, even if the next read is refused."""
    await start(home)
    await fill_window_between_reads(home, retry, late=late)
    home.radio.script[KITCHEN] = [REFUSED]
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2600)
    assert len(short_starts(home, retry + 90.2)) == 4


async def update_now(home: Home, *, more: bool) -> None:
    """Run an update now, and tell whether more follow every 30 seconds."""
    coordinator = coordinator_of(home)
    coordinator.update_interval = timedelta(seconds=30) if more else None
    await coordinator.async_refresh()


CHANGES = ["ip_address", "auth_token", "clock"]


def start_coverage_over(home: Home, change: str) -> None:
    """Give the kitchen a new address or token, or let the clock jump."""
    if change == "clock":
        coordinator_of(home).history.generation += 1
        home.scanner.reset_clock()
    else:
        speaker = runtime(home.entry).account.data[SPEAKER_ID]
        setattr(speaker, change, NEW_ADDRESS if change == "ip_address" else "new token")


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("late", [True, False], ids=["confirmed", "not confirmed"])
async def test_window_full_before_coverage_starts_over(
    home: Home, change: str, late: bool
) -> None:
    """Forget earlier 404s once the window is full, though coverage then starts over.

    It does so before the next read, also if no update used the full window until then.
    """
    await start(home)
    await fill_window_between_reads(home, RETRIES[3], late=late)
    start_coverage_over(home, change)
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert short_starts(home, RETRIES[3] + 90.2) == [
        960.53,
        1080.53,
        1200.53,
        1410.53,
        1740.53,
    ]


async def test_window_full_as_bermuda_unloads(home: Home) -> None:
    """Forget earlier 404s if the window fills during the last short scan, which fails."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(RETRIES[3] + 89)
    (bermuda,) = home.hass.config_entries.async_entries("bermuda")
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    # The read at 901.14. The window is full at 900.53.
    home.radio.script[KITCHEN] = [BluetoothScanError("refused")]
    await home.until(910)
    assert home.status(KITCHEN)["short_scans"] is False
    assert await home.hass.config_entries.async_setup(bermuda.entry_id)
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 910)) == 5


async def test_window_full_before_failed_scans(home: Home) -> None:
    """Forget earlier 404s once the window was full, even if it isn't at the next read."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, 2] = QUICK
    # The window is full at 900.53. The last read before that is at 899.11, and the next scan
    # already fails to start.
    await home.until(898.5)
    home.radio.delays[KITCHEN, 2] = BluetoothScanError("refused")
    await home.until(920)
    home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(925)
    # Scans work again, but for less than 75 of the last 90 seconds
    assert home.status(KITCHEN)["short_scans"] is True
    assert home.covers(KITCHEN) is False
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 925)) == 5


async def test_window_full_at_last_read(home: Home) -> None:
    """Forget earlier 404s if the last read fills the window, as no other may follow."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, 2] = QUICK
    # Too many scans fail for the window that ends at 900.53
    await home.until(820)
    home.radio.delays[KITCHEN, 2] = BluetoothScanError("refused")
    await home.until(840)
    home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(919)
    assert home.covers(KITCHEN) is False
    # The read at 919.08 fills a later one, and the next read is about 2 seconds away. The
    # new address ends the short scans before that, without a normal scan by their loop.
    await home.until(919.2)
    assert home.covers(KITCHEN) is True
    start_coverage_over(home, "ip_address")
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 919.2)) == 5


@pytest.mark.parametrize(
    ("answer", "again"),
    [
        (3, (928.5, None)),
        # A new 404, so the pause of 30 seconds ends at 932.11
        ((3, REFUSED[1]), (958.5, 30)),
    ],
    ids=["answered", "404"],
)
async def test_window_full_during_normal_start(
    home: Home, answer: Reply, again: tuple[float, int | None]
) -> None:
    """Forget earlier 404s if the window fills while a normal scan replaces short ones.

    But never a 404 to that normal scan.
    """
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(898.9)
    (bermuda,) = home.hass.config_entries.async_entries("bermuda")
    assert await home.hass.config_entries.async_unload(bermuda.entry_id)
    # This update ends the short scans, and the window is full at 900.53
    home.radio.delays[KITCHEN, 30] = answer
    await coordinator_of(home).async_refresh()
    await home.until(905)
    assert home.radio.sent(KITCHEN, 899) == [(899.08, None), (899.11, 30)]
    del home.radio.delays[KITCHEN, 30]
    assert await home.hass.config_entries.async_setup(bermuda.entry_id)
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(2700)
    assert home.radio.sent(KITCHEN, 900)[0] == again
    # The first refusal and four retries
    assert len(short_starts(home, 900)) == 5


async def test_window_full_as_updates_stop(home: Home) -> None:
    """Forget earlier 404s if the window fills right before the short scans expire."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, 2] = QUICK
    # The last update is at 856, so the scans expire at 901. The window is full at 900.53,
    # and the last read before that is at 899.08.
    await home.until(856)
    await update_now(home, more=False)
    await home.until(910)
    assert home.status(KITCHEN)["short_scans"] is False
    assert home.radio.sent(KITCHEN)[-1] == (899.11, 2)
    home.radio.delays[KITCHEN, 2] = REFUSED
    await update_now(home, more=True)
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 910)) == 5


async def test_update_after_full_window_keeps_new_404(home: Home) -> None:
    """Count a 404 after a full window, also if an update runs right after it."""
    await start(home)
    home.radio.delays[KITCHEN, 2] = QUICK
    # The 404 comes half a second before the update at 270.5, and the answer to the normal
    # scan's request after it
    await home.until(268.5)
    home.radio.script[KITCHEN] = [REFUSED]
    home.radio.delays[KITCHEN, 30] = 3.5
    await home.until(270.4)
    assert home.radio.sent(KITCHEN)[-1][1] == 30
    await home.until(280)
    home.radio.delays[KITCHEN, 30] = QUICK
    refused = home.radio.sent(KITCHEN)[-1][0]
    assert 269 < refused < 270.5
    await home.until(500)
    # The pause is over long before, but the normal scans have to cover first
    assert short_starts(home, 280)[0] >= refused + 90


async def test_both_scans_refused_after_full_window(home: Home) -> None:
    """Count the 404 to a short scan, also if the normal scan after it is refused."""
    await start(home)
    home.radio.delays[KITCHEN, 2] = QUICK
    await home.until(260)
    home.radio.script[KITCHEN] = [REFUSED, REFUSED]
    await home.until(400)
    # Normal scans start again at 300.5, so the retry has to wait until they cover
    assert short_starts(home, 265)[0] == 390.53


async def test_short_scans_reset_count_of_normal_ones(home: Home) -> None:
    """Forget earlier 404s to normal scans too once short scans covered the window."""
    home.radio.delays[KITCHEN] = REFUSED
    await home.add_bermuda()
    await home.start()
    # Refused at 0.5 and 60.5, it starts a scan at 180.5 and shares from 210.53 on
    await home.until(61)
    home.radio.delays.clear()
    await home.until(400)
    assert home.status(KITCHEN)["sharing"] is True
    home.radio.delays[KITCHEN] = REFUSED
    await home.until(700)
    # The normal scan after the short ones is refused at about 402, so the first pause of 30
    # seconds ends before the update at 450.5. The third one, of 180, would end at 582.
    after_short, again, *_ = [
        at for at, what in home.radio.sent(KITCHEN, 400) if what == 30
    ]
    assert 400 < after_short < 403
    assert again == 450.5


async def test_coverage_after_accepted_retry(home: Home) -> None:
    """Never add the normal scans before a retry that worked to those after it."""
    await start(home)
    # The read of the second short scan is refused, so the normal scan that starts at 154.65
    # counts
    await reply(home, 150.5, QUICK, QUICK, QUICK, QUICK, REFUSED)
    await home.until(156)
    assert home.radio.sent(KITCHEN, 154) == [(154.62, None), (154.65, 30)]
    assert home.covers(KITCHEN) is False
    await home.until(241)
    assert home.covers(KITCHEN) is False
    await home.until(271)
    assert home.covers(KITCHEN) is True


async def test_scan_that_may_be_replaced_allows_no_retry(home: Home) -> None:
    """Use what a normal scan heard after an unanswered short start, but not as coverage."""
    await home.add_bermuda()
    home.radio.hear(KITCHEN, [70])
    await home.start()
    # A short scan starts every 2.06 seconds. The one at 57.31 isn't answered for 2
    # seconds, and the next is refused. The normal start is still under way at 60.5, so the
    # update at 90.5 reads the scan, when the pause of 30 seconds is over.
    await home.until(56)
    home.radio.delays[KITCHEN, 2] = SILENT
    home.radio.delays[KITCHEN, 30] = 1.5
    await home.until(58)
    home.radio.delays[KITCHEN, 2] = REFUSED
    await home.until(61)
    del home.radio.delays[KITCHEN, 30]
    assert home.radio.sent(KITCHEN, 59) == [(59.31, 2), (59.34, 30)]
    await reply(home, 90.5, 0.02)
    await home.until(91)
    assert home.state == "home"
    await home.until(400)
    # 90 seconds after the scan that started at 90.52, then 120 seconds later
    assert short_starts(home, 60) == [180.53, 300.53]


@pytest.mark.parametrize(("sharing", "away"), [(True, 150.53), (False, 150.56)])
async def test_refused_retry_keeps_coverage(
    home: Home, sharing: bool, away: float
) -> None:
    """Confirm away at the update that starts a retry, as without one.

    That update doesn't wait for the retry, but it would for a normal scan to start.
    """
    # In the scan that starts at 60.52
    home.radio.hear(KITCHEN, [70])
    await start(home, sharing=sharing)
    await home.until(400)
    assert home.changes[-2:] == [(90.56, "home"), (away, "not_home")]


async def test_departure_during_refused_retry(home: Home) -> None:
    """Let a departure timer confirm away while a retry waits for its answer."""
    home.radio.hear(KITCHEN, [130])
    await start(home, delay=60)
    # So that the scan that hears the tag starts at 120.9, and the departure is due 90 + 60
    # seconds later, at 270.9
    await reply(home, 120.5, 0.4)
    await reply(home, 270.5, QUICK, (1.0, BluetoothScanUnsupported("404")))
    await home.until(400)
    assert short_starts(home) == REFUSED_STARTS[:3]
    assert home.changes[-1] == (270.9, "not_home")


@pytest.mark.parametrize(
    ("sharing", "last_home", "away"), [(True, 270.53, 300.56), (False, None, 270.56)]
)
async def test_retry_confirms_home_with_earlier_sighting(
    home: Home, sharing: bool, last_home: float | None, away: float
) -> None:
    """Confirm home once more when a sighting ends while a normal scan would start.

    The scan that hears the tag starts at 180.55, so it counts until 270.55. A retry never
    renews it.
    """
    home.radio.hear(KITCHEN, [190])
    await start(home, sharing=sharing)
    await reply(home, 180.5, 0.05)
    await home.until(275)
    assert home.scanner.tracked[0].last_sighted == pytest.approx(180.55)
    if last_home is not None:
        assert (home.state, confirmed(home)) == ("home", last_home)
    await home.until(400)
    assert home.changes[-1] == (away, "not_home")


@pytest.mark.parametrize(
    ("sharing", "retry", "scan", "away"),
    [
        (False, [], 150.53, 240.56),
        # It ends before the update at 240.5 decides, but only just
        (True, [(0.05, BluetoothScanUnsupported("404"))], 150.58, 270.53),
        # A start, 2 seconds of scanning, and a read that times out after 2 more
        (True, [QUICK, SILENT], 154.56, 270.53),
        # Answered in time for a normal scan, but not for a short one
        (True, [3.0], 153.53, 270.53),
    ],
    ids=["not sharing", "refused", "read fails", "too slow"],
)
async def test_sighting_after_retry_has_its_scans_start(
    home: Home, sharing: bool, retry: list[Reply], scan: float, away: float
) -> None:
    """Date a sighting from the normal scan that heard it, which a retry can put off."""
    home.radio.hear(KITCHEN, [160])
    await start(home, sharing=sharing)
    await reply(home, 150.5, QUICK, *retry)
    await home.until(235)
    assert home.scanner.tracked[0].last_sighted == pytest.approx(scan)
    saved = coordinator_of(home).history.snapshot()["trackers"]
    assert isinstance(saved, dict)
    assert saved["tag"]["sighted"] == pytest.approx(WALL + scan)
    await home.until(400)
    assert home.changes[-1] == (away, "not_home")


@pytest.mark.parametrize(
    ("first", "second", "away"),
    [
        # The normal scan after the first retry starts at 153.53 and hears the tag, so the
        # departure is due 90 + 30 seconds later, while the second retry is over
        ([3.0], [REFUSED], 273.53),
        # Short scans began at 270.53. At 360.5 that's 89.97 seconds ago.
        ([3.0], [QUICK] * 200, 390.5),
        # Here the scan starts at 155.53. The start of the second retry gets no answer until
        # 274.53, so the first scan that counts is that of the update at 300.5.
        ([1.0, SILENT], [SILENT], 390.56),
    ],
    ids=["refused", "accepted", "not answered"],
)
async def test_retry_puts_off_departure(
    home: Home, first: list[Reply], second: list[Reply], away: float
) -> None:
    """Pin how much later away comes when a retry starts coverage over: about 2 minutes."""
    home.radio.hear(KITCHEN, [160])
    await start(home, delay=30)
    await reply(home, 150.5, QUICK, *first)
    await reply(home, 270.5, QUICK, *second)
    await home.until(420)
    assert home.changes[-1] == (away, "not_home")


async def bedroom_on_normal_scans(home: Home) -> None:
    """Start with a bedroom that's too slow for short scans, but not for normal ones."""
    home.radio.delays[BEDROOM, 2] = 3.0
    await start(home)
    await home.until(200)
    assert home.status(BEDROOM)["not_sharing_because"] == "short_scans_not_answered"


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("retry", "away"),
    [
        # When the bedroom has answered the read after 3 seconds, and then the start
        (REFUSED, 273.53),
        # The first short scan was read at 272.59, before this update decided. The next
        # updates run every 30 seconds from 303.5 on.
        (QUICK, 363.56),
    ],
    ids=["refused", "accepted"],
)
async def test_retry_ends_while_update_waits(
    home: Home, retry: Reply, away: float
) -> None:
    """Decide with the coverage a retry leaves when another speaker answers slowly."""
    # In the scan that starts at 180.53
    home.radio.hear(KITCHEN, [190])
    await bedroom_on_normal_scans(home)
    await reply(home, 270.5, 3.0, speaker=BEDROOM)
    home.radio.delays[KITCHEN, 2] = retry
    await home.until(400)
    assert home.changes[-1] == (away, "not_home")


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("sharing", "kitchen", "away"),
    [
        # The bedroom alone decides
        (True, "refuses", 210.5),
        # The kitchen covers from the scan that the update at 180.5 started
        (False, "is back", 270.56),
        # The kitchen's short scans began at 210.53, so the update at 300.5 is just too early
        (True, "is back", 330.5),
        # It counts for 5 minutes from its only answer
        (True, "goes silent", 510.53),
    ],
)
async def test_speaker_back_with_empty_scan(
    home: Home, sharing: bool, kitchen: str, away: float
) -> None:
    """Pin how much later away comes when a speaker that refused normal scans is back.

    The kitchen refuses at 0.5 and 60.5. It's asked again at 180.5, and read at 210.5, when
    away is due as the bedroom heard the tag until 125 seconds.
    """
    home.radio.hear(BEDROOM, range(5, 126, 5))
    home.radio.delays[KITCHEN] = REFUSED
    await home.add_bermuda()
    await home.start({**SHARING, "bluetooth_bermuda": sharing})
    await home.until(180)
    if kitchen != "refuses":
        del home.radio.delays[KITCHEN]
    await home.until(210.6)
    if kitchen == "goes silent":
        home.radio.offline.add(KITCHEN)
    await home.until(600)
    assert [at for at, _ in home.radio.sent(KITCHEN)][:3] == [0.5, 60.5, 180.5]
    assert home.changes[-1] == (away, "not_home")


async def test_normal_start_after_retry_fails(home: Home) -> None:
    """Start coverage over at the next update, without counting another retry."""
    await start(home)
    await reply(home, 150.5, QUICK, REFUSED, BluetoothScanError("refused"))
    await home.until(181)
    assert home.radio.sent(KITCHEN, 150.55) == [(150.56, 30), (180.5, 30)]
    assert home.covers(KITCHEN) is False
    await home.until(1500)
    assert short_starts(home) == REFUSED_STARTS


@pytest.mark.parametrize(
    ("late", "retry"),
    [
        # A retry can take 6 seconds, and a scan may start up to 15 seconds after the last
        # one's end at 150.53
        (8.5, 158.93),
        # No time is left for one, so it comes at the next update
        (9.5, 189.53),
        (14.0, 194.53),
    ],
)
async def test_retry_only_with_room_in_coverage(
    home: Home, late: float, retry: float
) -> None:
    """Leave a retry for later when a late update has to start a normal scan at once."""
    await start(home)
    await home.until(150.4)
    loop = home.hass.loop
    assert isinstance(loop, VirtualTimeLoop)
    loop.stall(late)
    await home.until(170)
    assert home.covers(KITCHEN) is True
    await home.until(2400)
    assert short_starts(home)[1] == retry
    # None was used up meanwhile
    assert len(short_starts(home)) == 5


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(("answer", "covers"), [(2.9, True), (3.5, False)])
async def test_refresh_during_retry(home: Home, answer: float, covers: bool) -> None:
    """Send nothing in between, and use the scan after a retry only while it's recent.

    A refresh during the retry and one during the normal start after it skip the kitchen.
    The bedroom makes the second one slow, which puts off the next update.
    """
    await bedroom_on_normal_scans(home)
    # The start takes a second, and the read times out at 275.53
    await reply(home, 270.5, QUICK, 1.0, SILENT, 3.95)
    await home.until(272)
    await coordinator_of(home).async_refresh()
    await home.until(279.43)
    home.radio.delays[BEDROOM] = 3.95
    refresh = home.hass.async_create_task(coordinator_of(home).async_refresh())
    await home.until(287.4)
    assert refresh.done()
    del home.radio.delays[BEDROOM]
    # The scan is read 41.97 seconds after its start, plus the time for the answer
    await reply(home, 317.5, answer)
    await home.until(322)
    assert home.radio.sent(KITCHEN, 271)[:3] == [
        (273.53, None),
        (275.53, 30),
        (317.5, None),
    ]
    assert home.covers(KITCHEN) is covers


@pytest.mark.parametrize("field", ["ip_address", "auth_token"])
async def test_late_404_to_retry_after_new_address_or_token(
    home: Home, field: str
) -> None:
    """Drop a 404 from the old address or token, but keep the retry counted.

    It sets no pause either. The second retry's, of 180 seconds, would put off the third to
    480.53.
    """
    await start(home)
    await reply(home, 270.5, QUICK, (1.5, BluetoothScanUnsupported("404")))
    await home.until(271)
    start_coverage_over(home, field)
    await reply(home, 330.5, 0.02)
    await home.until(335)
    # The request to the old address may still replace the scan that starts at 300.5
    assert home.radio.sent(KITCHEN, 271) == [
        (300.5, 30),
        (330.5, None),
        (330.52, 30),
    ]
    await home.until(2400)
    assert short_starts(home) == [30.53, 150.53, 270.53, 420.53, 750.53]


async def test_unload_during_retry(home: Home) -> None:
    """Send nothing more once the entry unloads while a retry waits for its answer."""
    await start(home)
    await reply(home, 150.5, QUICK, (1.5, BluetoothScanUnsupported("404")))
    await home.until(151)
    assert await home.hass.config_entries.async_unload(home.entry.entry_id)
    await home.until(400)
    assert home.radio.sent(KITCHEN, 150.52) == [(150.53, 2)]


async def test_id_in_use_at_a_retry(home: Home) -> None:
    """Show why a retry can't begin, not the 404 before it, and don't count it."""
    await start(home)
    other = Proxy(scanner_id(KITCHEN), "other", None, False)
    unregister = bluetooth.async_register_scanner(home.hass, other)
    await home.until(200)
    assert short_starts(home) == [FIRST]
    assert home.status(KITCHEN)["not_sharing_because"] == "id_in_use"
    unregister()
    await home.until(2400)
    assert len(short_starts(home)) == 5
    assert home.status(KITCHEN)["not_sharing_because"] == "short_scans_not_supported"


@pytest.mark.usefixtures("two_speakers")
async def test_all_return_despite_retries(home: Home) -> None:
    """Return all speakers when one can't cover, though another one only refuses.

    With 0.3 seconds for each answer, the bedroom listens for 69 of 90 seconds.
    """
    home.radio.delays[BEDROOM] = 0.3
    await start(home)
    await home.until(390)
    assert home.status(BEDROOM)["short_scans"] is True
    await home.until(396)
    for speaker in (KITCHEN, BEDROOM):
        assert home.status(speaker)["not_sharing_because"] == "away_not_confirmed"
    await home.until(1500)
    assert home.state == "not_home"
    # The last two retries never come
    assert short_starts(home) == REFUSED_STARTS[:3]


@pytest.mark.parametrize(
    ("answers", "after", "again"),
    [
        # The start after the read at 180.5 is refused at 180.56
        ([(180.5, [QUICK, REFUSED])], 180.6, 300.5),
        # Refused at 181.03, once the 90 seconds are over, so the next updates come a second
        # later
        ([(180.5, [QUICK, (0.5, REFUSED[1])])], 181.1, 271.5),
        # The results come at 181.5, but the scan covers no more than until 180.53. The start
        # after them is refused at 181.53.
        ([(180.5, [1.0, REFUSED])], 181.6, 301.5),
        # The read at 210.5 is refused, or it fails and the one at 240.5 is refused
        ([(210.5, [REFUSED])], 210.6, 330.5),
        ([(210.5, [BluetoothScanError("refused")]), (240.5, [REFUSED])], 240.6, 360.5),
        # The read at 210.5 completes the window, and the start after it is refused at 210.56.
        # So the pause is 30 seconds.
        ([(210.5, [QUICK, REFUSED])], 210.6, 270.5),
    ],
    ids=[
        "start at once",
        "start",
        "late results",
        "read",
        "read after an error",
        "fourth scan",
    ],
)
async def test_normal_window_needs_finished_scans(
    home: Home, answers: list[tuple[float, list[Reply]]], after: float, again: float
) -> None:
    """Forget an earlier 404 only once the normal scans that were read fill the window.

    An error at 90.6 lets coverage start over then, so the window lasts until 180.6. The
    read at 180.5 falls just short of that. The first 404 still counts then, so the pause is
    90 seconds.
    """
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await reply(home, 90.5, (0.1, BluetoothScanError("refused")))
    for at, replies in answers:
        await reply(home, at, *replies)
    await home.until(after)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True
    await home.until(400)
    assert home.radio.sent(KITCHEN, after)[0] == (again, 30)


@pytest.mark.parametrize("change", CHANGES)
async def test_normal_window_full_before_coverage_starts_over(
    home: Home, change: str
) -> None:
    """Forget an earlier 404 once a read fills the window, though coverage then is lost."""
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    # As above, the read at 210.5 fills the window
    await reply(home, 90.5, (0.45, BluetoothScanError("refused")))
    await home.until(215)
    start_coverage_over(home, change)
    home.radio.script[KITCHEN] = [REFUSED]
    # Refused at 240.53, with a pause of 30 seconds. The second one would be 90.
    await home.until(400)
    assert home.radio.sent(KITCHEN, 215)[:2] == [(240.5, 30), (300.5, 30)]


async def test_normal_window_full_as_sharing_starts(home: Home) -> None:
    """Forget an earlier 404 at the read that fills the window and starts short scans.

    Coverage starts over with those.
    """
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start()
    # Its scans run from 60.5 on, and Bermuda loads before the read at 150.5
    await home.until(140)
    await home.add_bermuda()
    # The first short scan and the normal one after it are refused, at 150.59
    await reply(home, 150.5, QUICK, REFUSED, REFUSED)
    await home.until(400)
    # A pause of 30 seconds. The second one would be 90.
    assert home.radio.sent(KITCHEN, 150.5)[:4] == [
        (150.5, None),
        (150.53, 2),
        (150.56, 30),
        (210.5, 30),
    ]


@pytest.mark.usefixtures("two_speakers")
async def test_decisions_keep_limit(home: Home) -> None:
    """Stop after four retries that each worked for two scans, whatever else decides.

    A decision between two updates also counts a scan that wasn't read yet. The updates are
    34 seconds apart, as the bedroom doesn't answer, so a decision can come in between.
    """
    # Two scans work, and the results of the third are refused
    home.radio.script[KITCHEN] = [QUICK, QUICK, QUICK, QUICK, QUICK, REFUSED] * 20
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await home.until(31)
    home.radio.offline.add(BEDROOM)
    covered = 0
    for now in range(32, 2400):
        await home.until(now)
        covered += home.covers(KITCHEN) is True
        coordinator_of(home).graph_changed()
    assert covered
    # Three scans in each of five attempts
    assert len([at for at, what in home.radio.sent(KITCHEN) if what == 30]) == 15
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True


async def test_extra_updates_keep_limit(home: Home) -> None:
    """Stop after four retries that each worked for three scans of only 29 seconds."""
    # After the first refusal, the results of every fourth scan are refused
    home.radio.script[KITCHEN] = [REFUSED, *([QUICK] * 7 + [REFUSED]) * 20]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    coordinator_of(home).update_interval = timedelta(seconds=29)
    await home.until(3000)
    # One scan refused at once, and four in each of four retries
    assert len([at for at, what in home.radio.sent(KITCHEN) if what == 30]) == 17
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True


async def test_partial_recoveries_keep_limit(home: Home) -> None:
    """Stop after four retries that each worked for just under 90 seconds.

    In each, a late error lets coverage start over 0.45 seconds after an update. Three scans
    follow, and the next start is refused right after the last of them was read.
    """
    late = (0.45, BluetoothScanError("refused"))
    attempt: list[Reply] = [QUICK, late, *[QUICK] * 6, REFUSED]
    home.radio.script[KITCHEN] = [REFUSED, *attempt * 30]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    await home.until(3600)
    # One scan refused at once, and five starts in each of four retries
    starts = [at for at, what in home.radio.sent(KITCHEN) if what == 30]
    assert (len(starts), starts[-1]) == (21, 1200.53)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True


async def test_normal_window_full_before_failed_read(home: Home) -> None:
    """Forget an earlier 404 once a read fills the window, though the next one fails."""
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    # As above, the read at 210.5 fills the window
    await reply(home, 90.5, (0.45, BluetoothScanError("refused")))
    await reply(home, 240.5, BluetoothScanError("refused"), REFUSED)
    await home.until(400)
    # Refused at 240.53, with a pause of 30 seconds. The second one would be 90.
    assert home.radio.sent(KITCHEN, 240)[:3] == [
        (240.5, None),
        (240.5, 30),
        (300.5, 30),
    ]


async def test_normal_window_full_before_results_expire(home: Home) -> None:
    """Forget an earlier 404 once a read fills the window, though its results expire."""
    home.radio.script[KITCHEN] = [REFUSED]
    await home.start({**SHARING, "bluetooth_bermuda": False})
    # As above, the read at 210.5 fills the window
    await reply(home, 90.5, (0.45, BluetoothScanError("refused")))
    # That update is the last one for five minutes, and its results count until 510.53
    await home.until(210)
    coordinator_of(home).update_interval = None
    await home.until(515)
    home.radio.script[KITCHEN] = [REFUSED]
    await update_now(home, more=True)
    await home.until(700)
    # Refused at 515.03, with a pause of 30 seconds. The second one would be 90.
    assert home.radio.sent(KITCHEN, 211)[:2] == [(515, None), (545.5, 30)]


async def test_no_retries_by_themselves_with_polling_off(home: Home) -> None:
    """Ask a speaker that refused at setup again only when the user refreshes."""
    home.hass.config_entries.async_update_entry(home.entry, pref_disable_polling=True)
    home.radio.delays[KITCHEN] = REFUSED
    await home.add_bermuda()
    await home.start()
    home.radio.delays.clear()
    # The pause of 30 seconds isn't over yet
    await home.until(20)
    await coordinator_of(home).async_refresh()
    await home.until(3600)
    assert home.radio.sent(KITCHEN) == [(0.5, 30)]
    for now in range(3600, 3750, 30):
        await home.until(now)
        await coordinator_of(home).async_refresh()
    assert home.radio.sent(KITCHEN, 1)[:2] == [(3600, 30), (3630, None)]
    assert short_starts(home) == []
    assert home.status(KITCHEN)["not_sharing_because"] == "polling_off"
