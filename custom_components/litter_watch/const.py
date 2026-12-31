"""Constants for LitterWatch."""

from __future__ import annotations

DOMAIN = "litter_watch"
STORAGE_VERSION = 1
HISTORY_DAYS = 45

# --- basic ---------------------------------------------------------------
CONF_NAME = "name"
CONF_CAMERA = "camera_entity"
CONF_PRESENCE = "presence_entity"
CONF_CATS = "cats"
CONF_POPUR_DEVICE = "popur_device"
CONF_ID_PRIORITY = "identify_priority"

ID_AI = "ai"  # camera AI decides, litter box / weight only as fallback
ID_LITTER_BOX = "litter_box"  # the litter box's own pet attribution wins
ID_WEIGHT = "weight"  # LitterWatch's weight matching wins
REFERENCE_FOLDER = "reference"  # /media/litter_watch/reference/<cat>.jpg
AI_SNAPSHOT_TIMES = (4, 12, 25)  # seconds into a visit
TRACK_START = 35  # after the first looks, keep looking (CONF_LOOK_INTERVAL) until the cat leaves
TRACK_MAX = 30 * 60
LOOK_TIMEOUT = 90  # a quick "is the cat there?" look; the litter check may take longer
CONFIRM_WAIT = 20 * 60  # how long a visit nobody saw a cat in may wait for the litter box's own record

# --- detection section -----------------------------------------------------
SECTION_DETECTION = "detection"
CONF_PRESENCE_OFF_DELAY = "presence_off_delay"
CONF_MIN_VISIT = "min_visit_seconds"
CONF_CAMERA_MOTION = "camera_motion"
CONF_POLL_INTERVAL = "camera_poll_interval"
CONF_SENSITIVITY = "camera_sensitivity"
CONF_CROP = "camera_crop"  # "left,top,right,bottom" in % of the picture: where the litter box is

# --- weight section --------------------------------------------------------
SECTION_WEIGHT = "weight"
CONF_WEIGHT_ENABLED = "weight_enabled"
CONF_WEIGHT_ENTITY = "weight_entity"
CONF_WEIGHT_MODE = "weight_mode"
CONF_MIN_CAT_WEIGHT = "min_cat_weight"
CONF_MAX_CAT_WEIGHT = "max_cat_weight"
CONF_WEIGHT_TOLERANCE = "weight_tolerance"

WEIGHT_MODE_SCALE = "scale"  # live weight of the whole box (DIY load cells)
WEIGHT_MODE_CAT = "cat_weight"  # device reports the cat's weight after a visit (Popur S7, Litter-Robot...)

# --- AI section --------------------------------------------------------------
SECTION_AI = "ai"
CONF_OLLAMA_URL = "ollama_url"
CONF_OLLAMA_MODEL = "ollama_model"
CONF_AI_VERIFY = "ai_verify_visits"
CONF_AI_IDENTIFY = "ai_identify_cats"
CONF_AI_STOOL = "ai_analyze_stool"
CONF_ANALYSIS_DELAY = "analysis_delay"
CONF_LOOK_INTERVAL = "look_interval"  # seconds between looks while a cat is in the box

# --- alerts section ----------------------------------------------------------
SECTION_ALERTS = "alerts"
CONF_NOTIFY = "notify_service"
CONF_NOTIFY_VISITS = "notify_every_visit"
CONF_LONG_VISIT = "long_visit_minutes"  # floor for the "unusually long" check
CONF_STUCK_MINUTES = "still_in_box_minutes"  # live alert while the cat is still in there
CONF_CSV_LOG = "csv_log"
LONG_VISIT_FACTOR = 2.5  # this many times the cat's usual visit length
TYPICAL_DAYS = 14
TYPICAL_MIN_VISITS = 5
CONF_FREQ_COUNT = "frequent_visits_count"
CONF_FREQ_WINDOW = "frequent_visits_window"
CONF_MAX_DAILY = "max_daily_visits"
CONF_NO_BUSINESS_COUNT = "no_business_count"
CONF_NO_VISIT_HOURS = "no_visit_hours"
CONF_RETENTION = "snapshot_retention_days"
CONF_ALERT_HOURS = "alert_active_hours"  # an alert clears itself after this long (0 = until acknowledged)

