import hashlib
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_tau_release_canary as canary


def documents():
    market, drops, catalog, history, summary, rewards, names = [], {}, {}, {}, {}, [], {}
    for name, relic_id, reward, reward_id, mission, rotation, chance, intact in canary.CASES:
        full_name = name + " Relic"
        key, slug = full_name.lower().replace(" ", "_"), reward.lower().replace(" ", "_")
        market.extend([dict(id=relic_id, en=full_name, slug=key), dict(id=reward_id, en=reward, slug=slug)])
        acquisition = dict(section="Missions", source=mission, chance=chance)
        if rotation:
            acquisition["rotation"] = rotation
        drops[full_name] = {"sources": [acquisition]}
        drops[reward] = {"sources": [dict(section="Relics", source=full_name + " (Intact)", chance=intact)]}
        reward_row = dict(name=reward, urlName=slug)
        catalog[key] = dict(name=name, vaulted=False, rewards=[dict(reward_row, chances={"Intact": intact})])
        history[key] = dict(name=name, status="active", rewards=[reward_row.copy()], events=[])
        summary[key] = dict(name=name, status="active")
        rewards.append(reward_row)
        names[slug] = dict(id=reward_id, en=reward)
    old = "axi_a22_relic"
    catalog[old] = dict(name="Axi A22", vaulted=True)
    history[old] = dict(name="Axi A22", status="vaulted",
                        events=[dict(type="released", version="43.0", gameDate="2026-06-17")])
    summary[old] = dict(name="Axi A22", status="vaulted", released="2026-06-17")
    return ({"drops-index.json": {"items": drops}, "wm-items.json": {"items": market}},
            {"relics.json": catalog, "relic-deep-date.json": {"relics": history},
             "relic-deep-date-summary.json": {"items": summary}, "reward-items.json": rewards,
             "item-names-zh.json": names})


class SemanticChecks(unittest.TestCase):
    def setUp(self):
        self.item, self.relic = documents()

    def test_reviewed_launch_pair(self):
        self.item["drops-index.json"]["items"]["Lith M11 Relic"]["sources"][0]["source"] = "Perita/Coral  (Defense)"
        canary.verify_links(self.item, self.relic, True)

    def test_names_with_missing_unknown_duplicate_or_swapped_ids_fail(self):
        names = self.relic["item-names-zh.json"]
        left, right = names
        first, second = names[left]["id"], names[right]["id"]
        for replacement in ({right: names[right]}, *[
            {left: dict(names[left], id=bad), right: dict(names[right], id=other)}
            for bad, other in (("f" * 24, second), (second, second), (second, first))
        ]):
            self.relic["item-names-zh.json"] = replacement
            with self.assertRaisesRegex(ValueError, "[Mm]arket"):
                canary.verify_links(self.item, self.relic, True)

    def test_correct_catalog_but_wrong_public_edges(self):
        self.item["drops-index.json"]["items"]["Mag Prime Blueprint"]["sources"][0]["source"] = "Lith M1 Relic (Intact)"
        with self.assertRaisesRegex(ValueError, "Lith M11 Relic"):
            canary.verify_links(self.item, self.relic, True)

    def test_wrong_search_identity_or_lifecycle_reward_is_not_a_pass(self):
        self.item["wm-items.json"]["items"].append(dict(self.item["wm-items.json"]["items"][0], id="wrong"))
        with self.assertRaisesRegex(ValueError, "expected one slug"):
            canary.verify_links(self.item, self.relic, True)
        self.item["wm-items.json"]["items"].pop()
        self.relic["relic-deep-date.json"]["relics"]["neo_a17_relic"]["rewards"][0]["urlName"] = "other_prime"
        with self.assertRaisesRegex(ValueError, "same Item identity"):
            canary.verify_links(self.item, self.relic, True)

    def test_wrong_mission_rotation_at_launch(self):
        self.item["drops-index.json"]["items"]["Lith M11 Relic"]["sources"][0]["rotation"] = "Rotation C"
        with self.assertRaisesRegex(ValueError, "launch mission/rotation"):
            canary.verify_links(self.item, self.relic, True)

    def test_old_history_present_but_wrong_launch_vault_state(self):
        self.relic["relics.json"]["axi_a22_relic"]["vaulted"] = False
        self.relic["relic-deep-date.json"]["relics"]["axi_a22_relic"]["status"] = "active"
        self.relic["relic-deep-date-summary.json"]["items"]["axi_a22_relic"]["status"] = "active"
        with self.assertRaisesRegex(ValueError, "launch vault state"):
            canary.verify_links(self.item, self.relic, True)

    def test_future_rotations_not_frozen_but_history_is(self):
        self.relic["relics.json"]["neo_a17_relic"]["vaulted"] = True
        self.relic["relics.json"]["axi_a22_relic"]["vaulted"] = False
        for group in (self.relic["relic-deep-date.json"]["relics"], self.relic["relic-deep-date-summary.json"]["items"]):
            group["neo_a17_relic"]["status"], group["axi_a22_relic"]["status"] = "vaulted", "active"
        for key in ("Neo A17 Relic", "Kullervo Prime Blueprint"):
            self.item["drops-index.json"]["items"].pop(key)
        self.item["drops-index.json"]["items"]["Lith M11 Relic"]["sources"][0]["source"] = "Another Node"
        canary.verify_links(self.item, self.relic, False)
        with self.assertRaisesRegex(ValueError, "launch status"):
            canary.verify_links(self.item, self.relic, True)
        self.relic["relic-deep-date.json"]["relics"]["axi_a22_relic"]["events"] = []
        with self.assertRaisesRegex(ValueError, "U43.0 release history"):
            canary.verify_links(self.item, self.relic, False)


