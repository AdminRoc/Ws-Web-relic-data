import copy
import json
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_relic_db import (  # noqa: E402
    apply_reviewed_tau_hotfix_replacement,
    apply_reviewed_tau_hotfix_retirement,
    apply_reviewed_tau_rotation_status,
    build_names_zh,
    is_regular_official_acquisition,
    merge_official_relics,
    preserve_marketless_requiem_records,
    source_relic_key,
)
from relic_release import REVIEWED_TAU_ROTATION_RELICS, verified_tau_rotation_status  # noqa: E402


class BuildRelicDbIdentityTests(unittest.TestCase):
    def test_reward_names_publish_unique_market_ids_before_replacing_output(self):
        reward = {'one': {'urlName': 'first', 'name': 'One'}, 'two': {'urlName': 'second', 'name': 'Two'}}
        first = {'slug': 'first', 'id': 'a' * 24, 'zh': '一', 'en': 'One'}
        second = {'slug': 'second', 'id': 'b' * 24, 'en': 'Two'}
        with tempfile.TemporaryDirectory() as directory, patch('build_relic_db.DATA_DIR', directory):
            build_names_zh(reward, [first, second])
            output = Path(directory) / 'item-names-zh.json'
            published = output.read_bytes()
            self.assertEqual(json.loads(published)['second']['id'], second['id'])
            for bad in ([first], [first, first, second], [first, dict(second, id=first['id'])]):
                with self.assertRaises(ValueError):
                    build_names_zh(reward, bad)
                self.assertEqual(output.read_bytes(), published)

    def test_limits_stay_in_runner_file_bound_to_verified_ids(self):
        uid = "a"*24
        reward = {"sample": {"urlName":"sample", "name":"Sample"}}
        market = [dict(slug="sample", id=uid, en="Sample", maxRank=3)]
        with tempfile.TemporaryDirectory() as directory, patch("build_relic_db.DATA_DIR", directory):
            limits = Path(directory, "runner.json")
            with patch.dict("os.environ", {"RELIC_RANK_CATALOG": str(limits)}):
                build_names_zh(reward, market)
            self.assertEqual(json.loads(limits.read_bytes()), {uid:3})
            self.assertEqual(json.loads(Path(directory, "item-names-zh.json").read_bytes()),
                             {"sample":{"id":uid, "en":"Sample", "zh":""}})

    def test_requiem_relics_without_market_info_keep_canonical_keys(self):
        expected = {
            "Requiem Eterna Relic": "requiem_eterna_relic",
            "Requiem I": "requiem_i_relic",
            "Requiem II": "requiem_ii_relic",
            "Requiem III": "requiem_iii_relic",
            "Requiem IV": "requiem_iv_relic",
        }
        for name, key in expected.items():
            with self.subTest(name=name):
                self.assertEqual(source_relic_key(name, ""), key)

    def test_existing_market_identity_takes_precedence(self):
        self.assertEqual(source_relic_key("Axi C13", "axi_c13_relic"), "axi_c13_relic")

    def test_unknown_or_non_requiem_without_market_identity_is_not_guessed(self):
        self.assertIsNone(source_relic_key("Requiem V", ""))
        self.assertIsNone(source_relic_key("Axi C13", ""))

    def test_marketless_requiem_keeps_previous_status_and_rewards_unchanged(self):
        previous = {
            "requiem_i_relic": {
                "name": "Requiem I", "tier": "Requiem", "vaulted": True,
                "rewards": [{"name": "existing reward", "urlName": "existing_reward"}],
            }
        }
        candidate = {}

        preserve_marketless_requiem_records(candidate, previous, {"Requiem I"})

        self.assertEqual(candidate, previous)
        self.assertIsNot(candidate["requiem_i_relic"], previous["requiem_i_relic"])

    def test_marketless_requiem_requires_known_identity_and_previous_record(self):
        with self.assertRaisesRegex(RuntimeError, "Unknown marketless Requiem identity"):
            preserve_marketless_requiem_records({}, {}, {"Requiem V"})
        with self.assertRaisesRegex(RuntimeError, "no previous canonical record"):
            preserve_marketless_requiem_records({}, {}, {"Requiem I"})


