"""The Rheem ProTerra alarm catalogue: what each code on the econet bus means.

Source: Rheem's ProTerra hybrid electric water heater Use & Care manual
(AP21937), "Troubleshooting Alarm Codes", pages 27-29 (``MANUAL``). The
manual lists ``A`` codes (alarms: the board stopped the compressor, an element
or the whole heater) and ``T`` codes (alerts: the heater keeps running). Newer
controller firmware reports some alerts with an ``S`` (service) prefix, e.g.
the Sun Peaks unit (WH-HPW5-H6-01-04) shows the manual's ``T131 Clean Filter
Reminder`` as ``S131``; ``aliases`` cover those.

Classes:

- ``reminder``: routine maintenance on a timer (maintenance severity, never a
  problem; the heater is fine).
- ``warning``: the heater keeps going but wants attention (check).
- ``fault``: the board disabled the heat pump, an element or the heater
  (problem, or ``critical`` for a leak or freezing).

``explains`` names the derived families the code is the root cause of, so the
hub hides e.g. "tank cold" behind the alarm that explains it.
"""
import re

from bdh_sdk import appliances as ap

MANUAL = "https://files.rheem.ca/blobazrheem/wp-content/uploads/sites/3/ProTerra-use-and-Care.pdf"
MAINTENANCE_PAGE = f"{MANUAL}#page=23"
ALARMS_PAGE = f"{MANUAL}#page=27"
ALARMS_PAGE_2 = f"{MANUAL}#page=28"

REMINDER = "reminder"
WARNING = "warning"
FAULT = "fault"
CLASSES = (REMINDER, WARNING, FAULT)

_CLASS_SEVERITY = {REMINDER: ap.MAINTENANCE, WARNING: ap.CHECK, FAULT: ap.PROBLEM}
_CLASS_FAMILY = {REMINDER: ap.MAINTENANCE, WARNING: ap.VENDOR_ALARM, FAULT: ap.VENDOR_ALARM}

CODE_RE = re.compile(r"\b([ASTE]\d{3})\b")

_NOT_HEATING = (ap.NOT_HEATING,)
_ELEMENTS_ONLY = "The heat pump is off and the electric elements are heating the water, so hot water keeps coming but costs more."
_DISABLED = "The heater has shut itself off, so the tank will cool down."
_TECH_GUEST = "The water heater needs a service visit. Hot water may run short until then."
_SLOW_GUEST = "Hot water may be limited for a little while."

_CALL_TECH = ap.HowTo("What to do", (
    "Note the code shown on the heater's display.",
    "Call a qualified technician or Rheem support with the code and the model number.",
), ALARMS_PAGE)

_SENSOR_HOWTO = ap.HowTo("Check the sensor", (
    "On the display open Service > Sensors: -40 °F means the sensor circuit is open, +250 °F that it is shorted.",
    "A technician checks the sensor's plug and resistance and replaces the sensor or board.",
), ALARMS_PAGE)

_COMPRESSOR_HOWTO = ap.HowTo("Check the heat pump", (
    "Make sure nothing blocks the air around the top of the heater.",
    "Check the air filter on top of the unit is clean.",
    "If the code keeps coming back, a technician checks the fan, compressor and wiring.",
), ALARMS_PAGE)

_ELEMENT_HOWTO = ap.HowTo("Check the heating element", (
    "Turn off the heater's breaker before anyone opens the access panels.",
    "A technician checks the element's wiring and resistance, then replaces the element or the control board.",
), ALARMS_PAGE_2)

_VALVE_HOWTO = ap.HowTo("Check the shut-off valve", (
    "Check the shut-off valve's cable is plugged in at both ends.",
    "Unplug the valve and plug it back in.",
    "If the alarm stays, call Rheem support.",
), ALARMS_PAGE_2)


def _entry(cls, meaning, text, *, guest="", howto=None, about="", severity=None, explains=(),
           aliases=()):
    return {"class": cls, "meaning": meaning, "text": text, "guest_text": guest, "howto": howto,
            "about": about, "severity": severity or _CLASS_SEVERITY[cls], "family": _CLASS_FAMILY[cls],
            "explains": tuple(explains), "aliases": tuple(aliases)}


