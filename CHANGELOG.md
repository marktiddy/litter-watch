# Changelog

Versions follow [semantic versioning](https://semver.org): MAJOR.MINOR.PATCH.
Patch = fixes, minor = new features (settings keep working), major = something you need to reconfigure.

## 0.7.2
- Safer with slow or busy AI servers:
  - only one picture is sent to Ollama at a time; a watching look is skipped (not queued) while the AI is busy;
  - quick "is the cat there?" looks time out after 90 s;
  - a visit is never dropped as "probably a person" unless the AI actually answered at least two looks and saw
    no cat. Visits the AI could not check are kept and marked `unverified`.
- "Look at the cat every" now defaults to 15 s.
- The Last cat / Last litter photos show the last saved photo after a restart instead of a broken image.

## 0.7.1
- A cat's weight only uses readings from visits where LitterWatch itself knows which cat it was (camera AI,
  a manual correction, or a single cat). When the litter box's own pet guess (based on weight) decided, the
  reading stays on the visit but is not credited to that cat, so similar-weight cats can't swap weights.

## 0.7.0
- Poo spotting during the visit: while a cat is in the box the AI now looks every 10 s (setting "Look at the
  cat every") and looks for fresh poo before it is buried. A confident sighting counts and its frame is kept
  as the visit's poo photo.
- Every visit gets an `outcome` that only reports what the camera actually saw: `poo`, `wee`, `poo_and_wee`,
  or `not_seen` (e.g. buried or too dark). Nothing is inferred from timing or the self-clean. It is in the
  `litter_watch_visit` event, the visit attributes and the CSV.
- Plain-English messages: "Goliath had a poo 💩 (3 min, 4.21 kg)", "Colbie had a wee (1 min)"; without a
  sighting simply "Colbie used the litter box (40 s)". "Nothing left behind" is gone.
- New per-cat sensors "poos today" and "wees today" (seen only). "Visits without business" is now called
  "Visits without a wee or poo" (entity ids are unchanged on existing installs); the blockage alert says
  which sources found nothing.
- Litter photos are analysed at a higher resolution.

## 0.6.3
- Health alert clears itself: alerts older than "Clear an alert automatically after" (default 24 h) stop
  counting. Set 0 to keep them until "Acknowledge alerts".
- The reason is visible: Health alert has `reason`, `since` and `cat` attributes, and a new "Latest alert"
  sensor shows the message as its state.

## 0.6.2
- The AI now says *where* the cat is (in the box, getting in, next to it, elsewhere). Only "in" or
  "getting in" counts, so a cat sitting beside the box (which the Popur's radar notices) is no longer a visit.
- New optional setting "Litter box area in the picture" (Visit detection): crop the camera picture to the box
  before the AI looks at it, e.g. 20,10,80,90 (left, top, right, bottom in %).

## 0.6.1
- Person vs cat: a visit started by the Popur's "cat present" (whose radar also sees people) only counts,
  notifies and raises alerts once there is proof a cat was there: the camera AI saw a cat, the Popur wrote a
  pet record (weight), something was left behind, or (straining pattern) a long stay the Popur reports as
  "left without business". Otherwise it waits up to 20 minutes for the Popur's record and is then dropped
  ("probably a person", see the Ignored detections sensor).
- Visit photos and notifications use a frame in which the AI actually saw the cat, not an empty box.

## 0.6.0
- New setting "Notify me about every visit" (Alerts section, off by default): one notification per visit
  with the cat's photo, e.g. "Goliath used the litter box: 3 min · did business · normal stool".

## 0.5.4
- A visit reported by an occupancy sensor (e.g. the Popur's "cat present") is never thrown away because
  the AI missed the cat in a dark night-vision picture.
- The AI prompt now explains black-and-white night vision and dark / long-haired cats, and only counts
  a cat in, on or leaning into the box.
- While a sensor says a cat is in, the camera keeps looking every 30 s. Once it has seen the cat and then
  twice sees no cat, the visit ends 15 s after the last sighting (`ended_by: camera_cat_gone`), so
  visits are no longer stretched by the Popur keeping "cat present" on. These looks also vote on which cat it is.
- Notifications: a "Send test notification" button; if the phone rejects the photo the alert is re-sent
  without it; if sending fails the alert appears as a Home Assistant notification with the error, and the
  last result is shown on the "Active alerts" sensor (`last_notification`).

## 0.5.3
- Popur S7 quirks handled (found on a real box):
  - the Popur only reports "cat left" when the cat did NOT go; after a productive visit "cat present"
    stays on until the clean. An automatic clean now ends the visit at (clean start − clean delay)
    and counts the visit as productive;
  - the Popur's per-pet record is written after the clean and its duration can be nonsense: records
    are matched to the visit up to 30 min after it ended, and durations over 30 min are ignored
    (no more 108-minute ghost visits);
  - "still in the box" waits an extra clean delay when a Popur is linked;
  - with a Popur linked, the AI saying "nothing new" on its own no longer counts as "nothing left behind".
- A Popur pet that is already linked to a cat by its entity is not added again under the Popur's name.
- New `litter_watch.rename_cat` action rewrites history to a new name; entities of cats removed from
  the list are deleted.

## 0.5.2
- Cross-checks a stuck "cat present" sensor (e.g. a cat sitting next to the Popur):
  - the Popur's own visit record ends the visit at the box's measured duration;
  - before a "still in the box" alert the camera checks twice; an empty box ends the visit instead of alerting.
- Long-visit checks use the box's duration when LitterWatch's is clearly inflated.
- Visits record how they ended (`ended_by`).

## 0.5.1
- Fixes for Home Assistant's hassfest validation (no angle brackets in settings text).
- MIT licence; GitHub Actions updated to current versions.

## 0.5.0
- Visits and alerts appear in Activity (logbook) as readable lines; clicking one opens Visit history.
- New "Visit history" picker with "History cat photo" and "History litter photo" images: look back at any of the last 60 visits and their photos.
- Visits recorded from the Popur alone now also fire `litter_watch_visit`.

## 0.4.0
- "Did the cat go?" now combines the Popur's verdict, an AI before/after photo comparison and the scale.
  Any source that sees a deposit wins, so a wrong "left without business" from the Popur no longer raises alerts.
- The clean litter after a Popur self-clean is photographed and used as the "before" picture.
- Visit attributes and the CSV log show what each source said (`litter_box_said_business`, `ai_said_business`).
- Releases are built and tested by GitHub Actions; HACS installs the release zip.

## 0.3.2
- Long-visit alerts are judged per cat (2.5× its usual visit length, 8 min floor) and ignore long digs that produced something.
- "Still in the box" live alert moved to 15 minutes.
- Permanent CSV visit log; per-cat "usual visit length" sensor.

## 0.3.1
- qwen3.5 as default model; thinking switched off for speed. Integration icon.

## 0.3.0
- Camera AI decides which cat it was (3 snapshots, majority vote, reference photos); litter box and weight are fallbacks.
- `litter_watch.set_cat` and `litter_watch.save_reference_photo` actions.

## 0.2.0
- Direct Popur S7 link: presence, pets, per-pet visit events, business outcome, cleaning.

## 0.1.0
- First version.