class OfficialRelicRewardTests(unittest.TestCase):
    @staticmethod
    def drops(relic, reward):
        names = (reward, "Forma Blueprint", "Orokin Reactor Blueprint", "2X Forma Blueprint",
                 "Exilus Weapon Adapter Blueprint", "Orokin Catalyst Blueprint")
        by_refinement = {
            "Intact": (25.33, 25.33, 25.33, 11, 11, 2),
            "Exceptional": (23.33, 23.33, 23.33, 13, 13, 4),
            "Flawless": (20, 20, 20, 17, 17, 6),
            "Radiant": (16.67, 16.67, 16.67, 20, 20, 10),
        }
        drops = {}
        for refinement, chances in by_refinement.items():
            for name, chance in zip(names, chances):
                drops.setdefault(name, {"sources": []})["sources"].append({
                    "section": "Relics", "source": f"{relic} Relic ({refinement})",
                    "chance": chance,
                })
        return drops

    def test_official_whole_companions_stay_searchable_without_guessing_market_identity(self):
        for relic, name in (("Axi B13", "Carrier Prime"), ("Meso V19", "Wyrm Prime")):
            with self.subTest(relic=relic):
                candidate = {}
                market = [
                    {"en": f"{name} Blueprint", "slug": "component_blueprint"},
                    {"en": f"{name} Set", "slug": "companion_set"},
                ]
                merge_official_relics(candidate, self.drops(relic, name), market)
                rewards = next(iter(candidate.values()))["rewards"]
                self.assertEqual(len(rewards), 6)
                companion = next(r for r in rewards if r["name"] == name)
                self.assertEqual(companion["urlName"], "")
                self.assertEqual(companion["rarity"], "Common")
                self.assertEqual(companion["chances"], {
                    "Intact": 25.33, "Exceptional": 23.33, "Flawless": 20, "Radiant": 16.67,
                })

    def test_an_actual_exact_market_identity_still_takes_precedence(self):
        candidate = {}
        merge_official_relics(candidate, self.drops("Axi B13", "Carrier Prime"), [
            {"en": "Carrier Prime", "slug": "carrier_prime"},
        ])
        companion = next(r for r in candidate["axi_b13_relic"]["rewards"] if r["name"] == "Carrier Prime")
        self.assertEqual(companion["urlName"], "carrier_prime")

    def test_other_missing_prime_mappings_still_fail(self):
        for relic, name in (("Axi B13", "Wyrm Prime"), ("Axi B14", "Carrier Prime"),
                            ("Meso V19", "Wyrm Prime Blueprint")):
            with self.subTest(relic=relic, reward=name):
                with self.assertRaisesRegex(RuntimeError, "Official rewards missing market mappings"):
                    merge_official_relics({}, self.drops(relic, name), [])

    def test_expected_marketless_identity_does_not_exempt_incomplete_table(self):
        drops = self.drops("Axi B13", "Carrier Prime")
        drops["Carrier Prime"]["sources"].pop()
        with self.assertRaisesRegex(RuntimeError, "Incomplete official reward table"):
            merge_official_relics({}, drops, [])


