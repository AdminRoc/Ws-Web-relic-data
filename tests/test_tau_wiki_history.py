"""A lagging Wiki introduction cannot supersede the reviewed DE replacement."""
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_deep_date_db as builder
from relic_release import TAU_HOTFIX_RETIREMENT_EVIDENCE


class TauWikiHistoryTests(unittest.TestCase):
    def test_exact_wiki_launch_claim_keeps_reviewed_hotfix_and_other_conflicts_stop(self):
        key = "meso_v21_relic"
        local = {key: {
            "name": "Meso V21", "tier": "Meso", "vaulted": False,
            "dropRotationEvidence": TAU_HOTFIX_RETIREMENT_EVIDENCE,
            "rewards": [{"name": f"Test {n}", "urlName": f"test_{n}", "rarity": rarity}
                        for n, rarity in enumerate(["Common"] * 3 + ["Uncommon"] * 2 + ["Rare"])],
        }}
        wiki = {}
        with tempfile.TemporaryDirectory() as temp, contextlib.redirect_stdout(io.StringIO()), patch.multiple(
            builder, DATA_DIR=temp, fetch_text=lambda url: "", parse_wiki_module=lambda _: wiki,
            fetch_all_update_indexes=lambda *a, **kw: ({}, []), build_patchlogs_map=lambda: ({}, []),
            load_local_relics=lambda: local, fetch_varzia_relics=lambda: [(key, "mock")],
            now_iso=lambda: "2026-12-12T08:00:00Z",
        ):
            builder.main()
            path = Path(temp) / "relic-deep-date.json"
            original = path.read_bytes()
            old = json.loads(original)["relics"][key]["events"]
            self.assertEqual([(e["version"], e["source"]) for e in old], [("45.0.2", "de-pc-patch-notes")])
            wiki["Meso V21"] = {"tier": "Meso", "isBaro": False, "introduced": "45.0", "vaulted": None}
            builder.main()
            self.assertEqual(path.read_bytes(), original)
            for version, evidence in [("45.0.1", TAU_HOTFIX_RETIREMENT_EVIDENCE), ("45.0", None)]:
                wiki["Meso V21"]["introduced"] = version
                local[key]["dropRotationEvidence"] = evidence
                with self.assertRaisesRegex(RuntimeError, "Introduced version conflict"):
                    builder.main()
                self.assertEqual(path.read_bytes(), original)
