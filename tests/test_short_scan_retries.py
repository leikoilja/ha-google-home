"""Tests for trying short scans again after a speaker answered one with 404.

They run in simulated time; see speaker_home.py. The updates run every 30 seconds at half
past the second. Most tests use a speaker that refuses its first short scan at 30.53.
Its first normal scan after that doesn't count, so it covers from the one that the update
at 60.5 starts, and the retries follow once that has lasted 90 seconds and the pauses of
30, 90, 180 and 300 seconds are over.
"""

from itertools import pairwise

import pytest

from custom_components.google_home.bluetooth import (
    BluetoothScanError,
    BluetoothScanUnsupported,
)

# ruff sorts homeassistant as first-party, pylint as third-party
# pylint: disable=wrong-import-order
# The home fixture is imported for pytest, which finds it here by its name
# pylint: disable-next=unused-import
from .speaker_home import (
    BEDROOM,
    CHANGES,
    KITCHEN,
    QUICK,
    REFUSED,
    SHORT,
    SILENT,
    WALL,
    Home,
    Reply,
    confirmed,
    coordinator_of,
    fixture_home,  # noqa: F401
    reply,
    start_coverage_over,
    tag,
    update_now,
)
from .virtual_time import VirtualTimeLoop

# pylint: enable=wrong-import-order

pytestmark = pytest.mark.virtual_time

# When the first short scan and the retries start if the speaker refuses all of them
FIRST, *RETRIES = REFUSED_STARTS = [30.53, 150.53, 270.53, 480.53, 810.53]


def short_starts(home: Home, since: float = 0.0) -> list[float]:
    """Return when the kitchen was asked to start short scans."""
    return [at for at, what in home.radio.sent(KITCHEN, since) if what == SHORT]


async def start(home: Home, *, room: bool = True, delay: int = 0) -> None:
    """Start a home whose kitchen refuses every short scan, and run it until 61 seconds.

    The tag may have no room sensor, or an additional departure delay.
    """
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    home.hass.config_entries.async_add_subentry(home.entry, tag(delay, room=room))
    await home.start()
    # A little quicker than later reads, so that the update at 150.5 surely comes 90
    # seconds after the scan starts at 60.52
    await reply(home, 60.5, 0.02)
    await home.until(61)


async def test_every_short_scan_refused(home: Home) -> None:
    """Try four more times, then keep the normal scans, which work all the time."""
    await start(home)
    await home.until(2400)

    assert short_starts(home) == REFUSED_STARTS
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is False
    assert home.covers(KITCHEN) is True
    assert home.status(KITCHEN)["not_running_because"] == "short_scans_not_supported"


async def test_short_and_normal_scan_refused(home: Home) -> None:
    """Recover both kinds of scan when a speaker refuses the normal one as well."""
    await home.start()
    await reply(home, 30.5, QUICK, REFUSED, REFUSED)
    # The 404 to the normal scan came at 30.59, so its pause isn't over at 60.5
    await home.until(60.55)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is True
    await home.until(125)
    assert home.scanner.diagnostics()[KITCHEN]["unsupported"] is False
    await home.until(185)
    assert home.radio.sent(KITCHEN, 30.52)[:4] == [
        (30.53, SHORT),
        (30.56, 30),
        (90.5, 30),
        (120.5, None),
    ]
    assert home.status(KITCHEN)["running"] is True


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

    assert short_starts(home) == [30.53, 150.53, 270.53, 480.53, 485.59, 810.53]
    sent = home.radio.sent(KITCHEN)
    after = [
        following
        for (_, what), following in pairwise(sent)
        if following[1] == 30 and what != 30 and following[0] % 30 > 0.6
    ]
    assert after == [(154.53, 30), (277.56, 30), (485.62, 30), (813.53, 30)]


@pytest.mark.usefixtures("two_speakers")
async def test_short_scans_that_fail_after_one_success(home: Home) -> None:
    """Give up after four retries that each worked once, and leave the other speaker alone."""
    home.hass.config_entries.async_add_subentry(home.entry, tag())
    await home.start()
    for now in range(1, 1500):
        await home.until(now)
        # The first scan is over within 5.1 seconds, and then the next one is refused
        short = home.status(KITCHEN)["running"]
        home.radio.delays[KITCHEN, SHORT] = REFUSED if short else QUICK
        if now > 130:
            assert home.covers(BEDROOM) is True
            assert home.status(BEDROOM)["running"] is True

    # Two in each of five attempts
    assert len(short_starts(home)) == 10
    assert home.status(KITCHEN)["not_running_because"] == "short_scans_not_supported"
    bedroom = [at for at, what in home.radio.sent(BEDROOM, 31) if what == SHORT]
    assert max(b - a for a, b in pairwise(bedroom)) < 5.1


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
    home.radio.delays[KITCHEN, SHORT] = QUICK
    if errors:
        await home.until(165)
        home.radio.delays[KITCHEN, SHORT] = BluetoothScanError("refused")
        await home.until(165 + errors)
        home.radio.delays[KITCHEN, SHORT] = QUICK
    await home.until(refused)
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(2400)
    assert len(short_starts(home, refused)) == starts