class ReviewedTauRotationTests(unittest.TestCase):
    @staticmethod
    def relics():
        return {
            **{key: {"name": name, "vaulted": False} for key, name in REVIEWED_TAU_ROTATION_RELICS.items()},
            "neo_a1_relic": {"name": "Neo A1", "vaulted": False},
        }

    def setUp(self):
        self.official = set(REVIEWED_TAU_ROTATION_RELICS) | {"axi_b13_relic", "lith_m11_relic"}
        self.tau_drops = {"Lith M11 Relic": {"sources": [
            {"section": "Missions", "source": "Perita/Coral  (Defense)", "rotation": "Rotation A", "chance": 10},
        ]}}
        self.key = "lith_a13_relic"

    def test_complete_tau_evidence_affects_only_the_reviewed_identities(self):
        candidate = self.relics()
        apply_reviewed_tau_rotation_status(candidate, self.relics(), self.tau_drops, self.official)
        self.assertEqual(
            {key for key, relic in candidate.items() if verified_tau_rotation_status(key, relic) == "vaulted"},
            set(REVIEWED_TAU_ROTATION_RELICS),
        )
        self.assertFalse(candidate["neo_a1_relic"]["vaulted"])

    def test_missing_tau_or_opening_evidence_never_starts_retirement(self):
        for drops, confirmed in (({}, self.official), (self.tau_drops, self.official - {self.key})):
            candidate = self.relics()
            apply_reviewed_tau_rotation_status(candidate, self.relics(), drops, confirmed)
            self.assertEqual(candidate, self.relics())

    def test_stale_feed_does_not_undo_confirmed_state_but_a_real_mission_return_can(self):
        candidate = self.relics()
        apply_reviewed_tau_rotation_status(candidate, self.relics(), self.tau_drops, self.official)
        currently_unavailable = copy.deepcopy(candidate)
        candidate = self.relics()
        stale_drops = {"Lith A13 Relic": {"sources": [
            {"section": "Missions", "source": "Void/Hepit (Capture)", "chance": 10},
        ]}}
        apply_reviewed_tau_rotation_status(candidate, currently_unavailable, stale_drops, self.official)
        self.assertTrue(candidate[self.key]["vaulted"])

        for section, source, rotation in (
            ("Missions", "Void/Hepit (Capture)", ""),
            ("Missions", "Perita/Coral  (Defense)", "Rotation B"),
            ("Missions", "Höllvania/Hell-Scrub: Techrot (Survival)", "Rotation C"),
            ("Cetus Bounty Rewards", "Level 40 - 60 Cetus Bounty", "Rotation A · Stage 1"),
            ("Orb Vallis Bounty Rewards", "Level 5 - 15 Orb Vallis Bounty", "Rotation B · Stage 4 of 5"),
            ("Cambion Drift Bounty Rewards", "Level 30 - 40 Cambion Drift Bounty", "Rotation C · Stage 1"),
            ("Cambion Drift Bounty Rewards", "Level 40 - 50 Arcana Isolation Vault", "Rotation A · Stage 4 of 5"),
        ):
            with self.subTest(section=section, source=source):
                candidate = self.relics()
                row = {"section": section, "source": source, "rotation": rotation, "chance": 5}
                later = {**self.tau_drops, "Lith A13 Relic (Radiant)": {"sources": [row]}}
                apply_reviewed_tau_rotation_status(candidate, currently_unavailable, later, self.official)
                self.assertFalse(candidate[self.key]["vaulted"])
                self.assertTrue(all(candidate[key] == currently_unavailable[key] for key in candidate
                                    if key != self.key))

    def test_unknown_and_nonregular_sources_do_not_reopen_reviewed_relics(self):
        previous = self.relics()
        apply_reviewed_tau_rotation_status(previous, self.relics(), self.tau_drops, self.official)
        for section, source, rotation in (
            ("Missions", "Event: Earth/Coba (Defense)", ""),
            ("Missions", "Event: Höllvania/Exterminate: Techrot (Exterminate)", ""),
            ("Missions", "Dark Refractory, Deimos/Recall: Dactolyst (The Perita Rebellion)", "Rotation A"),
            ("Missions", "Höllvania/Exterminate: (Exterminate)", ""),
            ("Missions", "Höllvania/Exterminate: Scaldra/Techrot (Exterminate)", ""),
            ("Missions", "Höllvania/Exterminate: Placeholder (Exterminate)", ""),
            ("Missions", "Unknown/Placeholder", ""),
            ("Missions", "Void/Placeholder (Capture)", ""),
            ("Missions", "Void/Hepit (Unknown)", ""),
            ("Missions", "Void/Hepit", ""),
            ("Missions", "Void/Hepit (Capture)", "Rotation A · Stage 1"),
            ("Missions", "Level 5 - 15 Cetus Bounty", "Rotation A · Stage 1"),
            ("Cetus Bounty Rewards", "Void/Hepit (Capture)", ""),
            ("Cetus Bounty Rewards", "Level 5 - 15 Orb Vallis Bounty", "Rotation A · Stage 1"),
            ("Cetus Bounty Rewards", "Level 30 - 40 Arcana Isolation Vault", "Rotation A · Stage 1"),
            ("Cetus Bounty Rewards", "Level 15 - 25 Ghoul Bounty", "Rotation A · Stage 1"),
            ("Cetus Bounty Rewards", "Level 15 - 25 Plague Star", "Rotation A · Stage 1"),
            ("Orb Vallis Bounty Rewards", "Final Stage", "Rotation B · Stage 4 of 5"),
            ("Cambion Drift Bounty Rewards", "Level 40 - 50 Arcana Isolation Vault", "Unknown"),
            ("Prime Resurgence", "Varzia", ""),
        ):
            with self.subTest(section=section, source=source):
                row = {"section": section, "source": source, "rotation": rotation, "chance": 5}
                self.assertFalse(is_regular_official_acquisition(row))
                later = {**self.tau_drops, "Lith A13 Relic": {"sources": [row]}}
                candidate = self.relics()
                apply_reviewed_tau_rotation_status(candidate, previous, later, self.official)
                self.assertEqual(candidate, previous)
                # With no prior proof, an ambiguous acquisition is not declared retired or active.
                candidate = self.relics()
                apply_reviewed_tau_rotation_status(candidate, {}, later, self.official)
                self.assertEqual(candidate[self.key], self.relics()[self.key])

    def test_all_five_attested_hollvania_colon_labels_are_regular_missions(self):
        for source, rotation in (
            ("Höllvania/Assassinate: H-09 Tank (Assassination)", ""),
            ("Höllvania/Exterminate: Scaldra (Exterminate)", ""),
            ("Höllvania/Exterminate: Techrot (Exterminate)", ""),
            ("Höllvania/Hell-Scrub: Scaldra (Survival)", "Rotation A"),
            ("Höllvania/Hell-Scrub: Techrot (Survival)", "Rotation C"),
        ):
            with self.subTest(source=source):
                self.assertTrue(is_regular_official_acquisition(
                    {"section": "Missions", "source": source, "rotation": rotation, "chance": 5}
                ))

    def test_nonpositive_and_invalid_acquisition_probabilities_are_not_evidence(self):
        for chance in (0, -1, None, True, "5", float("nan"), float("inf"), 101):
            for section, source, rotation in (
                ("Missions", "Void/Hepit (Capture)", ""),
                ("Cetus Bounty Rewards", "Level 5 - 15 Cetus Bounty", "Rotation A · Stage 1"),
            ):
                with self.subTest(chance=chance, section=section):
                    self.assertFalse(is_regular_official_acquisition(
                        {"section": section, "source": source, "rotation": rotation, "chance": chance}
                    ))


