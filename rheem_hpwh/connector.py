"""Decode a Rheem ProTerra heat pump water heater read through the esphome-econet board.

The hub owns the connection (the board's ESPHome native API first, Home
Assistant as the fallback) and posts a :class:`~bdh_sdk.appliances.Snapshot`
of the mapped roles; :func:`decode` turns it into ``water_heater/1`` values,
events and signals.

Units: the native API reports temperatures in °F and Home Assistant in °C.
The hub passes each entity's ``unit_of_measurement``; temperatures are
converted to °C by that unit (no unit = °C, Home Assistant's convention).

Small in-process state per appliance (previous mode, element run, alarm
codes, recent tank temperatures) drives the transition events, the
element-response check and draw detection. It is rebuilt from the next
snapshots after a restart: nothing is emitted for a transition the connector
didn't see, and the first decode clears every catalogued signal that isn't
active (the hub may still hold one from before the restart).
"""
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from bdh_sdk import appliances as ap

from . import alarms

TYPE = "water_heater/1"

ESPHOME_MODEL = "esphome-econet"

ALARM_SLOTS = ("alarm_1", "alarm_2", "alarm_3", "alarm_4")

# Element-response check (design §8.3, UC1). A healthy upper element draws
# about 5.4 kW within seconds of switching on and lifts the upper tank
# 38 -> 54 °C in about 20 min.
ELEMENT_FULL_W = 4000.0  # "the element answered"
ELEMENT_DEAD_W = 1000.0  # below this the element isn't drawing anything
ELEMENT_GRACE_S = 180.0  # on this long without power before it counts as failed
ELEMENT_RISE_C = 1.0  # an upper-tank rise this big over the run means heat is going in

# Draw detection: a fast temperature drop at a probe means hot water left the
# tank and cold water came in at the bottom. Standby loss is ~1 °C per hour,
# far slower. Thresholds are deliberately coarse: a missed small draw is
# fine, a false one isn't.
DRAW_WINDOW_S = 600.0
DRAW_LOWER_DROP_C = 5.0
DRAW_UPPER_DROP_C = 2.0
DRAW_COOLDOWN_S = 1200.0  # one draw event per 20 min

# The two-probe tank energy proxy (design §8.3) with the uncalibrated weight.
PROXY_W = 0.5
INLET_C = 10.0  # assumed cold-water temperature until it is calibrated
DEFAULT_SETPOINT_C = 55.0

# A snapshot's newest state is "now" unless the wall clock is later by less
# than this (live: an unchanged reading still lets time pass; replays of old
# data use the data's own time).
_LIVE_SKEW_S = 6 * 3600.0

_MISSING = {"", "unavailable", "unknown", "none", "null", "nan"}

clock = time.time


def _role(domain, match, required=False, help=""):
    return ap.Role(domain, match, required, help)


#: Role id -> Role. ``match`` is both the HA entity id suffix
#: (``sensor.econet_hpwh_<match>``) and the board's ESPHome object id, except
#: where the help says otherwise. ESPHome text sensors are ``sensor`` entities
#: in Home Assistant, so their roles use that domain.
ROLES = {
    "upper_tank_temperature": _role("sensor", "upper_tank_temperature", True),
    "lower_tank_temperature": _role("sensor", "lower_tank_temperature"),
    "ambient_temperature": _role("sensor", "ambient_temperature"),
    "evaporator_temperature": _role("sensor", "evaporator_temperature"),
    "suction_temperature": _role("sensor", "suction_temperature"),
    "discharge_temperature": _role("sensor", "discharge_temperature"),
    "power": _role("sensor", "power", help="Electrical power in W."),
    "hot_water": _role("sensor", "hot_water", True, help="Rheem's own hot water estimate, %."),
    "compressor": _role("binary_sensor", "compressor"),
    "heating_element_state": _role("sensor", "heating_element_state",
                                   help="Text sensor: 'Off', 'Upper Element', 'Lower Element'."),
    "mode": _role("sensor", "mode", True,
                  help="Text sensor: what the heater is doing ('Energy Saver', 'Off: No Demand', "
                       "'Off: Disabled')."),
    "water_heater": _role("climate", "econet_hpwh",
                          help="The board's unnamed climate entity (climate.econet_hpwh in Home "
                               "Assistant, object id water_heater on the board): setpoint and "
                               "configured mode (preset)."),
    **{slot: _role("sensor", slot, help="Text sensor: an active alarm, e.g. 'S131 Clean Filter "
                                        "Reminder'.") for slot in ALARM_SLOTS},
    "alarm_history_1": _role("sensor", "alarm_history_1"),
    "alarm_history_2": _role("sensor", "alarm_history_2"),
    "microcontroller_connected": _role("binary_sensor", "microcontroller_connected", True,
                                       help="Whether the board can talk to the heater."),
    "energy": _role("sensor", "energy", help="Lifetime energy, kWh."),
    "compressor_runtime": _role("sensor", "compressor_runtime"),
    "upper_heating_element_runtime": _role("sensor", "upper_heating_element_runtime"),
    "lower_heating_element_runtime": _role("sensor", "lower_heating_element_runtime"),
    "vacation": _role("select", "vacation", help="'Off' or 'Permanent'."),
    # What the heater says it is (text sensors), for the hub's Details page.
    "model_number": _role("sensor", "model_number", help="Text sensor: the heater's model, e.g. 'CPROPH80 T2 RH375-SO'."),
    "serial_number": _role("sensor", "serial_number", help="Text sensor: the heater's serial number."),
    "software_version_number": _role("sensor", "software_version_number",
                                     help="Text sensor: the heater's firmware, e.g. 'WH-HPW5-H6-01-04'."),
    "unit_type": _role("sensor", "unit_type", help="Text sensor: the tank size, e.g. '80 Gallon'."),
}