#: Code -> entry. Codes and meanings are the manual's; the texts are ours.
CATALOGUE = {
    # -- reminders and alerts ---------------------------------------------------------------
    "T131": _entry(
        REMINDER, "Clean filter reminder (runtime timer)",
        "Routine maintenance: the air filter is due for a rinse. The heater is working normally.",
        aliases=("S131",),
        about="S131/T131 is a runtime timer, not a sensor: it appears every few months whether or "
              "not the filter is dirty.",
        howto=ap.HowTo("Clean the air filter", (
            "On the heater's display, set the mode to Electric or Off.",
            "Lift the air filter up out of its slot on top of the unit.",
            "Wash it with water and a little mild detergent.",
            "Let it dry, then lower it back into the slot.",
            "Set the mode back to what it was (usually Energy Saver).",
            "Clear the reminder: on the display open Current Alarms and press Clear Alarm.",
        ), MAINTENANCE_PAGE)),
    "T132": _entry(
        WARNING, "Water heater difficulty satisfying demand",
        "Hot water ran short: heavy use outpaced the heat pump, so the electric element took over "
        "to catch up. The heater is working; this clears by itself once the tank recovers.",
        guest=_SLOW_GUEST, explains=_NOT_HEATING, aliases=("S132",),
        about="An alert, not a fault: the heater couldn't keep up with demand.",
        howto=ap.HowTo("If it keeps happening", (
            "Check no hot tap is left running and look for leaks.",
            "Space out showers and laundry when the lodge is full.",
            "Switch to High Demand mode while many people are staying.",
        ), ALARMS_PAGE_2)),
    "T005": _entry(
        WARNING, "Compressor shutdown: discharge temperature high",
        "The heat pump paused because it isn't getting enough air. " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "T006": _entry(
        WARNING, "Suction temperature too low",
        "The heat pump paused because the air around it is too cold. " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "T009": _entry(
        WARNING, "Compressor wiring may be faulty",
        "The heat pump stopped: its wiring may be faulty. " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "T300": _entry(
        WARNING, "Water leak sensor not installed",
        "The water heater can't find its leak sensor, so it can't warn about a leak.",
        howto=ap.HowTo("Check the leak sensor", (
            "Check the leak sensor (the rope around the base) is in place.",
            "Check its cable is plugged into the control board.",
        ), ALARMS_PAGE_2)),
    "T504": _entry(
        WARNING, "WiFi chip communication error",
        "The heater's WiFi module isn't talking to its controller. Heating isn't affected.",
        about="Only the Rheem app connection is affected; BDH reads the heater over its own board."),
    "T901": _entry(
        WARNING, "Controller fault",
        "The heater's controller reported a fault. Call a technician if it comes back.",
        howto=_CALL_TECH),
    # -- compressor and heat pump ------------------------------------------------------------
    "A004": _entry(
        FAULT, "Compressor shutdown: discharge-suction trip",
        "The heat pump shut down (compressor fault). " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "A005": _entry(
        FAULT, "Compressor shutdown: discharge temperature high",
        "The heat pump shut down because it isn't getting enough air. " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "A006": _entry(
        FAULT, "Suction temperature too low",
        "The heat pump shut down (suction temperature too low). " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "A009": _entry(
        FAULT, "Compressor wiring may be faulty",
        "The heat pump shut down: its wiring may be faulty. " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, howto=_COMPRESSOR_HOWTO, explains=_NOT_HEATING),
    "A008": _entry(
        FAULT, "Dry fire condition detected",
        "The heater found air in the tank and shut off to protect its elements. " + _DISABLED,
        guest=_TECH_GUEST, explains=_NOT_HEATING,
        about="Usually an installation issue: air left in the tank after filling.",
        howto=ap.HowTo("Purge the air", (
            "Make sure the cold water supply to the heater is open.",
            "Run a hot water tap until water flows without spitting air.",
            "If the code stays, there is still air in the tank: run the tap again.",
        ), ALARMS_PAGE)),
    # -- sensors -------------------------------------------------------------------------------
    "A101": _entry(FAULT, "Suction temperature sensor failure",
                   "A heat pump sensor (suction) failed. " + _ELEMENTS_ONLY,
                   guest=_SLOW_GUEST, howto=_SENSOR_HOWTO, explains=_NOT_HEATING),
    "A102": _entry(FAULT, "Ambient temperature sensor failure",
                   "A heat pump sensor (room air) failed. " + _ELEMENTS_ONLY,
                   guest=_SLOW_GUEST, howto=_SENSOR_HOWTO, explains=_NOT_HEATING),
    "A103": _entry(FAULT, "Lower tank temperature sensor failure",
                   "The lower tank sensor failed. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_SENSOR_HOWTO, explains=_NOT_HEATING),
    "A104": _entry(FAULT, "Upper tank temperature sensor failure",
                   "The upper tank sensor failed. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_SENSOR_HOWTO, explains=_NOT_HEATING),
    "A105": _entry(FAULT, "Evaporator temperature sensor failure",
                   "A heat pump sensor (evaporator) failed. " + _ELEMENTS_ONLY,
                   guest=_SLOW_GUEST, howto=_SENSOR_HOWTO, explains=_NOT_HEATING),
    "A106": _entry(FAULT, "Discharge temperature sensor failure",
                   "A heat pump sensor (discharge) failed. " + _ELEMENTS_ONLY,
                   guest=_SLOW_GUEST, howto=_SENSOR_HOWTO, explains=_NOT_HEATING),
    # -- water ----------------------------------------------------------------------------------
    "A107": _entry(
        FAULT, "Water detected on floor: check for leaks",
        "The leak sensor at the base of the water heater is wet. Check for a leak now.",
        severity=ap.CRITICAL, guest="Water may be leaking near the water heater; please tell the owners.",
        howto=ap.HowTo("Check for a leak", (
            "Look for water around the base of the heater and its pipes.",
            "If it is leaking, close the cold water supply to the heater and call a plumber.",
            "If it's dry, the rope sensor may be damp: dry or replace it.",
        ), ALARMS_PAGE)),
    "A108": _entry(
        FAULT, "Condensate blocked: unclog line",
        "The condensate drain is blocked, so the heat pump stopped. " + _ELEMENTS_ONLY,
        guest=_SLOW_GUEST, explains=_NOT_HEATING,
        howto=ap.HowTo("Clear the condensate drain", (
            "Remove the top cover and look in the condensate pan.",
            "If there is water, find and clear the blockage in the condensate line.",
            "Pour a cup of bleach into the drain's access opening once a year to stop algae.",
        ), ALARMS_PAGE)),
    "A130": _entry(
        FAULT, "Unit off / air temperature freezing: enable unit",
        "Freeze warning: the heater is off and the room is below freezing. Turn the heater on.",
        severity=ap.CRITICAL, explains=_NOT_HEATING,
        howto=ap.HowTo("Protect the tank", (
            "Select a mode on the heater (e.g. Electric) to turn it on.",
            "Warm the room the heater is in.",
        ), ALARMS_PAGE_2)),
    # -- elements and relays -------------------------------------------------------------------
    "A125": _entry(FAULT, "Lower element error or relay stuck closed",
                   "The lower heating element or its relay failed. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_ELEMENT_HOWTO, explains=_NOT_HEATING),
    "A126": _entry(FAULT, "Upper element error or relay stuck closed",
                   "The upper heating element or its relay failed. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_ELEMENT_HOWTO, explains=_NOT_HEATING),
    "A127": _entry(FAULT, "Element wire routing error",
                   "The heating elements look mis-wired. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_ELEMENT_HOWTO, explains=_NOT_HEATING),
    "A128": _entry(FAULT, "Lower element relay failure to close",
                   "The lower element's relay won't close. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_ELEMENT_HOWTO, explains=_NOT_HEATING),
    "A129": _entry(FAULT, "Upper element relay failure to close",
                   "The upper element's relay won't close. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_ELEMENT_HOWTO, explains=_NOT_HEATING),
    "A200": _entry(
        FAULT, "High water temperature: ECO tripped",
        "The high-limit safety switch (ECO) tripped because the water got too hot. " + _DISABLED,
        guest=_TECH_GUEST, explains=_NOT_HEATING,
        about="The ECO must be reset by hand after a technician finds why the water overheated.",
        howto=_CALL_TECH),
    # -- shut-off valve ------------------------------------------------------------------------
    "A120": _entry(FAULT, "Shut-off valve can't close", "The automatic shut-off valve can't close, "
                   "so it can't stop a leak.", howto=_VALVE_HOWTO),
    "A121": _entry(FAULT, "Shut-off valve can't open", "The automatic shut-off valve can't open. "
                   + _DISABLED, guest=_TECH_GUEST, howto=_VALVE_HOWTO, explains=_NOT_HEATING),
    "A122": _entry(FAULT, "Shut-off valve inputs in error", "The automatic shut-off valve reports "
                   "an error.", howto=_VALVE_HOWTO),
    "A123": _entry(WARNING, "Shut-off valve not installed", "The heater expects an automatic "
                   "shut-off valve but can't find one.", howto=_VALVE_HOWTO),
    # -- controller ----------------------------------------------------------------------------
    "A502": _entry(FAULT, "Time clock needs to be programmed",
                   "The heater's controller failed (clock). " + _DISABLED,
                   guest=_TECH_GUEST, howto=_CALL_TECH, explains=_NOT_HEATING),
    "A503": _entry(FAULT, "Time clock not advancing properly",
                   "The heater's controller failed (clock). " + _DISABLED,
                   guest=_TECH_GUEST, howto=_CALL_TECH, explains=_NOT_HEATING),
    **{code: _entry(FAULT, "Controller fault: call tech service",
                    "The heater's controller failed. " + _DISABLED,
                    guest=_TECH_GUEST, howto=_CALL_TECH, explains=_NOT_HEATING)
       for code in ("A900", "A902", "A903", "A904", "A905")},
    "A906": _entry(FAULT, "Power board temperature protection sensor failure",
                   "The heater's controller is getting too hot. " + _DISABLED,
                   guest=_TECH_GUEST, howto=_CALL_TECH, explains=_NOT_HEATING),
}

_BY_ALIAS = {alias: code for code, e in CATALOGUE.items() for alias in e["aliases"]}


def lookup(code):
    """The catalogue entry for ``code`` (aliases included), or None."""
    return CATALOGUE.get(code) or CATALOGUE.get(_BY_ALIAS.get(code, ""))


def parse_codes(text):
    """Alarm codes in an alarm slot's text (``"S131 Clean Filter Reminder"`` -> ``["S131"]``)."""
    if not isinstance(text, str):
        return []
    return CODE_RE.findall(text.upper())


def signal_for(code, raw="", slot=""):
    """The active :class:`Signal` for ``code`` as shown in ``raw`` (an alarm slot's text)."""
    entry = lookup(code)
    facts = {"raw": raw[:200], "slot": slot}
    if entry is None:
        shown = raw.strip() or code
        return ap.Signal(code, ap.VENDOR_ALARM, ap.CHECK, True,
                         f"The water heater reports an alarm this connector doesn't know yet: "
                         f"{shown[:200]}.",
                         facts={**facts, "class": "unknown"})
    facts.update({"class": entry["class"], "meaning": entry["meaning"]})
    if entry["about"]:
        facts["about"] = entry["about"]
    return ap.Signal(code, entry["family"], entry["severity"], True, entry["text"],
                     guest_text=entry["guest_text"], howto=entry["howto"], facts=facts,
                     explains=entry["explains"])


def clear_for(code):
    """The :class:`Signal` that clears ``code``."""
    entry = lookup(code)
    family, severity = ((entry["family"], entry["severity"]) if entry
                        else (ap.VENDOR_ALARM, ap.CHECK))
    return ap.Signal(code, family, severity, False, "")


def all_codes():
    """Every catalogued code and alias."""
    return tuple(CATALOGUE) + tuple(_BY_ALIAS)