class TauHotfixRetirementTests(unittest.TestCase):
    key = "meso_v20_relic"

    def fixture(self):
        grades = {"Intact": 25.33, "Exceptional": 23.33, "Flawless": 20, "Radiant": 16.67}
        legacy = {"name": "Vadarya Prime Blueprint", "urlName": "vadarya_prime_blueprint",
                  "rarity": "Common", "chances": grades}
        return {"name": "Meso V20", "tier": "Meso", "vaulted": False,
                "rewards": [legacy, *({"name": f"other reward {n}"} for n in range(5))]}

    def test_preserves_v20_opening_table_during_and_after_acquisition_removal(self):
        old = self.fixture()
        for working, official in (({self.key: old}, {self.key}), ({}, set())):
            with self.subTest(official=official):
                replacement = {"name": "Meso V21", "tier": "Meso", "vaulted": False, "rewards": []}
                working["meso_v21_relic"] = replacement
                apply_reviewed_tau_hotfix_retirement(working, {self.key: old}, official)
                self.assertEqual(verified_tau_rotation_status(self.key, working[self.key]), "vaulted")
                self.assertEqual(working[self.key]["rewards"], old["rewards"])
                self.assertFalse(old["vaulted"])
                self.assertIs(working["meso_v21_relic"], replacement)

    def test_missing_or_mismatched_history_does_not_create_rewards(self):
        working = {}
        apply_reviewed_tau_hotfix_retirement(working, {}, set())
        self.assertEqual(working, {})
        wrong = self.fixture()
        wrong["rewards"][0]["rarity"] = "Rare"
        with self.assertRaisesRegex(RuntimeError, "V20.*opening"):
            apply_reviewed_tau_hotfix_retirement(working, {self.key: wrong}, set())

    def test_publishes_distinct_v21_rewards_and_preserves_v20(self):
        old = self.fixture()
        working = {}
        apply_reviewed_tau_hotfix_retirement(working, {self.key: old}, set())
        apply_reviewed_tau_hotfix_replacement(working, {self.key: old}, set())

        new_key = "meso_v21_relic"
        rewards = {row["name"]: row for row in working[new_key]["rewards"]}
        self.assertEqual(set(rewards), {
            "Vitrica Prime Handle", "Kompressa Prime Receiver", "2X Forma Blueprint",
            "Kestrel Prime Blade", "Paris Prime Upper Limb", "Lex Prime Blueprint",
        })
        self.assertEqual(rewards["Lex Prime Blueprint"]["urlName"], "lex_prime_blueprint")
        self.assertEqual(rewards["Lex Prime Blueprint"]["chances"], {
            "Intact": 25.33, "Exceptional": 23.33, "Flawless": 20.0, "Radiant": 16.67,
        })
        self.assertEqual(rewards["2X Forma Blueprint"]["chances"]["Intact"], 11.0)
        self.assertEqual(rewards["Vitrica Prime Handle"]["chances"]["Radiant"], 10.0)
        self.assertEqual(verified_tau_rotation_status(new_key, working[new_key]), "active")
        self.assertEqual(working[self.key]["rewards"], old["rewards"])

    def test_official_v21_openings_keep_reviewed_introduction_only_with_active_sources(self):
        key = "meso_v21_relic"
        prior = {}
        apply_reviewed_tau_hotfix_retirement(prior, {self.key: self.fixture()}, set())
        apply_reviewed_tau_hotfix_replacement(prior, {}, set())
        official = {field: prior[key][field] for field in ("name", "tier", "vaulted", "rewards")}
        mission = {"section": "Missions", "source": "Perita/Coral  (Defense)", "chance": 10}
        drops = {"Meso V21 Relic": {"sources": [mission]}}
        working = {self.key: prior[self.key], key: dict(official)}
        apply_reviewed_tau_hotfix_replacement(working, prior, {key}, drops)
        self.assertEqual(verified_tau_rotation_status(key, working[key]), "active")
        self.assertIs(working[key]["rewards"], official["rewards"])
        self.assertNotIn("openingRewardEvidence", working[key])
        for bad in ({}, {"Meso V21 Relic": {"sources": [dict(mission, chance=0)]}},
                    {**drops, "Meso V20 Relic (Radiant)": {"sources": [mission]}}):
            with self.assertRaisesRegex(RuntimeError, "V21"):
                apply_reviewed_tau_hotfix_replacement({**working, key: dict(official)}, prior, {key}, bad)
        wrong = [dict(r, name="Vadarya Prime Blueprint", urlName="vadarya_prime_blueprint")
                 if r["name"] == "Lex Prime Blueprint" else r for r in official["rewards"]]
        with self.assertRaisesRegex(RuntimeError, "V21"):
            apply_reviewed_tau_hotfix_replacement(
                {**working, key: dict(official, rewards=wrong)}, prior, {key}, drops)

    def test_v21_fallback_preserves_the_last_release_and_defers_to_official_rows(self):
        key = "meso_v21_relic"
        previous = {key: {"name": "Meso V21", "tier": "Meso", "vaulted": True, "rewards": []}}
        working = {}
        apply_reviewed_tau_hotfix_replacement(working, previous, set())
        self.assertEqual(working, previous)
        self.assertIsNot(working[key], previous[key])

        official = dict(previous[key], vaulted=False)
        working[key] = official
        apply_reviewed_tau_hotfix_replacement(working, previous, {key})
        self.assertIs(working[key], official)