async def fill_window_between_reads(home: Home, retry: float, *, late: bool) -> None:
    """Let a retry work until its window is full, 90 seconds after it starts.

    That's between two reads. The update due 0.03 seconds before confirms away with the full
    window only if it runs late.
    """
    await home.until(retry - 0.1)
    home.radio.delays[KITCHEN, SHORT] = QUICK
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
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(2600)
    assert len(short_starts(home, retry + 90.2)) == 4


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
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert short_starts(home, RETRIES[3] + 90.2) == [
        960.53,
        1080.53,
        1200.53,
        1410.53,
        1740.53,
    ]


async def test_window_full_before_failed_scans(home: Home) -> None:
    """Forget earlier 404s once the window was full, even if it isn't at the next read."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    # The window is full at 900.53. The last read before that is at 896.52, and the next scan
    # already fails to start.
    await home.until(896.53)
    home.radio.delays[KITCHEN, SHORT] = BluetoothScanError("refused")
    await home.until(920)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    # The first scan that works is read at 925.58
    await home.until(926)
    # Scans work again, but for less than 75 of the last 90 seconds
    assert home.status(KITCHEN)["running"] is True
    assert home.covers(KITCHEN) is False
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 926)) == 5


async def test_window_full_at_last_read(home: Home) -> None:
    """Forget earlier 404s if the last read fills the window, as no other may follow."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    # Too many scans fail for the window that ends at 900.53
    await home.until(820)
    home.radio.delays[KITCHEN, SHORT] = BluetoothScanError("refused")
    await home.until(840)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    await home.until(917.5)
    assert home.covers(KITCHEN) is False
    # The read at 917.52 fills a later one with the 15th scan since 841.65, and the next read
    # is about 5 seconds away. The new address ends the short scans before that, without a
    # normal scan by their loop.
    await home.until(917.6)
    assert home.covers(KITCHEN) is True
    start_coverage_over(home, "ip_address")
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 917.6)) == 5


async def test_window_full_as_updates_stop(home: Home) -> None:
    """Forget earlier 404s if the window fills right before the short scans expire."""
    await start(home)
    await home.until(RETRIES[3] - 0.1)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    # The last update is at 856, so the scans expire at 901. The window is full at 900.53,
    # and the last read before that is at 896.52.
    await home.until(856)
    await update_now(home, more=False)
    await home.until(910)
    assert home.status(KITCHEN)["running"] is False
    assert home.radio.sent(KITCHEN)[-1] == (896.55, SHORT)
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await update_now(home, more=True)
    await home.until(2700)
    # The first refusal and four retries
    assert len(short_starts(home, 910)) == 5


async def test_update_after_full_window_keeps_new_404(home: Home) -> None:
    """Count a 404 after a full window, also if an update runs right after it."""
    await start(home)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    # The 404 comes shortly before the update at 270.5, and the answer to the normal scan's
    # request after it. For that, the read at 266.88 is slow.
    await home.until(266)
    home.radio.script[KITCHEN] = [1.9, REFUSED]
    home.radio.delays[KITCHEN, 30] = 3.5
    await home.until(270.4)
    assert home.radio.sent(KITCHEN)[-1][1] == 30
    await home.until(280)
    home.radio.delays[KITCHEN, 30] = QUICK
    refused = home.radio.sent(KITCHEN)[-1][0]
    assert 268.5 < refused < 270.5
    await home.until(500)
    # The pause is over long before, but the normal scans have to cover first
    assert short_starts(home, 280)[0] >= refused + 90


async def test_both_scans_refused_after_full_window(home: Home) -> None:
    """Count the 404 to a short scan, also if the normal scan after it is refused."""
    await start(home)
    home.radio.delays[KITCHEN, SHORT] = QUICK
    await home.until(260)
    home.radio.script[KITCHEN] = [REFUSED, REFUSED]
    await home.until(400)
    # Normal scans start again at 300.5, so the retry has to wait until they cover
    assert short_starts(home, 265)[0] == 390.53