class ReadbackChecks(unittest.TestCase):
    def setUp(self):
        self.documents = documents()

    def test_item_consumer_bytes_checked_against_immutable_manifest(self):
        data = {name: json.dumps(doc).encode() for name, doc in self.documents[0].items()}
        entries = {name[:-5]: dict(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest(), path="data/item/" + name)
                   for name, raw in data.items()}
        manifest = dict(source_repository="Ws-Web", release_id="one", artifacts=entries)
        data["item-release.json"] = json.dumps(manifest).encode()
        parts = {name: dict(start=i, count=1, sha256=hashlib.sha256(raw).hexdigest())
                 for i, (name, raw) in enumerate(data.items())}
        pointer = dict(manifest, schema_version=1, assets_revision=canary.ITEM_BASELINE, snapshot=dict(slot="a", files=parts))

        def get(url):
            if url.startswith("https://raw.githubusercontent.com/"):
                return data["item-release.json"]
            args = parse_qs(urlsplit(url).query)
            self.assertEqual(args["revision"], [canary.ITEM_BASELINE])
            self.assertEqual(args["slot"], ["a"])
            return list(data.values())[int(args["start"][0])]

        with patch.object(canary, "fetch", side_effect=get):
            self.assertEqual(canary.snapshot("item", pointer, canary.ITEM_BASELINE), self.documents[0])
            # A corrupted blob and its slot hash agree internally, but the pinned manifest disagrees.
            data["wm-items.json"] += b" "
            parts["wm-items.json"]["sha256"] = hashlib.sha256(data["wm-items.json"]).hexdigest()
            with self.assertRaisesRegex(ValueError, "differ from pinned manifest"):
                canary.snapshot("item", pointer, canary.ITEM_BASELINE)

    def test_pointer_pin_enforced_before_readback(self):
        with patch.object(canary, "fetch") as network:
            with self.assertRaisesRegex(ValueError, "public pointer"):
                canary.snapshot("item", {"assets_revision": canary.ITEM_BASELINE}, "0" * 40)
            network.assert_not_called()

    def test_mid_check_release_change_is_not_success(self):
        before_item = dict(assets_revision=canary.ITEM_BASELINE)
        before_relic = dict(commit_sha=canary.RELIC_BASELINE)
        pointers = [before_item, before_relic, dict(before_item, generation="changed")]
        with patch.object(canary, "pointer", side_effect=pointers), patch.object(canary, "snapshot", side_effect=self.documents):
            with self.assertRaisesRegex(ValueError, "pointer changed"):
                canary.verify_live()


if __name__ == "__main__":
    unittest.main()
