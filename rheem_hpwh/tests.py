"""Replay tests: the live native dump (°F) and three days of Home Assistant history (°C)."""
import json
import os
import unittest
import urllib.request
from datetime import datetime
from importlib import resources
from unittest import mock

from bdh_sdk import appliances as ap

from . import alarms, connector

APPLIANCE = ap.ApplianceRef("sunpeaks_hpwh", "water_heater/1", "Water heater")
T0 = 1_800_000_000.0


def _fixture(name):
    return json.loads(resources.files("rheem_hpwh").joinpath("fixtures", name).read_text("utf-8"))


def _decode(states, source="ha", changed=()):
    snap = ap.Snapshot(source, states, tuple(changed))
    return connector.decode(APPLIANCE, snap)


def _signals(decoded):
    return {s.code: s for s in decoded.signals}


def _kinds(decoded):
    return [e.kind for e in decoded.events]


def ha_states(t=T0, **overrides):
    """A healthy Home Assistant snapshot (°C) at ``t``; ``overrides`` replace states."""
    base = {
        "upper_tank_temperature": ("52.0", {"unit_of_measurement": "°C"}),
        "lower_tank_temperature": ("40.0", {"unit_of_measurement": "°C"}),
        "ambient_temperature": ("20.0", {"unit_of_measurement": "°C"}),
        "power": ("400", {"unit_of_measurement": "W"}),
        "hot_water": ("80", {"unit_of_measurement": "%"}),
        "compressor": ("on", {}),
        "heating_element_state": ("Off", {}),
        "mode": ("Energy Saver", {}),
        "water_heater": ("auto", {"temperature": 55.0, "temperature_unit": "°C",
                                  "preset_mode": "Eco Mode"}),
        "alarm_1": ("", {}), "alarm_2": ("", {}), "alarm_3": ("", {}), "alarm_4": ("", {}),
        "microcontroller_connected": ("on", {}),
        "vacation": ("Off", {}),
    }
    for role, value in overrides.items():
        base[role] = value if isinstance(value, tuple) else (value, base.get(role, ("", {}))[1])
    return {role: ap.RoleState(state, attrs, t) for role, (state, attrs) in base.items()}


def replay(fixture):
    """Decode the fixture's history step by step; yields (t, Decoded)."""
    start = fixture["start"]
    units = fixture["units"]
    attrs = fixture["attributes"]
    current = {role: (state, start) for role, state in fixture["initial"].items()}

    def snapshot(changed):
        states = {}
        for role, (state, t) in current.items():
            a = dict(attrs.get(role, {}))
            if role in units:
                a["unit_of_measurement"] = units[role]
            states[role] = ap.RoleState(state, a, t)
        return ap.Snapshot(fixture["source"], states, tuple(changed))

    yield start, connector.decode(APPLIANCE, snapshot(()))
    changes = fixture["changes"]
    i = 0
    while i < len(changes):
        t = changes[i][0]
        changed = []
        while i < len(changes) and changes[i][0] == t:
            _t, role, state = changes[i]
            current[role] = (state, start + t)
            changed.append(role)
            i += 1
        yield start + t, connector.decode(APPLIANCE, snapshot(changed))


