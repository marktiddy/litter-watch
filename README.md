# LitterWatch for Home Assistant

LitterWatch is a do-it-yourself version of an AI litter box camera. It runs entirely on your own hardware: an ordinary camera, Home Assistant and (optionally) a local Ollama vision model. Nothing goes to the cloud and there's no subscription.

What it does:

- **Counts and times every visit**, for the box as a whole and for each cat
- **Works out which cat it was.** It uses the litter box's own per-pet sensors first, then weight, then AI on what the cat looks like
- **Tracks each cat's weight** (optional), from a smart litter box such as the Popur S7 or from DIY load cells
- **Photographs the litter after each visit.** It can ask a local AI model to flag diarrhoea, blood or hard pellets
- **Sends health alerts** for very long visits (straining), lots of visits in a short time (cystitis or a blockage), too many visits in a day, abnormal stool, and a cat that hasn't visited for a long time
- **Stores long-term statistics** in Home Assistant's history and statistics, so you can chart trends

> LitterWatch can tell you when something has changed. It is not a diagnosis. If a cat is straining and producing little or no urine, especially a male cat, treat it as an emergency and call your vet.

---

## 1. Install

**HACS (custom repository):** HACS → ⋮ → *Custom repositories* → add this repo as an *Integration* → install **LitterWatch** → restart Home Assistant.

**Manual:** copy `custom_components/litter_watch` into `/config/custom_components/` and restart.

Then go to **Settings → Devices & services → Add integration → LitterWatch**.

Requires Home Assistant 2025.3 or newer.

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

LitterWatch shrinks each image to 1024 px and sends it to Ollama, which must answer in JSON. A failed AI call never loses a visit; it's just recorded without the AI result. The **Ignored detections** diagnostic sensor shows the last AI error, if any.

## 5. Camera tips

- Mount the camera **above the box, looking down**, so it can see the litter surface.
- In the dark, IR night vision only gives a grey picture, so colour (blood) can't be judged. A small warm LED strip that switches on with the occupancy sensor makes a big difference.
- Snapshots are saved to `/media/litter_watch/<box>/<date>/` and deleted after the retention period (14 days by default). You can browse them in **Media → Local media**.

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

## 8. Housekeeping

- Press **Pause 15 min for cleaning** before you scoop or top up the litter, so it isn't counted as a visit. In live-scale mode, the weight after the pause becomes the new empty-box weight.
- Visit history is kept for 45 days (in `.storage/litter_watch.<id>`). Long-term trends are kept in Home Assistant's statistics.
- Development: `pip install pytest-homeassistant-custom-component` and then `pytest`.
