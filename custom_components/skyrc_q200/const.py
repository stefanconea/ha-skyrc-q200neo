"""Constants for the SkyRC Q200neo integration."""
DOMAIN = "skyrc_q200"
NAME_PREFIX = "#Charger-"
CONF_PASSWORD = "password"
DEFAULT_PASSWORD = "5793"  # the app's Constant.DEFAULT_PASSWORD
PORTS = (1, 2, 3, 4)
DEFAULT_POLL_INTERVAL = 30  # seconds

SERVICE_START = "start_program"

# Options: connection policy
OPT_KEEP_CONNECTED = "keep_connected"  # False = connect only while something needs the charger
OPT_POLL_INTERVAL = "poll_interval"
OPT_UNLOCK_BUTTONS = "unlock_buttons"  # True = send the unlock (0x06) at the end of every session

# Options (start-all defaults)
OPT_PROGRAM = "default_program"
OPT_CHARGE_CURRENT = "charge_current"
OPT_DELTA_PEAK = "delta_peak"
OPT_TRICKLE = "trickle_current"
OPT_CHARGE_END_VOLTAGE = "charge_end_voltage"