class Base(unittest.TestCase):
    def setUp(self):
        connector.reset()
        patcher = mock.patch.object(connector, "clock", lambda: 0.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(connector.reset)


class MappingTests(unittest.TestCase):
    def test_roles_match_home_assistant_entity_ids(self):
        roles = connector.mapping().roles
        self.assertTrue(roles["upper_tank_temperature"].matches("sensor.econet_hpwh_upper_tank_temperature"))
        self.assertTrue(roles["mode"].matches("sensor.econet_hpwh_mode"))
        self.assertTrue(roles["heating_element_state"].matches("sensor.econet_hpwh_heating_element_state"))
        self.assertTrue(roles["compressor"].matches("binary_sensor.econet_hpwh_compressor"))
        self.assertTrue(roles["water_heater"].matches("climate.econet_hpwh"))
        self.assertTrue(roles["vacation"].matches("select.econet_hpwh_vacation"))
        self.assertTrue(roles["alarm_1"].matches("sensor.econet_hpwh_alarm_1"))
        self.assertFalse(roles["alarm_1"].matches("sensor.econet_hpwh_alarm_history_1"))
        self.assertFalse(roles["power"].matches("sensor.econet_hpwh_wifi_signal_strength"))
        self.assertFalse(roles["upper_tank_temperature"].matches("binary_sensor.econet_hpwh_upper_tank_temperature"))

    def test_each_ha_entity_matches_exactly_one_role(self):
        roles = connector.mapping().roles
        for role_id, role in roles.items():
            entity = f"{role.domain}.econet_hpwh" if role.match == "econet_hpwh" \
                else f"{role.domain}.econet_hpwh_{role.match}"
            hits = [r for r, rr in roles.items() if rr.matches(entity)]
            self.assertEqual(hits, [role_id], entity)

    def test_required_and_freshness(self):
        spec = connector.mapping()
        required = {r for r, role in spec.roles.items() if role.required}
        self.assertEqual(required, {"upper_tank_temperature", "hot_water", "mode",
                                    "microcontroller_connected"})
        self.assertEqual(spec.freshness_for("upper_tank_temperature"), 900)
        self.assertEqual(spec.freshness_for("alarm_1"), 3600)
        self.assertEqual(spec.integration, "esphome")
        self.assertEqual(spec.device_model, "esphome-econet")

    def test_plugin_spec(self):
        from .plugin import spec

        self.assertEqual(spec.kind, "connector")
        self.assertEqual(spec.appliance_types, ("water_heater/1",))
        self.assertIn("appliances.report", spec.permissions)

    def test_identity_is_optional_and_passed_through_as_reported(self):
        spec = connector.mapping()
        self.assertEqual(spec.identity, {"brand": "Rheem"})
        self.assertFalse({"model_number", "serial_number", "software_version_number", "unit_type"}
                         & {r for r, role in spec.roles.items() if role.required})
        connector.reset()
        self.addCleanup(connector.reset)
        d = _decode(ha_states(model_number=" CPROPH80 T2 RH375-SO ", serial_number="unknown",
                              software_version_number="WH-HPW5-H6-01-04", unit_type="80 Gallon"))
        self.assertEqual(d.identity, {"model": "CPROPH80 T2 RH375-SO", "firmware": "WH-HPW5-H6-01-04",
                                      "size": "80 Gallon"})
        self.assertEqual(ap.Decoded.from_dict(d.to_dict()).identity, d.identity)
        self.assertEqual(_decode(ha_states()).identity, {})


class NativeTests(Base):
    def test_live_native_dump_in_fahrenheit(self):
        fx = _fixture("native_live.json")
        states = {r: ap.RoleState(s["state"], s["attributes"], T0) for r, s in fx["states"].items()}
        d = _decode(states, "esphome")
        v = d.values
        self.assertTrue(v["online"])
        self.assertAlmostEqual(v["upper_tank_temp"], 39.92, places=2)
        self.assertAlmostEqual(v["lower_tank_temp"], 27.07, places=2)
        self.assertAlmostEqual(v["ambient_temp"], 22.11, places=2)
        self.assertEqual(v["hot_water_pct"], 20.0)
        self.assertEqual(v["setpoint"], 55.0)
        self.assertEqual(v["mode"], "off")
        self.assertEqual(v["power_w"], 84.0)
        self.assertFalse(v["element_on"])
        self.assertFalse(v["compressor_on"])
        self.assertEqual(v["alarm_codes"], ["S131"])
        s131 = _signals(d)["S131"]
        self.assertTrue(s131.active)
        self.assertEqual(s131.severity, ap.MAINTENANCE)
        d.check("water_heater/1")

    def test_same_reading_in_celsius_and_fahrenheit(self):
        c = _decode(ha_states(upper_tank_temperature="39.917")).values
        connector.reset()
        f = _decode(ha_states(upper_tank_temperature=("103.8506", {"unit_of_measurement": "°F"}))).values
        self.assertAlmostEqual(c["upper_tank_temp"], f["upper_tank_temp"], places=2)

    def test_kelvin_and_kw(self):
        v = _decode(ha_states(upper_tank_temperature=("323.15", {"unit_of_measurement": "K"}),
                              power=("5.3", {"unit_of_measurement": "kW"}))).values
        self.assertEqual(v["upper_tank_temp"], 50.0)
        self.assertEqual(v["power_w"], 5300.0)

    def test_fahrenheit_setpoint_without_unit(self):
        v = _decode(ha_states(water_heater=("auto", {"target_temperature": 131.0}))).values
        self.assertEqual(v["setpoint"], 55.0)

    def test_unavailable_is_none_and_offline(self):
        v = _decode(ha_states(upper_tank_temperature="unavailable",
                              microcontroller_connected="on")).values
        self.assertIsNone(v["upper_tank_temp"])
        self.assertFalse(v["online"])
        connector.reset()
        v = _decode(ha_states(microcontroller_connected="off")).values
        self.assertFalse(v["online"])


class ModeTests(Base):
    def test_preset_names(self):
        for preset, mode in (("Eco Mode", "eco"), ("Heat Pump", "heat_pump"),
                             ("High Demand", "high_demand"), ("Electric", "electric"), ("Off", "off")):
            connector.reset()
            v = _decode(ha_states(water_heater=("auto", {"temperature": 55.0, "preset_mode": preset}))).values
            self.assertEqual(v["mode"], mode, preset)

    def test_vacation_wins(self):
        self.assertEqual(_decode(ha_states(vacation="Permanent")).values["mode"], "vacation")

    def test_no_demand_keeps_last_mode_and_change_emits_event(self):
        no_preset = ("auto", {"temperature": 55.0})
        _decode(ha_states(water_heater=no_preset, mode="Energy Saver"))
        d = _decode(ha_states(T0 + 60, water_heater=no_preset, mode="Off: No Demand"))
        self.assertEqual(d.values["mode"], "eco")
        self.assertNotIn("mode_change", _kinds(d))
        d = _decode(ha_states(T0 + 120, water_heater=no_preset, mode="Off: Disabled"))
        self.assertEqual(d.values["mode"], "off")
        ev = [e for e in d.events if e.kind == "mode_change"][0]
        self.assertEqual((ev.data["from"], ev.data["to"]), ("eco", "off"))

    def test_unknown_on_cold_start_with_no_demand(self):
        v = _decode(ha_states(water_heater=("auto", {}), mode="Off: No Demand")).values
        self.assertEqual(v["mode"], "unknown")


class AlarmTests(Base):
    def test_s131_is_calm_maintenance_with_howto(self):
        d = _decode(ha_states(alarm_1="S131 Clean Filter Reminder"))
        s = _signals(d)["S131"]
        self.assertTrue(s.active)
        self.assertEqual((s.family, s.severity), (ap.MAINTENANCE, ap.MAINTENANCE))
        self.assertEqual(s.text, "Routine maintenance: the air filter is due for a rinse. "
                                 "The heater is working normally.")
        self.assertIsNotNone(s.howto)
        self.assertTrue(s.howto.url.startswith("https://"))
        self.assertGreaterEqual(len(s.howto.steps), 4)
        self.assertEqual(s.facts["class"], "reminder")

    def test_t132_is_a_check_that_explains_not_heating(self):
        d = _decode(ha_states(alarm_2="T132 Water Heater difficulty satisfying demand."))
        s = _signals(d)["T132"]
        self.assertEqual((s.family, s.severity), (ap.VENDOR_ALARM, ap.CHECK))
        self.assertEqual(s.explains, (ap.NOT_HEATING,))
        self.assertIn("element", s.text)

    def test_appear_and_clear(self):
        _decode(ha_states(alarm_1="S131 Clean Filter Reminder"))
        d = _decode(ha_states(T0 + 30, alarm_1="S131 Clean Filter Reminder",
                              alarm_2="T132 Water Heater difficulty satisfying demand."))
        self.assertIn("alarm", _kinds(d))
        self.assertTrue(_signals(d)["T132"].active)
        d = _decode(ha_states(T0 + 60, alarm_1="S131 Clean Filter Reminder"))
        sig = _signals(d)
        self.assertFalse(sig["T132"].active)
        self.assertTrue(sig["S131"].active)
        self.assertIn("alarm_clear", _kinds(d))
        self.assertEqual(d.values["alarm_codes"], ["S131"])
        d = _decode(ha_states(T0 + 90, alarm_1="S131 Clean Filter Reminder"))
        self.assertNotIn("T132", _signals(d))

    def test_first_decode_clears_stale_catalogue_signals(self):
        sig = _signals(_decode(ha_states(alarm_1="S131 Clean Filter Reminder")))
        self.assertFalse(sig["T132"].active)
        self.assertFalse(sig["A104"].active)
        self.assertFalse(sig["element_no_power"].active)
        self.assertTrue(sig["S131"].active)

    def test_unreadable_slots_clear_nothing(self):
        _decode(ha_states(alarm_1="S131 Clean Filter Reminder"))
        d = _decode(ha_states(T0 + 30, alarm_1="unavailable", alarm_2="unavailable",
                              alarm_3="unavailable", alarm_4="unavailable"))
        self.assertNotIn("S131", _signals(d))
        self.assertIsNone(d.values["alarm_codes"])

    def test_faults_and_unknown_codes(self):
        sig = _signals(_decode(ha_states(alarm_1="A104 Upper Tank Temp Sensor Failure",
                                         alarm_2="A107 Water Detected on Floor",
                                         alarm_3="E999 Something New")))
        self.assertEqual(sig["A104"].severity, ap.PROBLEM)
        self.assertEqual(sig["A104"].explains, (ap.NOT_HEATING,))
        self.assertEqual(sig["A107"].severity, ap.CRITICAL)
        self.assertEqual((sig["E999"].family, sig["E999"].severity), (ap.VENDOR_ALARM, ap.CHECK))
        self.assertIn("E999 Something New", sig["E999"].text)

    def test_alarm_history_entry_is_logged(self):
        _decode(ha_states(alarm_history_1="06:39:31 11/24/26 T504 Wifi Chip Communication Error"))
        d = _decode(ha_states(T0 + 30, alarm_history_1="02:20:49 11/27/26 T132 Water Heater "
                                                       "difficulty satisfying demand."))
        ev = [e for e in d.events if e.kind == "alarm_logged"][0]
        self.assertEqual(ev.data["code"], "T132")

    def test_catalogue_entries_build(self):
        for code in alarms.all_codes():
            s = alarms.signal_for(code, f"{code} text", "alarm_1")
            self.assertTrue(s.active and s.text)
            self.assertIsNotNone(alarms.lookup(code))
            self.assertIn(alarms.lookup(code)["class"], alarms.CLASSES)
            self.assertFalse(alarms.clear_for(code).active)

    @unittest.skipUnless(os.environ.get("BDH_NETWORK_TESTS"), "set BDH_NETWORK_TESTS=1 to check URLs")
    def test_howto_urls_resolve(self):
        urls = {e["howto"].url.split("#")[0] for e in alarms.CATALOGUE.values() if e["howto"]}
        for url in urls:
            req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "bdh-test"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                self.assertEqual(resp.status, 200, url)


class ElementTests(Base):
    def _run(self, powers, upper_rise_per_step=0.0, step=30):
        """Element on from T0, a decode every ``step`` s with ``powers``; returns the decodes."""
        out = [_decode(ha_states(T0 - 30))]
        upper = 45.0
        for i, power in enumerate(powers):
            t = T0 + i * step
            states = ha_states(t, heating_element_state="Upper Element", power=str(power),
                               upper_tank_temperature=str(upper))
            states["heating_element_state"] = ap.RoleState("Upper Element", {}, T0)
            out.append(_decode(states))
            upper += upper_rise_per_step
        return out

    def test_dead_element_fires_after_three_minutes(self):
        decodes = self._run([300] * 10)
        fired = [i for i, d in enumerate(decodes) if "element_no_power" in _signals(d)
                 and _signals(d)["element_no_power"].active]
        self.assertTrue(fired)
        self.assertGreater((fired[0] - 1) * 30, connector.ELEMENT_GRACE_S)
        self.assertIn("element_on", _kinds(decodes[1]))
        s = _signals(decodes[-1])["element_no_power"]
        self.assertEqual((s.family, s.severity), (ap.NOT_HEATING, ap.PROBLEM))
        self.assertEqual(s.facts["element"], "Upper Element")

    def test_healthy_element_never_fires(self):
        decodes = self._run([350] + [5300] * 20, upper_rise_per_step=0.4)
        self.assertFalse(any(s.active for d in decodes for s in d.signals if s.code == "element_no_power"))

    def test_low_power_but_rising_tank_never_fires(self):
        decodes = self._run([300] * 12, upper_rise_per_step=0.3)
        self.assertFalse(any(s.active for d in decodes for s in d.signals if s.code == "element_no_power"))

    def test_clears_when_element_draws_again(self):
        self._run([300] * 10)
        states = ha_states(T0 + 330, heating_element_state="Upper Element", power="5300",
                           upper_tank_temperature="45")
        sig = _signals(_decode(states))
        self.assertFalse(sig["element_no_power"].active)
        d = _decode(ha_states(T0 + 360, heating_element_state="Off"))
        self.assertIn("element_off", _kinds(d))
        self.assertNotIn("element_no_power", _signals(d))


class ReplayTests(Base):
    """Three days at Sun Peaks (Nov 27-29 2026): normal behaviour, two element runs, T132 x3."""

    @classmethod
    def setUpClass(cls):
        cls.fixture = _fixture("nov27_29_ha.json")

    def _all(self):
        return list(replay(self.fixture))

    def test_every_decode_fits_the_type(self):
        for _t, d in self._all():
            d.check("water_heater/1")

    def test_normal_element_runs_never_raise_element_no_power(self):
        decodes = self._all()
        self.assertFalse([t for t, d in decodes for s in d.signals
                          if s.code == "element_no_power" and s.active])
        offs = [e for _t, d in decodes for e in d.events if e.kind == "element_off"]
        long_runs = [e for e in offs if e.data["duration_s"] > 600]
        self.assertGreaterEqual(len(long_runs), 2)
        for e in long_runs:
            self.assertGreater(e.data["max_power_w"], 5000)
            self.assertGreater(e.data["upper_rise_c"], 8)

    def test_t132_comes_and_goes_three_times(self):
        events = [(t, e) for t, d in self._all() for e in d.events]
        appear = [t for t, e in events if e.kind == "alarm" and e.data["code"] == "T132"]
        clear = [t for t, e in events if e.kind == "alarm_clear" and e.data["code"] == "T132"]
        self.assertEqual(len(appear), 3)
        self.assertEqual(len(clear), 3)

    def test_s131_stays_active_throughout(self):
        for _t, d in self._all():
            s = _signals(d).get("S131")
            self.assertTrue(s is not None and s.active)

    def test_evening_draw_is_detected(self):
        day = datetime.fromisoformat("2026-11-27T21:50:00-08:00").timestamp()
        draws = [t for t, d in self._all() for e in d.events if e.kind == "draw"]
        self.assertTrue([t for t in draws if day <= t <= day + 20 * 60], draws)
        self.assertLess(len(draws), 40)

    def test_proxy_is_in_events_not_values(self):
        decodes = self._all()
        self.assertTrue(all("hot_water_proxy_pct" not in d.values for _t, d in decodes))
        ev = next(e for _t, d in decodes for e in d.events if e.kind == "element_on")
        self.assertIn("hot_water_proxy_pct", ev.data)
