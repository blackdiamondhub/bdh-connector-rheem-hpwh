from bdh_sdk import PluginSpec

# A connector: the hub reads the water heater's esphome-econet board (ESPHome
# native API, or Home Assistant as the fallback) and asks rheem_hpwh.connector
# to decode the mapped entities into water_heater/1 values, events and signals.
# It needs no network of its own and has no pages, so it runs headless:
# the SDK serves it without Django.
spec = PluginSpec(
    id="rheem_hpwh",
    app="rheem_hpwh",
    kind="connector",
    headless=True,
    appliance_types=("water_heater/1",),
    connector="rheem_hpwh.connector",
    permissions=("appliances.report",),
    lifecycle="always",
    network="none",
    memory_mb=96,
)