SECTIONS: dict[str, list[str]] = {
    SECTION_DETECTION: [
        CONF_PRESENCE_OFF_DELAY,
        CONF_MIN_VISIT,
        CONF_CAMERA_MOTION,
        CONF_POLL_INTERVAL,
        CONF_SENSITIVITY,
        CONF_CROP,
    ],
    SECTION_WEIGHT: [
        CONF_WEIGHT_ENABLED,
        CONF_WEIGHT_ENTITY,
        CONF_WEIGHT_MODE,
        CONF_MIN_CAT_WEIGHT,
        CONF_MAX_CAT_WEIGHT,
        CONF_WEIGHT_TOLERANCE,
    ],
    SECTION_AI: [
        CONF_OLLAMA_URL,
        CONF_OLLAMA_MODEL,
        CONF_AI_VERIFY,
        CONF_AI_IDENTIFY,
        CONF_AI_STOOL,
        CONF_ANALYSIS_DELAY,
        CONF_LOOK_INTERVAL,
    ],
    SECTION_ALERTS: [
        CONF_NOTIFY,
        CONF_NOTIFY_VISITS,
        CONF_LONG_VISIT,
        CONF_STUCK_MINUTES,
        CONF_FREQ_COUNT,
        CONF_FREQ_WINDOW,
        CONF_NO_BUSINESS_COUNT,
        CONF_MAX_DAILY,
        CONF_NO_VISIT_HOURS,
        CONF_ALERT_HOURS,
        CONF_RETENTION,
        CONF_CSV_LOG,
    ],
}

# Optional keys that may be cleared by the user (absent => None)
OPTIONAL_KEYS = (CONF_CROP, CONF_POPUR_DEVICE, CONF_PRESENCE, CONF_WEIGHT_ENTITY, CONF_OLLAMA_URL, CONF_NOTIFY)

DEFAULTS: dict = {
    CONF_NAME: "Litter box",
    CONF_CAMERA: None,
    CONF_PRESENCE: None,
    CONF_POPUR_DEVICE: None,
    CONF_CATS: "",
    CONF_ID_PRIORITY: ID_AI,
    CONF_PRESENCE_OFF_DELAY: 20,
    CONF_MIN_VISIT: 10,
    CONF_CAMERA_MOTION: True,
    CONF_POLL_INTERVAL: 2,
    CONF_SENSITIVITY: 6,
    CONF_CROP: None,
    CONF_WEIGHT_ENABLED: False,
    CONF_WEIGHT_ENTITY: None,
    CONF_WEIGHT_MODE: WEIGHT_MODE_CAT,
    CONF_MIN_CAT_WEIGHT: 1.0,
    CONF_MAX_CAT_WEIGHT: 12.0,
    CONF_WEIGHT_TOLERANCE: 0.5,
    CONF_OLLAMA_URL: None,
    CONF_OLLAMA_MODEL: "qwen3.5",
    CONF_AI_VERIFY: True,
    CONF_AI_IDENTIFY: True,
    CONF_AI_STOOL: True,
    CONF_ANALYSIS_DELAY: 15,
    CONF_LOOK_INTERVAL: 15,
    CONF_NOTIFY: None,
    CONF_NOTIFY_VISITS: False,
    CONF_LONG_VISIT: 8.0,
    CONF_STUCK_MINUTES: 15.0,
    CONF_CSV_LOG: True,
    CONF_FREQ_COUNT: 4,
    CONF_FREQ_WINDOW: 60,
    CONF_NO_BUSINESS_COUNT: 3,
    CONF_MAX_DAILY: 8,
    CONF_NO_VISIT_HOURS: 24,
    CONF_RETENTION: 14,
    CONF_ALERT_HOURS: 24,
}

UNKNOWN_CAT = "Unknown"

# What a visit produced - only what the camera actually SAW. Nothing is inferred from
# timing, the self-clean or the litter box's own guess; a buried deposit is "not_seen".
OUTCOME_POO_AND_WEE = "poo_and_wee"
OUTCOME_POO = "poo"
OUTCOME_WEE = "wee"
OUTCOME_NOT_SEEN = "not_seen"

STOOL_STATES = [
    "not_analyzed",
    "none_visible",
    "normal",
    "soft",
    "diarrhea",
    "hard_pellets",
    "blood",
    "unknown",
]

ALERT_LONG_VISIT = "long_visit"
ALERT_FREQUENT = "frequent_visits"
ALERT_DAILY = "daily_visits"
ALERT_STOOL = "abnormal_stool"
ALERT_NO_VISIT = "no_visit"
ALERT_NO_BUSINESS = "no_business"

EVENT_VISIT = f"{DOMAIN}_visit"
EVENT_ALERT = f"{DOMAIN}_alert"