async def test_short_scans_reset_count_of_normal_ones(home: Home) -> None:
    """Forget earlier 404s to normal scans too once short scans covered the window."""
    home.radio.delays[KITCHEN] = REFUSED
    await home.start()
    # Refused at 0.5 and 60.5, it starts a scan at 180.5 and short ones from 210.53 on
    await home.until(61)
    home.radio.delays.clear()
    await home.until(400)
    assert home.status(KITCHEN)["running"] is True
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
    # The read of the second short scan is refused, so the normal scan that starts at 160.65
    # counts
    await reply(home, 150.5, QUICK, QUICK, QUICK, QUICK, REFUSED)
    await home.until(162)
    assert home.radio.sent(KITCHEN, 160) == [(160.62, None), (160.65, 30)]
    assert home.covers(KITCHEN) is False
    await home.until(241)
    assert home.covers(KITCHEN) is False
    await home.until(271)
    assert home.covers(KITCHEN) is True


async def test_scan_that_may_be_replaced_allows_no_retry(home: Home) -> None:
    """Use what a normal scan heard after an unanswered short start, but not as coverage."""
    home.radio.hear(KITCHEN, [70])
    await home.start()
    # A short scan starts every 5.06 seconds. The one at 55.83 isn't answered, and the next,
    # 3 seconds later, is refused. The normal start is still under way at 60.5, so the
    # update at 90.5 reads the scan, when the pause of 30 seconds is over.
    await home.until(55)
    home.radio.delays[KITCHEN, SHORT] = SILENT
    home.radio.delays[KITCHEN, 30] = 1.7
    await home.until(57)
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.until(61)
    del home.radio.delays[KITCHEN, 30]
    assert home.radio.sent(KITCHEN, 58) == [(58.83, SHORT), (58.86, 30)]
    await reply(home, 90.5, 0.02)
    await home.until(91)
    assert home.state == "home"
    await home.until(400)
    # 90 seconds after the scan that started at 90.52, then 120 seconds later
    assert short_starts(home, 60) == [180.53, 300.53]


@pytest.mark.parametrize(("room", "away"), [(True, 150.53), (False, 150.56)])
async def test_refused_retry_keeps_coverage(
    home: Home, room: bool, away: float
) -> None:
    """Confirm away at the update that starts a retry, as without one.

    That update doesn't wait for the retry, but it would for a normal scan to start.
    """
    # In the scan that starts at 60.52
    home.radio.hear(KITCHEN, [70])
    await start(home, room=room)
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
    ("room", "last_home", "away"), [(True, 270.53, 300.56), (False, None, 270.56)]
)
async def test_retry_confirms_home_with_earlier_sighting(
    home: Home, room: bool, last_home: float | None, away: float
) -> None:
    """Confirm home once more when a sighting ends while a normal scan would start.

    The scan that hears the tag starts at 180.55, so it counts until 270.55. A retry never
    renews it.
    """
    home.radio.hear(KITCHEN, [190])
    await start(home, room=room)
    await reply(home, 180.5, 0.05)
    await home.until(275)
    assert home.scanner.tracked[0].last_sighted == pytest.approx(180.55)
    if last_home is not None:
        assert (home.state, confirmed(home)) == ("home", last_home)
    await home.until(400)
    assert home.changes[-1] == (away, "not_home")


