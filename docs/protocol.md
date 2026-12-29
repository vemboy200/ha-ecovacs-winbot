# Ecovacs Winbot BLE protocol

How the ECOVACS HOME app talks to a Winbot over Bluetooth, and what the integration does with it. Reverse engineered on 2026-11-22 from an iOS PacketLogger capture of the app, then checked live with the scripts in `tools/` and through Home Assistant.

Anything marked *unconfirmed* or *reading* is an interpretation of the data, not something we've tested.

## Models seen

| Model | Model id (MID) | Firmware | Source |
|---|---|---|---|
| Winbot W2 Pro Omni | `b7oysg` | SVER 2.6.0, BVER K13_V316.03.08, VVER 10.0.8 | The maintainer's robot: app captures, scripts and Home Assistant |
| Winbot Mini 2 | `zbsb7p` | `getOTAStatus.ver` 3.6.0 (no SVER), BVER K13_V316.03.08, VVER 100.4.8.2 | A user's robot, through Home Assistant and their own tests ([#7](https://github.com/vemboy200/ha-ecovacs-winbot/issues/7)). No app capture yet |
| Winbot W1 Pro | `4xq430` | OTA version 1.3.1 | A user's report from their own robot ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)). No capture or logs seen by us yet |
| Winbot W2s Omni | `v50csw` | 4.8.0 (field not stated) | A user's report from their own robot ([#38](https://github.com/vemboy200/ha-ecovacs-winbot/issues/38)). No capture or logs seen by us yet |

Unless a section says otherwise, everything below was seen on the W2 Pro Omni. Where another model is known to differ, it's said in place and summed up in [Winbot Mini 2 differences](#winbot-mini-2-differences) and [Winbot W1 Pro differences](#winbot-w1-pro-differences).

The W2 Pro Omni and Mini 2 only work while attached to the glass: the robot has to be switched on and placed on the window (holding its start button) before a `clean` command does anything. The app asks for the same, so there's no remote start from scratch.

## Devices

| Advertised name | What it is | Manufacturer data | Notes |
|---|---|---|---|
| `WINBOT_<mid>_<nnnn>` | The robot | the robot's own MAC: the first 2 bytes as the company id (little endian), the last 4 as data | The app talks only to this one |
| `WINBASE_<mid>_<nnnn>` | The Omni station (W2 Pro Omni) | company id 5505, data `0002a30d` | Advertises only sometimes; not used by the app in our capture |

