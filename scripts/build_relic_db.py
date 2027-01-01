#!/usr/bin/env python3
"""Build Database A: relic identities from WFCD and rewards from official drops.

Groups WFCD relics by base name, then applies the official drop table to all
ordinary relics (including new ones not yet in WFCD). Tradable reward slugs
and translations come from the shared warframe.market item manifest.

Outputs:
  data/relics.json       — { relic_url_name: { name, tier, vaulted, rewards[] } }
  data/reward-items.json — [ { name, urlName, rarity } ] unique reward items
"""

import json
import os
import re
import sys
import subprocess
import tempfile
import urllib.request
from http.client import HTTPException
from urllib.error import HTTPError
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256

from relic_release import (
    OFFICIAL_CHANCE_RARITY,
    REVIEWED_TAU_ROTATION_RELICS,
    TAU_HOTFIX_REPLACEMENT_RELIC,
    TAU_HOTFIX_RETIRED_RELIC,
    TAU_HOTFIX_RETIREMENT_EVIDENCE,
    TAU_ROTATION_EVIDENCE,
    validate_relic_key_continuity,
    validate_reward_names,
    verified_tau_rotation_status,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(REPO_ROOT, "data")

RELIC_SOURCE_URLS = [
    "https://raw.githubusercontent.com/WFCD/warframe-items/master/data/json/Relics.json",
    "https://cdn.jsdelivr.net/gh/WFCD/warframe-items@master/data/json/Relics.json",
]
ASSETS_REPOSITORY = "AdminRoc/Ws-Web-assets"
ASSETS_MANIFEST = "data/item/item-release.json"
ASSETS_INPUTS = (
    ("wm-items", "data/item/wm-items.json", list, 1500),
    ("drops-index", "data/item/drops-index.json", dict, 2000),
)
# Local fallback for development
LOCAL_RELIC_PATH = os.path.join(
    os.path.dirname(REPO_ROOT), "How-To-Design-The-UI", "warframe-items", "data", "json", "Relics.json"
)
REQUIEM_SOURCE_KEYS = {
    "Requiem Eterna Relic": "requiem_eterna_relic",
    "Requiem I": "requiem_i_relic",
    "Requiem II": "requiem_ii_relic",
    "Requiem III": "requiem_iii_relic",
    "Requiem IV": "requiem_iv_relic",
}

# DE Update 45 lists whole companions here, not their blueprints or sets.
# Keep the official reward discoverable without inventing a market identity.
OFFICIAL_MARKETLESS_PRIME_REWARDS = {
    ("Axi B13", "Carrier Prime"),
    ("Meso V19", "Wyrm Prime"),
}


def fetch_bytes(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Ws-Web-relic/1.0"})
    with urllib.request.urlopen(req, timeout=60) as response:
        return response.read()


def fetch_json(url=None):
    if url is None:
        # Try local file first
        if os.path.exists(LOCAL_RELIC_PATH):
            with open(LOCAL_RELIC_PATH, "rb") as handle:
                data = handle.read()
            print(f"  WFCD local {LOCAL_RELIC_PATH} sha256={sha256(data).hexdigest()} observed={datetime.now(timezone.utc).isoformat()}")
            return json.loads(data)
        # Try URLs
        for u in RELIC_SOURCE_URLS:
            try:
                print(f"  Fetching: {u}")
                data = fetch_bytes(u)
                parsed = json.loads(data)
                print(f"  WFCD sha256={sha256(data).hexdigest()} observed={datetime.now(timezone.utc).isoformat()}")
                return parsed
            except Exception as e:
                print(f"  Failed: {e}")
        raise RuntimeError("Could not load Relics.json from any source")
    return json.loads(fetch_bytes(url))


def base_relic_name(name):
    """Extract base relic name, e.g. 'Axi A1 Intact' -> 'Axi A1'"""
    for suffix in (" Intact", " Exceptional", " Flawless", " Radiant"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def relic_tier(name):
    """Extract relic tier: Lith, Meso, Neo, Axi, Requiem"""
    for tier in ("Lith", "Meso", "Neo", "Axi", "Requiem", "Vanguard"):
        if name.startswith(tier):
            return tier
    return "Other"


def source_relic_key(base_name, market_url_name):
    """Resolve source identity, including canonical Requiem keys without marketInfo."""
    if market_url_name:
        return market_url_name
    if base_name == "Requiem Relic":
        return None
    if relic_tier(base_name) == "Requiem":
        return REQUIEM_SOURCE_KEYS.get(base_name)
    return None


def preserve_marketless_requiem_records(relics, previous_relics, source_names):
    """Keep known Requiem records intact when WFCD omits their marketInfo."""
    for source_name in sorted(source_names):
        key = REQUIEM_SOURCE_KEYS.get(source_name)
        if not key:
            raise RuntimeError(f"Unknown marketless Requiem identity in WFCD source: {source_name}")
        if key not in previous_relics:
            raise RuntimeError(f"Cannot safely build {key}; no previous canonical record exists")
        previous = previous_relics[key]
        if previous.get("name") != source_name or previous.get("tier") != "Requiem":
            raise RuntimeError(f"Previous canonical identity does not match WFCD source for {key}")
        relics[key] = deepcopy(previous)


def fetch_asset(urls, descriptor, item_type, minimum):
    """Read the exact bytes declared for one artifact of a fixed Assets commit."""
    for replica, url in zip(('raw', 'cdn'), urls):
        try:
            raw = fetch_bytes(url)
            if len(raw) != descriptor["bytes"] or sha256(raw).hexdigest() != descriptor["sha256"]:
                raise ValueError("length or SHA-256 differs from the fixed manifest")
            data = json.loads(raw)
            if (not isinstance(data, dict) or not isinstance(data.get("items"), item_type)
                    or type(data.get("count")) is not int or data["count"] != len(data["items"])
                    or data["count"] < minimum):
                raise ValueError("artifact envelope or coverage invalid")
            print(f"  Assets verified file={descriptor['path']} replica={replica} bytes={len(raw)} sha256={descriptor['sha256']}")
            return data["items"]
        except (OSError, HTTPException, ValueError) as exc:
            code = getattr(exc, "code", None)
            print(f"  Assets input rejected file={descriptor['path']} replica={replica} http={code} reason={type(exc).__name__}")
    raise RuntimeError(f"Could not verify fixed Assets artifact {descriptor['path']}")


def read_manifest_from_git(commit):
    """Use the exact commit object if Raw is unavailable. Never check out code."""
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid fixed Assets revision")
    with tempfile.TemporaryDirectory(prefix="relic-input-") as folder:
        def git(*args):
            return subprocess.check_output(
                ["git", "-C", folder, *args], stderr=subprocess.DEVNULL, timeout=35,
                env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_REPLACE_OBJECTS": "1"},
            )
        git("init", "--quiet", "--bare")
        git("remote", "add", "origin", f"https://github.com/{ASSETS_REPOSITORY}.git")
        git("fetch", "--quiet", "--no-tags", "--depth=1", "--filter=blob:none", "origin", commit)
        if git("rev-parse", "--verify", "FETCH_HEAD^{commit}").strip() != commit.encode("ascii"):
            raise RuntimeError("Fetched Assets object did not match the resolved commit")
        return git("show", f"{commit}:{ASSETS_MANIFEST}")


def fetch_shared_assets():
    ref = "refs/heads/main"
    revision = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", f"https://github.com/{ASSETS_REPOSITORY}.git", ref],
        text=True, timeout=30,
    )
    resolved = re.fullmatch(r"([a-f0-9]{40})\trefs/heads/main", revision.rstrip("\r\n"))
    if resolved is None:
        raise RuntimeError("Could not resolve the authoritative Assets revision")
    commit = resolved[1]

    raw_base = f"https://raw.githubusercontent.com/{ASSETS_REPOSITORY}/{commit}"
    cdn_base = f"https://cdn.jsdelivr.net/gh/{ASSETS_REPOSITORY}@{commit}"
    try:
        manifest_raw = fetch_bytes(f"{raw_base}/{ASSETS_MANIFEST}")
    except (OSError, HTTPException) as error:
        if isinstance(error, HTTPError) and error.code not in (404, 408, 500, 502, 503, 504):
            raise
        print(f"  Assets manifest transport unavailable ({type(error).__name__}); reading fixed Git {commit}")
        manifest_raw = read_manifest_from_git(commit)
    manifest = json.loads(manifest_raw)
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or (
        manifest["schema_version"] != 1 or manifest.get("source_repository") != "Ws-Web" or
        manifest.get("assets_release_path") != ASSETS_MANIFEST or not isinstance(manifest.get("artifacts"), dict) or
        not isinstance(manifest.get("release_id"), str) or not re.fullmatch(r"[a-f0-9]{40}", manifest["release_id"])
    ):
        raise RuntimeError("Invalid fixed Assets manifest")

    # Same canonical release identity as Assets tools/sync_item_artifacts.py.
    identity = {k: manifest[k] for k in ("schema_version", "source_repository", "assets_release_path", "artifacts")}
    canonical = json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if sha256(canonical).hexdigest()[:40] != manifest["release_id"]:
        raise RuntimeError("Fixed Assets release identity mismatch")

    for name, path, _, _ in ASSETS_INPUTS:
        entry = manifest["artifacts"].get(name)
        if not isinstance(entry, dict) or entry.get("path") != path or type(entry.get("bytes")) is not int or (
            entry["bytes"] <= 0 or not isinstance(entry.get("sha256"), str) or not re.fullmatch(r"[a-f0-9]{64}", entry["sha256"])
        ):
            raise RuntimeError(f"Invalid fixed Assets descriptor for {name}")
    print(f"  Assets git={commit} release_id={manifest['release_id']}")
    inputs = tuple(fetch_asset((f"{raw_base}/{path}", f"{cdn_base}/{path}"), manifest["artifacts"][name], kind, minimum)
                   for name, path, kind, minimum in ASSETS_INPUTS)
    print(f"  Fixed Assets inputs complete git={commit} manifest_sha256={sha256(manifest_raw).hexdigest()}")
    return inputs


def merge_official_relics(relics, drops, market_items):
    """Apply DE reward tables to normal and identified Requiem relics."""
    market_slugs = {
        item["en"].casefold(): item["slug"]
        for item in market_items if item.get("en") and item.get("slug")
    }
    known_names = {relic["name"]: slug for slug, relic in relics.items()}
    official = {}
    source_pattern = re.compile(
        r"^((?:Lith|Meso|Neo|Axi|Vanguard) [A-Za-z0-9]+|Requiem (?:(?i:I|II|III|IV)|Eterna)) Relic "
        r"\((Intact|Exceptional|Flawless|Radiant)\)$"
    )
    chance_rarity = {
        "Intact": {25.33: "Common", 11: "Uncommon", 2: "Rare"},
        "Exceptional": {23.33: "Common", 13: "Uncommon", 4: "Rare"},
        "Flawless": {20: "Common", 17: "Uncommon", 6: "Rare"},
        "Radiant": {16.67: "Common", 20: "Uncommon", 10: "Rare"},
    }
    for item_name, item in drops.items():
        for source in item.get("sources", []):
            if source.get("section") != "Relics":
                continue
            match = source_pattern.match(source.get("source", ""))
            if not match:
                continue
            base, refinement = match.groups()
            if base.startswith("Requiem ") and base != "Requiem Eterna":
                base = "Requiem " + base.split()[1].upper()
            chance = source.get("chance")
            eterna = base == "Requiem Eterna"
            rarity = "Rare" if eterna and refinement == "Intact" and chance == 9.5 else chance_rarity[refinement].get(chance)
            if eterna:
                base = "Requiem Eterna Relic"
            if not rarity:
                raise RuntimeError(f"Unknown official chance for {base}: {refinement} {chance}")
            slug = REQUIEM_SOURCE_KEYS.get(base) or known_names.get(base) or market_slugs.get((base + " Relic").casefold())
            if not slug:
                slug = base.lower().replace(" ", "_") + "_relic"
            info = official.setdefault(slug, {"name": base, "rewards": {}})
            reward = info["rewards"].setdefault((item_name, rarity), {
                "name": item_name,
                "urlName": market_slugs.get(item_name.casefold(), ""),
                "rarity": rarity,
                "chances": {},
            })
            previous = reward["chances"].get(refinement)
            if previous is not None and previous != chance:
                raise RuntimeError(f"Conflicting official chances for {base}: {item_name} {refinement}")
            reward["chances"][refinement] = chance

    added = 0
    missing_requiem = set(REQUIEM_SOURCE_KEYS.values()).intersection(relics).difference(official)
    if missing_requiem:
        raise RuntimeError(f"Official Requiem reward tables missing: {sorted(missing_requiem)}")
    for slug, info in official.items():
        rewards = list(info.pop("rewards").values())
        unmapped = [
            reward["name"] for reward in rewards
            if "Prime" in reward["name"] and not reward["urlName"]
            and (info["name"], reward["name"]) not in OFFICIAL_MARKETLESS_PRIME_REWARDS
        ]
        if unmapped:
            raise RuntimeError(f"Official rewards missing market mappings for {info['name']}: {unmapped}")
        rarities = sorted(reward["rarity"] for reward in rewards)
        if slug == "requiem_eterna_relic":
            # DE publishes eight 9.5% Intact records without a full 100% table.
            if len(rewards) != 8 or any(r["chances"] != {"Intact": 9.5} or r["rarity"] != "Rare" for r in rewards):
                raise RuntimeError("Unexpected official Requiem Eterna reward table")
        else:
            if (len(rewards) != 6 or rarities != sorted(["Common"] * 3 + ["Uncommon"] * 2 + ["Rare"])
                    or any(len(reward["chances"]) != 4 for reward in rewards)):
                raise RuntimeError(f"Incomplete official reward table for {info['name']}: {len(rewards)} rewards")
            for refinement in chance_rarity:
                total = sum(reward["chances"][refinement] for reward in rewards)
                if abs(total - 100) > 0.05:
                    raise RuntimeError(f"Invalid official chance total for {info['name']} {refinement}: {total}")
        info["rewards"] = rewards
        if slug in relics and relics[slug]["name"] != info["name"]:
            raise RuntimeError(f"Relic slug collision: {slug}")
        if slug in relics:
            relics[slug]["rewards"] = rewards
        else:
            relics[slug] = {"name": info["name"], "tier": relic_tier(info["name"]),
                            "vaulted": False, "rewards": rewards}
            added += 1
    print(f"  Applied official rewards to {len(official)} relics; added {added} missing relics")
    return set(official)


# DE's regular mission and bounty labels in the pre-Tau and U45 PC tables.
# These are evidence of ordinary drops, not generic source labels or vendors.
MISSION_WORLDS = {
    "Ceres", "Dark Refractory, Deimos", "Deimos", "Duviri", "Earth", "Eris", "Eris Mortem", "Europa",
    "Fornax", "Höllvania", "Jupiter", "Kuva Fortress", "Lua", "Mars", "Mercury", "Neptune", "Perita",
    "Phobos", "Pluto", "Sanctuary", "Saturn", "Sedna", "Uranus", "Veil Proxima", "Venus", "Void", "Zariman",
}
MISSION_TYPES = {
    "Alchemy", "Arena", "Ascension", "Assassination", "Caches", "Capture", "Conclave", "Convoy", "Defection",
    "Defense", "Disruption", "Excavation", "Exterminate", "Follie's Hunt", "Hard", "Infested Salvage",
    "Interception", "Legacyte Harvest", "Mayhem", "Mobile Defense", "Normal", "Pursuit", "Racket",
    "Rescue", "Rush", "Sabotage", "Sanctuary Onslaught", "Shrine Defense", "Skirmish", "Spy", "Survival",
    "The Circuit", "The Perita Rebellion", "Void Armageddon", "Void Cascade", "Void Flood",
}
MISSION_SOURCE = re.compile(r"([^/:]+)/([\w][\w'.’ ,\-]*?) +\(([^()]+)\)")
# The five regular colon-bearing Höllvania labels attested in DE's tables.
# Keep the colon exception exact: other labels include Event and Recall missions.
HOLLVANIA_COLON_MISSIONS = {
    "Höllvania/Assassinate: H-09 Tank (Assassination)",
    "Höllvania/Exterminate: Scaldra (Exterminate)",
    "Höllvania/Exterminate: Techrot (Exterminate)",
    "Höllvania/Hell-Scrub: Scaldra (Survival)",
    "Höllvania/Hell-Scrub: Techrot (Survival)",
}
NONREGULAR_SOURCE = re.compile(r"\b(?:event|ghouls?|plague|varzia|unknown|placeholder)\b", re.I)
BOUNTY_SOURCE = re.compile(r"Level (\d{1,3}) - (\d{1,3}) (.+)")
OUTDOOR_BOUNTY_LEVELS = {(5, 15), (10, 30), (20, 40), (30, 50), (40, 60), (50, 70), (100, 100)}
BOUNTY_LEVELS = {
    "Cetus Bounty Rewards": {"Cetus Bounty": OUTDOOR_BOUNTY_LEVELS},
    "Orb Vallis Bounty Rewards": {"Orb Vallis Bounty": OUTDOOR_BOUNTY_LEVELS},
    "Cambion Drift Bounty Rewards": {
        "Cambion Drift Bounty": {(5, 15), (15, 25), (25, 30), (30, 40), (40, 60), (100, 100)},
        "Arcana Isolation Vault": {(30, 40), (40, 50), (50, 60)},
    },
}
ROTATIONS = {"Rotation A", "Rotation B", "Rotation C"}
BOUNTY_STAGES = {"Stage 1", "Stage 2, Stage 3 of 4, and Stage 3 of 5", "Stage 4 of 5", "Final Stage"}


def is_regular_official_acquisition(row):
    if not isinstance(row, dict):
        return False
    section, source, chance = (row.get(k) for k in ("section", "source", "chance"))
    rotation = row.get("rotation", "")
    if (not all(isinstance(value, str) for value in (section, source, rotation))
            or type(chance) not in (int, float) or not 0 < chance <= 100
            or NONREGULAR_SOURCE.search(source)):
        return False
    if section == "Missions":
        if rotation and rotation not in ROTATIONS:
            return False
        if source in HOLLVANIA_COLON_MISSIONS:
            return True
        match = MISSION_SOURCE.fullmatch(source)
        return bool(match and match[1] in MISSION_WORLDS and match[3] in MISSION_TYPES)
    match = BOUNTY_SOURCE.fullmatch(source)
    bounds = BOUNTY_LEVELS.get(section, {}).get(match[3], ()) if match else ()
    rotation_name, _, stage = rotation.partition(" · ")
    return bool(match and (int(match[1]), int(match[2])) in bounds
                and rotation_name in ROTATIONS and stage in BOUNTY_STAGES)


def apply_reviewed_tau_rotation_status(relics, previous_relics, drops, official_keys):
    """Use the audited rotation only with complete Tau evidence; keep prior proof on stale input."""
    def sources(item):
        return drops.get(item, {}).get("sources", [])

    # Permanent Prime Legends anchors distinguish a released Tau table from the
    # pre-Tau feed; every affected relic must still have validated opening rewards.
    has_tau_table = (
        (REVIEWED_TAU_ROTATION_RELICS.keys() | {"lith_m11_relic", "axi_b13_relic"}) <= official_keys
        and any(is_regular_official_acquisition(row) and row["section"] == "Missions"
                and row["source"].startswith("Perita/") for row in sources("Lith M11 Relic"))
    )
    for key, name in REVIEWED_TAU_ROTATION_RELICS.items():
        relic = relics.get(key, {})
        if relic.get("name") != name:
            continue
        verified = verified_tau_rotation_status(key, previous_relics.get(key, {}))
        if has_tau_table:
            acquisition = [*sources(f"{name} Relic"), *sources(f"{name} Relic (Radiant)")]
            if not acquisition:
                verified = "vaulted"
            elif any(map(is_regular_official_acquisition, acquisition)):
                # A later normal mission or bounty can supersede the reviewed rotation.
                # Event and vendor sources are not evidence of ordinary drops.
                verified = "active"
        if verified is not None:
            relic["vaulted"] = verified == "vaulted"
            relic["dropRotationEvidence"] = TAU_ROTATION_EVIDENCE


def apply_reviewed_tau_hotfix_retirement(relics, previous_relics, official_keys):
    key, name = TAU_HOTFIX_RETIRED_RELIC
    # The hotfix removed acquisition but explicitly preserved existing V20s.
    # Keep the validated launch-era reward table if the current feed omits it.
    retained = previous_relics.get(key)
    if key not in relics and retained is None:
        return
    if retained is None and key in official_keys:
        retained = relics[key]
    rewards = retained.get("rewards", []) if retained else []
    vadarya = [row for row in rewards if row.get("name") == "Vadarya Prime Blueprint"]
    if (retained is None or retained.get("name") != name or retained.get("tier") != "Meso"
            or len(rewards) != 6 or len(vadarya) != 1
            or vadarya[0].get("urlName") != "vadarya_prime_blueprint"
            or vadarya[0].get("rarity") != "Common"
            or vadarya[0].get("chances") != {
                "Intact": 25.33, "Exceptional": 23.33, "Flawless": 20.0, "Radiant": 16.67,
            }):
        raise RuntimeError("Cannot verify the original Meso V20 opening rewards")
    relics[key] = {**deepcopy(retained), "vaulted": True, "dropRotationEvidence": TAU_HOTFIX_RETIREMENT_EVIDENCE}


def apply_reviewed_tau_hotfix_replacement(relics, previous_relics, official_keys, drops=None):
    key, name = TAU_HOTFIX_REPLACEMENT_RELIC
    if key not in official_keys and key in previous_relics:
        relics[key] = deepcopy(previous_relics[key])
        return
    retired_key = TAU_HOTFIX_RETIRED_RELIC[0]
    if verified_tau_rotation_status(retired_key, relics.get(retired_key, {})) != "vaulted":
        return

    # DE Public Export, ExportRelicArcane_en.json!00_GmQHBMArBK+7v1PAaF8kIw.
    # All four T2VoidProjectionKullervoPrimeE variants have these six slots.
    # The export provides their rarities and counts. Use standard refinement odds.
    slots = (
        ("Vitrica Prime Handle", "vitrica_prime_handle", "Rare"),
        ("Kompressa Prime Receiver", "kompressa_prime_receiver", "Uncommon"),
        ("2X Forma Blueprint", "", "Uncommon"),
        ("Kestrel Prime Blade", "kestrel_prime_blade", "Common"),
        ("Paris Prime Upper Limb", "paris_prime_upper_limb", "Common"),
        ("Lex Prime Blueprint", "lex_prime_blueprint", "Common"),
    )
    if key in official_keys:
        # Opening rewards certify identity, not availability. Verify the separate
        # mission evidence before carrying the DE introduction into the Wiki pass.
        current = relics[key]
        suffixes = (" Relic", " Relic (Radiant)")
        def acquisition(label):
            return [row for suffix in suffixes for row in drops.get(label + suffix, {}).get("sources", [])]

        if (current.get("name") != name or current.get("tier") != "Meso"
                or sorted((r["name"], r["urlName"], r["rarity"]) for r in current["rewards"]) != sorted(slots)
                or not drops or acquisition(TAU_HOTFIX_RETIRED_RELIC[1])
                or not any(map(is_regular_official_acquisition, acquisition(name)))):
            raise RuntimeError("Cannot verify Meso V21 replacement and acquisition evidence")
        current["vaulted"] = False
        current["dropRotationEvidence"] = TAU_HOTFIX_RETIREMENT_EVIDENCE
        return
    chances_by_rarity = {
        rarity: {
            refinement: next(chance for chance, label in weights.items() if label == rarity)
            for refinement, weights in OFFICIAL_CHANCE_RARITY.items()
        }
        for rarity in ("Common", "Uncommon", "Rare")
    }
    relics[key] = {
        "name": name, "tier": "Meso", "vaulted": False,
        "rewards": [
            {"name": reward, "urlName": slug, "rarity": rarity, "chances": chances_by_rarity[rarity].copy()}
            for reward, slug, rarity in slots
        ],
        "dropRotationEvidence": TAU_HOTFIX_RETIREMENT_EVIDENCE,
        "openingRewardEvidence": "de-public-export-standard-refinement",
    }


def apply_reviewed_relic_acquisition(relics, drops, market_items, official_keys):
    """Resolve ordinary availability before applying the independent exchange check."""
    market_by_slug = {}
    duplicate_slugs = set()
    market_ids = {}
    for item in market_items:
        slug, market_id = item.get("slug"), item.get("id")
        if slug in market_by_slug:
            duplicate_slugs.add(slug)
        market_by_slug[slug] = item
        market_ids[market_id] = market_ids.get(market_id, 0) + 1

    reviewed = REVIEWED_TAU_ROTATION_RELICS.keys() | {TAU_HOTFIX_RETIRED_RELIC[0], TAU_HOTFIX_REPLACEMENT_RELIC[0]}
    confirmed = 0
    for key in official_keys:
        relic = relics[key]
        name = f'{relic["name"]} Relic'
        # WFCD can mark a whole group vaulted while DE still lists current
        # mission drops. Only positive, same-release acquisition evidence counts.
        # Missing sources never establish retirement or create lifecycle events.
        if (relic.get("vaulted") is True and key not in reviewed
                and relic.get("tier") in {"Lith", "Meso", "Neo", "Axi"}
                and any(is_regular_official_acquisition(row)
                        for label in (name, name + " (Radiant)")
                        for row in drops.get(label, {}).get("sources", []))):
            relic["vaulted"] = False
            confirmed += 1
        if relic.get("vaulted") is not False or key in duplicate_slugs:
            continue
        note = drops.get(name, {}).get("acquisition")
        if not isinstance(note, dict) or note.get("kind") != "standing-exchange":
            continue
        market_entry = market_by_slug.get(key, {})
        market_id = market_entry.get("id")
        if (market_id and market_ids[market_id] == 1 and market_entry.get("en") == name
                and note.get("marketId") == market_id):
            relic["acquisition"] = note.copy()
    if confirmed:
        print(f"  Confirmed ordinary acquisition despite WFCD vaulted flags: {confirmed}")


def build():
    os.makedirs(DATA_DIR, exist_ok=True)

    print("Loading Relics.json...")
    all_relics = fetch_json()
    print(f"  Loaded {len(all_relics)} relic entries (including refinement variants)")

    # Group by base relic name
    relics = {}
    relics_path = os.path.join(DATA_DIR, "relics.json")
    previous_relics = {}
    if os.path.exists(relics_path):
        with open(relics_path, "r", encoding="utf-8") as f:
            previous_relics = json.load(f)
    marketless_requiem_names = set()

    for entry in all_relics:
        base = base_relic_name(entry["name"])
        tier = relic_tier(base)
        url_name = source_relic_key(base, entry.get("marketInfo", {}).get("urlName", ""))
        if not url_name:
            if base == "Requiem Relic":
                continue
            if tier == "Requiem":
                raise RuntimeError(f"Unknown marketless Requiem identity in WFCD source: {base}")
            continue
        if tier == "Requiem" and not entry.get("marketInfo", {}).get("urlName"):
            marketless_requiem_names.add(base)
            continue

        if url_name not in relics:
            relics[url_name] = {
                "name": base,
                "tier": tier,
                "vaulted": entry.get("vaulted", False),
                "rewards": [],
            }

        # Merge rewards (use Intact chances as reference)
        refinement = entry["name"].split()[-1] if " " in entry["name"] else ""
        for reward in entry.get("rewards", []):
            item = reward.get("item", {})
            item_name = item.get("name", "")
            wm = item.get("warframeMarket") or {}
            item_url = wm.get("urlName", "")
            rarity = reward.get("rarity", "")
            chance = reward.get("chance", 0)

            if not item_name:
                continue

            # Check if reward already in this relic
            existing = next(
                (r for r in relics[url_name]["rewards"] if r.get("name") == item_name and r.get("rarity") == rarity and r.get("urlName") == item_url),
                None,
            )
            if existing:
                existing["chances"][refinement] = chance
            else:
                relics[url_name]["rewards"].append({
                    "name": item_name,
                    "urlName": item_url,
                    "rarity": rarity,
                    "chances": {refinement: chance} if refinement else {},
                })

    preserve_marketless_requiem_records(relics, previous_relics, marketless_requiem_names)

    print("Loading shared market names and official drop-table index...")
    market_items, drops = fetch_shared_assets()
    official_keys = merge_official_relics(relics, drops, market_items)
    apply_reviewed_tau_rotation_status(relics, previous_relics, drops, official_keys)
    apply_reviewed_tau_hotfix_retirement(relics, previous_relics, official_keys)
    apply_reviewed_tau_hotfix_replacement(relics, previous_relics, official_keys, drops)
    apply_reviewed_relic_acquisition(relics, drops, market_items, official_keys)
    reward_set = {}
    rarity_rank = {"Common": 0, "Uncommon": 1, "Rare": 2}
    for relic in relics.values():
        for reward in relic["rewards"]:
            slug = reward.get("urlName")
            if not slug:
                continue
            previous = reward_set.get(slug)
            if previous is None or rarity_rank.get(reward["rarity"], -1) > rarity_rank.get(previous["highestRarity"], -1):
                reward_set[slug] = {"name": reward["name"], "urlName": slug,
                                    "highestRarity": reward["rarity"]}
    print(f"  Grouped into {len(relics)} unique relics ({len(reward_set)} unique reward items)")

    if previous_relics:
        approved_renames = validate_relic_key_continuity(previous_relics, relics)
        if approved_renames:
            print("  Approved identity correction after exact reward validation: "
                  + ", ".join(f"{old} -> {new}" for old, new in approved_renames.items()))

    # Write relics.json
    with open(relics_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(relics, f, ensure_ascii=False, indent=2)
    print(f"  Wrote {relics_path}")

    # Write reward-items.json
    reward_items = sorted(reward_set.values(), key=lambda x: x["name"])
    reward_items_path = os.path.join(DATA_DIR, "reward-items.json")
    with open(reward_items_path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(reward_items, f, ensure_ascii=False, indent=2)
    print(f"  Wrote {reward_items_path}")

    # Write item-names-zh.json (EN -> ZH mapping from Ws-Web-assets wm-items.json)
    build_names_zh(reward_set, market_items)

    # Summary
    tier_counts = {}
    for r in relics.values():
        tier_counts[r["tier"]] = tier_counts.get(r["tier"], 0) + 1
    print(f"  Tier distribution: {tier_counts}")
    print("Done.")


def build_names_zh(reward_set, market_items):
    """Fetch Ws-Web-assets's wm-items.json and extract zh/en names for reward slugs.

    Writes data/item-names-zh.json: { urlName: { id, zh, en } }
    """
    reward_slugs = {reward["urlName"] for reward in reward_set.values()}
    names = {
        item["slug"]: {"id": item.get("id"), "zh": item.get("zh") or "", "en": item.get("en") or ""}
        for item in market_items if item.get("slug") in reward_slugs
    }
    validate_reward_names(reward_set.values(), names, market_items)
    # Pass the already verified, fixed Assets catalog to stage B without changing
    # the public names digest or issuing another market request.
    rank_path = os.getenv("RELIC_RANK_CATALOG")
    if rank_path:
        limits = {item["id"]: item.get("maxRank") for item in market_items if item.get("slug") in names}
        with open(rank_path, "w", encoding="utf-8") as f:
            json.dump(limits, f)
    print(f"  Matched {len(names)}/{len(reward_set)} names")

    out = os.path.join(DATA_DIR, "item-names-zh.json")
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(names, f, ensure_ascii=False, indent=2)
    print(f"  Wrote {out}")


if __name__ == "__main__":
    build()
