""" "Constants for the Sure Petcare integration."""

DOMAIN = "surepcha"

CONF_EMAIL = "email"
CONF_PASSWORD = "password"

TOKEN = "token"
CLIENT_DEVICE_ID = "client_device_id"
FACTORY = f"{DOMAIN}_factory"
TIMEOUT_API = 10
KEY_API = f"{DOMAIN}_api"
COORDINATOR_LIST = "coordinator_list"
COORDINATOR_DICT = "coordinator_dict"
COORDINATOR = "coordinator"
ENTRY_ID = "entry_id"
SCAN_INTERVAL = 300
POLLING_SPEED = "polling_speed"
EVENT_TIMELINE = f"{DOMAIN}_timeline_event"
LOCATION_INSIDE = "location_inside"
LOCATION_OUTSIDE = "location_outside"
OPTION_DEVICES = "devices"
OPTION_PROPERTIES = "properties"
OPTION_TIMELINE = "timeline"
TIMELINE_POLLING_SPEED = "timeline_polling_speed"
OPTION_DATA = "data"
DEVICE_OPTION = "device_option"
OPTIONS_FINISHED = "finished"
PRODUCT_ID = "product_id"
DEVICES = "devices"
NAME = "name"
MANUAL_PROPERTIES = "manual_properties"
HOUSEHOLD_ID = "household_id"

BATTERY_TYPE = "battery_type"
BATTERY_TYPE_ALKALINE = "alkaline"
BATTERY_TYPE_NIMH = "nimh"
# Per-cell (full, empty) voltages used to compute the battery percentage
BATTERY_VOLTAGES: dict[str, tuple[float, float]] = {
    BATTERY_TYPE_ALKALINE: (1.6, 1.2),
    BATTERY_TYPE_NIMH: (1.4, 1.1),
}
