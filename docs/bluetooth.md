# Bluetooth tracking

Your Google speakers can tell Home Assistant whether your phone, or another Bluetooth device, is home. The speakers scan for nearby Bluetooth devices, and each device you track gets a tracker entity that shows `home` or `not_home`.

Bluetooth tracking is off until you turn it on. While it's off, the integration sends no Bluetooth requests to your speakers.

Each tracker also shows [which speakers hear the device, and how strongly](#see-which-speakers-hear-a-device). For a device you choose, an experimental sensor can [guess the room it's in](#show-which-room-a-device-is-in). Bluetooth signal strength changes a lot even when a phone doesn't move, so don't rely on the room.

## Turn on Bluetooth tracking

1. Go to **Settings** > **Devices & services** > **Google Home** and select **Configure**.
2. Under **Bluetooth**, turn on **Bluetooth tracking** and select **Submit**.
3. Back on the **Google Home** page, select **Track a Bluetooth device** for each device you want to track. See [Add a device to track](#add-a-device-to-track).

The speakers start scanning once you've added the first device, and stop when you remove the last one.

If you turn Bluetooth tracking off again, the devices you added stay, and their trackers show `unavailable` until you turn it back on. To stop tracking a device for good, delete it as described in [Add a device to track](#add-a-device-to-track).

## Add a device to track

Give the device a name, such as _Alex's phone_, and under **IRK or MAC address** enter one of these. The integration tells them apart by their format:

- **IRK** (Identity Resolving Key): use this for phones. Phones change their Bluetooth address from time to time, and the IRK lets the integration recognize every address the phone uses. To find the IRK of your phone, follow [Getting your Identity Resolving Key](https://www.home-assistant.io/integrations/private_ble_device/#getting-your-identity-resolving-key-irk) in the Private BLE Device documentation. You can paste it as 32 hex digits or in base64, as you find it there.
- **MAC address**: use this for devices whose address never changes, such as some watches, tags and headphones, in the form `AA:BB:CC:DD:EE:FF` or `AA-BB-CC-DD-EE-FF`. A phone's MAC address stops matching once the phone changes it.

If the phone is already in Home Assistant's [Private BLE Device](https://www.home-assistant.io/integrations/private_ble_device/) integration, you can select it under **Phone from Private BLE Device** instead of entering its IRK. The form then hides **IRK or MAC address**; clear your choice to see it again. Ask the phone's owner first. The IRK is copied once, so Google Home goes on tracking the phone even if you disable or delete it in Private BLE Device. To stop, delete it from Google Home too.

The form shows this choice only while Private BLE Device has a phone to select. It leaves out phones that are disabled there and phones that you already track here. If several phones have the same name, it adds the name that Private BLE Device gave them at first, which contains the first six digits of the IRK. If a phone is missing because its name still isn't unique, or contains an IRK, rename its device in Private BLE Device, or enter its IRK. You don't need Private BLE Device to track a phone by IRK.

The tracker is named after the device, such as `device_tracker.alex_s_phone`. Home Assistant lists it under **Diagnostic** on the device's page, as it does for its own Bluetooth trackers.

Once you track a device, the **Google Home** page lists each tracked device on its own, and your speakers and displays under **Devices that don't belong to a sub-entry**. That's how Home Assistant shows every integration with sub-entries: your speakers and displays are still there.

To stop tracking a device, delete it: open it on the **Google Home** page, open the **⋮** menu and select **Delete**. Deleting it from its device page does the same.

To rename a tracked device, open its device page, select the pencil icon (**Edit settings**), change **Name** and select **Update**. The tracker takes the new name straight away and keeps its entity ID. The **Google Home** page still lists the device under the name you first gave it: to change that too, open its **⋮** menu there and select **Rename**. To change its IRK or MAC address, delete it and add it again.

## Change departure timing

If a device briefly shows away while it is still home, you can add a departure delay for that tracker:

1. Open **Settings** > **Devices & services** > **Google Home**.
2. Select the cog (**Reconfigure**) next to the tracked Bluetooth device.
3. Under **Additional departure delay**, select one of the radio buttons: **0 seconds (normal timing)**, **30 seconds**, **60 seconds**, **90 seconds** or **120 seconds**, then select **Submit**. You can also set it when adding a device.

The default, **0 seconds (normal timing)**, adds no delay. A longer delay can suppress brief away transitions, but also slows detection of a real departure. It applies only to this tracker and doesn't delay arrival. Your tracker and its links to people stay in place, and you do not need to enter its IRK or MAC address again.

The delay extends the normal 90-second presence window, measured from the start of the last scan that heard the device. For example, 60 seconds makes the departure threshold 150 seconds from that scan start. While a device has a room sensor, [several short scans count as one](#what-changes-for-your-trackers) here. The tracker still shows away only once the speakers can confirm `not_home`, as described in [How the tracker works](#how-the-tracker-works). If they can't until after the threshold, it may show away as soon as they can, without waiting another full delay.

Changes apply without reloading the integration or restarting the absence clock. Increasing the delay does not turn an already-away tracker home. Waiting does not refresh the last confirmed state: if scans cannot confirm absence, the tracker can still become unavailable. A delay does not fix missed Bluetooth advertisements or guarantee that every short away transition will disappear.

## How the tracker works

About every 30 seconds, whatever the [update interval](configuration.md#change-the-update-interval), each speaker reports what it heard since the last check and starts a new scan. Bluetooth devices that are weaker than -80 dBm are ignored, so a phone heard faintly from outside doesn't count. While a device has a [room sensor](#show-which-room-a-device-is-in), speakers scan in another way, and may pause briefly: what this page says about scanning without a break then means [listening for long enough](#what-changes-for-your-trackers).

A speaker is _active_ if it has returned usable scan results in the last 5 minutes, counting results from before a restart or reload, and you haven't excluded or disabled it since. Only active speakers can confirm that a device is away. [Tracker is unavailable](#tracker-is-unavailable) explains this and the other ways a speaker stops being active.

| State         | When                                                                                                                                        |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `home`        | A speaker heard the device in the last 90 seconds. It also stays `home` while an [additional departure delay](#change-departure-timing) runs, and while the speakers can't confirm `not_home`, for up to 5 minutes from the last confirmation. |
| `not_home`    | At least one speaker is active, every active speaker has scanned without a break for the last 90 seconds, and none heard the device. When leaving `home`, any additional departure delay must also have elapsed. |
| `unknown`     | There is no recent saved confirmation and the speakers haven't confirmed `home` or `not_home` yet. Fresh scans normally take about 30 to 90 seconds. If it takes longer, see [Tracker doesn't show `home` or stays `unknown`](#tracker-doesnt-show-home-or-stays-unknown). |
| `unavailable` | The tracker showed `home` or `not_home`, but the speakers haven't confirmed either for 5 minutes, for example because a speaker stopped answering and no other speaker scans without a break. If another speaker does, the tracker shows `home` whenever a speaker hears the device, and otherwise normally shows `not_home` once the silent speaker stops being active. See [Tracker is unavailable](#tracker-is-unavailable). Also while Bluetooth tracking is off. |

With no additional departure delay, in the best case a phone shows `home` within about a minute of arriving, and `not_home` about 60 to 90 seconds after it leaves.

After a successful Home Assistant restart or integration reload, a tracker can start with its recently confirmed `home` or `not_home` state. It keeps only the unused part of the original five minutes since confirmation: restarting repeatedly never makes that confirmation newer. Without a usable saved confirmation, including on first installation or after a long shutdown, it starts `unknown`.

A normal startup can publish the saved state first. An explicit integration reload, a late setup or a failed setup can still show `unavailable` while Home Assistant removes or waits for the entity. Once the entity is back, a usable saved state lets it show the saved `home` or `not_home` instead of `unknown`, but it can't hide those Home Assistant availability transitions. The speakers must rebuild live scan coverage after every restart/reload, and a new sighting can show `home` immediately.

Turning tracking, polling or the integration off invalidates saved tracker state when the integration observes that change. Re-enabling starts fresh. Renaming a tracker keeps its saved state; deleting and re-adding it does not.

While [polling is turned off](configuration.md#turn-off-polling) in the integration's system options, the speakers don't scan on their own, and [Refresh devices](actions.md#refresh-devices) doesn't make them scan, so trackers usually stay `unknown`.

## See which speakers hear a device

Each tracker has a `speakers` attribute. It lists the speakers that hear the device, by their names in the Google Home app, with the signal strength of each in dBm. Values closer to 0 are stronger, and the strongest speaker comes first:

```yaml
speakers:
  Speaker A: -58
  Speaker B: -74
```

You can see it in [**Settings** > **Tools** > **States**](https://my.home-assistant.io/redirect/tools_states/), or use it in templates, such as `{{ state_attr('device_tracker.example_device', 'speakers') }}`.

Each value is the median of what that speaker heard over 5 minutes. A speaker is listed only if it heard the device in at least two scans in that time, at -80 dBm or stronger: the same readings that count for `home`. The attribute updates every 5 minutes.

The attribute is empty (`{}`):

- While the device is away.
- For the first 5 minutes after the tracker changes to `home`, including after Home Assistant starts.
- After 5 minutes in which no speaker heard the device in two scans, even if the tracker still shows `home`.

Treat the values as a rough guide. In testing, one speaker's readings varied by about 20 dB with a phone lying still. The median smooths this out, but the strongest speaker isn't necessarily the nearest, so don't rely on the attribute to tell which room you're in. It's useful for checking how well your speakers cover the places where you keep the device: a device that only one speaker hears, at close to -80 dBm, can show `not_home` when its signal stays below that for about 90 seconds with no additional departure delay.

Home Assistant doesn't keep the attribute's values in its history, so only the current value is available.

## Show which room a device is in

!!! warning "Experimental"

    The room is a guess. It can be wrong, out of date or missing.

Each phone or tag you track can get a **Room** sensor. It shows the area of the speaker that hears the device best, or `unknown`. It's useful for finding a device that lies still, such as keys with a tag. Don't use it for lights that follow someone, or for anything about safety.

- **A speaker behind a wall can hear the device best.** The sensor then shows the wrong room for as long as the device lies there.
- **It can't show a room without a working speaker,** or notice someone who only passes through.
- **It's usually about a minute behind.** In simulations, the room usually changed 40 to 60 seconds after the device moved.
- **It can change to a wrong room while the device lies still.** A speaker can report an old signal strength again and again, so a repeated value counts only once. If the nearest speaker really hears the device at exactly the same strength for more than a minute, it stops counting, and another room can show.
- **A device that rarely sends Bluetooth signals,** such as some watches or a phone that's asleep, often shows a wrong room or `unknown`.

### Before you turn it on

- **Ask the phone's owner.** Everyone who can sign in to your Home Assistant can see the room.
- **Home Assistant records the room in its history,** for 10 days by default. If you don't want that, [exclude the sensor](https://www.home-assistant.io/integrations/recorder/#configure-filter) and restart Home Assistant before you turn it on. Its entity ID is normally `sensor.`, the area of the phone or tag if you've set one, its name and the word for _room_, such as `sensor.alex_s_phone_room`. That word is translated in some languages and English in others, see [Entity names in other languages](entities.md#entity-names-in-other-languages). Check the ID once the sensor is there. If it's different, correct the filter and restart again.
- **It affects all your Bluetooth trackers,** not only this device's. See [What changes for your trackers](#what-changes-for-your-trackers).

### Turn on the room sensor

1. Set an area on the device page of each speaker. A speaker without an area is compared with the others too. While it wins, the sensor shows `unknown`.
2. Go to **Settings** > **Devices & services** > **Google Home** and select the cog (**Reconfigure**) next to the device.
3. Turn on **Room sensor (experimental)** and select **Submit**. The integration reloads.

The sensor is on the device's page, under **Diagnostic**. It shows `unknown` for at least the first 40 seconds after each reload or restart, and while the device's tracker doesn't show `home`. If a Bluetooth update fails as a whole, both show `unavailable`. If you change a speaker's area, the sensor follows within a few seconds.

The integration compares what each speaker heard in the last 60 seconds. It ignores signals weaker than -80 dBm. A speaker needs two readings to show a new room, and one to keep it. While the room shown still has a reading, another one must be at least 5 dB stronger to replace it.

To remove the sensor, turn the switch off in the same place. Disabling the sensor isn't enough: the speakers then keep their shorter scans. What Home Assistant has recorded stays until it's purged. Your speakers go back to normal scans once no device has a room sensor.

### What changes for your trackers

While at least one device has a room sensor, all speakers scan for 5 seconds at a time, one scan right after the other, instead of 30 seconds at a time. Your trackers use the same scans. They still decide whether you're home about every 30 seconds.

- **`not_home` can come later.** After a restart or reload, the speakers first confirm it about 30 to 60 seconds later than with normal scans. If even one speaker often takes more than about a third of a second to answer, or doesn't answer, it can take many minutes, and a tracker can show `unavailable` in between.
- **A tracker can show `not_home` by mistake more often,** mainly for a device that the speakers rarely hear. A speaker can miss a signal that is sent between two scans.
- **A device that's barely in range can show `home` more often,** and the values in the [`speakers` attribute](#see-which-speakers-hear-a-device) can be a little stronger, because the strongest of several scans counts.
- **Your speakers get about 6 times as many Bluetooth requests.** Whether that affects the sound they play isn't known. If you notice dropouts, turn the room sensors off.

If a tracker matters to you, for example because it turns off the heating, watch it for a few days before you rely on it with a room sensor on.

To confirm `not_home`, a speaker must have run short scans for at least 90 seconds, and must have finished at least 75 seconds of listening in the last 90. What it hears between two decisions counts from the start of its first scan in that time, which can be about 30 seconds before the signal. The 90 seconds until `not_home`, and any [additional departure delay](#change-departure-timing), run from then.

### When speakers go back to normal scans

A speaker on normal scans still counts for your trackers, but not for the room. The sensor can then show the room of another speaker, or `unknown`.

- **A speaker doesn't answer any short scan within 2 seconds, or answers each one with an error other than HTTP 404:** it goes back within about 2 minutes, until you reload the integration.
- **Its short scans worked at first, but none has for 90 seconds:** it goes back, and starts short scans again once it answers a normal one.
- **It answers a short scan with HTTP 404 (not found):** it goes back at once, as it might be starting up. It tries again up to four times: when its normal scans have run without a break for 90 seconds, and 30 seconds have passed since the 404, then 90, 180 and 300 seconds since each try that didn't last. The first try normally comes about 2 minutes after the 404. After the last one, it keeps its normal scans until you reload the integration. A try can delay `not_home` by a few minutes if you leave around the same time.
- **Your speakers can't confirm `not_home` for 6 minutes:** they all go back until you reload the integration, and the log says so. Time in which a speaker hasn't answered at all for 90 seconds doesn't count, so one unplugged speaker normally doesn't cause this. But while any speaker is still [active](#how-the-tracker-works), they always go back after about 10 minutes in a row.

One slow speaker can be enough to make them all go back: if it regularly takes more than about half a second to answer, it can't listen for 75 of 90 seconds. About a minute earlier, the log can warn that this speaker "has not provided continuous Bluetooth coverage". Improve its Wi-Fi connection, [stop using it for Bluetooth tracking](#tracker-is-unavailable) if your other speakers cover its room, or turn the room sensors off. After a reload alone, the same happens again.

A speaker that takes between about a third and half a second listens for long enough only some of the time. `not_home` can then come minutes later. If your speakers don't manage it at the same time for 6 minutes, they all go back too. In diagnostics, such a speaker's `checks_with_enough_listening` is clearly lower than the number of `short_scans` under `checks`.

To see how a speaker scans, [download diagnostics](troubleshooting.md#download-diagnostics). For each speaker, `short_scans` shows whether they're `running`, and otherwise why not, in `not_running_because`:

| Reason                      | What to do                                                                                                   |
| --------------------------- | ------------------------------------------------------------------------------------------------------------ |
| `no_normal_scan_yet`        | Wait a minute. Short scans start after the speaker's first normal scan. If this stays, the speaker doesn't answer: see [Tracker is unavailable](#tracker-is-unavailable). |
| `not_scanning`              | The speaker is excluded, disabled, no longer in your Google account's list, has no known address or doesn't support Bluetooth scans. |
| `short_scans_not_supported` | The speaker answered with HTTP 404. Give it 15 minutes to try again, then reload the integration.            |
| `short_scans_not_answered`  | The speaker is too slow for short scans, or answered each one with an error. [Debug logs](troubleshooting.md#collect-debug-logs) show which. If it's too slow, improve its Wi-Fi connection. Then reload the integration. |
| `away_not_confirmed`        | All speakers went back. Reload the integration, then download diagnostics about 3 and 6 minutes later and compare them. The speaker whose `checks_with_enough_listening` rose least, or whose `failed_requests` rose most, is the likely cause. A single file can mislead, because the values vary from scan to scan. |
| `polling_off`               | [Turn polling back on](configuration.md#turn-off-polling).                                                    |
| `failed`                    | Something unexpected went wrong. [Collect debug logs](troubleshooting.md#collect-debug-logs) and open an issue. |

## Tracker is unavailable

A tracker makes a new `not_home` decision only while at least one speaker is [active](#how-the-tracker-works) and every active speaker has scanned without a break for the last 90 seconds, or [listened for long enough](#what-changes-for-your-trackers) in short scans for a room sensor. A speaker becomes active when it returns usable scan results. Failed requests provide no absence evidence; a single missed response does not by itself make a recently confirmed away tracker `unknown` or `unavailable`.

A speaker that stops returning usable results remains active for **five minutes from its last usable scan reply**, then stops blocking away. Reloading or restarting does not restart that timeout. If a saved scanner record can no longer be matched to its exact speaker, it expires sooner: **90 seconds from its original last reply**, or its earlier saved deadline. These timeouts are fixed, shared across trackers and separate from the normal 90-second departure window.

The integration keeps trying inactive speakers on its usual schedule. A new usable reply brings a still-listed speaker back, but it must rebuild continuous coverage from fresh scans. A fresh positive sighting can show `home` immediately. New Google Home devices start being tried automatically once their address and token are available, unless excluded or disabled; a device that has never answered supplies no evidence and does not block away forever.

While it can't tell, the tracker keeps its last state for 5 minutes from when the speakers last confirmed it, so a speaker that misses a scan or comes online doesn't make it flap. If you arrive in that time and only the silent speaker can hear you, `home` waits until another speaker hears you. After the 5 minutes, the tracker shows `unavailable` until the speakers can tell again.

[Download diagnostics](troubleshooting.md#download-diagnostics) to see which speakers are excluded or unsupported, which are active and for how much longer, which have never returned scan results since the integration last loaded, and which aren't currently covering the presence window.

A speaker that replies intermittently can remain active but repeatedly fail to build 90 seconds of unbroken scans. After five minutes without continuous coverage, the integration logs a warning such as "Kitchen has not provided continuous Bluetooth coverage for 5 minutes, so Bluetooth trackers cannot show away". This warning applies while that speaker still blocks away; an inactive speaker no longer blocks it. A complete coverage window resets the warning period.

If that speaker is unplugged or out of service, tell the integration not to use it:

1. Go to **Settings** > **Devices & services** > **Google Home** and select **Configure**.
2. Under **Bluetooth**, select the speaker in **Speakers not used for Bluetooth tracking**, then select **Submit**.

You can't delete a speaker that Google still lists in your home, even when it's offline. To stop using it immediately, exclude it, or disable it as described below.

A speaker that you [disable in Home Assistant](configuration.md#stop-checking-some-devices) stops scanning until you enable it again, and no longer keeps trackers from showing `not_home`. If no other speaker scans, trackers can't tell whether you're home, as described above.

A silent speaker also stops blocking `not_home` once Google no longer lists it, for example after you remove it from the Google Home app. The integration notices when it next fetches Google's device list: normally within about 20 minutes, or later with a long [update interval](configuration.md#change-the-update-interval) or after a fetch fails. Only a successful complete device list proves removal: a failed fetch or missing local token does not. After removal, late replies cannot add it back; a later successful list must include it again.

Devices that don't support Bluetooth scans, such as a Chromecast Audio or an Android TV, are left out automatically. A device that has never returned usable results cannot confirm absence.

The integration recognizes such a device by its answer to a normal scan, HTTP 404 (not found), and then stops counting it at once. Because a speaker that is starting up might answer the same, it's asked again up to four times, at the first check after 30, 90, 180 and 300 seconds, each counted from its last 404. After that, it's left out until you reload the integration. If it scans without a break for 90 seconds in between, its next 404 counts as the first one again. With normal scans, that takes three or four.

A speaker that recovers this way becomes active with its first usable results, so `not_home` waits until it has scanned for 90 seconds too. In simulations with quick answers, that took about 60 seconds longer, or up to about 2 minutes if the speaker then started short scans for a [room sensor](#what-changes-for-your-trackers). If it stops answering right after its first results, it can hold `not_home` back for the five minutes above.

## Tracker doesn't show `home` or stays `unknown`

Without a usable saved confirmation, as described in [How the tracker works](#how-the-tracker-works), a tracker shows `unknown` until the speakers first confirm `home` or `not_home`. Only a tracker with a confirmation can later become `unavailable` while tracking is on. An active speaker that stopped answering can delay that first away decision until its 5-minute timeout or until you [exclude or disable it](#tracker-is-unavailable). Restarting is not a way to clear its original timeout.

The speakers can't confirm either state while none of them scans, for example while:

- Every speaker is [excluded](#tracker-is-unavailable) or [disabled](configuration.md#stop-checking-some-devices).
- None of your speakers and displays supports Bluetooth scans.
- Home Assistant [can't reach your speakers](troubleshooting.md#device-offline-or-not-compatible).
- [Polling is turned off](configuration.md#turn-off-polling).

If a tracker shows `not_home` while the device is near a speaker, the speakers that scan don't find the device:

- The speaker it's near doesn't scan: it's excluded or disabled, doesn't support Bluetooth scans, has never answered, or has become inactive. The debug lines below show which speakers scan.
- Its signal is weaker than -80 dBm at every speaker that scans. Try it right next to one.
- The IRK or MAC address you entered doesn't match the device. Track a phone by its IRK, as its MAC address stops matching once the phone changes it.
- The speakers don't pick the device up in their scans. Which devices they pick up, and when, for example while a phone is asleep or connected to headphones, hasn't been tested.

To see what each speaker does:

1. [Turn on debug logging](troubleshooting.md#collect-debug-logs).
2. Reload the integration, so that the log starts with the first scans: **Settings** > **Devices & services** > **Google Home** > **⋮** > **Reload**.
3. Wait a few minutes, then turn off debug logging and download the log file.
4. Look for these lines:
    - `Kitchen heard 12 Bluetooth devices`: the speaker scans. The count includes every device it heard, at any signal strength, not only yours.
    - `Kitchen answered a Bluetooth scan with 404, asking it again at the first check after 30 seconds`: the integration doesn't scan with it for now, [in case it's starting up](#tracker-is-unavailable).
    - `Kitchen doesn't support Bluetooth scans, not using it until reload`: it still answered with 404 each time, so the integration doesn't scan with it.
    - `Failed to start Bluetooth scan` or `Failed to read Bluetooth scan`, followed by the speaker's name and the reason: the speaker didn't answer, or answered with an error. If this keeps happening, see [Tracker is unavailable](#tracker-is-unavailable).
    - `Discarded Bluetooth scan of Kitchen read 50 seconds after it started`: the results came too late to use, which counts as a missed scan.

If no line names a speaker, the integration doesn't scan with it: it's excluded or disabled, or the integration hasn't found it on your network.

## Privacy

- The IRKs and MAC addresses you enter, and the IRKs you copy from Private BLE Device, are stored in Home Assistant's configuration, like the master token. The integration doesn't send them to your speakers, log them, or show them in entity attributes or the [diagnostics file](troubleshooting.md#download-diagnostics).
- The speakers hear every Bluetooth device nearby, including your neighbors'. The integration keeps only whether your tracked devices were heard, by which speakers and how strongly. It doesn't store or log other addresses.
- The integration gets the scan results from your speakers over your local network and doesn't send them anywhere.
- A [room sensor](#show-which-room-a-device-is-in) shows everyone who can sign in to your Home Assistant which room a device is probably in, and Home Assistant records it in its history unless you exclude it. To choose the room, the integration uses only the signal strengths of the last minute. It keeps them in memory, not in the history. The diagnostics file shows how your speakers scan, but neither rooms nor readings.
- For restart continuity, it keeps one latest snapshot per integration entry in Home Assistant's local `.storage` directory. It contains tracker state and original evidence/expiry times, plus opaque scanner registry or random record IDs and reply/expiry times. It does not contain radio readings, addresses, IRKs, speaker names, local tokens or a history of movements. Its size depends on tracked devices and recent scanner records; it is replaced and pruned, not appended daily. The file is private local storage, not encryption.

## Known limitations

- Whether scanning affects audio that a speaker plays over Bluetooth hasn't been tested. If you notice dropouts, turn off Bluetooth tracking or exclude that speaker.
- A speaker that sits near a wall can hear a phone outside, as long as the signal is stronger than -80 dBm. The phone then shows `home` while you're just outside.
- A silent speaker may be the only one hearing a device that is still home. Once that speaker's timeout expires, scans from the others, which don't hear the device, can incorrectly show `not_home`. While no speaker is active, or an active speaker hasn't scanned without a break for the last 90 seconds (or [listened for long enough](#what-changes-for-your-trackers) in short scans for a room sensor), the integration never infers away: it keeps the last confirmed state only until 5 minutes after that confirmation, then shows `unavailable`; without any confirmation it stays `unknown`.
- A tracker that starts with its saved state may hide an arrival or departure during the downtime until the speakers hear the device or confirm `not_home`, or until 5 minutes have passed since the saved confirmation. Because a home confirmation can use a sighting almost 90 seconds earlier, saved home can represent a sighting nearly six and a half minutes old. Saved state doesn't change the normal 90-second presence window. The optional additional departure delay can postpone `not_home` even when the speakers could confirm it, but neither saved state nor the delay guarantees that intermittent false-away transitions disappear.
- Local writes are best effort. A failed write or interrupted process can lose recent confirmations, leave older still-unexpired state, or forget which speakers were recently active. A disable/re-enable completed before the integration could observe it cannot always be reconstructed after process loss. Wrong system time during downtime can also make saved ages unreliable; detected time discontinuities discard continuity and start fresh.