#: identity field -> role, passed through as the heater reports it.
IDENTITY_ROLES = {"model": "model_number", "serial": "serial_number", "firmware": "software_version_number",
                  "size": "unit_type"}
BRAND = "Rheem"

_TEMPS = ("upper_tank_temperature", "lower_tank_temperature", "ambient_temperature",
          "evaporator_temperature", "suction_temperature", "discharge_temperature", "power")
FRESHNESS = {
    **{role: 900 for role in _TEMPS},
    "hot_water": 3600,
    "mode": 3600,
    "microcontroller_connected": 3600,
}


def mapping():
    return ap.MappingSpec("esphome", ESPHOME_MODEL, roles=dict(ROLES), freshness=dict(FRESHNESS),
                          default_freshness=3600, identity={"brand": BRAND})


# -- reading role states --------------------------------------------------------------------------

def _raw(snapshot, role):
    st = snapshot.states.get(role)
    if st is None or st.state is None:
        return None
    if isinstance(st.state, str) and st.state.strip().lower() in _MISSING - {""}:
        return None
    return st.state


def _text(snapshot, role):
    value = _raw(snapshot, role)
    return None if value is None else str(value).strip()


def _num(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _bool(snapshot, role):
    value = _raw(snapshot, role)
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("on", "true", "1", "yes", "connected"):
            return True
        if v in ("off", "false", "0", "no", "disconnected"):
            return False
    return None


def to_celsius(value, unit):
    """``value`` in ``unit`` (°F, °C, K; empty = °C) as °C, or None."""
    value = _num(value)
    if value is None:
        return None
    unit = (unit or "").strip().upper().replace("°", "").replace("DEG", "")
    if unit in ("F", "FAHRENHEIT"):
        return (value - 32.0) * 5.0 / 9.0
    if unit in ("K", "KELVIN"):
        return value - 273.15
    return value


def _temp(snapshot, role):
    st = snapshot.states.get(role)
    if st is None:
        return None
    return to_celsius(_raw(snapshot, role), st.attributes.get("unit_of_measurement"))


def _power(snapshot):
    st = snapshot.states.get("power")
    value = _num(_raw(snapshot, "power"))
    if st is None or value is None:
        return None
    if (st.attributes.get("unit_of_measurement") or "").strip().lower() == "kw":
        value *= 1000.0
    return value


def _setpoint(snapshot):
    """The climate entity's target: ``target_temperature`` (native) or ``temperature`` (HA)."""
    st = snapshot.states.get("water_heater")
    if st is None:
        return None
    attrs = st.attributes
    value = _num(attrs.get("target_temperature", attrs.get("temperature")))
    unit = attrs.get("unit_of_measurement") or attrs.get("temperature_unit")
    if value is not None and not unit and value > 80:
        unit = "°F"  # no water heater setpoint is above 80 °C; °F ones always are
    return to_celsius(value, unit)


# -- mode ----------------------------------------------------------------------------------------

#: The climate preset (the mode the heater is set to) -> normalised mode.
PRESET_MODES = {
    "off": "off",
    "eco mode": "eco",
    "energy saver": "eco",
    "heat pump": "heat_pump",
    "high demand": "high_demand",
    "performance": "high_demand",
    "electric": "electric",
    "vacation": "vacation",
}
#: The "Mode" text sensor (what the heater is doing) -> normalised mode.
#: "Off: No Demand" (tank satisfied) says nothing about the mode it is set to.
TEXT_MODES = {
    **PRESET_MODES,
    "off: disabled": "off",
    "disabled": "off",
    "off: no demand": None,
}


def _mode(snapshot, previous):
    """(normalised mode, raw mode text, preset) for ``snapshot``.

    Vacation (the select not "Off") wins, then the climate's preset, then the
    "Mode" text; when that only says the tank is satisfied, the last known
    mode stands (or "unknown").
    """
    raw = _text(snapshot, "mode")
    vacation = _text(snapshot, "vacation")
    climate = snapshot.states.get("water_heater")
    preset = None
    hvac = None
    if climate is not None:
        attrs = climate.attributes
        preset = attrs.get("preset_mode") or attrs.get("custom_preset") or attrs.get("preset")
        hvac = _text(snapshot, "water_heater")
    if vacation and vacation.lower() not in ("off", "none"):
        return "vacation", raw, preset
    if isinstance(hvac, str) and hvac.lower() == "off":
        return "off", raw, preset
    if isinstance(preset, str) and preset.strip().lower() in PRESET_MODES:
        return PRESET_MODES[preset.strip().lower()], raw, preset
    if raw is None:
        return None, None, preset
    key = raw.lower()
    if key in TEXT_MODES:
        mode = TEXT_MODES[key]
        return (mode or previous or "unknown"), raw, preset
    if key.startswith("off"):
        return previous or "unknown", raw, preset
    return "unknown", raw, preset


# -- per-appliance state ---------------------------------------------------------------------------

@dataclass
class _State:
    seen: bool = False
    mode: str | None = None
    compressor: bool | None = None
    element: bool | None = None
    element_name: str = ""
    element_since: float = 0.0
    element_upper0: float | None = None
    element_max_w: float = 0.0
    element_full_at: float | None = None
    ref_t: float = 0.0  # since when the element hasn't shown full power
    ref_upper: float | None = None
    no_power: bool = False
    codes: dict = field(default_factory=dict)  # code -> raw text
    history_1: str | None = None
    temps: deque = field(default_factory=lambda: deque(maxlen=200))  # (t, upper, lower)
    draw_ok_at: float = 0.0


_states = {}
_lock = threading.Lock()


def reset(key=None):
    """Forget the state of appliance ``key`` (or of all): tests, and a re-mapped appliance."""
    with _lock:
        if key is None:
            _states.clear()
        else:
            _states.pop(key, None)


def _now(snapshot):
    times = [s.observed_at for s in snapshot.states.values() if s.observed_at]
    newest = max(times) if times else 0.0
    wall = clock()
    if wall and 0 <= wall - newest < _LIVE_SKEW_S:
        return wall
    return newest or wall


def _when(snapshot, role, now):
    st = snapshot.states.get(role)
    t = st.observed_at if st is not None and st.observed_at else now
    return min(t, now)


def _clamp_pct(value):
    return None if value is None else max(0.0, min(100.0, value))


def proxy_pct(upper, lower, setpoint):
    """The two-probe "% hot water" estimate (w=0.5, inlet 10 °C), for calibration only."""
    if upper is None or lower is None:
        return None
    setpoint = setpoint if setpoint is not None else DEFAULT_SETPOINT_C
    if setpoint <= INLET_C + 1:
        return None
    blend = PROXY_W * upper + (1 - PROXY_W) * lower
    return round(_clamp_pct(100.0 * (blend - INLET_C) / (setpoint - INLET_C)), 1)


# -- decode --------------------------------------------------------------------------------------

def decode(appliance, snapshot):
    with _lock:
        state = _states.setdefault(appliance.key, _State())
        return _decode(state, snapshot)


def _decode(state, snapshot):
    now = _now(snapshot)
    first = not state.seen
    state.seen = True

    upper = _temp(snapshot, "upper_tank_temperature")
    lower = _temp(snapshot, "lower_tank_temperature")
    power = _power(snapshot)
    setpoint = _setpoint(snapshot)
    hot_water = _clamp_pct(_num(_raw(snapshot, "hot_water")))
    compressor = _bool(snapshot, "compressor")
    element_text = _text(snapshot, "heating_element_state")
    element = None if element_text is None else element_text.lower() != "off"
    mode, mode_raw, preset = _mode(snapshot, state.mode)
    connected = _bool(snapshot, "microcontroller_connected")
    online = bool(connected) and upper is not None and hot_water is not None and mode_raw is not None
    proxy = proxy_pct(upper, lower, setpoint)

    codes = _active_codes(snapshot)
    values = {
        "online": online,
        "mode": mode,
        "hot_water_pct": hot_water,
        "upper_tank_temp": _round(upper),
        "lower_tank_temp": _round(lower),
        "ambient_temp": _round(_temp(snapshot, "ambient_temperature")),
        "evaporator_temp": _round(_temp(snapshot, "evaporator_temperature")),
        "suction_temp": _round(_temp(snapshot, "suction_temperature")),
        "discharge_temp": _round(_temp(snapshot, "discharge_temperature")),
        "power_w": _round(power, 1),
        "compressor_on": compressor,
        "element_on": element,
        "setpoint": _round(setpoint),
        "alarm_codes": None if codes is None else list(codes),
    }
    common = {"hot_water_pct": hot_water, "hot_water_proxy_pct": proxy,
              "upper_c": _round(upper), "lower_c": _round(lower)}
    events, signals = [], []

    # mode
    if mode is not None:
        if state.mode is not None and mode != state.mode:
            events.append(ap.Event("mode_change", _when(snapshot, "mode", now),
                                   {"from": state.mode, "to": mode, "raw": mode_raw, "preset": preset}))
        state.mode = mode

    # compressor
    if compressor is not None:
        if state.compressor is not None and compressor != state.compressor:
            events.append(ap.Event("compressor_on" if compressor else "compressor_off",
                                   _when(snapshot, "compressor", now),
                                   {**common, "power_w": _round(power, 1)}))
        state.compressor = compressor

    # alarms
    signals += _alarm_signals(state, codes, events, now, first)
    _history_event(state, snapshot, events, now)

    # element and draws
    signals += _element_check(state, snapshot, element, element_text, power, upper, now, events, common)
    if first and not state.no_power:
        signals.append(ap.Signal("element_no_power", ap.NOT_HEATING, ap.PROBLEM, False, ""))
    _draw_check(state, upper, lower, now, events, common)

    identity = {field: text for field, role in IDENTITY_ROLES.items() if (text := _text(snapshot, role))}
    return ap.Decoded(values=values, events=tuple(events), signals=tuple(signals),
                      identity=identity).check(TYPE)


def _round(value, digits=2):
    return None if value is None else round(value, digits)


def _active_codes(snapshot):
    """{code: (raw text, slot)} from the alarm slots; None when no slot is readable."""
    readable = False
    codes = {}
    for slot in ALARM_SLOTS:
        st = snapshot.states.get(slot)
        if st is None:
            continue
        raw = _raw(snapshot, slot)
        if raw is None and st.state != "":
            continue  # unavailable: says nothing either way
        readable = True
        text = "" if raw is None else str(raw).strip()
        for code in alarms.parse_codes(text):
            codes.setdefault(code, (text, slot))
    return codes if readable else None


def _alarm_signals(state, codes, events, now, first):
    if codes is None:
        return []
    signals = [alarms.signal_for(code, raw, slot) for code, (raw, slot) in codes.items()]
    for code, (raw, slot) in codes.items():
        if not first and code not in state.codes:
            entry = alarms.lookup(code)
            events.append(ap.Event("alarm", now, {"code": code, "text": raw[:200], "slot": slot,
                                                  "class": entry["class"] if entry else "unknown"}))
    gone = set(state.codes) - set(codes)
    if first:
        gone |= set(alarms.all_codes()) - set(codes)
    for code in sorted(gone):
        signals.append(alarms.clear_for(code))
        if code in state.codes:
            events.append(ap.Event("alarm_clear", now, {"code": code}))
    state.codes = {code: raw for code, (raw, _slot) in codes.items()}
    return signals


def _history_event(state, snapshot, events, now):
    """``alarm_logged`` when the heater's alarm history gains an entry (even a brief alarm)."""
    text = _text(snapshot, "alarm_history_1")
    if text is None:
        return
    if state.history_1 is not None and text and text != state.history_1:
        codes = alarms.parse_codes(text)
        if codes:
            events.append(ap.Event("alarm_logged", _when(snapshot, "alarm_history_1", now),
                                   {"code": codes[0], "text": text[:200]}))
    state.history_1 = text


def _element_check(state, snapshot, element, element_text, power, upper, now, events, common):
    """Whether the element answers: about 5.4 kW and a rising upper tank.

    ``element_no_power`` (not_heating, problem) when the element has been on
    for over ``ELEMENT_GRACE_S`` without reaching ``ELEMENT_DEAD_W`` and the
    upper tank hasn't risen ``ELEMENT_RISE_C``. It clears when an element
    run draws full power again.
    """
    signals = []
    if element is None:
        return signals
    if element and not state.element:
        known = state.element is not None
        start = _when(snapshot, "heating_element_state", now)
        state.element_name = element_text
        state.element_since = state.ref_t = start
        state.element_upper0 = state.ref_upper = upper
        state.element_max_w = power or 0.0
        state.element_full_at = None
        if known:
            events.append(ap.Event("element_on", start, {**common, "element": element_text,
                                                         "power_w": _round(power, 1)}))
    elif not element and state.element:
        duration = max(0.0, _when(snapshot, "heating_element_state", now) - state.element_since)
        rise = None if upper is None or state.element_upper0 is None else upper - state.element_upper0
        events.append(ap.Event("element_off", _when(snapshot, "heating_element_state", now), {
            **common, "element": state.element_name, "duration_s": round(duration),
            "max_power_w": round(state.element_max_w), "upper_rise_c": _round(rise),
            "response_s": (None if state.element_full_at is None
                           else round(state.element_full_at - state.element_since)),
        }))
    state.element = element
    if not element:
        return signals

    if power is not None:
        state.element_max_w = max(state.element_max_w, power)
        if power >= ELEMENT_FULL_W:
            if state.element_full_at is None:
                state.element_full_at = now
            state.ref_t, state.ref_upper = now, upper
            if state.no_power:
                state.no_power = False
                signals.append(ap.Signal("element_no_power", ap.NOT_HEATING, ap.PROBLEM, False, ""))
            return signals
    if state.ref_upper is None:
        state.ref_upper = upper
    rising = upper is not None and state.ref_upper is not None and upper - state.ref_upper >= ELEMENT_RISE_C
    failed = (power is not None and power < ELEMENT_DEAD_W and not rising
              and now - state.ref_t > ELEMENT_GRACE_S)
    if failed:
        state.no_power = True
    if state.no_power:
        signals.append(ap.Signal(
            "element_no_power", ap.NOT_HEATING, ap.PROBLEM, True,
            "The heating element has been switched on for over 3 minutes, but the heater draws "
            "under 1 kW and the tank isn't warming. The element, its wiring or the control "
            "board may have failed.",
            guest_text="Hot water may run out sooner than usual.",
            howto=ap.HowTo("Check the heating element", (
                "Check the water heater's breaker hasn't tripped.",
                "Look for an alarm code on the heater's display (A125-A129 are element faults).",
                "A technician checks the element's wiring and resistance.",
            ), alarms.ALARMS_PAGE_2),
            facts={"element": state.element_name, "on_for_s": round(now - state.element_since),
                   "power_w": _round(power, 1), "max_power_w": round(state.element_max_w),
                   "upper_c": _round(upper), "upper_at_start_c": _round(state.element_upper0),
                   "expected_w": ELEMENT_FULL_W},
        ))
    return signals


def _draw_check(state, upper, lower, now, events, common):
    if upper is None and lower is None:
        return
    temps = state.temps
    if not temps or temps[-1][0] <= now:
        temps.append((now, upper, lower))
    while temps and now - temps[0][0] > DRAW_WINDOW_S:
        temps.popleft()
    if now < state.draw_ok_at:
        return
    ups = [u for _t, u, _l in temps if u is not None]
    lows = [lo for _t, _u, lo in temps if lo is not None]
    upper_drop = max(ups) - upper if ups and upper is not None else 0.0
    lower_drop = max(lows) - lower if lows and lower is not None else 0.0
    if lower_drop >= DRAW_LOWER_DROP_C or upper_drop >= DRAW_UPPER_DROP_C:
        events.append(ap.Event("draw", now, {**common, "upper_drop_c": round(upper_drop, 1),
                                             "lower_drop_c": round(lower_drop, 1),
                                             "window_s": round(now - temps[0][0])}))
        state.draw_ok_at = now + DRAW_COOLDOWN_S
