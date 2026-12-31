# LitterWatch for Home Assistant

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=marktiddy&repository=litter-watch&category=integration)
[![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=litter_watch)
[![Buy me a coffee](https://img.shields.io/badge/Buy%20me%20a%20coffee-%E2%98%95-FFDD00)](https://buymeacoffee.com/marktiddy)

> ⚠️ **Beta.** LitterWatch is new and still being tuned on real litter boxes. Expect rough edges: visit timing,
> cat recognition (especially on dark night-vision pictures) and alert thresholds may need adjusting for your setup,
> and settings can change between versions (see the [changelog](CHANGELOG.md)). It is **not** a medical device:
> it can miss things or raise false alarms, so always trust your own eyes and your vet.
> Please [report problems](https://github.com/marktiddy/litter-watch/issues).

LitterWatch is a do-it-yourself version of an AI litter box camera. It runs entirely on your own hardware: an ordinary camera, Home Assistant and (optionally) a local Ollama vision model. Nothing goes to the cloud and there's no subscription.

> 🐾 **Works great with the Popur S7.** Pair it with the community [Popur S7 integration](https://github.com/BookCatKid/popur-s7-ha) and LitterWatch picks up your pets, their weights, whether each visit "produced" anything, and the self-clean cycle automatically. See [Popur S7 setup](#3-popur-s7-setup-keep-the-box-in-the-popur-app).

What it does:

- **Counts and times every visit**, for the box as a whole and for each cat
- **Works out which cat it was.** It uses the litter box's own per-pet sensors first, then weight, then AI on what the cat looks like
- **Tracks each cat's weight** (optional), from a smart litter box such as the Popur S7 or from DIY load cells
- **Photographs the litter after each visit.** It can ask a local AI model to flag diarrhoea, blood or hard pellets
- **Sends health alerts** for visits that are unusually long *for that cat* and produced nothing (straining), repeated unproductive visits, lots of visits in a short time (cystitis or a blockage), too many visits in a day, abnormal stool, and a cat that hasn't visited for a long time
- **Stores long-term statistics** in Home Assistant's history and statistics, so you can chart trends

> LitterWatch can tell you when something has changed. It is not a diagnosis. If a cat is straining and producing little or no urine, especially a male cat, treat it as an emergency and call your vet.

---

## 1. Install

**HACS (recommended).** Click this button to open the repository in your own Home Assistant's HACS:

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=marktiddy&repository=litter-watch&category=integration)

Or add it by hand: HACS → ⋮ → **Custom repositories** → `https://github.com/marktiddy/litter-watch`, type **Integration**. Then download **LitterWatch** and restart Home Assistant.

**Manual.** Download `litter_watch.zip` from the [latest release](https://github.com/marktiddy/litter-watch/releases/latest), unzip it into `/config/custom_components/litter_watch/`, and restart Home Assistant.

Then add the integration:

[![Add integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=litter_watch)

(Or go to **Settings → Devices & services → Add integration → LitterWatch**.)

Requires Home Assistant 2026.3 or newer.

**Using a Popur S7?** Install the [Popur S7 integration](https://github.com/BookCatKid/popur-s7-ha) first, then pick your litter box in LitterWatch's settings.

## 2. Settings

Everything except the camera is optional. You can change any of it later under **Configure**.

| Setting | What it's for |
|---|---|
| **Camera** | Points down into the box. Used for snapshots, AI checks and (as a fallback) motion detection. |
| **Popur S7 litter box** | Links a Popur S7 from the `popur_s7` integration: presence, cats, weight, outcome and cleaning are all wired up automatically (see section 3). |
| **Occupancy / cat present sensor** | The most reliable way to know when a visit starts and ends. Use the Popur S7 *Cat present* sensor, a Frigate `cat` occupancy sensor or an mmWave sensor. |
| **Cats** | One cat per line, written as `Name \| weight kg \| looks like \| entities`. Only the name is required. |
| **Visit detection** | End-of-visit delay, minimum visit length, and camera-motion fallback settings. |
| **Weight tracking** | Turns weight on or off, picks the sensor, and chooses between *the cat's weight after each visit* (smart boxes) and *live weight of the whole box* (DIY load cells). |
| **Local AI (Ollama)** | URL, model, and which checks to run: *confirm a cat is really there*, *identify cats by their looks*, *check the litter after each visit*. |
| **Alerts** | Notify service (e.g. `notify.mobile_app_pixel_8`) and alert thresholds. Set a threshold to 0 to turn that alert off. |

How visits are detected, in order of preference: **occupancy sensor → live scale → camera motion**. The camera-motion fallback compares each frame with a picture of the empty box. It's good enough to get started, but a cat sitting perfectly still or heavily disturbed litter can confuse it.

### Example cat list

```
Mochi | 4.2 | grey tabby, white paws | sensor.popur_s7_mochi_last_visit, sensor.popur_s7_mochi_weight
Bean  | 5.6 | solid black
```

### Telling cats apart

The **Who decides which cat it was** setting (in the Local AI section) controls who gets the final say:

- **Camera AI first** (the default) is the right choice when your cats weigh about the same. Smart litter boxes, the Popur included, tell pets apart by weight, so their per-pet records are unreliable for cats of similar size. With this setting the box's guess is only used when the AI isn't sure.
- **Litter box first** and **Weight first** are for cats that differ clearly in weight.

How the AI decides:

1. **Three looks per visit.** Snapshots are taken at 4, 12 and 25 seconds, and each one is identified separately. A *high* answer counts double, a *medium* answer counts once, and a *low* answer is ignored. If the snapshots disagree, the AI returns "unknown" and the next source is used instead of guessing.
2. **Reference photos.** This makes the biggest difference for look-alike cats. Put one clear photo of each cat, taken from roughly the camera's angle, in `/media/litter_watch/reference/<name>.jpg` (for example `mochi.jpg`). These photos are sent to the model alongside each snapshot.
3. **Descriptions.** In the cat list, write what's different about each cat, for example `Mochi | | grey tabby, white chin, thick ringed tail`.
4. **Corrections.** If a visit gets the wrong cat, call the `litter_watch.set_cat` action with the cat's name (it fixes the latest visit, or a specific `visit_id`). Turn on `save_as_reference` to use that visit's snapshot as the cat's new reference photo. `litter_watch.save_reference_photo` does the same with the last cat snapshot.

Every visit stores what each source said (`ai_said`, `ai_votes`, `litter_box_said`), so you can check how often the Popur and the AI agree. The weight from the litter box always stays with the visit, so each cat's weight sensor follows the AI's choice of cat, not the box's.

## 3. Popur S7 setup (keep the box in the Popur app)

Once the S7 is paired with the Popur app, you can't move it to Smart Life or Tuya. You don't need to. The community [**Popur S7** integration](https://github.com/BookCatKid/popur-s7-ha) (`popur_s7`, 0.3.x) signs in with your Popur account and talks to the box over your LAN, with live MQTT pushes and a fall back to Popur's cloud.

1. Install and set up **Popur S7**. In the Popur app, under **Settings → Scale**, turn on **Detect pets** and **Track pet data**, and add your cats there.
2. In LitterWatch, pick the S7 under **Popur S7 litter box**. That's the only thing you need to set. LitterWatch then finds everything else itself:

| Popur entity | What LitterWatch does with it |
|---|---|
| *Cat present* | Starts and ends visits (you can leave the occupancy field empty) |
| *Pet visit* event, one per pet | Adds each pet as a cat automatically, and adds the weight and the box's own visit duration to the matching visit (matched by time; repeats are ignored). The Popur's choice of pet is used only as a fallback when the camera AI isn't sure (see *Telling cats apart*). |
| *Cat presence* (`cat_left` / `cat_done_business`) | Records whether each visit **produced anything**, and alerts after repeated unproductive visits |
| *Cleaning* | Takes the litter photo **immediately** when the rake starts, and ignores camera motion while the drum turns |
| *Cat weight* | Used if you turn on weight tracking without choosing another sensor |

3. Add a line to **Cats** for each cat with a description (`Mochi | | grey tabby, white chin`), and add reference photos (see *Telling cats apart*). The names must match the pet names in the Popur app.

Extra entities when a Popur is linked: **Visits without business today**, for the box and for each cat. There's also an alert, **Alert after this many visits without business** (default 3 within the frequent-visits window). Repeated unproductive trips are the classic sign of cystitis or a urinary blockage.

**People near the box.** The Popur's "cat present" uses radar, which can also see people. LitterWatch only counts a visit once it has proof of a cat: the camera saw one, the Popur recorded a pet weight, something was left behind, or a long stay that the Popur reports as "left without business". If the Popur keeps triggering on people, turn down its **Radar range** and **Radar sensitivity** (number entities on the Popur device).

Notes:

- Popur's per-pet records come from its cloud about 45 s after the cat leaves. LitterWatch fills them in when they arrive.
- If live MQTT is down, *Cat present* only updates every 60 s (the poll interval), so short visits can be missed. LitterWatch still records them from the Popur record, using the box's own duration, marked `detected_by: litter_box`.
- The S7 only allows one LAN session at a time. While the Popur app is open, updates can lag.
- I couldn't test against a real S7. The link was tested against the entity layout of `popur_s7` 0.3.3.

## 4. Local AI with Ollama

1. Install Ollama on a machine with a GPU, or at least plenty of RAM. Then pull a vision model:
   `ollama pull qwen3.5` (recommended; it is a vision model. Other options: `qwen2.5vl:7b`, `gemma3:12b`). Small models such as `moondream` are fine for "is there a cat?" but struggle to tell similar cats apart or to compare against reference photos.
2. Let Home Assistant reach it: set `OLLAMA_HOST=0.0.0.0` on that machine and restart Ollama.
3. In LitterWatch, set the URL to `http://<ollama-ip>:11434`. The settings screen checks the connection, and if the model isn't installed it lists the ones that are.

**Hardware.** A 7–12B vision model needs a GPU, or an Apple Silicon Mac, to answer in a few seconds. LitterWatch sends one
picture at a time. While a cat is in the box it looks every **15 s** by default (*Look at the cat every*), and it skips a
look if the AI is still busy. If your server takes more than about 10 s per picture, raise that setting. A slow or offline
AI never makes LitterWatch drop a visit: such visits are kept and marked `unverified`.

LitterWatch shrinks each image to 1024 px and sends it to Ollama, which must answer in JSON. A failed AI call never loses a visit; it's just recorded without the AI result. The **Ignored detections** diagnostic sensor shows the last AI error, if any.

## 5. Camera tips

- Mount the camera **above the box, looking down**, so it can see the litter surface.
- In the dark, IR night vision only gives a grey picture, so colour (blood) can't be judged. A small warm LED strip that switches on with the occupancy sensor makes a big difference.
- Snapshots are saved to `/media/litter_watch/<box>/<date>/` and deleted after the retention period (14 days by default). You can browse them in **Media → Local media**.

- **Crop to the box.** If the camera also sees the room, set **Litter box area in the picture** (Visit detection
  settings) to four percentages: left, top, right, bottom. For example, `20,10,80,90` keeps the middle of the picture.
  The AI then only judges the box itself, and a cat sitting next to it isn't counted as a visit.

## 6. Entities

For the box: *Cat in box*, *Health alert*, *Visits today*, *Time in box today*, *Average visits per day*, *Last visit*, *Last visit duration*, *Last cat*, *Litter check* (`normal`, `soft`, `diarrhea`, `hard_pellets`, `blood`, `none_visible`…), *Active alerts*, *Last cat snapshot* and *Last litter snapshot* images, *Monitoring* switch, and buttons for *Check litter now*, *Acknowledge alerts* and *Pause 15 min for cleaning*.

With a live scale you also get *Litter weight*, *Last deposit* and a *Tare scale* button.

For each cat: *visits today*, *time in box today*, *average visits per day*, *last visit*, and *weight* when weight data is available.

Events you can use in automations:

- `litter_watch_visit` fires after each visit has been analysed, with the full visit record
- `litter_watch_alert` fires for every alert, with `type`, `cat`, `message` and `image`

### Example: push the litter photo with any alert

```yaml
automation:
  - alias: Litter alert with photo
    triggers:
      - trigger: event
        event_type: litter_watch_alert
    actions:
      - action: notify.mobile_app_pixel_8
        data:
          title: "🐾 {{ trigger.event.data.box }}"
          message: "{{ trigger.event.data.message }}"
          data:
            image: "{{ trigger.event.data.image }}"
```

(If you set a notify service in the settings, LitterWatch already does this for you.)

### Automations: what each visit produced

Every `litter_watch_visit` event has an `outcome` that only reports what the camera actually **saw**:
`poo`, `wee`, `poo_and_wee`, or `not_seen` (buried, too dark, or nothing there). LitterWatch never guesses
from timing or the self-clean. For example, to get a notification for every poo:

```yaml
triggers:
  - trigger: event
    event_type: litter_watch_visit
conditions:
  - condition: template
    value_template: "{{ trigger.event.data.outcome in ['poo', 'poo_and_wee'] }}"
actions:
  - action: notify.mobile_app_your_phone
    data:
      message: "💩 {{ trigger.event.data.cat }} had a poo"
      data:
        image: "{{ trigger.event.data.poo_snapshot or trigger.event.data.litter_snapshot }}"
```

Poo is looked for **during** the visit (the AI looks every 10 s while the cat is in the box, before it buries
anything) and again in the litter photo afterwards. A clear view of the litter and a little light at night
make the biggest difference.

## 7. Dashboard

Replace `litter_box` with your box's name and `mochi` with your cat's.

```yaml
type: vertical-stack
cards:
  - type: tile
    entity: binary_sensor.litter_box_health_alert
    tap_action: { action: more-info }
  - type: glance
    entities:
      - entity: sensor.litter_box_visits_today
        name: Today
      - entity: sensor.litter_box_average_visits_per_day
        name: Avg / day
      - entity: sensor.litter_box_litter_check
        name: Litter
      - entity: sensor.litter_box_last_cat
        name: Last cat
  - type: picture-entity
    entity: image.litter_box_last_litter_snapshot
    show_state: false
  - type: statistics-graph
    title: Visits per day
    chart_type: bar
    period: day
    stat_types: [change]
    entities:
      - sensor.litter_box_mochi_visits_today
      - sensor.litter_box_bean_visits_today
  - type: history-graph
    title: Weight
    hours_to_show: 720
    entities:
      - sensor.litter_box_mochi_weight
      - sensor.litter_box_bean_weight
  - type: entities
    entities:
      - switch.litter_box_monitoring
      - button.litter_box_pause_15_min_for_cleaning
      - button.litter_box_check_litter_now
      - button.litter_box_acknowledge_alerts
```

### Looking back at a visit

- **Activity** shows every visit as a readable line, for example *Mochi used the litter box: 3 min · did business · normal stool · 4.21 kg*. Alerts are listed there too. Clicking an entry opens **Visit history**.
- **Visit history** (a dropdown) lists the last 60 visits, newest first. Pick one and the **History cat photo** and **History litter photo** images show that visit's pictures. Its details (cat, how it was identified, weight, outcome, litter notes) appear as attributes. While the newest visit is selected, it follows new visits automatically.

Dashboard card:

```yaml
type: vertical-stack
cards:
  - type: entities
    entities:
      - entity: select.litter_box_visit_history
        name: Visit
  - type: horizontal-stack
    cards:
      - type: picture-entity
        entity: image.litter_box_history_cat_photo
        name: Cat
      - type: picture-entity
        entity: image.litter_box_history_litter_photo
        name: Litter
```

Photos are deleted after the retention period (14 days by default). After that, the visit is still listed but has no picture.

## 8. Long visits and diggers

Some cats dig for minutes, so a fixed time limit gives false alarms. A visit only counts as long when **all** of these are true:

- it's longer than **Long visit: never alert below** (8 minutes by default)
- it's longer than **2.5 times that cat's usual visit length**. This is learned over the last 2 weeks and shown in the *usual visit length* sensor for each cat. It kicks in once the cat has 5 visits.
- with a Popur linked, the cat **didn't do anything**. A long dig that ended with business never triggers an alert.

**Did the cat actually go?** LitterWatch combines up to three sources:

- the Popur's own verdict
- the AI comparing a *before* photo with an *after* photo. The before photo is the clean litter after the last self-clean, or the litter after the previous visit.
- the scale, on a DIY live scale (10 g or more added)

If any source sees a deposit, the visit counts as productive. A visit only counts as "nothing left behind" when at least one source says so and none says otherwise. That way, a wrong "left without business" from the Popur doesn't raise alerts. Each visit shows what every source said (`litter_box_said_business`, `ai_said_business`).

There's a separate live alert if a cat is **still in the box after 15 minutes** (*Alert while a cat is still in the box after*). Set it to 0 to turn it off.

## 9. Where your data is kept

Everything stays on your Home Assistant:

| What | Where | How long |
|---|---|---|
| Every visit, with all its details | `/config/.storage/litter_watch.<id>` (what the sensors use) | 45 days |
| **Permanent visit log** | `/config/litter_watch/<box>_visits.csv`, one row per visit added about 20 minutes after it (so late Popur data is included). Opens in Excel or Google Sheets. | Forever. Turn it off with *Keep a permanent visit log*. |
| Visits per day, time in box, weights, usual visit length | Home Assistant long-term statistics (the sensors have state classes) | Forever. Use statistics-graph cards. |
| Sensor history | Recorder database | Your recorder setting (10 days by default) |
| Every visit and alert as an event (`litter_watch_visit`, `litter_watch_alert`) | Recorder and logbook | Your recorder setting |
| Snapshots | `/media/litter_watch/<box>/<date>/` | 14 days by default |

The CSV log is written once per visit and isn't rewritten afterwards. If you later correct a visit with `litter_watch.set_cat`, the correction appears in the sensors but not in rows that are already in the CSV.

## 10. Updating and releases

Versions follow MAJOR.MINOR.PATCH and are listed in `CHANGELOG.md`. To release a new version:

1. Add a `## 0.4.1` section to `CHANGELOG.md` describing what changed.
2. Run `./scripts/release.sh 0.4.1`. It sets the version in `manifest.json`, commits, tags `v0.4.1` and pushes.
3. GitHub Actions then runs the tests, checks that the tag matches the manifest, builds `litter_watch.zip` and publishes a GitHub release using your changelog text. HACS installs that zip.

Pushes and pull requests are also checked by the **Validate** workflow: the tests, hassfest (Home Assistant's own checker) and HACS validation.

Home Assistant only loads integration code when it starts, so a code update needs a restart. HACS shows a **Restart required** notification you can tap to restart. Settings changes take effect immediately with no restart.

## 11. Housekeeping

- Press **Pause 15 min for cleaning** before you scoop or top up the litter, so it isn't counted as a visit. In live-scale mode, the weight after the pause becomes the new empty-box weight.
- Visit history is kept for 45 days (in `.storage/litter_watch.<id>`). Long-term trends are kept in Home Assistant's statistics.
- Development: `pip install pytest-homeassistant-custom-component` and then `pytest`.

---

## Support

If LitterWatch helps keep your cats healthy, you can [buy me a coffee ☕](https://buymeacoffee.com/marktiddy). More Home Assistant guides are in [home-assistant-tutorials](https://github.com/marktiddy/home-assistant-tutorials).

Found a bug or have an idea? [Open an issue](https://github.com/marktiddy/litter-watch/issues).
