"""Published lifecycle events remain durable when an observation is incomplete."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from relic_release import write_lifecycle_outputs


AXI = "axi_a22_relic"
EVENT = {"type": "released", "version": "43.0", "gameDate": "2026-06-17", "gameDateTZ": "US-ET", "ts": None}


def document(events, *, date="2026-12-11T00:00:00Z", extra=None):
    relics = {AXI: {"name": "Axi A22", "tier": "Axi", "rewards": []}, **(extra or {})}
    full = {"generated": date, "varziaRelics": [], "relics": {}}
    summary = {"generated": date, "varziaRelics": [], "items": {}}
    for key, identity in relics.items():
        history = events if key == AXI else []
        full["relics"][key] = {**identity, "status": "active", "varzia": False, "varziaSet": None, "events": history}
        observed = history[0] if history else {}
        summary["items"][key] = {
            "name": identity["name"], "tier": identity["tier"], "status": "active", "varzia": False, "varziaSet": None,
            "released": observed.get("gameDate"), "releasedTZ": observed.get("gameDateTZ"), "vaultedAt": None,
            "vaultedTZ": None, "lastChange": observed.get("gameDate"),
        }
    return relics, full, summary, {"generated": date, "versions": {}}


class LifecycleHistoryTests(unittest.TestCase):
    def test_only_the_observed_event_can_be_missing_from_wiki_not_from_output(self):
        new_key = "axi_z1_relic"
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            write_lifecycle_outputs(data, *document([EVENT]))
            candidate = document([], extra={new_key: {"name": "Axi Z1", "tier": "Axi", "rewards": []}})
            write_lifecycle_outputs(data, *candidate)
            full = json.loads((data / "relic-deep-date.json").read_bytes())
            summary = json.loads((data / "relic-deep-date-summary.json").read_bytes())
            self.assertEqual(full["relics"][AXI]["events"], [EVENT])
            self.assertEqual(summary["items"][AXI]["released"], EVENT["gameDate"])
            self.assertEqual(full["relics"][new_key]["events"], [])

    def test_conflicting_same_precision_date_keeps_all_prior_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            write_lifecycle_outputs(data, *document([EVENT]))
            frozen = {path: path.read_bytes() for path in data.iterdir()}
            with self.assertRaisesRegex(RuntimeError, "review"):
                write_lifecycle_outputs(data, *document([{**EVENT, "gameDate": "2026-06-18"}]))
            self.assertEqual({path: path.read_bytes() for path in data.iterdir()}, frozen)

    def test_corrupt_prior_lifecycle_is_never_a_first_release(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            write_lifecycle_outputs(data, *document([EVENT]))
            broken = data / "relic-deep-date.json"
            broken.write_bytes(b"broken baseline")
            with self.assertRaisesRegex(RuntimeError, "previous"):
                write_lifecycle_outputs(data, *document([]))
            self.assertEqual(broken.read_bytes(), b"broken baseline")
