"""SkyRC Q200neo charger over Bluetooth LE.

protocol.py, programs.py and client.py have no Home Assistant imports, so tools/ctl.py, tools/probe.py
and the unit tests can use them without HA installed. The HA wiring lives in ha_setup.py and is only
loaded when Home Assistant is available.
"""
try:
    from .ha_setup import (  # noqa: F401
        CONFIG_SCHEMA,
        PLATFORMS,
        async_setup,
        async_setup_entry,
        async_unload_entry,
    )
except ModuleNotFoundError as err:
    # Used as a plain library (tests, tools). Any missing third-party module means "no usable HA here",
    # including transitive HA dependencies. A missing module of this package is a real bug.
    if err.name is None or err.name.split(".")[0] == __name__.split(".")[0] and "skyrc_q200" in err.name:
        raise
