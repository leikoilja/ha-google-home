# Bluetooth tracking

Your Google speakers can tell Home Assistant whether your phone, or another Bluetooth device, is home. The speakers scan for nearby Bluetooth devices, and each device you track gets a tracker entity that shows `home` or `not_home`.

Bluetooth tracking is off until you turn it on. While it's off, the integration sends no Bluetooth requests to your speakers.

It tells home from away, not which room you're in. Bluetooth signal strength changes a lot even when a phone doesn't move, so the integration doesn't use it to place you in a room. Each tracker does show [which speakers hear the device, and how strongly](#see-which-speakers-hear-a-device). If you use the Bermuda integration, it can [guess the room of a tag](#show-a-tags-room-with-bermuda-experimental), or of [a phone you choose](#share-a-phone-with-bermuda), from what your speakers hear.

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

The delay extends the normal 90-second presence window, measured from the start of the last scan that heard the device. For example, 60 seconds makes the departure threshold 150 seconds from that scan start. While you share tags or phones with Bermuda, [several short scans count as one](#what-changes-for-your-trackers) here. The tracker still shows away only once the speakers can confirm `not_home`, as described in [How the tracker works](#how-the-tracker-works). If they can't until after the threshold, it may show away as soon as they can, without waiting another full delay.

Changes apply without reloading the integration or restarting the absence clock. Increasing the delay does not turn an already-away tracker home. Waiting does not refresh the last confirmed state: if scans cannot confirm absence, the tracker can still become unavailable. A delay does not fix missed Bluetooth advertisements or guarantee that every short away transition will disappear.

## How the tracker works

About every 30 seconds, whatever the [update interval](configuration.md#change-the-update-interval), each speaker reports what it heard since the last check and starts a new scan. Bluetooth devices that are weaker than -80 dBm are ignored, so a phone heard faintly from outside doesn't count. While you [share tags or phones with Bermuda](#show-a-tags-room-with-bermuda-experimental), speakers scan in another way, and may pause briefly: what this page says about scanning without a break then means [listening for long enough](#what-changes-for-your-trackers).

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

## Show a tag's room with Bermuda (experimental)

[Bermuda](https://github.com/agittins/bermuda) is a separate custom integration that guesses which room a Bluetooth device is in, by comparing how strongly different scanners hear it. Your speakers can act as scanners for it, so that it can guess the room of a tag you track here.

!!! warning "Before you turn this on"

    - **It's for advanced users, and has had only limited testing.** On a real Home Assistant installation, Bermuda guessed the room from what the speakers heard: mostly the right one in some places, and mostly the wrong one elsewhere. How often it's right in other homes isn't known. Don't use it for anything that matters for safety or security, such as unlocking a door.
    - **The room can be out of date.** A speaker might report a signal that it picked up before its scan started, so Bermuda can show the room where the tag was as the one where it is. In testing, one speaker kept reporting the same signal strength for almost a minute after the tag was switched off. How old such signals can be hasn't been measured.
    - **Every device you track by MAC address is shared**, not only tags: also a phone or someone else's device, if you entered its MAC address. A phone you track by IRK is shared only if you [turn that on for it](#share-a-phone-with-bermuda). See [Privacy](#privacy).
    - **Bermuda can also show which room a person's phone is in.** It adds sensors such as **Area** on its own for every phone or other device in Home Assistant's [Private BLE Device](https://www.home-assistant.io/integrations/private_ble_device/) integration. They don't need your speakers or this option. See [Privacy](#privacy) for how to avoid them.
    - **It needs a pre-release of Bermuda**, 0.9.0-pre1 or later.
    - **It changes when every tracker shows `home` and `not_home`**, including those of devices that aren't shared. See [What changes for your trackers](#what-changes-for-your-trackers).
    - **Each speaker gets about 14 times as many Bluetooth requests.** What that does to your Wi-Fi, to the speaker and to audio it plays isn't known.

### Set up Bermuda with your speakers

1. Install Bermuda 0.9.0-pre1 or later from the Marketplace. A copy of its source code doesn't work, as it doesn't say which version it is.
    1. [Open Bermuda in the Marketplace](https://my.home-assistant.io/redirect/marketplace_repository/?owner=agittins&repository=bermuda&category=integration), or go to **Settings** > **Marketplace**, search for **Bermuda** and open it. The first time you open the Marketplace, accept its notice, as in [Install the integration](installation.md#install-the-integration).
    2. Select **⋮** > **Install another version**. The **Install** button can give you an older version that doesn't work with your speakers.
    3. Under **Version**, choose `v0.9.0-pre1` or later. The list marks versions like this one as **Pre-release**. Then select **Install**, or **Update** if you already have Bermuda.
    4. If the Marketplace says that Home Assistant needs a restart, select **Restart Home Assistant**. Then add Bermuda if you haven't yet. Home Assistant may open its setup by itself.
2. Set an area on the device page of each speaker. Bermuda shows that area as the tag's room.
3. Go to **Settings** > **Devices & services** > **Google Home** and select **Configure**. Under **Bluetooth**, turn on **Bluetooth tracking** and **Share tags with Bermuda (experimental)**, then select **Submit**.
4. [Track the tag](#add-a-device-to-track) by its MAC address, if you don't yet. It must keep the same address and send Bluetooth signals often. Phones usually change their address, so don't enter a phone's MAC address here: it's shared until the phone changes it. To show a phone's room, see [Share a phone with Bermuda](#share-a-phone-with-bermuda).
5. Wait about two minutes, until Bermuda has seen the tag. Then open Bermuda's **Configure** menu, choose **Select Devices** and select the tag.

Bermuda then adds sensors for the tag, such as **Area** and **Distance**. If you also have Bluetooth proxies, Bermuda compares them with your speakers, which may hear the same tag more or less strongly at the same distance. Bermuda's own settings can correct that.

Bermuda gets only the MAC address and signal strength from your speakers. It doesn't get a tag's name or sensor data from them, and can't recognize an iBeacon by its ID. It also doesn't add a distance sensor or maximum radius setting for each speaker, as it does for Bluetooth proxies.

While the option is off, or no device can be shared, your speakers scan as described in [How the tracker works](#how-the-tracker-works), and nothing is shared.

### Share a phone with Bermuda

Your speakers can also help Bermuda guess the room of a phone that you track by IRK. This is off for every phone until you turn it on for that phone.

!!! warning "Before you turn this on"

    - **Ask the phone's owner.** Everyone who can see Bermuda's sensors or its tracker can see which room the phone is in. Home Assistant also keeps a history of it, which can start as soon as Bermuda finds the phone, before you turn on anything here. If you don't want that, [keep the phone's rooms out of the history](#keep-a-phones-rooms-out-of-the-history) before you follow these steps.
    - **Every Home Assistant user can then read the phone's IRK.** You must add the phone to Home Assistant's Private BLE Device integration, which uses the full IRK to identify the phone's device and entities. Home Assistant gives these identifiers to every signed-in user who asks for the list of devices or entities, not only to administrators. Whoever has the IRK can recognize the phone by Bluetooth, even after it changes its address. This comes from Private BLE Device, with or without the switch here. Google Home doesn't use the IRK to identify anything in Home Assistant, and doesn't give it to Bermuda.
    - **Turning it off again doesn't stop Bermuda.** Bermuda also follows the phone on its own, through your Bluetooth adapters and proxies. See [Stop showing a phone's room](#stop-showing-a-phones-room).
    - **It needs a Bluetooth adapter or a Bluetooth proxy in Home Assistant**, which must hear the phone when you add it to Private BLE Device. Your speakers don't count for that.
    - **It can make the room worse.** If a speaker keeps reporting an old signal, Bermuda can show the room that the phone has left, even if a Bluetooth proxy hears it in the right one. In a simulation in which a speaker did that for 55 seconds, the room was wrong or empty for 84 of the 110 seconds after the phone had moved. Another Bluetooth proxy in the room that you're missing can be the better choice.
    - **The room can disappear while the phone is there.** Phones don't send Bluetooth signals all the time, and Bermuda shows no room once nothing has heard the phone for 30 seconds. In a simulation in which a phone was heard every 45 seconds, it had no room for 38% of the time.
    - **It changes when all your trackers show `home` and `not_home`**, once the first phone or tag is shared. See [What changes for your trackers](#what-changes-for-your-trackers).

1. Follow steps 1 to 3 of [Set up Bermuda with your speakers](#set-up-bermuda-with-your-speakers).
2. Add the phone to Home Assistant's [Private BLE Device](https://www.home-assistant.io/integrations/private_ble_device/) integration, if you haven't yet.
3. If you added it after Bermuda started, reload Bermuda, which usually doesn't notice the phone until then: go to **Settings** > **Devices & services** > **Bermuda** and select **⋮** > **Reload**. Bermuda then adds sensors for the phone, such as **Area**. You don't need to select the phone in Bermuda.
4. [Track the phone](#add-a-device-to-track) in Google Home with the same IRK, if you don't yet.
5. On the **Google Home** page, select the cog (**Reconfigure**) next to the phone. Turn on **Share with Bermuda (experimental)** and select **Submit**.

The speakers start sharing the phone within about a minute. They also stop sharing it if you disable its **Area** sensor in Bermuda, or disable or delete it in Private BLE Device.

The phone now has up to three trackers: from Google Home, Private BLE Device and Bermuda. They can disagree. Someone in Home Assistant is home if any Bluetooth tracker linked to them says so, so link only one, such as the one from Google Home.

Bermuda also uses signals that are too weak for the trackers here, so a phone just outside your home can get a room while its tracker shows `not_home`.

### Stop showing a phone's room

To stop your speakers from sharing a phone, turn off **Share with Bermuda (experimental)** for it, in the same place. Their readings of it are hidden at once. If nothing else hears the phone, Bermuda clears its room after about 30 seconds. Some of its sensors still show older values then: the `current_mac` attribute has the phone's last address, and **Area Last Seen**, if you enabled it, has the last room. They don't mean that Bermuda still hears the phone.

That doesn't stop Bermuda itself. While a Bluetooth adapter or proxy hears the phone, Bermuda goes on showing its room, even if you delete the phone from Google Home. To stop that too:

1. On the **Private BLE Device** integration page, select **⋮** > **Disable** or **Delete** for the phone. This also stops its tracker in that integration. Disabling only its tracker entity isn't enough.
2. Reload Bermuda: go to **Settings** > **Devices & services** > **Bermuda** and select **⋮** > **Reload**. Until you do, Bermuda can go on following the phone, even after the phone changes its address.
3. The phone's sensors in Bermuda are now `unavailable`. To remove them, delete the phone's device in Bermuda.

Home Assistant users can read the phone's IRK until you delete the phone in Private BLE Device and also delete its device in Bermuda. Disabling isn't enough for that.

What Home Assistant recorded before stays in its history. See [Privacy](#privacy).

### Keep a phone's rooms out of the history

Home Assistant records the phone's room from Bermuda's sensors, and from the `area` and `scanner` attributes of Bermuda's tracker. Private BLE Device's tracker also says which adapter or proxy hears the phone, in its `source` attribute.

To keep them out of the history, add this filter to your `configuration.yaml` and restart Home Assistant, before you add the phone to Private BLE Device:

```yaml
recorder:
  exclude:
    entity_globs:
      - "*private_ble_device_*"
```

If you already have a `recorder:` section, add the filter there. It covers every entity whose ID contains the name that Private BLE Device gives a phone at first: `Private BLE Device` and six characters. In these cases it isn't enough, or does harm:

- **The phone has another name when Bermuda finds it**, for example because you named it right after you added it. Bermuda's entity IDs then contain that name. So name the phone only after Bermuda has added its sensors, and keep the entity IDs. If the phone already has another name, add a line for it, such as `- "*sample_phone*"` for a phone named Sample Phone. That line also stops the history of any other entity with this name in its ID, such as those from the phone's Home Assistant app.
- **Your `recorder:` section has `include:` rules.** Don't add this filter as it is: your rules can win over it, and with some of them it makes Home Assistant record entities that it didn't record before. Instead, change your own rules so that they leave out the phone's entities. Don't remove the last `include:` rule: without any, Home Assistant records everything that you don't exclude. If you exclude domains or patterns, removing the last included domain or pattern can have the same effect even when individual entities are still on your include list. Home Assistant's [guide to these filters](https://www.home-assistant.io/integrations/recorder/#configure-filter) says which rule wins.

Once Bermuda has added its sensors, compare the entity IDs of the phone in Private BLE Device and in Bermuda with your filter, and exclude those that it misses. What was recorded before stays. See [Home Assistant's guide to these filters](https://www.home-assistant.io/integrations/recorder/#configure-filter).

### What changes for your trackers

While a speaker shares tags or phones, it scans for 2 seconds at a time, one scan right after the other, instead of 30 seconds at a time. Your trackers use the same scans, so this affects all of them. The decision whether you're home still comes about every 30 seconds.

- **Away can come later.** After a restart or reload, the first time the speakers confirm `not_home` comes about 30 to 60 seconds later. A tracker that starts with its saved `not_home` shows that at once, as before. If speakers often answer slowly or not at all, `not_home` can come many minutes later (11 in one simulation), and a tracker can show `unavailable` in between.
- **A tracker can show `not_home` by mistake more often**, mainly for a device that the speakers rarely hear. In simulations with five speakers that lost 1% of the requests, and a device heard once a minute on average, 36% of the decisions were wrong, up from 28% without sharing. A device heard every 10 seconds got a wrong decision at most 0.5% of the time in both cases. Your home can differ: in testing on a real installation, a tag that was at home briefly showed `not_home` once, soon after the option was turned on. Whether the option caused that isn't known.
- **Leaving home with a tag hasn't been tested.** On the real installation, the tag was shielded or switched off instead, and its tracker showed `not_home` within a few minutes.
- **A device that's barely in range can show `home` more often**, and the values in the [`speakers` attribute](#see-which-speakers-hear-a-device) can be a little stronger, because the strongest of many short scans counts.
- **A phone that rarely sends Bluetooth signals** hasn't been tested with these scans.

To confirm `not_home`, a speaker that shares must have run short scans for at least 90 seconds, and must have finished at least 75 seconds of listening in the last 90. It can miss a signal that is sent while it isn't listening.

What a speaker hears between two decisions counts from the start of its first scan in that time, which can be about 30 seconds before the signal. The 90 seconds until `not_home`, and any [additional departure delay](#change-departure-timing), run from then. A device that a speaker hears shows `home` at the next decision.

Speakers return to normal scans on their own when sharing doesn't work well:

- A speaker that always takes longer than 2 seconds to answer, or answers every short scan with an error other than HTTP 404, returns to normal scans within about 2 minutes, until you reload the integration. It still counts for `home` and `not_home`, but Bermuda doesn't see it.
- If a speaker's short scans worked at first, but then none does for 90 seconds, it returns to normal scans. It shares again once it answers a normal scan, or later if it's still [recovering from HTTP 404](#after-http-404-to-a-short-scan).
- If a speaker answers a short scan with HTTP 404 (not found), it returns to normal scans at once, and [tries a short scan again](#after-http-404-to-a-short-scan) up to four times. In testing on a real installation, a speaker did this while it was starting up.
- After any other error, a speaker keeps running short scans, unless none works for 90 seconds. When it tries again after HTTP 404, though, the first scan must work.
- If your speakers can't confirm `not_home` for 6 minutes, they all return to normal scans until you reload the integration, and the log says so. Once a speaker hasn't answered at all for 90 seconds, that time isn't counted, so one outage of a speaker or your network normally doesn't make them return. But while any speaker is still [active](#how-the-tracker-works), they always do after about 10 minutes in a row, for example when several speakers stop answering short scans one after another. In simulations, five speakers that lost 5% of the requests always returned.

While your speakers can't newly confirm `not_home`, a tracker keeps showing what was last confirmed, `home` or `not_home`, for up to 5 minutes from that confirmation, and then shows `unavailable`. One that was never confirmed stays `unknown`. If a speaker hears the device, its tracker still shows `home`.

How soon `not_home` is confirmed after the return depends on the normal scans. In a simulation in which all of them succeeded, it took about 2 minutes. If they fail too, it can take much longer.

One speaker can be enough to make them all return: if it regularly takes between about 0.2 and 2 seconds to answer, it can't listen for 75 of 90 seconds. About a minute earlier, the log can warn that this speaker "has not provided continuous Bluetooth coverage", even though it works. Improve its Wi-Fi connection, [stop using it for Bluetooth tracking](#tracker-is-unavailable) if your other speakers cover its room, or turn this option off. Reloading alone doesn't help: your speakers then can't confirm `not_home` for several minutes again.

If a tracker matters to you, for example because it turns off the heating, watch it for a few days before you rely on it with this option on.

#### After HTTP 404 to a short scan

A speaker tries a short scan again when its normal scans have run without a break for 90 seconds and a pause is over: 30 seconds after the first 404, then 90, 180 and 300 seconds after each try that didn't last. If its normal scans work, the first try comes about 2 minutes after the 404. A speaker that refuses every time tries for the last time after about 13 minutes, and then keeps its normal scans until you reload the integration.

Each try starts with a single short scan:

- **If it works**, the speaker shares again, and later errors other than HTTP 404 are handled as usual. Once it has shared for 90 seconds, and listened for at least 75 of them, it has recovered: its next 404 counts as the first one again. If it returns to normal scans before that, for any reason, this try is used up too.
- **If it fails**, with HTTP 404, another error, no answer or an answer after more than 2 seconds, the speaker returns to normal scans, and the try is used up.

A try alone never counts as hearing a device, but `not_home` can come later if you leave around the same time. These are examples from simulations in which the speakers answered everything else quickly, not limits:

- **The speaker refuses again, answers too slowly, or doesn't return the results:** about 30 seconds later. In that time, a tracker can confirm `home` once more without hearing the device again, because a speaker heard it less than 90 seconds before. That confirmation then holds for up to 5 minutes if the speakers can't tell any more.
- **The speaker doesn't answer the request to start the scan, or answers it with another error, or the short scans work:** about 2 minutes later, because the speaker must then listen for 90 seconds again.

With a poor connection, it can take longer.

### Bermuda doesn't show a room

[Download diagnostics](troubleshooting.md#download-diagnostics). For each speaker, `bermuda` shows whether it's `sharing`, and otherwise why not:

| `not_sharing_because`       | What to do                                                                                                                                                                                                                                         |
| --------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `polling_off`               | [Turn on polling](configuration.md#turn-off-polling).                                                                                                                                                                                              |
| `bluetooth_not_loaded`      | Home Assistant's own Bluetooth integration isn't running. Check the log for its error.                                                                                                                                                             |
| `bermuda_not_loaded`        | Install and add Bermuda, or enable it.                                                                                                                                                                                                             |
| `bermuda_version`           | Install Bermuda 0.9.0-pre1 or later, not a copy of its source code. The log says which version it found.                                                                                                                                           |
| `nothing_to_share`          | Track a tag by its MAC address, or [share a phone](#share-a-phone-with-bermuda). If you did, look at the tracker's `not_shared_because` below.                                                                                                     |
| `no_normal_scan_yet`        | Wait for the speaker to answer a normal scan. A speaker that's excluded, disabled or doesn't support Bluetooth scans never shares. Otherwise, if this stays, see [Tracker is unavailable](#tracker-is-unavailable).                                |
| `short_scans_not_answered`  | None of the speaker's short scans worked in the first 90 seconds: it answers too slowly, or only with errors. Improve its Wi-Fi connection, then reload the integration.                                                                           |
| `short_scans_not_supported` | The speaker answered a short scan with HTTP 404 (not found). It can do that while it starts up. Wait about 15 minutes, as it [tries again](#after-http-404-to-a-short-scan) up to four times. If this stays, reload the integration.               |
| `away_not_confirmed`        | All speakers returned to normal scans. If the log warned about a speaker, improve its connection or exclude it, as described [above](#what-changes-for-your-trackers), then reload the integration. If it warned about none, turn this option off. |
| `id_in_use`                 | Another device or scanner uses the ID that Bermuda would know this speaker by. Restart Home Assistant. If this stays, this speaker can't be shared.                                                                                                |
| `foreign_history`           | The same, for a scanner that Home Assistant remembers. This speaker can't be shared.                                                                                                                                                               |
| `no_device`, `failed`       | Something unexpected went wrong. [Collect debug logs](troubleshooting.md#collect-debug-logs) and open an issue.                                                                                                                                    |

For each tracker, `not_shared_because` shows why that device can't be shared. It's `null` if nothing about the device itself prevents it:

| `not_shared_because`        | What to do                                                                                                                                                                                                         |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `switch_off`                | [Turn on sharing](#share-a-phone-with-bermuda) for this phone.                                                                                                                                                     |
| `not_in_private_ble_device` | Add the phone to Private BLE Device with the same IRK, or enable it there.                                                                                                                                         |
| `not_in_bermuda`            | Reload Bermuda, so that it finds the phone. If this stays, enable the phone's **Area** sensor in Bermuda.                                                                                                          |
| `address_of_phone`          | You entered this MAC address, but it belongs to a phone you track by IRK, or did when you tracked it. Only that phone's switch counts. If you no longer track the phone by IRK, delete this device and add it again to share it. |

If the speakers share but the device has no room, check that you selected the tag in Bermuda (a phone needs no selection), that each speaker has an area, and that the `speakers` attribute of its tracker lists a speaker.

## Tracker is unavailable

A tracker makes a new `not_home` decision only while at least one speaker is [active](#how-the-tracker-works) and every active speaker has scanned without a break for the last 90 seconds, or [listened for long enough](#what-changes-for-your-trackers) while it shares tags or phones with Bermuda. A speaker becomes active when it returns usable scan results. Failed requests provide no absence evidence; a single missed response does not by itself make a recently confirmed away tracker `unknown` or `unavailable`.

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

A speaker that recovers this way becomes active with its first usable results, so `not_home` waits until it has scanned for 90 seconds too. In simulations with quick answers, that took about 60 seconds longer, or up to about 2 minutes if the speaker started sharing tags or phones with Bermuda. If it stops answering right after its first results, it can hold `not_home` back for the five minutes above.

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
- While you [share tags with Bermuda](#show-a-tags-room-with-bermuda-experimental), the MAC address and signal strength of every device you track by MAC address, not only tags, and of every phone that you [turned this on for](#share-a-phone-with-bermuda), and which speaker heard it, are available in Home Assistant for about 4 seconds after each scan starts. Bermuda reads them there, and other integrations can too. That includes other people's devices, if you entered their MAC addresses. An address that belongs to any other phone you track by IRK in the Google Home integration isn't shared, and neither is any address that you don't track there.
    - The integration never shares an IRK: it shares a phone's current addresses, their signal strength and which speaker heard them. Bermuda takes the IRK from Private BLE Device, and recognizes the addresses with it.
    - Private BLE Device and Bermuda use the full IRK of a phone that you add to Private BLE Device to identify its devices and entities. Every signed-in Home Assistant user can read it there, not only administrators, whether or not you share the phone here.
    - If you entered a phone's current address as a MAC address and also track the phone by IRK, only the phone's switch decides. The address isn't shared either once you delete the phone, unless you delete the MAC address too and add it again. The integration can only tell this if it was loaded while you tracked both.
    - Bermuda's sensors and its tracker show a phone's room to everyone who can see them. The `current_mac` attribute of the sensors shows the last address that Bermuda saw. Home Assistant keeps the history of all of them for 10 days by default, and long-term statistics of **Distance** for longer. If you don't want a record of someone's rooms, [keep them out of the history](#keep-a-phones-rooms-out-of-the-history) before you add the phone to Private BLE Device. If you turn sharing off, what was recorded stays.
    - Bermuda's debug log and the reply of its `bermuda.dump_devices` action can contain a phone's IRK and address, whether you share it here or not. Check them before you post them.
    - Bermuda also adds room sensors for every device in Home Assistant's Private BLE Device integration, such as the phones of people in your home, without asking you to select them. It hears those devices through Home Assistant's own Bluetooth adapter or Bluetooth proxies, and gets no IRK from this integration. If you also entered a phone's current MAC address here, and don't track that phone here by IRK, your speakers' readings of it count too. Turning this option off doesn't remove the sensors. If you don't want them, open the **Private BLE Device** integration page before you add Bermuda, and select **⋮** > **Disable** for each phone there. This also turns off its tracker in that integration. Disabling only the phone's device or its tracker entity isn't enough. If Bermuda is already running, see [Stop showing a phone's room](#stop-showing-a-phones-room). Or let Bermuda add the sensors, and then disable them.
    - The diagnostics file of Home Assistant's Bluetooth integration can contain these addresses: check it before you share it.
    - Bermuda keeps the devices you selected in it, and Home Assistant keeps the history of their sensors. Turning the option off stops sharing at once, but doesn't delete either.
    - Home Assistant's Bluetooth integration can keep an ID made up for each speaker, without any addresses it heard.
- For restart continuity, it keeps one latest snapshot per integration entry in Home Assistant's local `.storage` directory. It contains tracker state and original evidence/expiry times, plus opaque scanner registry or random record IDs and reply/expiry times. It does not contain radio readings, addresses, IRKs, speaker names, local tokens or a history of movements. Its size depends on tracked devices and recent scanner records; it is replaced and pruned, not appended daily. The file is private local storage, not encryption.

## Known limitations

- Whether scanning affects audio that a speaker plays over Bluetooth hasn't been tested. If you notice dropouts, turn off Bluetooth tracking or exclude that speaker.
- A speaker that sits near a wall can hear a phone outside, as long as the signal is stronger than -80 dBm. The phone then shows `home` while you're just outside.
- A silent speaker may be the only one hearing a device that is still home. Once that speaker's timeout expires, scans from the others, which don't hear the device, can incorrectly show `not_home`. While no speaker is active, or an active speaker hasn't scanned without a break for the last 90 seconds (or [listened for long enough](#what-changes-for-your-trackers) while it shares tags or phones with Bermuda), the integration never infers away: it keeps the last confirmed state only until 5 minutes after that confirmation, then shows `unavailable`; without any confirmation it stays `unknown`.
- A tracker that starts with its saved state may hide an arrival or departure during the downtime until the speakers hear the device or confirm `not_home`, or until 5 minutes have passed since the saved confirmation. Because a home confirmation can use a sighting almost 90 seconds earlier, saved home can represent a sighting nearly six and a half minutes old. Saved state doesn't change the normal 90-second presence window. The optional additional departure delay can postpone `not_home` even when the speakers could confirm it, but neither saved state nor the delay guarantees that intermittent false-away transitions disappear.
- Local writes are best effort. A failed write or interrupted process can lose recent confirmations, leave older still-unexpired state, or forget which speakers were recently active. A disable/re-enable completed before the integration could observe it cannot always be reconstructed after process loss. Wrong system time during downtime can also make saved ages unreliable; detected time discontinuities discard continuity and start fresh.