The robot's company id isn't a manufacturer's, so it differs per robot (30337 on our W2 Pro Omni). A W1 Pro owner reports the same with the MAC's bytes reversed ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)). A W2s Omni owner reports company id 37249 on a robot whose MAC starts with `81:91`, which fits the W2 Pro Omni's order; the rest of the data wasn't reported ([#38](https://github.com/vemboy200/ha-ecovacs-winbot/issues/38)). To recognize a robot heard without its name, the integration checks for the service below and its own MAC, in either order. *Not known:* whether the station's data is its MAC too. The W2s Omni owner also hears a second device with the same company id that refuses connections, *probably* the station.

Both advertise service `0000fff0-…`. The advertisements carry no state, and the robot stops advertising while something is connected to it.

The W2 Pro Omni's BLE module reports manufacturer `WLT`, model `WLT8016M`, and a serial ending in `_115200`, which looks like a transparent BLE-to-UART bridge (*unconfirmed*). Its Device Information service reports hardware revision `V1.0.0` and software revision `K13_V316.02.01`; that's the module, not the robot.

**No authentication:** no pairing, bonding or login. A fresh connection can send `getInfo` and gets an answer.

**One connection at a time (likely):** while a Mac held the connection, the ECOVACS HOME app couldn't connect.

## GATT

| Service | Characteristic | Properties | Use |
|---|---|---|---|
| `fff0` | `fff1` (value handle 0x1b, CCCD 0x1c) | notify | Robot → host messages |
| `fff0` | `fff2` (value handle 0x1f) | write without response | Host → robot messages |
| `ffe0` | `ffe1` / `ffe2` | notify / write without response | Not used by the app |
| `02f00000-0000-0000-0000-00000000fe00` | `ff00`–`ff03` | various (`ff02` reads `ntf_enable`) | Probably module config / OTA; leave alone |

The robot asks for an MTU of 517. Messages longer than one notification are split across several; reassemble until the frame ends (see [Checksum](#checksum) for why a `\n` alone isn't enough).

## Framing

```
request:  "`FP" + cmd + "\0" + "12124\0" + "q" + ID + "\0" + "j" + JSON + CRC + "\n"
reply:    "`FP" + cmd + "\0" + "12124\0" + "p" + ID + "\0" + "j" + JSON + CRC + "\n"
push:     "`FP" + cmd + "\0" + "j" + JSON + CRC + "\n"
```

- `ID` is 4 random uppercase ASCII letters; the reply echoes it.
- `12124` was the same in every message (app's and robot's); it's probably a fixed protocol or app id, not a secret.
- Push messages are unsolicited, named `on…`, and have no `12124` or ID.
- Push messages can start with `` `FR `` instead of `` `FP `` (seen on an `onBatteryInfo` sent right after connecting; the earlier pushes weren't logged with their first 3 bytes). The CRC still covers everything after those 3 bytes. The integration accepts `` `F `` + any letter.
- The robot sends an `onBatteryInfo` push right after a fresh connection, before any request.

Request JSON: `{"body":{"data":{...}}}`. Reply/push JSON: `{"body":{"code":0,"msg":"ok","data":{...}}}` (`code`/`msg` sometimes absent on pushes).

The integration waits up to 8 s for a reply; one Mini 2 reply took 8.2 s and was missed.

### Checksum

`CRC` is one byte: CRC-8, polynomial `0x31`, init `0x00`, no reflection, no final XOR, computed over everything after `` `FP `` up to (not including) the CRC byte.

- **Requests:** the app's `clean` / `return` request had a wrong CRC (0x6a instead of 0x60), and the robot still carried it out, so the robot may not check it. The integration always sends the correct one.
- **A CRC byte of `0x0A` makes the robot drop the request.** `0x0A` is the `\n` terminator, so the robot apparently sees the frame end one byte early. Found in a volume sweep (3 of 101 requests unanswered) and confirmed by forcing the CRC to `0x0A`: 3 of 3 dropped, while 3 normal requests right after were answered. The message ID is part of the CRC, so the integration picks a new ID until the CRC isn't `0x0A`.
- **Incoming frames** can also end in a `0x0A` CRC, so the integration only treats a `\n` as the end of a frame when the JSON before the CRC byte parses.
- **Bad CRCs from the robot:** all 89 frames the W2 Pro Omni sent in the captures had a valid CRC, so the integration drops incoming frames whose CRC doesn't match. The Mini 2 does sometimes send replies with a bad CRC (2 dropped `sprayWater` replies in #7), so on that model a dropped frame shows up as a missed reply. Whether those frames are damaged or only the CRC is wrong isn't known.

## Status: `getInfo`

Request data: `{"timestamp": <unix seconds>}`. One reply carries the whole status, one key per section. The integration polls it, and the robot pushes most sections on its own when they change (see [Push events](#push-events)).

| Key | Fields seen | Notes |
|---|---|---|
| `getBatteryInfo` | `value`, `isCharging`, `isEnergize`, `isLow` | See [Battery](#battery) |
| `getAdsorption` | `adsorption` (string `"0"`/`"1"`) | `"1"` = suction on, attached to glass. Same on the W2 Pro Omni and the Mini 2 (#22) |
| `getRobotInfo` | `SN`, `MAC`, `DID`, `MID`, `VVER`, `SVER`, `BVER` | See [Identity and firmware](#identity-and-firmware). The Mini 2 has no `SVER` |
| `getCleanInfo` | `state`, `trigger`, `cleanState{router, motionState, direction, border, duration}` | See [Clean state](#clean-state). The Mini 2 also sends `posture` (2 seen) and no `border` or `duration` while idle |
| `getError` | `code` (list) | `[0]` = no error. See [Errors](#errors) |
| `getOTAStatus` | `status`, `progress`, `ver` | `ver` matches `SVER` on the W2 Pro Omni. On the Mini 2 it's the only firmware version, and the integration falls back to it |
| `getSprayInfo` | `auto` | Automatic spraying. `water` is only ever pushed, see `onSprayInfo` |
| `getVoice` | `using`, `support`, `value` | `value` is the volume. `using` is the voice language (`en` on the W2 Pro Omni as delivered, `fr` on a Mini 2). `support` is the list of languages the robot can download, not what it has: `zh,hk,en,de,fr,it,es,ru,ko,ja,pl` on the W2 Pro Omni, plus `he,tr` on the Mini 2. See [Voice language](#voice-language) |
| `getGlassType` | `type`, `area` | W2 Pro Omni only; not in the Mini 2's reply. Values not decoded |
| `getCastersInfo` | `casters` | Mini 2 only (`0` seen). Meaning unknown |

### Battery

- `value` is a 5-step level (5 = full, 4 ≈ 80%), not a percentage, on the W2 Pro Omni. On the W1 Pro it's a percentage while unplugged (one reading so far, 85) and always 0 while plugged in ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)). The Mini 2 sends no `value`: it runs on mains while cleaning and has only a backup battery.
- `isCharging` follows the plug on the W2 Pro Omni, not whether the battery is still charging: it stayed 1 after the robot was full (see [Switching off on the charger](#switching-off-on-the-charger-2026-11-23)). On the Mini 2 it stayed 0 in every reading, and the W1 Pro never sends it.
- `isEnergize` stays 1 on the W2 Pro Omni, even unplugged, so its meaning there is unknown. On the Mini 2 it tracks the plug: unplugged mid-clean on the glass, a fresh connection read `isEnergize: 0, isLow: 1, isCharging: 0`. It follows the plug on the W1 Pro too.
- `isLow` is the low-battery flag.

The integration gives models with a level a Battery sensor, and models without one (the Mini 2, listed in `products.NO_BATTERY_LEVEL`) Battery low (`isLow`) and Plugged in (`isEnergize`) instead. The W1 Pro (`products.WINBOT_W1_PRO`) gets Battery and Plugged in, but no Charging; its 0 while plugged in is ignored, so Battery keeps the last reading. On any other model, a `value` above 5 is taken as a percentage.

### Identity and firmware

- `MID` is Ecovacs's product class id, also in the advertised name: a random code per product and region (`b7oysg` = W2 Pro Omni, `W2_STATION_HIGH_LEVEL_AMR`). Names for the Winbot ids are in `custom_components/ecovacs_winbot/winbot/products.py`, from Ecovacs's product catalog (`pim/product/getProductIotMap`) as saved by ecovacs-deebot.js.
- `SVER` is the W2 Pro Omni's main firmware (`getOTAStatus.ver` matches it).
- `VVER` is the voice pack version. On the W2 Pro Omni it was `10.0.8` with the English it came with, `100.6.8` after the app downloaded Spanish, and `100.2.8` after the app downloaded English again. The Mini 2 reports `100.4.8.2` with French. The middle number matches the language's position in `getVoice`'s `support` list counting from 0 (`en` 2, `fr` 4, `es` 6), which fits all three downloaded packs but is a *guess*.
- `BVER` (`K13_V316.03.08` on both models) is probably the Bluetooth module's firmware (*guess*): the letter would fit the pattern of `SVER` and `VVER`, and it shares the `K13_V316` prefix with the BLE module's software revision (`K13_V316.02.01`), though not the number.
- `SN`, `MAC` and `DID` identify the robot. The integration keeps them out of its logs.

### Errors

`getError.code` is a list; `[0]` means no error. Codes seen:

| Code | Model | When |
|---|---|---|
| `3007` | Mini 2 | Pushed twice (`onError`) when the robot was unplugged while on the glass, right before it stopped answering (#7). *Reading:* power lost; not confirmed |
| `3022` | Mini 2 | In the same reading after that unplug: `[3007, 3007, 3022]` |
| `3022` | W1 Pro | Pushed (`onError`) when the robot is unplugged, then `[0]` once it clears ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)). *Reading:* mains power lost, on models where the battery is only a backup. Both models that sent it are like that. We haven't seen it on the W2 Pro Omni, which cleans on its battery, but we have few error readings from it unplugged |
| `3016` | W1 Pro | During a clean ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)). Its owner thinks it means the robot is stuck; not confirmed |

The integration's Error code sensor shows the codes as they come, comma-separated; none have names yet.

## Clean state

| `state` | `trigger` | Meaning |
|---|---|---|
| `idle` | `button` | Idle (last action was a button press), or stopped with the robot's button mid-clean |
| `clean` | `button` | Cleaning, started with the robot's button |
| `clean` | `app` | Cleaning, started or changed from the app or Home Assistant (both report `app`) |
| `idle` | `app` | Stopped from the app or Home Assistant |
| `idle` | `workComplete` | **Cleaning finished**, also after a `return` |
| `idle` | `bpc` | **Stopped because the wiping pad is dirty.** The robot stops mid-clean without its usual end sound and says the wiping pad is dirty (three times). Seen 4 times on 2026-12-12 (W2 Pro Omni) after several cleans in a row on the same pad, in deep, edge and timed modes; the push came at the same moment as the voice prompt. The ECOVACS HOME app then shows "Please re-adhere it to the same glass. After washing the cleaning cloth and placing it back on the same glass, WINBOT will automatically clean the remaining glass", so the robot remembers where it stopped (what the resume looks like in the protocol isn't known yet). What the letters stand for isn't known; "breakpoint continue" would fit |
| `move` | `app` | Remote-control driving (router `control`) |
| not reported | `alert` | W1 Pro: sent together with errors `3022` and `3016` ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)). Not seen on the other models |

Pause shows as state `clean` with motionState `pause`. A stop from the app or button is `idle` + `app`/`button`, never `workComplete`, so a "finished" event can key on `workComplete` alone. A dirty-pad stop (`bpc`) isn't a finish either: the window may not be done.

- `cleanState.router` is the current mode: `depth`, `auto`, `border`, `spot`, `return`, `control` seen. Pressing the W2 Pro Omni's mode button switched depth → auto, and `border` went 1 → 0 at the same time (*meaning unconfirmed*).
- A return from idle goes `idle` → `clean` with router `return`, then `idle` + `workComplete`. It isn't a new clean, so the integration doesn't fire `started` for it.
- `cleanState.motionState`: `pause` while idle before the run, `working` during it, and it **stays `working` after `workComplete`**. Don't use it to detect the end.
- `cleanState.duration` is the timed-clean setting, not elapsed time: it stayed `0` through a full untimed clean (20 polls over 2 minutes). No source of elapsed time on the robot is known.

## Commands

All of these were captured from the app on 2026-11-22, and the integration sends each of them. Start, pause, stop, return, every mode, volume and driving were tested from Home Assistant on the W2 Pro Omni; Mini 2 results are noted where known.

### `clean`

The main command. Request data: `{"act": <act>, "content": {...}}`.

| `act` | `content` the app sent | Result |
|---|---|---|
| `start` | `{"duration":0,"windowType":"inner","border":1,"type":"depth","direction":"normal"}` | Starts a clean, or switches mode mid-clean (no need to stop first). `onCleanInfo` state `clean`, trigger `app`, router = `type` |
| `pause` | `{"duration":0,"border":1,"type":"depth","direction":"normal"}` | motionState → `pause` (state stays `clean`) |
| `resume` | same as pause | motionState → `working` |
| `stop` | `{"type":"spot"}` | state → `idle`, trigger `app` (**not** `workComplete`) |

`content` fields for `start`:

| Field | Values seen | Meaning |
|---|---|---|
| `type` | `depth`, `border`, `spot`, `return` | Cleaning mode. `return` = go back (it ended with `workComplete` about a second later) |
| `border` | `0`, `1` | Edge cleaning on/off (*reading*; the app toggled it alongside mode changes) |
| `duration` | `0`, `5`, `10` | Timed clean in minutes: `10` = the app's 10-minute timed clean, `5` = the 5-minute clean (sent from Home Assistant, the robot ran it), `0` = until done. Echoed in `cleanState.duration` |
| `windowType` | `inner` | Only `inner` seen; absent for `spot` and `return` |
| `direction` | `normal`, `left`, `right` | Starting direction (*reading*; the integration always sends `normal`) |

What the integration sends: `start` with the content above for the chosen mode (`windowType` only for `depth` and `border`); `pause`, `resume` and `stop` with the current mode, border, duration and direction from the last status; return as `start` with `{"type":"return","border":0,"duration":0}`.

**No reply frame:** the robot never answers `clean` with a reply (0 replies to the app's 14 requests). It pushes `onCleanInfo` within about 0.3 s instead, so the integration waits for that push.

**Mini 2:** start (once on the glass, also from idle after a button clean), pause, stop and return work. `depth` stays `depth`, but `border` and `spot` are echoed, then about 0.1 s later `onCleanInfo` reports router `auto`. Its app lists the modes Quick, Deep, Edge, Thorough, Spot and Remote control, so some `type` names may differ from the W2 Pro Omni's. Before the robot is on the glass, `clean start` gets no `onCleanInfo` at all, whatever the content.

### Other commands

| Command | Data | Reply | Notes |
|---|---|---|---|
| `setVoice` | `{"value": 0-63}` | `{using, support, value}` | Voice volume. The app sent 7, 14, 21. A 0-100 sweep: 0-63 accepted and echoed, anything higher clamped to 63. The robot beeps at the new volume each time. Works on the Mini 2 |
| `setVoice` | `{"using": "<language>"}` | `{using, support, value}` | Voice language. Any language in `support` is accepted, echoed and kept, but the robot goes silent unless it's the installed one. See [Voice language](#voice-language) |
| `setSprayInfo` | `{"auto": 0 \| 1}` | `{auto}` | Automatic spraying off/on |
| `sprayWater` | `{"direction": "auto"}` | `{success: 1}` | Spray once now. Works on the Mini 2 |
| `wheelsStart` | `{"direction": "forward" \| "backward"}` | `code 0` | Wheel cleaning: spins the treads in that direction for about 5 s, then they stop by themselves (tested 2026-11-26 with the robot off the glass, held). No push before, during or after, and no stop command is needed. Sending the other direction mid-spin reverses the treads right away and restarts the timer. The integration offers it only while the robot isn't on the glass |
| `wheelMove` | `{"angle": <deg>, "speed": 1-3, "act": "move"}` | none | Remote-control driving. See [Remote control](#remote-control). Works on the Mini 2 |
| `getBuryData` | `{}` | lifetime statistics | See [Lifetime statistics](#lifetime-statistics-getburydata) |
| `XLog` | `{"level","tag","message"}` | | The app sends its own log lines to the robot. The integration doesn't |

## Push events

| Event | Data | When |
|---|---|---|
| `onBatteryInfo` | same as `getBatteryInfo` | Right after connecting; charging stopped; level dropped 5 → 4 |
| `onCleanInfo` | same as `getCleanInfo` | Clean started, mode changed, paused, stopped, finished, driving started and ended |
| `onAdsorption` | `adsorption` | Suction turned on at start |
| `onGlassType` | `type`, `area` | Shortly after start |
| `onSprayInfo` | `auto`, `water` | Mid-clean; `water: 0` = **out of water** (the robot's voice said so at the same moment). Never sent with water present: nothing after a refill, a clean start, a manual spray, or a finished clean with a full tank. `water` can't be polled: `getSprayInfo` only returns `auto` |
| `onCollision` | `direction` | Always `{"direction": "br,"}`, whichever edge, corner or bumper was hit, so it doesn't say which side. The trailing comma suggests a list. *Reading:* `br` means "bumper". The W1 Pro never sent it, even with its bumpers pressed during a clean ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)) |
| `onError` | `code` | Mini 2: `3007` twice when unplugged on the glass (see [Errors](#errors)). W1 Pro: `3022` when unplugged, then `[0]` once it clears |

## Lifetime statistics: `getBuryData`

Request data `{}`. W2 Pro Omni reply from 2026-11-22:

```
glass_count [24,0,20,0,0]      glass_scale [2,11,2,18,0]     glass_area 1600
clean_sum [15,0,93,0,0,0,0,41,67]   key_count [1,11,6,0,140,0]   lowBattery [0,0,0,0,0]
battery_temp [293,306]   finally_mode [0,0]   advise_cuccess 1388
charge_count 31   no_water_count 6   fall_count 0   fall_Time 0   motor_die_count 0
err_data: three arrays of 13 (one value, 1763942912, looks like a Unix timestamp)
```

The Mini 2 sends the same keys with two differences: `low_battery` instead of `lowBattery`, and `clean_sum` has 5 positions instead of 9. After an unplug on the glass, its `low_battery[0]` held a timestamp about 30 s after the unplug.

The W1 Pro sends different keys ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)): `powerCount`, `cleanCount`, `day_count`, `rtc_error`, `errorTable`, `powerClock`, `cleanDuration`, `adsorption_duration`, `adsorption_total_times`, `glass_size`, `FrameCount`, `NoFrameCount`, `error_duration` and `NoWaterTimes`. Its owner reports that `NoWaterTimes` is the out-of-water count, `cleanCount` goes up by 1 when a clean starts, and `powerCount` goes up when the robot is switched on. It has no charge or fall count. *Assumed:* `NoWaterTimes` is a plain number like the W2 Pro Omni's `no_water_count`; we haven't seen its value.

The W1 Pro's `errorTable` is 8 rows of 8 numbers. The 5th row went up when its owner unplugged it (error `3022`). They think the 6th row is error `3016`, by elimination. *Not known:* what the columns mean.

The integration shows `charge_count`, `no_water_count` (`NoWaterTimes` on the W1 Pro) and `fall_count` as sensors, since their names say what they count. Diagnostics include the whole reply, to help decode the rest. *Not known:* what most array positions mean, the unit of `glass_area`, what the two `battery_temp` values are, and what `motor_die_count` counts.

Second W2 Pro Omni reading, 2026-11-23 about 4:45 PM local (robot indoors, about 68 °F; 62 °F outside), compared with the first:

| Field | 2026-11-22 | 2026-11-23 | Reading |
|---|---|---|---|
| `no_water_count` | 6 | 8 | Up by 2, and the robot reported out of water twice in between. **Confirmed** as the out-of-water count |
| `charge_count` | 31 | 35 | Several plug-ins in between, consistent with a charge count |
| `battery_temp` | [293, 306] | [293, 306] | **Kelvin**: 20 °C / 68 °F and 33 °C / 91 °F. Tenths of a degree Celsius would mean the battery never read below 84 °F, even after the robot sat outside at 62 °F. Unchanged after cleans, a charge and time outside, so not a live temperature. *Not known:* whether it's the lifetime low and high or values saved at some event |
| `glass_count` | [24,0,20,0,0] | [34,0,29,0,0] | Positions 0 and 2 grew by 10 and 9 |
| `glass_scale` | [2,11,2,18,0] | [2,11,2,29,0] | Position 3 grew by 11 |
| `clean_sum` | [15,0,93,0,0,0,0,41,67] | [17,0,94,3,0,0,0,41,76] | Positions 0, 2, 3 and 8 grew |
| `key_count` | [1,11,6,0,140,0] | [1,11,10,0,150,0] | Button presses, mapped below |
| `finally_mode` | [0,0] | [0,3] | |
| `advise_cuccess` | 1388 | 1452 | |
| `err_data` | | | Three rows of 13. *Reading:* per error type, rows 0 and 2 a count and row 1 the Unix time it last happened. Position 4: 2 times, last 2025-11-24 00:08 UTC. Position 2 is new: 2 times, last 2026-11-22 21:39 UTC (during the first tests) |

**`key_count` mapped** on the W2 Pro Omni (2026-11-23, pressing each button and reading again with `tools/winbot_keys.py`):

| Position | Button | Live message when pressed |
|---|---|---|
| 0 | not one of the W2 Pro Omni's four buttons (value 1) | |
| 1 | Power (+2 for off and on) | None; the robot just stops or starts advertising |
| 2 | Cleaning mode (+1 per press) | `onCleanInfo` with the new `router` |
| 3 | not one of the four (value 0) | |
| 4 | Cable reel (+1 per press) | **None**: the counter is the only trace |
| 5 | not one of the four (value 0) | |

The start/pause button isn't counted anywhere in `key_count`; it shows up live as `onCleanInfo` state `clean` / `idle` with trigger `button`. Positions 0, 3 and 5 may be buttons on other models or on the station.

## Remote control

The ECOVACS HOME app needs a cloud account and an internet connection even to drive the robot over Bluetooth, so the integration's `ecovacs_winbot.drive` action replaces the app's joystick entirely.

From an app capture (2026-11-22) and `tools/winbot_drive.py` on the window (2026-11-23, W2 Pro Omni attached to the glass):

- The app sends `wheelMove {"angle": <n>, "speed": 2, "act": "move"}` about every 100 ms while the joystick is held, and the robot doesn't reply.
- The robot pushes `onCleanInfo` state `move`, router `control`, trigger `app` about 0.2 s after the first `wheelMove`.
- **It stops by itself.** About 1.1 to 1.3 s after the last `wheelMove` it pushes state `idle` (router back to `auto`), in all 14 runs (speeds 1 to 5, bursts of 0.5 to 2 s). So a dropped connection mid-move leaves it stopped within about a second, and no stop message is needed.
- **`angle` is a direction on the window, in degrees:** 360 up, 180 down, 90 right, 270 left, and in between works too (45 drove diagonally to the upper right). The robot first turns to face that way, then drives. It may reverse instead of turning around: facing right, 270 made it back up to the left.
- **`speed` is 1 to 3**, faster as it goes up (the app sends 2). 4 and 5 were accepted but looked slower than 3, so values above 3 seem to fall back to a slower speed.
- **Collisions:** each hit while driving gave one `onCollision` `br,` and the robot went idle about a second later. Once, left pressed against the right edge, it repeated about once a second; bumper taps while it sat idle may report nothing.
- **During a clean** (2026-12-12, W2 Pro Omni, twice, from Home Assistant): a drive switches the robot from `clean` to `move` right away, and about a second after the drive it goes `idle` with trigger `app`. The clean doesn't resume.

The `drive` action, on the vacuum entity, takes `angle` (0 to 360), `speed` (1 to 3, default 2) and `duration` (0 to 10 seconds, default 1), repeats `wheelMove` every 100 ms for the duration, then stops. It sends 360 for an angle of 0, since 360 is what the app sends. It was tested from Home Assistant with the README's D-pad card (2026-11-26). Home Assistant's dashboard has no hold-to-drive control, so from a dashboard each press is one drive of a fixed length, not the app's continuous joystick.

## Observations

### First full clean (W2 Pro Omni, 2026-11-22, about 4 minutes)

```
12:32:22 onCleanInfo   state=clean trigger=button router=depth motionState=working
12:32:23 onAdsorption  "1"
12:32:47 onGlassType   type=0 area=0
12:32:56 onBatteryInfo value 5 -> 4
12:34:38 onCleanInfo   router depth -> auto, border 1 -> 0   (mode button pressed)
12:35:15 onSprayInfo   auto=1 water=0   (voice prompt: out of water)
12:36:10 onCleanInfo   state=idle trigger=workComplete
```

A `getInfo` poll every 10 s saw every change within one interval.

### Switching off on the charger (2026-11-23)

The W2 Pro Omni was plugged in already full (battery LEDs steady, which on this robot means full; blinking means charging), with Home Assistant connected through a Bluetooth proxy. About 10 minutes later the robot switched itself off: the LEDs went dark, Home Assistant's connection dropped, reconnect attempts got no answer, and it stopped advertising. So the robot powers off by itself once it's full, and an open connection doesn't keep it on. One test so far; how long it waits after reaching full from a lower charge isn't known.

### Unplugged on the glass (Mini 2, #7)

Unplugged mid-clean while on the glass, the Mini 2 kept going on its backup battery, pushed `onError` `3007` twice, and then stopped answering on the open connection. Only a new connection saw the change (`isEnergize: 0, isLow: 1`, errors `[3007, 3007, 3022]`). So when the robot stops answering, the integration disconnects, and the next check reconnects. Off the glass, the Mini 2 switches off at once when unplugged.

## Voice language

Tested on the W2 Pro Omni (2026-12-12):

- The robot holds **one voice pack at a time**. The ECOVACS HOME app downloads a new language from Ecovacs's servers and sends it to the robot (presumably over Bluetooth, since the robot has no other link to the phone), which is slow and replaces the old pack. `VVER` changes with it.
- `setVoice {"using": "de"}` on the English pack was accepted, and `getVoice` read `de` afterwards, but the robot went silent: no prompts, no error. The same happened with `es`. Setting `en` again brought the voice back, with the welcome prompt.
- After the app installed Spanish, `using` read `es`, and `setVoice {"using": "en"}` made the robot silent until it was set back to `es`. Downloading English again in the app brought English back, as `VVER` `100.2.8` rather than the original `10.0.8`.

So `setVoice` with `using` can only mute the robot, and the integration doesn't offer a language select.

## Winbot Mini 2 differences

| | W2 Pro Omni | Mini 2 |
|---|---|---|
| Connectivity | Bluetooth only | Bluetooth only |
| Battery level (`value`) | 5-step level | None; backup battery only |
| `isEnergize` | Always 1 | Follows the plug |
| Firmware | `SVER` | `getOTAStatus.ver` only |
| `getGlassType` | Yes | No |
| `getCastersInfo`, `posture` | No | Yes |
| `border` / `spot` modes | Stay as sent | Fall back to `auto` about 0.1 s after start |
| Reply CRCs | Always valid in captures | Sometimes bad |
| `getBuryData` | `lowBattery`, 9-position `clean_sum` | `low_battery`, 5-position `clean_sum` |

## Winbot W1 Pro differences

As reported by one owner ([#30](https://github.com/vemboy200/ha-ecovacs-winbot/issues/30)):

| | W2 Pro Omni | W1 Pro |
|---|---|---|
| MAC in the advertisement | Normal byte order | Reversed |
| Battery level (`value`) | 5-step level | Percentage while unplugged, 0 while plugged in |
| `isCharging` | Follows the plug | Never sent |
| `isEnergize` | Always 1 | Follows the plug |
| `onCollision` | On each hit | Never seen |
| Trigger `alert` | Never seen | Sent with errors |
| `getBuryData` | See [Lifetime statistics](#lifetime-statistics-getburydata) | Different keys, no charge or fall count |

Its owner reports that start, stop, spray, driving, automatic spraying and volume all work with the commands above.

## Not yet known

- The Mini 2's mode names: an app capture of each of its modes (Quick, Deep, Edge, Thorough, Spot) would settle why `border` and `spot` fall back to `auto`.
- What most error codes mean (is `3016` on the W1 Pro "stuck"?), which `state` comes with the `alert` trigger, and other `state` / `trigger` values (error, fell off, low battery).
- What `border`, `direction` and `glass_type` values do, and what `water` reads when the tank has water.
- What `wheelsStart` does while the robot is on the glass (only tested off it), and what `wheelMove` does during a clean.
- Whether the app varies `speed` with how far the joystick is pushed, whether it sends anything on release, and whether other `wheelMove` `act` values exist.
- Whether the station (`WINBASE`) has anything useful.
