import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from relic_release import (  # noqa: E402
    TAU_HOTFIX_RETIREMENT_EVIDENCE,
    TAU_ROTATION_EVIDENCE,
    migrate_approved_lifecycle_keys,
    resolve_local_relic_key,
    validate_lifecycle_release,
    validate_relic_key_continuity,
)


CHANCES = {
    "Common": {"Intact": 25.33, "Exceptional": 23.33, "Flawless": 20, "Radiant": 16.67},
    "Uncommon": {"Intact": 11, "Exceptional": 13, "Flawless": 17, "Radiant": 20},
    "Rare": {"Intact": 2, "Exceptional": 4, "Flawless": 6, "Radiant": 10},
}
AXI_Y2_REWARDS = [
    ("Fang Prime Blueprint", "fang_prime_blueprint", "Common"),
    ("Orthos Prime Handle", "orthos_prime_handle", "Common"),
    ("Epitaph Prime Barrel", "epitaph_prime_barrel", "Uncommon"),
    ("Yareli Prime Neuroptics Blueprint", "yareli_prime_neuroptics_blueprint", "Rare"),
    ("Akarius Prime Link", "akarius_prime_link", "Uncommon"),
    ("Kompressa Prime Blueprint", "kompressa_prime_blueprint", "Common"),
]


def make_axi_y2_relic():
    return {
        "name": "Axi Y2",
        "tier": "Axi",
        "vaulted": True,
        "rewards": [
            {"name": name, "urlName": slug, "rarity": rarity, "chances": dict(CHANCES[rarity])}
            for name, slug, rarity in AXI_Y2_REWARDS
        ],
    }


def make_lifecycle_record(relic, status="vaulted"):
    events = [
        {"type": "released", "gameDate": "2018-02-22", "gameDateTZ": "US-ET", "ts": None},
        {"type": "vaulted", "gameDate": "2023-08-30", "gameDateTZ": "US-ET", "ts": None},
    ]
    rewards = [
        {"name": reward["name"], "rarity": reward["rarity"], "urlName": reward["urlName"], "zh": None}
        for reward in relic["rewards"]
    ]
    full_record = {
        "name": relic["name"],
        "tier": relic["tier"],
        "isBaro": False,
        "status": status,
        "events": events,
        "rewards": rewards,
        "varzia": False,
        "varziaSet": None,
    }
    summary_record = {
        "name": relic["name"],
        "tier": relic["tier"],
        "status": status,
        "released": events[0]["gameDate"],
        "releasedTZ": events[0]["gameDateTZ"],
        "vaultedAt": events[1]["gameDate"],
        "vaultedTZ": events[1]["gameDateTZ"],
        "lastChange": events[-1]["gameDate"],
        "varzia": False,
        "varziaSet": None,
    }
    return full_record, summary_record


def canonical_relic_key(name, tier):
    import re
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + "_relic"


