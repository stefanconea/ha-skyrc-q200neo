"""Constants for the SkyRC Q200neo integration."""
from datetime import timedelta

DOMAIN = "skyrc_q200"
NAME_PREFIX = "#Charger-"
CONF_PASSWORD = "password"
DEFAULT_PASSWORD = "5793"  # the app's Constant.DEFAULT_PASSWORD
PORTS = (1, 2, 3, 4)
SCAN_INTERVAL = timedelta(seconds=10)

SERVICE_START = "start_program"

# Options (start-all defaults)
OPT_PROGRAM = "default_program"
OPT_CHARGE_CURRENT = "charge_current"
OPT_DELTA_PEAK = "delta_peak"
OPT_TRICKLE = "trickle_current"
OPT_CHARGE_END_VOLTAGE = "charge_end_voltage"
