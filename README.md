# bdh-connector-rheem-hpwh

A [Black Diamond Hub](https://github.com/blackdiamondhub/BlackDiamondHub) **connector**
for a Rheem ProTerra hybrid (heat pump) water heater read through an
[esphome-econet](https://github.com/esphome-econet/esphome-econet) board. It was built
for the Sun Peaks unit (CPROPH80 T2 RH375-SO, 80 gal, controller WH-HPW5-H6-01-04).

The hub owns the connection to the board: the ESPHome native API first, Home Assistant
as the fallback. It posts a snapshot of the mapped entities to this connector, and
the connector decodes the snapshot into a `water_heater/1` appliance:

- **Values**:
  - `online`: the board talks to the heater and the required readings are present.
  - `mode`: `off`, `eco`, `heat_pump`, `high_demand`, `electric`, `vacation` or `unknown`.
  - `hot_water_pct`: Rheem's own estimate.
  - Tank and refrigerant temperatures in °C.
  - `power_w`, `compressor_on`, `element_on`, `setpoint` and `alarm_codes`.
- **Events**:
  - `alarm` / `alarm_clear`: a code appears in or leaves the alarm slots.
  - `alarm_logged`: the heater's alarm history gains an entry.
  - `element_on` / `element_off`: the `element_off` event carries the duration, peak power, upper-tank rise and response time.
  - `compressor_on` / `compressor_off` and `mode_change`.
  - `draw`: a fast temperature drop at a tank probe.
- **Signals**:
  - One signal for each active alarm code, classed from the catalogue below (calm maintenance for the filter reminder).
  - `element_no_power` (family `not_heating`, severity problem): the element has been switched on for over 3 minutes, the heater draws under 1 kW and the upper tank isn't rising.

It is a connector, not an app. It has no pages, needs no network of its own and only
holds the `appliances.report` permission. It runs headless (`headless=True`,
bdh-sdk 0.61+): the SDK serves it without Django, in about 35 MB.

## Install

This connector is on the hub's **beta** channel in the
[app catalog](https://github.com/blackdiamondhub/bdh-app-catalog). To install it:

1. In the hub, go to Settings > Apps, turn on beta apps, and install
   *Rheem Hpwh*.
2. Add the appliance and pick the board (an ESPHome device, or its Home Assistant
   device). The hub matches the board's entities to the roles below.

To develop locally:

```
pip install -e .   # needs bdh-sdk >= 0.61.0b1 (headless)
python -m unittest rheem_hpwh.tests
```

Set `BDH_NETWORK_TESTS=1` to also check that the HowTo links resolve.

## Mapping

`integration="esphome"`, `device_model="esphome-econet"`.

A role matches an entity when the entity's domain equals the role's domain and its
object id is the role's `match` or ends with `_<match>`. For example,
`sensor.econet_hpwh_upper_tank_temperature` in Home Assistant, or the board's object id
`upper_tank_temperature`.

The board's text sensors are `sensor` entities in Home Assistant, so their roles use
the `sensor` domain. Their ESPHome object id is the same `match`.

| Role | Domain | Match | Required | Freshness |
|---|---|---|---|---|
| upper_tank_temperature | sensor | upper_tank_temperature | yes | 900 s |
| lower_tank_temperature | sensor | lower_tank_temperature | | 900 s |
| ambient_temperature | sensor | ambient_temperature | | 900 s |
| evaporator_temperature | sensor | evaporator_temperature | | 900 s |
| suction_temperature | sensor | suction_temperature | | 900 s |
| discharge_temperature | sensor | discharge_temperature | | 900 s |
| power | sensor | power (W) | | 900 s |
| hot_water | sensor | hot_water (%) | yes | 3600 s |
| compressor | binary_sensor | compressor | | 3600 s |
| heating_element_state | sensor (text) | heating_element_state | | 3600 s |
| mode | sensor (text) | mode | yes | 3600 s |
| water_heater | climate | econet_hpwh (ESPHome object id `water_heater`) | | 3600 s |
| alarm_1 … alarm_4 | sensor (text) | alarm_1 … alarm_4 | | 3600 s |
| alarm_history_1, alarm_history_2 | sensor (text) | alarm_history_1, alarm_history_2 | | 3600 s |
| microcontroller_connected | binary_sensor | microcontroller_connected | yes | 3600 s |
| energy | sensor | energy (kWh) | | 3600 s |
| compressor_runtime | sensor | compressor_runtime (h) | | 3600 s |
| upper_heating_element_runtime | sensor | upper_heating_element_runtime (h) | | 3600 s |
| lower_heating_element_runtime | sensor | lower_heating_element_runtime (h) | | 3600 s |
| vacation | select | vacation | | 3600 s |
| model_number | sensor (text) | model_number | | 3600 s |
| serial_number | sensor (text) | serial_number | | 3600 s |
| software_version_number | sensor (text) | software_version_number | | 3600 s |
| unit_type | sensor (text) | unit_type | | 3600 s |

The climate entity has no name on the board, so it is `climate.econet_hpwh` in Home
Assistant (object id `water_heater` natively).

**Identity.** The mapping names the brand (Rheem). Each decode passes the heater's model
(`model_number`), serial (`serial_number`), firmware (`software_version_number`) and size
(`unit_type`, e.g. "80 Gallon") through as reported, trimmed; a missing or unknown one is left
out. The hub shows them to staff on the appliance's Details page.

**Units.** The native API reports temperatures in °F and Home Assistant reports them
in °C. Each reading is converted to °C using its `unit_of_measurement` (°F, °C or K).
A reading with no unit is treated as °C. A climate setpoint with no unit that is above
80 is treated as °F.

**Mode.** The modes are worked out in this order:

1. If the vacation select is anything other than "Off", the mode is `vacation`.
2. Otherwise, the climate preset sets the mode: Eco Mode, Heat Pump, High Demand,
   Electric or Off.
3. Otherwise, the mode comes from the "Mode" text (what the heater is doing).
   "Off: No Demand" only means the tank is satisfied, so the last known mode stands.

**% hot water.** `hot_water_pct` is the heater's own estimate, reported in 20 %
steps. The design's two-probe proxy, `0.5·upper + 0.5·lower` scaled between a 10 °C
inlet and the setpoint, is calculated as well. It goes into event data
(`hot_water_proxy_pct`) for later calibration. It is not reported as a value.

**Element check and draws.**

- A healthy upper element draws about 5.3 kW within seconds. It lifted the upper tank
  38 → 54 °C in about 22 min on Nov 27.
- `element_no_power` fires when the element has been on for over 180 s, power is below
  1000 W, and the upper tank has risen less than 1 °C since the element was last seen
  at ≥ 4000 W (or since it switched on).
- It clears when a later run reaches ≥ 4000 W.
- A `draw` event fires when, within 10 minutes, the lower probe drops ≥ 5 °C or the
  upper probe drops ≥ 2 °C. After a `draw` event there is a 20-minute cooldown.
- The state is in-process and small. After a restart it is rebuilt from the next
  snapshots, and the first decode clears any catalogued signal that isn't active.

## Alarm catalogue

The codes and meanings come from Rheem's *ProTerra Hybrid Electric Water Heater Use &
Care Manual* (AP21937), "Troubleshooting Alarm Codes", pages 27–29:
<https://files.rheem.ca/blobazrheem/wp-content/uploads/sites/3/ProTerra-use-and-Care.pdf>.
The wording of the texts is ours.

`T` codes are alerts: the heater keeps running. `A` codes are alarms: the heat pump,
an element or the whole heater stops. Newer controllers report some alerts with an `S`
prefix. For example, the Sun Peaks unit shows the manual's T131 as **S131**. Aliases
cover these.

| Class | Severity | Codes |
|---|---|---|
| reminder | maintenance (family `maintenance`) | T131 / S131 clean filter reminder |
| warning | check | T132 / S132 difficulty satisfying demand (explains `not_heating`), T005, T006, T009 (heat pump paused), T300 leak sensor not installed, T504 WiFi chip, T901 controller, A123 shut-off valve not installed |
| fault | problem | A004, A005, A006, A009 (compressor), A008 dry fire, A101–A106 sensor failures, A108 condensate blocked, A120–A122 shut-off valve, A125–A129 element / relay errors, A200 ECO high temperature, A502, A503 clock, A900, A902–A905 controller, A906 power board temperature |
| fault | **critical** | A107 water on the floor, A130 unit off and air freezing |

Faults that stop heating explain `not_heating`. Most entries carry a HowTo that links
to the manual's page.

The S131 HowTo ("Clean the air filter") paraphrases the manual's filter maintenance
on page 23:

1. Set the mode to Electric or Off.
2. Lift the filter out of the top of the heater.
3. Wash it with mild detergent and water.
4. Let it dry and put it back.
5. Set the mode back.
6. Clear the reminder under Current Alarms > Clear Alarm.

A code that isn't in the catalogue becomes a `vendor_alarm` check that shows the raw
text. When a code disappears from alarm slots 1–4, its signal is sent with
`active=False`.

## Tests

The tests in `rheem_hpwh/tests.py` replay fixtures:

- `fixtures/native_live.json`: a live native API dump of the Sun Peaks board, in °F.
- `fixtures/nov27_29_ha.json`: three days of the board's Home Assistant history, in °C.
  This covers normal operation, the T132 episodes and the 5.3 kW element runs.
  Regenerate it with `tools/export_ha_history.py`.

The hub's CI runs the tests through Django (`manage.py test rheem_hpwh`).

## License

MIT
