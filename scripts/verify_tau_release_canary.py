#!/usr/bin/env python3
"""Read-only post-publication check of the Item -> Relic player data path.

Run without arguments to inspect the two active production snapshots, or pass
both expected commit SHAs to verify that exact pair is actually serving.
No GitHub token, file writes, workflow dispatches, or KV writes are used.
This checks public data relationships, not browser rendering or scheduler origin.
"""
import argparse
import hashlib
import json
import re
import sys
import time
from urllib.error import URLError
from urllib.parse import urlencode

from publish_release_pointer import read
from relic_release import validate_reward_names


ITEM_BASELINE = "c0f13d49f44e0c4e8357336d7a307ccb20e1c94d"
RELIC_BASELINE = "a10b8b37eb8e1c7f69ce63ef3d38cf7494252c74"
# PC Tau launch: https://www.warframe.com/droptables (December 9, 2026).
# Mission / rotation, trading IDs and reward links were verified independently.
# Launch availability is NOT a perpetual rule about the live drop rotation.
CASES = (
    ("Neo A17", "6b19996e093df71c914b4093", "Kullervo Prime Blueprint", "6b1981f5093df71c914b3e90",
     "Void/Oxomoco (Exterminate)", "", 6.25, 25.33),
    ("Lith M11", "6b198c7a093df71c914b3eb6", "Mag Prime Blueprint", "54a73e65e779893a797fff82",
     "Perita/Coral (Defense)", "Rotation A", 10.0, 2.0),
)
SITES = {
    "item": ("Ws-Web-assets", "data/item/", "assets_revision", "item-release.json", "item-artifact",
             ("wm-items.json", "drops-index.json")),
    "relic": ("Ws-Web-relic-data", "data/", "commit_sha", "release-manifest.json", "release-artifact",
              ("relics.json", "relic-deep-date.json", "relic-deep-date-summary.json", "reward-items.json",
               "item-names-zh.json")),
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fetch(url):
    return read(url, timeout=25, attempts=2)


def pointer(site):
    return json.loads(fetch(f"https://{site}.wfspeed.run/api/kv?key={site}_release_meta&v={time.time_ns()}"))


def snapshot(site, meta, expected):
    repo, prefix, field, manifest_name, endpoint, names = SITES[site]
    revision = meta[field]
    require(isinstance(revision, str) and re.fullmatch(r"[a-f0-9]{40}", revision),
            f"{site}: malformed public commit")
    require(expected is None or expected == revision, f"{site}: expected {expected}, public pointer is {revision}")
    layout = meta["snapshot"]
    require(layout["slot"] in ("a", "b") and meta["schema_version"] == 1, f"{site}: unsupported snapshot")

    def artifact(name):
        part = layout["files"][name]
        start, count = part["start"], part["count"]
        require(type(start) is int and type(count) is int and 0 <= start and 1 <= count <= 16
                and start + count <= 64, f"{site}/{name}: invalid snapshot range")
        query = urlencode(dict(revision=revision, slot=layout["slot"], start=start, count=count, v=time.time_ns()))
        data = fetch(f"https://{site}.wfspeed.run/api/{endpoint}?{query}")
        require(hashlib.sha256(data).hexdigest() == part["sha256"], f"{site}/{name}: public bytes mismatch")
        return data

    raw = artifact(manifest_name)
    pinned = fetch(f"https://raw.githubusercontent.com/AdminRoc/{repo}/{revision}/{prefix}{manifest_name}")
    require(raw == pinned, f"{site}: public and commit-pinned manifests differ")
    doc = json.loads(raw)
    require(meta["release_id"] == doc["release_id"] and bool(doc["release_id"]), f"{site}: release ID mismatch")
    if site == "item":
        require(meta["source_repository"] == doc["source_repository"] == "Ws-Web"
                and meta["artifacts"] == doc["artifacts"], "item: active pointer differs from manifest")
        entries = {k + ".json": v for k, v in doc["artifacts"].items()}
    else:
        require(meta["repository"] == doc["repository"] == "AdminRoc/Ws-Web-relic-data"
                and hashlib.sha256(raw).hexdigest() == meta["manifest_sha256"]
                and len(raw) == meta["manifest_bytes"], "relic: active pointer differs from manifest")
        entries = doc["files"]
    docs = {}
    for name in names:
        data, entry = artifact(name), entries[name]
        require(len(data) == entry["bytes"] and hashlib.sha256(data).hexdigest() == entry["sha256"],
                f"{site}/{name}: bytes differ from pinned manifest")
        if site == "item":
            require(entry["path"] == prefix + name, f"item/{name}: manifest path mismatch")
        docs[name] = json.loads(data)
    return docs


def one(rows, field, expected, label):
    hits = [r for r in rows if r.get(field) == expected]
    require(len(hits) == 1, f"{label}: expected one {field}={expected}, found {len(hits)}")
    return hits[0]


def verify_links(item, relic, launch_pair):
    drops, market = item["drops-index.json"]["items"], item["wm-items.json"]["items"]
    catalog, history = relic["relics.json"], relic["relic-deep-date.json"]["relics"]
    summary, rewards = relic["relic-deep-date-summary.json"]["items"], relic["reward-items.json"]

    def rows(name):
        key = name.lower().replace(" ", "_") + "_relic"
        record, full, short = catalog[key], history[key], summary[key]
        require(record["name"] == full["name"] == short["name"] == name, f"{name}: identity mismatch")
        state = full["status"]
        require(type(record["vaulted"]) is bool and state == short["status"] and bool(state),
                f"{name}: public lifecycle status mismatch")
        if state in ("active", "vaulted"):
            require((state == "vaulted") == record["vaulted"], f"{name}: public vault state mismatch")
        return record, full, short

    for name, relic_id, reward, reward_id, mission, rotation, chance, intact in CASES:
        record, full, _ = rows(name)
        rm = one(market, "id", relic_id, name)
        wm = one(market, "id", reward_id, reward)
        require(rm["en"] == name + " Relic" and rm["slug"] == name.lower().replace(" ", "_") + "_relic"
                and wm["en"] == reward and bool(wm["slug"]), f"{name}: wrong market identity")
        for entry in (rm, wm):
            one(market, "slug", entry["slug"], name)
        canon = one(record["rewards"], "name", reward, name)
        for r in (canon, one(full["rewards"], "name", reward, name), one(rewards, "name", reward, name)):
            require(r["urlName"] == wm["slug"], f"{name}: {reward} does not link to the same Item identity")
        if launch_pair:
            require(record["vaulted"] is False and full["status"] == "active" and canon["chances"]["Intact"] == intact,
                    f"{name}: incorrect launch status or Intact reward chance")
        if record["vaulted"]:
            continue  # Retired relics may disappear from the official live drop index.
        require(not rm.get("wm_deleted") and not wm.get("wm_deleted"), f"{name}: inactive market identity")
        acq = drops.get(rm["en"], {}).get("sources", [])
        require(any(s.get("source") and s.get("section") not in ("Relics", None, "") for s in acq),
                f"{name}: missing active acquisition source in Item")
        if launch_pair:
            require(any(s.get("section") == "Missions" and " ".join(s["source"].split()) == mission
                        and s.get("rotation", "") == rotation and s.get("chance") == chance for s in acq),
                    f"{name}: missing reviewed launch mission/rotation")
        intact_row = one(drops.get(reward, {}).get("sources", []), "source", rm["en"] + " (Intact)", reward)
        require(intact_row["section"] == "Relics" and intact_row["chance"] == canon["chances"]["Intact"],
                f"{name}: Item and Relic disagree on the Intact reward")
    old, full, short = rows("Axi A22")
    require(any(e.get("type") == "released" and e.get("version") == "43.0"
                and e.get("gameDate") == "2026-06-17" for e in full["events"])
            and short["released"] == "2026-06-17", "Axi A22: lost the U43.0 release history")
    if launch_pair:
        require(old["vaulted"] is True and full["status"] == "vaulted", "Axi A22: incorrect Tau launch vault state")
    validate_reward_names(rewards, relic.get("item-names-zh.json"), market)


def verify_live(item_revision=None, relic_revision=None):
    require((item_revision is None) == (relic_revision is None), "pin both expected commits or neither")
    before = {site: pointer(site) for site in SITES}
    item = snapshot("item", before["item"], item_revision)
    relic = snapshot("relic", before["relic"], relic_revision)
    revisions = before["item"]["assets_revision"], before["relic"]["commit_sha"]
    launch_pair = revisions == (ITEM_BASELINE, RELIC_BASELINE)
    verify_links(item, relic, launch_pair)
    require(all(pointer(site) == value for site, value in before.items()),
            "a production pointer changed during the check; rerun against the new pair")
    return revisions, launch_pair


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--item-revision", help="expected active Item assets commit (full SHA)")
    parser.add_argument("--relic-revision", help="expected active Relic data commit (full SHA)")
    args = parser.parse_args()
    try:
        (item_sha, relic_sha), launch = verify_live(args.item_revision, args.relic_revision)
    except (KeyError, TypeError, ValueError, URLError, TimeoutError) as err:
        sys.exit(f"TAU CANARY NOT VERIFIED: {err}")
    print(f"TAU DATA CANARY OK Item={item_sha} Relic={relic_sha}; "
          f"Neo A17 -> Kullervo Prime Blueprint; Lith M11 -> Mag Prime Blueprint; "
          f"Axi A22 release history preserved. Launch rotation assertions: {launch}.")
