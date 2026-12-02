"""Export a water heater's Home Assistant history as a replay fixture for the tests.

    HA_URL=http://192.168.10.212:8123 HA_TOKEN=... \
        python tools/export_ha_history.py 2026-11-27T00:00:00-08:00 2026-11-30T00:00:00-08:00 \
        > rheem_hpwh/fixtures/nov27_29_ha.json

Or convert a saved ``/api/history/period`` response: ``--from-file hist.json``.
Entities are matched to the connector's roles with ``Role.matches``; numeric
series are thinned to changes of at least 0.2 (°C, %) or 50 W so the
fixture stays small.
"""
import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from rheem_hpwh.connector import ROLES  # noqa: E402

PREFIX = "econet_hpwh"
STEP = {"power": 50.0}
DEFAULT_STEP = 0.2
#: Entities HA doesn't record a history for in the window: their static state.
STATIC = {
    "microcontroller_connected": "on",
    "vacation": "Off",
}
#: Units Home Assistant reports (°C install).
UNITS = {role: "°C" for role in ROLES if role.endswith("_temperature")}
UNITS.update({"power": "W", "hot_water": "%"})
#: The climate entity's attributes (constant over the window; minimal_response drops them).
CLIMATE_ATTRS = {"temperature": 55.0, "temperature_unit": "°C", "preset_mode": "Eco Mode"}


def _fetch(start, end):
    url = os.environ["HA_URL"].rstrip("/")
    ids = ",".join(f"{r.domain}.{PREFIX}" if r.match == PREFIX else f"{r.domain}.{PREFIX}_{r.match}"
                   for r in ROLES.values())
    q = urllib.parse.urlencode({"end_time": end, "filter_entity_id": ids,
                                "minimal_response": "", "no_attributes": ""})
    req = urllib.request.Request(f"{url}/api/history/period/{urllib.parse.quote(start)}?{q}",
                                 headers={"Authorization": f"Bearer {os.environ['HA_TOKEN']}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def _ts(text):
    return datetime.fromisoformat(text).timestamp()


def _role_of(entity_id):
    for role_id, role in ROLES.items():
        if role.matches(entity_id):
            return role_id
    return None


def convert(history):
    start = min(_ts(series[0]["last_changed"]) for series in history if series)
    initial, changes = dict(STATIC), []
    for series in history:
        if not series:
            continue
        role = _role_of(series[0]["entity_id"])
        if role is None:
            continue
        step = STEP.get(role, DEFAULT_STEP)
        last = None
        for i, point in enumerate(series):
            state = point["state"]
            t = round(_ts(point["last_changed"]) - start, 1)
            try:
                num = float(state)
            except (TypeError, ValueError):
                num = None
            if num is not None:
                if last is not None and abs(num - last) < step:
                    continue
                last = num
                state = round(num, 2)
            if i == 0:
                initial[role] = state
            elif changes and changes[-1][1] == role and changes[-1][2] == state:
                continue
            else:
                changes.append([t, role, state])
    changes.sort(key=lambda c: c[0])
    return {"source": "ha", "start": start, "units": UNITS,
            "attributes": {"water_heater": CLIMATE_ATTRS},
            "initial": initial, "changes": changes}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("start", nargs="?")
    p.add_argument("end", nargs="?")
    p.add_argument("--from-file")
    args = p.parse_args()
    history = json.load(open(args.from_file)) if args.from_file else _fetch(args.start, args.end)
    json.dump(convert(history), sys.stdout, separators=(",", ":"))


if __name__ == "__main__":
    main()