class RelicReleaseTests(unittest.TestCase):
    def test_tau_hotfix_records_both_events_without_rewriting_v20_history(self):
        base = make_axi_y2_relic()
        old_key, new_key = "meso_v20_relic", "meso_v21_relic"
        old = dict(base, name="Meso V20", tier="Meso", dropRotationEvidence=TAU_HOTFIX_RETIREMENT_EVIDENCE)
        new = dict(base, name="Meso V21", tier="Meso", vaulted=False, dropRotationEvidence=TAU_HOTFIX_RETIREMENT_EVIDENCE)
        relics = {"axi_y2_relic": base, old_key: old, new_key: new}
        original = {"type": "released", "version": "45.0", "gameDate": "2026-12-09",
                    "gameDateTZ": "US-ET", "ts": None, "source": "de-pc-patch-notes"}
        old_row, old_summary = make_lifecycle_record(old)
        old_row["events"] = [dict(original)]
        old_summary.update(released="2026-12-09", vaultedAt=None, vaultedTZ=None, lastChange="2026-12-09")
        other_row, other_summary = make_lifecycle_record(base)
        full = {"generated": "2026-12-10T04:54:04Z", "relics": {"axi_y2_relic": other_row, old_key: old_row},
                "varziaRelics": []}
        summary = {"generated": full["generated"], "items": {"axi_y2_relic": other_summary, old_key: old_summary},
                   "varziaRelics": []}
        previous = {"axi_y2_relic": base, old_key: old}

        self.assertTrue(migrate_approved_lifecycle_keys(relics, full, summary, True, previous))
        self.assertEqual(old_row["events"][0], original)
        self.assertEqual(old_row["events"][-1]["type"], "vaulted")
        self.assertEqual(summary["items"][old_key]["vaultedAt"], "2026-12-10")
        self.assertEqual(full["relics"][new_key]["events"][0]["type"], "released")
        self.assertEqual(summary["items"][new_key]["released"], "2026-12-10")
        self.assertIsNone(summary["items"][new_key]["vaultedAt"])
        self.assertFalse(migrate_approved_lifecycle_keys(relics, full, summary, True, previous))

    def test_exact_axi_y2_key_correction_is_accepted(self):
        relic = make_axi_y2_relic()
        mapping = validate_relic_key_continuity(
            {"axi_o7_relic": copy.deepcopy(relic)},
            {"axi_y2_relic": copy.deepcopy(relic)},
        )
        self.assertEqual(mapping, {"axi_o7_relic": "axi_y2_relic"})

    def test_corrected_record_matches_the_confirmed_official_reward_table(self):
        relic = make_axi_y2_relic()
        for old_slug, new_slug in (("axi_o7_relic", "axi_y2_relic"),):
            with self.subTest(old_slug=old_slug, new_slug=new_slug):
                mapping = validate_relic_key_continuity(
                    {old_slug: copy.deepcopy(relic)},
                    {new_slug: copy.deepcopy(relic)},
                )
                self.assertEqual(mapping[old_slug], new_slug)
        self.assertEqual(len(relic["rewards"]), 6)

    def test_any_semantic_change_blocks_the_key_correction(self):
        mutations = [
            lambda r: r.update(name="Axi O7"),
            lambda r: r.update(tier="Neo"),
            lambda r: r.update(vaulted=False),
            lambda r: r["rewards"][0].update(urlName="different_prime_blueprint"),
            lambda r: r["rewards"][0].update(rarity="Uncommon"),
            lambda r: r["rewards"][0]["chances"].update(Radiant=16),
        ]
        for mutate in mutations:
            with self.subTest(mutation=mutate):
                old = make_axi_y2_relic()
                new = make_axi_y2_relic()
                mutate(new)
                with self.assertRaises(RuntimeError):
                    validate_relic_key_continuity(
                        {"axi_o7_relic": old}, {"axi_y2_relic": new}
                    )

    def test_rejects_unrelated_missing_key_or_extra_key_delta(self):
        with self.assertRaises(RuntimeError):
            validate_relic_key_continuity({"lith_a1_relic": {}}, {})
        with self.assertRaises(RuntimeError):
            validate_relic_key_continuity(
                {"axi_o7_relic": make_axi_y2_relic()},
                {"axi_y2_relic": make_axi_y2_relic(), "neo_b1_relic": {}},
            )

    def test_rejects_candidate_that_still_uses_the_known_stale_key(self):
        relic = make_axi_y2_relic()
        with self.assertRaisesRegex(RuntimeError, "Known stale relic key"):
            validate_relic_key_continuity({"axi_o7_relic": relic}, {"axi_o7_relic": relic})

    def test_new_non_conflicting_relic_addition_remains_allowed(self):
        self.assertEqual(
            validate_relic_key_continuity({"lith_a1_relic": {}}, {"lith_a1_relic": {}, "neo_b1_relic": {}}),
            {},
        )

    def test_lifecycle_rekey_preserves_history_and_is_idempotent(self):
        relic = make_axi_y2_relic()
        full_record, summary_record = make_lifecycle_record(relic)
        full = {"generated": "test-generation", "relics": {"axi_o7_relic": full_record}, "varziaRelics": []}
        summary = {"generated": "test-generation", "items": {"axi_o7_relic": summary_record}, "varziaRelics": []}
        original_full = copy.deepcopy(full_record)
        original_summary = copy.deepcopy(summary_record)

        changed = migrate_approved_lifecycle_keys({"axi_y2_relic": relic}, full, summary)
        self.assertTrue(changed)
        self.assertNotIn("axi_o7_relic", full["relics"])
        self.assertNotIn("axi_o7_relic", summary["items"])
        self.assertEqual(full["relics"]["axi_y2_relic"], original_full)
        self.assertEqual(summary["items"]["axi_y2_relic"], original_summary)
        self.assertEqual(validate_lifecycle_release({"axi_y2_relic": relic}, full, summary), 1)
        self.assertFalse(migrate_approved_lifecycle_keys({"axi_y2_relic": relic}, full, summary))

    def test_lifecycle_rekey_rejects_both_keys_or_reward_disagreement(self):
        relic = make_axi_y2_relic()
        full_record, summary_record = make_lifecycle_record(relic)
        full = {"generated": "g", "relics": {"axi_o7_relic": full_record, "axi_y2_relic": copy.deepcopy(full_record)}, "varziaRelics": []}
        summary = {"generated": "g", "items": {"axi_o7_relic": summary_record}, "varziaRelics": []}
        with self.assertRaisesRegex(RuntimeError, "exactly one"):
            migrate_approved_lifecycle_keys({"axi_y2_relic": relic}, full, summary)

        full = {"generated": "g", "relics": {"axi_o7_relic": full_record}, "varziaRelics": []}
        full["relics"]["axi_o7_relic"]["rewards"][0]["urlName"] = "wrong_reward_identity"
        summary = {"generated": "g", "items": {"axi_o7_relic": summary_record}, "varziaRelics": []}
        with self.assertRaisesRegex(RuntimeError, "reward identity mismatch"):
            migrate_approved_lifecycle_keys({"axi_y2_relic": relic}, full, summary)

    def test_verified_regular_rotation_changes_status_only_and_preserves_prime_resurgence(self):
        key = "axi_a22_relic"
        relic = dict(make_axi_y2_relic(), name="Axi A22", dropRotationEvidence=TAU_ROTATION_EVIDENCE)
        row, item = make_lifecycle_record(relic, status="active")
        for record in (row, item):
            record.update(varzia=True, varziaSet="example-current-vendor-window")
        existing = make_axi_y2_relic()
        existing_row, existing_summary = make_lifecycle_record(existing)
        relics = {key: relic, "axi_y2_relic": existing}
        full = {"generated": "g", "relics": {key: row, "axi_y2_relic": existing_row}, "varziaRelics": [key]}
        summary = {"generated": "g", "items": {key: item, "axi_y2_relic": existing_summary}, "varziaRelics": [key]}
        saved_row, saved_item = copy.deepcopy(row), copy.deepcopy(item)
        with self.assertRaisesRegex(RuntimeError, "verified rotation status mismatch"):
            validate_lifecycle_release(relics, full, summary)
        self.assertTrue(migrate_approved_lifecycle_keys(relics, full, summary))
        self.assertEqual(full["relics"][key], {**saved_row, "status": "vaulted"})
        self.assertEqual(summary["items"][key], {**saved_item, "status": "vaulted"})
        self.assertEqual(full["varziaRelics"], [key])
        self.assertEqual(summary["varziaRelics"], [key])
        self.assertFalse(migrate_approved_lifecycle_keys(relics, full, summary))

    def test_official_reward_refresh_changes_only_snapshot_and_preserves_history(self):
        previous = make_axi_y2_relic()
        candidate = copy.deepcopy(previous)
        candidate["rewards"][0].update(
            name="Updated Prime Blueprint",
            urlName="updated_prime_blueprint",
        )
        full_record, summary_record = make_lifecycle_record(previous)
        next(
            reward for reward in full_record["rewards"]
            if reward["urlName"] == "orthos_prime_handle"
        )["zh"] = "保留的中文名"
        full = {"generated": "test-generation", "relics": {"axi_y2_relic": full_record}, "varziaRelics": []}
        summary = {"generated": "test-generation", "items": {"axi_y2_relic": summary_record}, "varziaRelics": []}
        original_events = copy.deepcopy(full_record["events"])
        original_non_reward_fields = {
            key: copy.deepcopy(value)
            for key, value in full_record.items()
            if key != "rewards"
        }
        original_summary = copy.deepcopy(summary)

        changed = migrate_approved_lifecycle_keys(
            {"axi_y2_relic": candidate}, full, summary,
            refresh_official_rewards=True,
        )

        self.assertTrue(changed)
        refreshed = full["relics"]["axi_y2_relic"]
        self.assertEqual(refreshed["events"], original_events)
        self.assertEqual(
            {key: value for key, value in refreshed.items() if key != "rewards"},
            original_non_reward_fields,
        )
        self.assertEqual(summary, original_summary)
        self.assertEqual(
            next(
                reward for reward in refreshed["rewards"]
                if reward["urlName"] == "updated_prime_blueprint"
            )["name"],
            "Updated Prime Blueprint",
        )
        self.assertNotIn("fang_prime_blueprint", {r["urlName"] for r in refreshed["rewards"]})
        self.assertEqual(
            next(r for r in refreshed["rewards"] if r["urlName"] == "orthos_prime_handle")["zh"],
            "保留的中文名",
        )
        self.assertFalse(
            migrate_approved_lifecycle_keys(
                {"axi_y2_relic": candidate}, full, summary,
                refresh_official_rewards=True,
            )
        )

    def test_official_reward_refresh_rejects_invalid_rarity_chance_without_mutation(self):
        relic = make_axi_y2_relic()
        relic["rewards"][0]["chances"]["Radiant"] = 17
        full_record, summary_record = make_lifecycle_record(make_axi_y2_relic())
        full = {"generated": "g", "relics": {"axi_y2_relic": full_record}, "varziaRelics": []}
        summary = {"generated": "g", "items": {"axi_y2_relic": summary_record}, "varziaRelics": []}
        original_full = copy.deepcopy(full)

        with self.assertRaisesRegex(RuntimeError, "official relic chance/rarity mismatch"):
            migrate_approved_lifecycle_keys(
                {"axi_y2_relic": relic}, full, summary,
                refresh_official_rewards=True,
            )
        self.assertEqual(full, original_full)

    def test_official_table_can_list_same_reward_name_in_distinct_rarity_slots(self):
        previous = make_axi_y2_relic()
        candidate = copy.deepcopy(previous)
        candidate["rewards"][0].update(name="2X Forma Blueprint", urlName="")
        candidate["rewards"][2].update(name="2X Forma Blueprint", urlName="")
        full_record, summary_record = make_lifecycle_record(previous)
        full = {"generated": "g", "relics": {"axi_y2_relic": full_record}, "varziaRelics": []}
        summary = {"generated": "g", "items": {"axi_y2_relic": summary_record}, "varziaRelics": []}

        changed = migrate_approved_lifecycle_keys(
            {"axi_y2_relic": candidate}, full, summary,
            refresh_official_rewards=True,
        )

        self.assertTrue(changed)
        forma_rows = [
            reward for reward in full["relics"]["axi_y2_relic"]["rewards"]
            if reward["name"] == "2X Forma Blueprint"
        ]
        self.assertEqual({r["rarity"] for r in forma_rows}, {"Common", "Uncommon"})
        self.assertEqual(len(forma_rows), 2)

    def test_new_active_relic_gets_unknown_history_only_when_absent_from_baseline(self):
        relic = make_axi_y2_relic()
        relic["name"] = "Axi C13"
        relic["vaulted"] = False
        key = "axi_c13_relic"
        existing = make_axi_y2_relic()
        full_row, summary_row = make_lifecycle_record(existing)
        full = {"generated": "old", "relics": {"axi_y2_relic": full_row}, "varziaRelics": []}
        summary = {"generated": "old", "items": {"axi_y2_relic": summary_row}, "varziaRelics": []}
        current = {"axi_y2_relic": existing, key: relic}

        changed = migrate_approved_lifecycle_keys(
            current, full, summary,
            refresh_official_rewards=True,
            previous_relics={},
        )

        self.assertTrue(changed)
        row = full["relics"][key]
        self.assertEqual(row["status"], "active")
        self.assertEqual(row["events"], [])
        self.assertEqual(len(row["rewards"]), 6)
        self.assertEqual(summary["items"][key]["released"], None)
        self.assertNotEqual(full["generated"], "old")
        self.assertEqual(full["generated"], summary["generated"])
        self.assertEqual(validate_lifecycle_release(current, full, summary), 2)
        self.assertFalse(migrate_approved_lifecycle_keys(
            current, full, summary,
            refresh_official_rewards=True,
            previous_relics={},
        ))

    def test_new_lifecycle_seed_rejects_key_missing_from_baseline(self):
        relic = make_axi_y2_relic()
        relic["name"] = "Axi C13"
        relic["vaulted"] = False
        key = "axi_c13_relic"
        existing = make_axi_y2_relic()
        full_row, summary_row = make_lifecycle_record(existing)
        with self.assertRaisesRegex(RuntimeError, "not new relative to previous relic database"):
            migrate_approved_lifecycle_keys(
                {"axi_y2_relic": existing, key: relic},
                {"generated": "g", "relics": {"axi_y2_relic": full_row}, "varziaRelics": []},
                {"generated": "g", "items": {"axi_y2_relic": summary_row}, "varziaRelics": []},
                refresh_official_rewards=True,
                previous_relics={key: copy.deepcopy(relic)},
            )

    def test_new_lifecycle_seed_rejects_one_sided_missing_key_sets(self):
        relic = make_axi_y2_relic()
        relic["name"] = "Axi C13"
        relic["vaulted"] = False
        key = "axi_c13_relic"
        existing = make_axi_y2_relic()
        full_row, summary_row = make_lifecycle_record(existing)
        with self.assertRaisesRegex(RuntimeError, "missing lifecycle keys differ"):
            migrate_approved_lifecycle_keys(
                {"axi_y2_relic": existing, key: relic},
                {"generated": "g", "relics": {"axi_y2_relic": full_row}, "varziaRelics": []},
                {"generated": "g", "items": {"axi_y2_relic": summary_row, key: {}}, "varziaRelics": []},
                refresh_official_rewards=True,
                previous_relics={},
            )

    def test_deep_date_resolver_uses_exact_canonical_identity_only(self):
        relic = make_axi_y2_relic()
        self.assertEqual(
            resolve_local_relic_key("Axi Y2", "Axi", {"axi_y2_relic": relic}, canonical_relic_key),
            "axi_y2_relic",
        )
        with self.assertRaisesRegex(RuntimeError, "name-only match"):
            resolve_local_relic_key("Axi Y2", "Axi", {"axi_o7_relic": relic}, canonical_relic_key)
        mismatched_tier = copy.deepcopy(relic)
        mismatched_tier["tier"] = "Neo"
        with self.assertRaisesRegex(RuntimeError, "Canonical key collision"):
            resolve_local_relic_key("Axi Y2", "Axi", {"axi_y2_relic": mismatched_tier}, canonical_relic_key)
        self.assertIsNone(resolve_local_relic_key("Axi Z9", "Axi", {}, canonical_relic_key))


if __name__ == "__main__":
    unittest.main()