@pytest.mark.parametrize(
    ("room", "retry", "scan", "away"),
    [
        (False, [], 150.53, 240.56),
        # It ends before the update at 240.5 decides, but only just
        (True, [(0.05, BluetoothScanUnsupported("404"))], 150.58, 270.53),
        # A start, 5 seconds of scanning, and a read that times out after 2 more
        (True, [QUICK, SILENT], 157.56, 270.53),
        # Answered in time for a normal scan, but not for a short one
        (True, [3.0], 153.53, 270.53),
    ],
    ids=["no room sensor", "refused", "read fails", "too slow"],
)
async def test_sighting_after_retry_has_its_scans_start(
    home: Home, room: bool, retry: list[Reply], scan: float, away: float
) -> None:
    """Date a sighting from the normal scan that heard it, which a retry can put off."""
    home.radio.hear(KITCHEN, [160])
    await start(home, room=room)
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
        # The scan starts at 157.56, so the departure is due at 277.56. The first short scan
        # was read at 275.59. They began at 270.53, 89.97 seconds before the update at 360.5.
        ([QUICK, SILENT], [QUICK] * 200, 390.5),
        # Here the scan starts at 158.53. The start of the second retry gets no answer until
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
    home.radio.delays[BEDROOM, SHORT] = 3.0
    await start(home)
    await home.until(200)
    assert home.status(BEDROOM)["not_running_because"] == "short_scans_not_answered"


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("retry", "away"),
    [
        # When the bedroom has answered the read and the start after 3 seconds each
        (REFUSED, 276.5),
        # The first short scan was read at 275.59, before this update decided. The next
        # updates run every 30 seconds from 306.5 on.
        (QUICK, 366.56),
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
    await reply(home, 270.5, 3.0, 3.0, speaker=BEDROOM)
    home.radio.delays[KITCHEN, SHORT] = retry
    await home.until(400)
    assert home.changes[-1] == (away, "not_home")


@pytest.mark.usefixtures("two_speakers")
@pytest.mark.parametrize(
    ("room", "kitchen", "away"),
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
    home: Home, room: bool, kitchen: str, away: float
) -> None:
    """Pin how much later away comes when a speaker that refused normal scans is back.

    The kitchen refuses at 0.5 and 60.5. It's asked again at 180.5, and read at 210.5, when
    away is due as the bedroom heard the tag until 125 seconds.
    """
    home.radio.hear(BEDROOM, range(5, 126, 5))
    home.radio.delays[KITCHEN] = REFUSED
    await home.start(room=room)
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
    ("late", "answers", "retry"),
    [
        # A retry can take 9 seconds, and a scan may start up to 15 seconds after the last
        # one's end at 150.53. This one takes 1.9 + 5 + 2, so the next scan starts at 165.33.
        (6.0, [QUICK, 1.9, SILENT], 156.43),
        # No time is left for one, so it comes at the next update
        (6.5, [], 186.53),
        (14.0, [], 194.53),
    ],
)
async def test_retry_only_with_room_in_coverage(
    home: Home, late: float, answers: list[Reply], retry: float
) -> None:
    """Leave a retry for later when a late update has to start a normal scan at once."""
    await start(home)
    await home.until(150.4)
    home.radio.script[KITCHEN] = answers
    loop = home.hass.loop
    assert isinstance(loop, VirtualTimeLoop)
    loop.stall(late)
    # Also once the update after that has read the next scan
    for now in (170, 190, 200):
        await home.until(now)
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
    # The start takes a second, and the read times out at 278.53
    await reply(home, 270.5, QUICK, 1.0, SILENT, 3.95)
    await home.until(272)
    await coordinator_of(home).async_refresh()
    await home.until(282.43)
    home.radio.delays[BEDROOM] = 3.95
    refresh = home.hass.async_create_task(coordinator_of(home).async_refresh())
    await home.until(290.4)
    assert refresh.done()
    del home.radio.delays[BEDROOM]
    # The scan is read 41.97 seconds after its start, plus the time for the answer
    await reply(home, 320.5, answer)
    await home.until(325)
    assert home.radio.sent(KITCHEN, 271)[:3] == [
        (276.53, None),
        (278.53, 30),
        (320.5, None),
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
    assert home.radio.sent(KITCHEN, 150.52) == [(150.53, SHORT)]


@pytest.mark.usefixtures("two_speakers")
async def test_all_return_despite_retries(home: Home) -> None:
    """Return all speakers when one can't cover, though another one only refuses.

    With 0.6 seconds for each answer, the bedroom listens for at most 73.2 of 90 seconds.
    """
    await start(home)
    home.radio.delays[BEDROOM] = 0.6
    # The first update ended at 0.53 with nothing that blocked away. The one at 360.5 ends
    # just over 6 minutes later.
    await home.until(360)
    assert home.status(BEDROOM)["running"] is True
    await home.until(368)
    for speaker in (KITCHEN, BEDROOM):
        assert home.status(speaker)["not_running_because"] == "away_not_confirmed"
    await home.until(1500)
    assert home.state == "not_home"
    # The last two retries never come
    assert short_starts(home) == REFUSED_STARTS[:3]


async def test_normal_window_full_as_retry_starts(home: Home) -> None:
    """Forget an earlier 404 to a normal scan at the read that fills the window.

    The same read starts a retry of short scans.
    """
    home.radio.script[KITCHEN] = [REFUSED]
    # Its first short scan is refused at 90.56. The normal scans count from 120.52 on.
    home.radio.delays[KITCHEN, SHORT] = REFUSED
    await home.start()
    await reply(home, 120.5, 0.02)
    # The retry and the normal scan after it are refused, at 210.59
    await reply(home, 210.5, QUICK, REFUSED, REFUSED)
    await home.until(400)
    # A pause of 30 seconds. The second one would be 90.
    assert home.radio.sent(KITCHEN, 210.5)[:4] == [
        (210.5, None),
        (210.53, SHORT),
        (210.56, 30),
        (270.5, 30),
    ]