class RelicAcquisitionTests(unittest.TestCase):
    def test_regular_drop_overrides_wfcd_flag_before_exchange_identity_check(self):
        from build_relic_db import apply_reviewed_relic_acquisition

        key = "axi_b13_relic"
        name = "Axi B13 Relic"
        market = {"id": "6b198a22093df71c914b3eac", "slug": key, "en": name}
        note = {"kind": "standing-exchange", "marketId": market["id"]}
        row = {"section": "Missions", "source": "Perita/Garnet (Assassination)", "chance": 12.5}
        for suffix in ("", " (Radiant)"):
            for owner in (market, dict(market, id="other")):
                with self.subTest(suffix=suffix, owner=owner["id"]):
                    drops = {name: {"acquisition": note}}
                    drops.setdefault(name + suffix, {})["sources"] = [row]
                    relic = {"name": "Axi B13", "tier": "Axi", "vaulted": True}
                    apply_reviewed_relic_acquisition({key: relic}, drops, [owner], {key})
                    self.assertIs(relic["vaulted"], False)
                    self.assertEqual(relic.get("acquisition"), note if owner == market else None)

    def test_no_rotation_inference_from_unconfirmed_or_scoped_sources(self):
        from build_relic_db import apply_reviewed_relic_acquisition

        row = {"section": "Missions", "source": "Void/Hepit (Capture)", "chance": 12.5}
        for name, entry, official in [
            ("Axi A27", {"sources": [row]}, False),
            ("Axi A27", {"historicalSources": [{"row": row}]}, True),
            ("Axi A27", {"sources": [dict(row, source="Event: Void/Hepit (Capture)")]}, True),
            ("Axi A27", {"sources": [dict(row, chance=0)]}, True),
            ("Axi A27", {"sources": [dict(row, section="Relics")]}, True),
            ("Meso V20", {"sources": [row]}, True),
            ("Requiem I", {"sources": [row]}, True),
            (next(iter(REVIEWED_TAU_ROTATION_RELICS.values())), {"sources": [row]}, True),
        ]:
            with self.subTest(name=name, entry=entry):
                key = name.lower().replace(" ", "_") + "_relic"
                relic = {"name": name, "tier": name.split()[0], "vaulted": True}
                drops = {name + " Relic": entry}
                apply_reviewed_relic_acquisition({key: relic}, drops, [], {key} if official else set())
                self.assertIs(relic["vaulted"], True)

    def test_copies_standing_exchange_to_the_verified_active_relic_only(self):
        from build_relic_db import apply_reviewed_relic_acquisition

        key = "axi_b13_relic"
        name = "Axi B13"
        market_id = "6b198a22093df71c914b3eac"
        note = {"kind": "standing-exchange", "label": "声望兑换", "text": "找卡图拉斯特",
                "url": "https://www.warframe.com/en/patch-notes/pc/45-0-0", "marketId": market_id}
        drops = {name + " Relic": {"acquisition": note}}
        market = [{"id": market_id, "slug": key, "en": name + " Relic"}]
        rewards = [{"name": "Carrier Prime Blueprint"}]
        relics = {key: {"name": name, "vaulted": False, "rewards": rewards},
                  "axi_b14_relic": {"name": "Axi B14", "vaulted": False, "rewards": []}}
        apply_reviewed_relic_acquisition(relics, drops, market, {key})
        self.assertEqual(relics[key]["acquisition"], note)
        self.assertEqual(relics[key]["rewards"], rewards)
        self.assertNotIn("acquisition", relics["axi_b14_relic"])
        for confirmed, vaulted, records in [
            (set(), False, market),
            ({key}, True, market),
            ({key}, False, [{**market[0], "id": "other"}]),
            ({key}, False, [market[0], market[0]]),
        ]:
            candidate = {key: {"name": name, "vaulted": vaulted, "rewards": rewards}}
            apply_reviewed_relic_acquisition(candidate, drops, records, confirmed)
            self.assertNotIn("acquisition", candidate[key])


if __name__ == "__main__":
    unittest.main()
