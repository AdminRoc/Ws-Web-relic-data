"""Fail-closed identity and cross-artifact checks for the relic data release.

The single approved key correction below is specific to WFCD's old Axi Y2
marketInfo.urlName. It is not a rule that different relics or reward items are
interchangeable.
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable


REFINEMENTS = {"Intact", "Exceptional", "Flawless", "Radiant"}
OFFICIAL_CHANCE_RARITY = {
    "Intact": {25.33: "Common", 11.0: "Uncommon", 2.0: "Rare"},
    "Exceptional": {23.33: "Common", 13.0: "Uncommon", 4.0: "Rare"},
    "Flawless": {20.0: "Common", 17.0: "Uncommon", 6.0: "Rare"},
    "Radiant": {16.67: "Common", 20.0: "Uncommon", 10.0: "Rare"},
}
EXPECTED_RARITIES = {"Common": 3, "Uncommon": 2, "Rare": 1}
APPROVED_KEY_RENAMES = {
    "axi_o7_relic": {
        "target": "axi_y2_relic",
        "name": "Axi Y2",
        "tier": "Axi",
    },
}


# https://www.warframe.com/en/patch-notes/pc/45-0-0
# The exact regular-drop rotation reviewed against DE's 2026-12-09 PC tables.
# Prime Resurgence / Varzia is a separate availability field.
TAU_ROTATION_EVIDENCE = "de-pc-tau-drop-tables"
REVIEWED_TAU_ROTATION_RELICS = {
    name.lower().replace(" ", "_") + "_relic": name
    for name in (
        "Axi A21", "Axi A22", "Axi D6", "Axi P10", "Axi S21",
        "Lith A13", "Lith C15", "Lith G14", "Lith L8", "Lith V11",
        "Meso C11", "Meso D8", "Meso D9", "Meso V17", "Neo A16", "Neo C11", "Neo V13",
    )
}


# https://forums.warframe.com/topic/1535935-tau-hotfix-4502/
TAU_HOTFIX_RETIRED_RELIC = ("meso_v20_relic", "Meso V20")
TAU_HOTFIX_REPLACEMENT_RELIC = ("meso_v21_relic", "Meso V21")
TAU_HOTFIX_RETIREMENT_EVIDENCE = "de-pc-tau-hotfix-45-0-2"


def verified_tau_rotation_status(key: str, relic: dict) -> str | None:
    if ((key, relic.get("name")) == TAU_HOTFIX_RETIRED_RELIC
            and relic.get("dropRotationEvidence") == TAU_HOTFIX_RETIREMENT_EVIDENCE
            and relic.get("vaulted") is True):
        return "vaulted"
    if ((key, relic.get("name")) == TAU_HOTFIX_REPLACEMENT_RELIC
            and relic.get("dropRotationEvidence") == TAU_HOTFIX_RETIREMENT_EVIDENCE
            and relic.get("vaulted") is False):
        return "active"
    if (key in REVIEWED_TAU_ROTATION_RELICS
            and relic.get("name") == REVIEWED_TAU_ROTATION_RELICS[key]
            and relic.get("dropRotationEvidence") == TAU_ROTATION_EVIDENCE
            and type(relic.get("vaulted")) is bool):
        return "vaulted" if relic["vaulted"] else "active"
    return None


def _require_object(value: Any, label: str) -> dict:
    if not isinstance(value, dict):
        raise RuntimeError(f"{label} must be a JSON object")
    return value


def validate_reward_names(rewards, names, market=None):
    slugs = {}
    for reward in rewards:
        slug, name = reward.get("urlName"), reward.get("name")
        if not isinstance(slug, str) or not slug or slug in slugs or not isinstance(name, str) or not name.strip():
            raise ValueError("Invalid or duplicate tradable relic reward")
        slugs[slug] = name
    if not isinstance(names, dict) or set(slugs) != set(names):
        raise ValueError("Relic market names do not cover exactly the tradable rewards")

    authority, id_owners = {}, {}
    if market is not None:
        for item in market:
            slug, market_id = item.get("slug"), item.get("id")
            if slug in slugs:
                if slug in authority:
                    raise ValueError("Several market identities use reward slug " + slug)
                authority[slug] = market_id
            id_owners.setdefault(market_id, []).append(slug)
    seen = set()
    for slug, name in slugs.items():
        row = names[slug]
        market_id = row.get("id") if isinstance(row, dict) else None
        english = row.get("en") if isinstance(row, dict) else None
        if (not isinstance(market_id, str) or not re.fullmatch(r"[a-f0-9]{24}", market_id) or market_id in seen
                or not isinstance(english, str) or name.casefold() != english.casefold()):
            raise ValueError("Invalid or duplicate market identity for reward " + slug)
        if market is not None and (authority.get(slug) != market_id or id_owners.get(market_id) != [slug]):
            raise ValueError("Market identity differs from the fixed catalog for reward " + slug)
        seen.add(market_id)
    return len(seen)


def _relic_reward_signature(record: dict, label: str) -> tuple:
    rewards = record.get("rewards")
    if not isinstance(rewards, list) or len(rewards) != 6:
        raise RuntimeError(f"{label} must contain exactly six rewards")
    signature = []
    slugs = set()
    for reward in rewards:
        if not isinstance(reward, dict):
            raise RuntimeError(f"{label} contains a malformed reward")
        name = reward.get("name")
        slug = reward.get("urlName")
        rarity = reward.get("rarity")
        chances = reward.get("chances")
        if not all(isinstance(value, str) and value for value in (name, slug, rarity)):
            raise RuntimeError(f"{label} contains an incomplete reward identity")
        if slug in slugs:
            raise RuntimeError(f"{label} contains duplicate reward slug {slug}")
        slugs.add(slug)
        if rarity not in {"Common", "Uncommon", "Rare"}:
            raise RuntimeError(f"{label} contains an invalid rarity for {slug}")
        if not isinstance(chances, dict) or set(chances) != REFINEMENTS:
            raise RuntimeError(f"{label} has incomplete refinement chances for {slug}")
        normalized_chances = []
        for refinement in sorted(REFINEMENTS):
            chance = chances[refinement]
            if isinstance(chance, bool) or not isinstance(chance, (int, float)) or not math.isfinite(chance):
                raise RuntimeError(f"{label} has an invalid chance for {slug} {refinement}")
            normalized_chances.append((refinement, float(chance)))
        signature.append((slug, name, rarity, tuple(normalized_chances)))
    return tuple(sorted(signature))


def validate_relic_key_continuity(previous: dict, current: dict) -> dict[str, str]:
    """Reject key loss except for one exact, semantically identical correction."""
    previous = _require_object(previous, "previous relic database")
    current = _require_object(current, "candidate relic database")

    for old_key, rule in APPROVED_KEY_RENAMES.items():
        new_key = rule["target"]
        if old_key in current:
            raise RuntimeError(
                f"Known stale relic key is still present: {old_key}; "
                f"expected canonical key {new_key}"
            )
        if new_key in current:
            canonical = current[new_key]
            if canonical.get("name") != rule["name"] or canonical.get("tier") != rule["tier"]:
                raise RuntimeError(f"Canonical relic identity mismatch for {new_key}")

    missing = set(previous) - set(current)
    added = set(current) - set(previous)
    if not missing:
        return {}

    for old_key, rule in APPROVED_KEY_RENAMES.items():
        new_key = rule["target"]
        if missing == {old_key} and added == {new_key}:
            old_record = _require_object(previous[old_key], f"previous {old_key}")
            new_record = _require_object(current[new_key], f"candidate {new_key}")
            for label, record in ((old_key, old_record), (new_key, new_record)):
                if record.get("name") != rule["name"] or record.get("tier") != rule["tier"]:
                    raise RuntimeError(f"Refusing key correction: {label} is not {rule['name']} ({rule['tier']})")
                if not isinstance(record.get("vaulted"), bool):
                    raise RuntimeError(f"Refusing key correction: {label} has no boolean vaulted state")
            if old_record["vaulted"] != new_record["vaulted"]:
                raise RuntimeError("Refusing key correction: vaulted state changed")
            if _relic_reward_signature(old_record, old_key) != _relic_reward_signature(new_record, new_key):
                raise RuntimeError("Refusing key correction: reward identities, rarities, or official chances changed")
            return {old_key: new_key}

    raise RuntimeError(
        "Relic key regression is not the exact approved one-key correction; "
        f"missing={sorted(missing)}, added={sorted(added)}"
    )


def resolve_local_relic_key(
    name: str,
    tier: str,
    local_relics: dict,
    key_builder: Callable[[str, str], str],
) -> str | None:
    """Resolve only a canonical key; refuse fuzzy same-name key substitutions."""
    canonical = key_builder(name, tier)
    record = local_relics.get(canonical)
    if record is not None:
        if record.get("name") != name or record.get("tier") != tier:
            raise RuntimeError(
                f"Canonical key collision for {name} ({tier}) at {canonical}: "
                f"stored as {record.get('name')} ({record.get('tier')})"
            )
        return canonical

    same_name = [
        (key, value) for key, value in local_relics.items()
        if isinstance(value, dict) and value.get("name") == name
    ]
    if same_name:
        detail = ", ".join(f"{key} ({value.get('tier')})" for key, value in same_name)
        raise RuntimeError(
            f"Non-canonical relic key for {name} ({tier}); refusing name-only match: {detail}"
        )
    return None


def _lifecycle_reward_signature(record: dict, label: str) -> tuple:
    rewards = record.get("rewards")
    if not isinstance(rewards, list):
        raise RuntimeError(f"{label} lifecycle rewards must be a list")
    signature = []
    for reward in rewards:
        if not isinstance(reward, dict):
            raise RuntimeError(f"{label} has a malformed lifecycle reward")
        name = reward.get("name")
        rarity = reward.get("rarity")
        slug = reward.get("urlName", "")
        if not isinstance(name, str) or not isinstance(rarity, str) or not isinstance(slug, str):
            raise RuntimeError(f"{label} has an incomplete lifecycle reward")
        signature.append((name, rarity, slug))
    return tuple(sorted(signature))


def _validate_official_rewards(record: dict, label: str) -> tuple:
    """Validate the exact six-row reward shape before syncing lifecycle snapshots."""
    rewards = record.get("rewards")
    if not isinstance(rewards, list) or len(rewards) != 6:
        raise RuntimeError(f"{label} must contain exactly six official rewards")

    signature = []
    identities = set()
    rarity_counts = {rarity: 0 for rarity in EXPECTED_RARITIES}
    totals = {refinement: 0.0 for refinement in REFINEMENTS}
    for reward in rewards:
        if not isinstance(reward, dict):
            raise RuntimeError(f"{label} contains a malformed official reward")
        name = reward.get("name")
        slug = reward.get("urlName")
        rarity = reward.get("rarity")
        chances = reward.get("chances")
        if not isinstance(name, str) or not name.strip() \
           or not isinstance(slug, str) \
           or rarity not in EXPECTED_RARITIES:
            raise RuntimeError(f"{label} contains an incomplete official reward identity")
        identity = (name, rarity, slug)
        if identity in identities:
            raise RuntimeError(f"{label} contains a duplicate official reward identity")
        identities.add(identity)
        rarity_counts[rarity] += 1

        if not isinstance(chances, dict) or set(chances) != REFINEMENTS:
            raise RuntimeError(f"{label} has incomplete official refinement chances")
        for refinement in REFINEMENTS:
            chance = chances[refinement]
            if isinstance(chance, bool) or not isinstance(chance, (int, float)) \
               or not math.isfinite(chance):
                raise RuntimeError(f"{label} has an invalid official chance for {name} {refinement}")
            normalized = round(float(chance), 2)
            if OFFICIAL_CHANCE_RARITY[refinement].get(normalized) != rarity:
                raise RuntimeError(
                    f"{label} official relic chance/rarity mismatch: {name} {refinement} {normalized}"
                )
            totals[refinement] += float(chance)
        signature.append(identity)

    if rarity_counts != EXPECTED_RARITIES:
        raise RuntimeError(f"{label} must contain three Common, two Uncommon, and one Rare reward")
    for refinement, total in totals.items():
        if abs(total - 100.0) > 0.05:
            raise RuntimeError(f"{label} official {refinement} chances total {total}, expected 100")
    return tuple(sorted(signature))


def refresh_official_reward_snapshots(relics: dict, full: dict) -> list[str]:
    """Refresh only stale full-history reward snapshots from validated official rows."""
    relics = _require_object(relics, "relics")
    full = _require_object(full, "deep-date")
    full_rows = _require_object(full.get("relics"), "deep-date.relics")
    expected = {key for key, value in relics.items() if value.get("tier") != "Requiem"}
    if set(full_rows) != expected:
        missing = sorted(expected - set(full_rows))
        extra = sorted(set(full_rows) - expected)
        raise RuntimeError(
            "Cannot refresh official rewards with incomplete lifecycle keys; "
            f"missing={missing}, extra={extra}"
        )

    updated = []
    for key in sorted(expected):
        canonical = _require_object(relics[key], f"relics.{key}")
        row = _require_object(full_rows[key], f"deep-date.relics.{key}")
        if row.get("name") != canonical.get("name") or row.get("tier") != canonical.get("tier"):
            raise RuntimeError(f"Lifecycle identity mismatch during official reward refresh: {key}")

        official_signature = _validate_official_rewards(canonical, key)
        previous_rewards = row.get("rewards")
        previous_signature = _lifecycle_reward_signature(row, key)
        if len(previous_rewards) != 6:
            raise RuntimeError(f"{key} lifecycle snapshot must contain exactly six rewards")
        previous_by_identity = {}
        previous_rarity_counts = {rarity: 0 for rarity in EXPECTED_RARITIES}
        for reward in previous_rewards:
            if not isinstance(reward, dict):
                raise RuntimeError(f"{key} has a malformed lifecycle reward")
            if reward["rarity"] not in EXPECTED_RARITIES or not reward["name"].strip():
                raise RuntimeError(f"{key} has an invalid lifecycle reward identity")
            zh = reward.get("zh")
            if zh is not None and not isinstance(zh, str):
                raise RuntimeError(f"{key} has an invalid lifecycle reward translation")
            identity = (reward["name"], reward["rarity"], reward.get("urlName", ""))
            if identity in previous_by_identity:
                raise RuntimeError(f"{key} contains a duplicate lifecycle reward identity")
            previous_by_identity[identity] = zh
            previous_rarity_counts[reward["rarity"]] += 1
        if previous_rarity_counts != EXPECTED_RARITIES:
            raise RuntimeError(f"{key} lifecycle snapshot has an invalid 3/2/1 rarity distribution")

        if previous_signature == official_signature:
            continue

        row["rewards"] = [
            {
                "name": reward["name"],
                "rarity": reward["rarity"],
                "urlName": reward["urlName"],
                "zh": previous_by_identity.get(
                    (reward["name"], reward["rarity"], reward["urlName"])
                ),
            }
            for reward in canonical["rewards"]
        ]
        updated.append(key)

    return updated


def _rekey_mapping(container: dict, old_key: str, new_key: str, label: str, rule: dict) -> bool:
    old_present = old_key in container
    new_present = new_key in container
    if old_present == new_present:
        state = "both" if old_present else "neither"
        raise RuntimeError(f"{label} must contain exactly one of {old_key}/{new_key}; found {state}")
    key = old_key if old_present else new_key
    record = _require_object(container[key], f"{label}.{key}")
    if record.get("name") != rule["name"] or record.get("tier") != rule["tier"]:
        raise RuntimeError(f"{label}.{key} is not the approved {rule['name']} ({rule['tier']}) record")
    if not old_present:
        return False
    updated = {new_key if key == old_key else key: value for key, value in container.items()}
    container.clear()
    container.update(updated)
    return True


def _rekey_varzia_list(document: dict, old_key: str, new_key: str, label: str) -> bool:
    values = document.get("varziaRelics")
    if not isinstance(values, list) or len(values) != len(set(values)):
        raise RuntimeError(f"{label}.varziaRelics must be a unique list")
    if old_key in values and new_key in values:
        raise RuntimeError(f"{label}.varziaRelics contains both old and new identity keys")
    if old_key not in values:
        return False
    document["varziaRelics"] = [new_key if key == old_key else key for key in values]
    return True


def migrate_approved_lifecycle_keys(
    relics: dict,
    full: dict,
    summary: dict,
    refresh_official_rewards: bool = False,
    previous_relics: dict | None = None,
) -> bool:
    """Apply the approved key correction and optional official reward snapshot refresh."""
    changed = False
    full_rows = _require_object(full.get("relics"), "deep-date.relics")
    summary_rows = _require_object(summary.get("items"), "deep-date-summary.items")

    for old_key, rule in APPROVED_KEY_RENAMES.items():
        new_key = rule["target"]
        if old_key in relics or new_key not in relics:
            raise RuntimeError(f"Relic definitions are not at the canonical key state for {old_key} -> {new_key}")
        canonical = _require_object(relics[new_key], f"relics.{new_key}")
        if canonical.get("name") != rule["name"] or canonical.get("tier") != rule["tier"]:
            raise RuntimeError(f"Canonical relic identity mismatch for {new_key}")

        changed |= _rekey_mapping(full_rows, old_key, new_key, "deep-date.relics", rule)
        changed |= _rekey_mapping(summary_rows, old_key, new_key, "deep-date-summary.items", rule)
        changed |= _rekey_varzia_list(full, old_key, new_key, "deep-date")
        changed |= _rekey_varzia_list(summary, old_key, new_key, "deep-date-summary")

        if not refresh_official_rewards:
            lifecycle_signature = _lifecycle_reward_signature(full_rows[new_key], new_key)
            canonical_signature = tuple(
                sorted((reward["name"], reward["rarity"], reward.get("urlName", ""))
                       for reward in canonical["rewards"])
            )
            if lifecycle_signature != canonical_signature:
                raise RuntimeError(f"Lifecycle reward identity mismatch after re-keying {new_key}")

    if refresh_official_rewards and previous_relics is not None:
        changed |= seed_new_active_lifecycle_keys(relics, full, summary, previous_relics)

    if refresh_official_rewards:
        updated = refresh_official_reward_snapshots(relics, full)
        if updated:
            changed = True
            print(
                "Refreshed official reward snapshots while preserving lifecycle history: "
                + ", ".join(updated)
            )
    changed |= _sync_reviewed_tau_rotation_status(relics, full_rows, summary_rows)
    changed |= _sync_tau_hotfix_lifecycle_events(relics, full_rows, summary_rows)
    validate_lifecycle_release(relics, full, summary)
    return changed


def _sync_reviewed_tau_rotation_status(relics: dict, full_rows: dict, summary_rows: dict) -> bool:
    changed = False
    reviewed = REVIEWED_TAU_ROTATION_RELICS.keys() | {TAU_HOTFIX_RETIRED_RELIC[0], TAU_HOTFIX_REPLACEMENT_RELIC[0]}
    for key in reviewed & full_rows.keys() & summary_rows.keys():
        status = verified_tau_rotation_status(key, relics.get(key, {}))
        row, summary = full_rows[key], summary_rows[key]
        if status is None or row.get("status") == "baro":
            continue
        if row.get("status") != status or summary.get("status") != status:
            row["status"] = summary["status"] = status
            changed = True
    return changed


def _lifecycle_event_dates(events: list[dict]) -> dict:
    released = next((event for event in events if event.get("type") == "released"), {})
    vaulted = next((event for event in reversed(events) if event.get("type") == "vaulted"), {})
    return {
        "released": released.get("gameDate"),
        "releasedTZ": released.get("gameDateTZ"),
        "vaultedAt": vaulted.get("gameDate"),
        "vaultedTZ": vaulted.get("gameDateTZ"),
        "lastChange": events[-1].get("gameDate") if events else None,
    }


def _sync_tau_hotfix_lifecycle_events(relics: dict, full_rows: dict, summary_rows: dict) -> bool:
    changed = False
    for (key, name), event_type in (
        (TAU_HOTFIX_RETIRED_RELIC, "vaulted"),
        (TAU_HOTFIX_REPLACEMENT_RELIC, "released"),
    ):
        if relics.get(key, {}).get("name") != name or key not in full_rows or key not in summary_rows:
            continue
        events = full_rows[key]["events"]
        if any(event.get("type") == event_type and event.get("version") == "45.0.2" for event in events):
            continue
        events.append({
            "type": event_type, "version": "45.0.2", "gameDate": "2026-12-10",
            "gameDateTZ": "US-ET", "ts": None, "source": "de-pc-patch-notes",
        })
        events.sort(key=lambda event: (event.get("gameDate") or "9999-12-31", event.get("type") != "released"))
        summary_rows[key].update(_lifecycle_event_dates(events))
        changed = True
    return changed


def seed_new_active_lifecycle_keys(
    relics: dict,
    full: dict,
    summary: dict,
    previous_relics: dict,
) -> bool:
    """Create unknown-history lifecycle rows only for verified, newly added active relics."""
    relics = _require_object(relics, "relics")
    previous_relics = _require_object(previous_relics, "previous relic database")
    full_rows = _require_object(full.get("relics"), "deep-date.relics")
    summary_rows = _require_object(summary.get("items"), "deep-date-summary.items")
    expected = {key for key, value in relics.items() if value.get("tier") != "Requiem"}

    if set(full_rows) - expected or set(summary_rows) - expected:
        raise RuntimeError("Cannot seed lifecycle keys while lifecycle data has extra keys")
    full_missing = expected - set(full_rows)
    summary_missing = expected - set(summary_rows)
    if full_missing != summary_missing:
        raise RuntimeError("Cannot seed lifecycle keys; missing lifecycle keys differ between full and summary")
    if not full_missing:
        return False
    if full.get("generated") != summary.get("generated"):
        raise RuntimeError("Cannot seed lifecycle keys while lifecycle generations differ")

    candidates = []
    for key in sorted(full_missing):
        if key in previous_relics:
            raise RuntimeError(f"Cannot seed {key}; it is not new relative to previous relic database")
        relic = _require_object(relics[key], f"relics.{key}")
        name = relic.get("name")
        tier = relic.get("tier")
        if not isinstance(name, str) or not name.strip() or tier not in {"Lith", "Meso", "Neo", "Axi"}:
            raise RuntimeError(f"Cannot seed {key}; relic identity or tier is not a normal relic")
        canonical_key = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_") + "_relic"
        if key != canonical_key:
            raise RuntimeError(f"Cannot seed {key}; canonical identity key is {canonical_key}")
        if relic.get("vaulted") is not False:
            raise RuntimeError(f"Cannot seed {key}; new relic is not confirmed active by canonical data")
        _validate_official_rewards(relic, key)
        candidates.append((key, relic))

    for key, relic in candidates:
        rewards = [
            {"name": reward["name"], "rarity": reward["rarity"], "urlName": reward["urlName"], "zh": None}
            for reward in relic["rewards"]
        ]
        full_rows[key] = {
            "name": relic["name"], "tier": relic["tier"], "isBaro": False,
            "status": "active", "events": [], "rewards": rewards,
            "varzia": False, "varziaSet": None,
        }
        summary_rows[key] = {
            "name": relic["name"], "tier": relic["tier"], "status": "active",
            "released": None, "releasedTZ": None, "vaultedAt": None,
            "vaultedTZ": None, "lastChange": None,
            "varzia": False, "varziaSet": None,
        }

    from datetime import datetime, timezone
    generated = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    full["generated"] = generated
    summary["generated"] = generated
    print("Seeded new active relic lifecycle rows with unknown history: " + ", ".join(key for key, _ in candidates))
    return True


def lifecycle_summary(row: dict) -> dict:
    return {
        "name": row["name"],
        "tier": row["tier"],
        "status": row.get("status"),
        **_lifecycle_event_dates(row["events"]),
        "varzia": row.get("varzia"),
        "varziaSet": row.get("varziaSet"),
    }


def validate_lifecycle_release(relics: dict, full: dict, summary: dict) -> int:
    """Validate complete non-Requiem lifecycle coverage and reward consistency."""
    relics = _require_object(relics, "relics")
    full = _require_object(full, "deep-date")
    summary = _require_object(summary, "deep-date-summary")
    full_rows = _require_object(full.get("relics"), "deep-date.relics")
    summary_rows = _require_object(summary.get("items"), "deep-date-summary.items")
    expected = {key for key, value in relics.items() if value.get("tier") != "Requiem"}
    if set(full_rows) != expected or set(summary_rows) != expected:
        raise RuntimeError(
            "Lifecycle keys do not match non-Requiem relics; "
            f"full_missing={sorted(expected - set(full_rows))}, "
            f"full_extra={sorted(set(full_rows) - expected)}, "
            f"summary_missing={sorted(expected - set(summary_rows))}, "
            f"summary_extra={sorted(set(summary_rows) - expected)}"
        )
    if full.get("generated") != summary.get("generated"):
        raise RuntimeError("Lifecycle full/summary generations differ")
    if full.get("varziaObservation") != summary.get("varziaObservation"):
        raise RuntimeError("Lifecycle full/summary Varzia observations differ")

    full_varzia = full.get("varziaRelics")
    summary_varzia = summary.get("varziaRelics")
    if not isinstance(full_varzia, list) or not isinstance(summary_varzia, list):
        raise RuntimeError("Lifecycle varziaRelics fields must be lists")
    if len(full_varzia) != len(set(full_varzia)) or len(summary_varzia) != len(set(summary_varzia)):
        raise RuntimeError("Lifecycle varziaRelics contains duplicate keys")
    if set(full_varzia) != set(summary_varzia) or not set(full_varzia).issubset(expected):
        raise RuntimeError("Lifecycle full/summary Varzia relic identities differ")
    varzia_keys = set(full_varzia)

    for key in expected:
        canonical = _require_object(relics[key], f"relics.{key}")
        row = _require_object(full_rows[key], f"deep-date.relics.{key}")
        item = _require_object(summary_rows[key], f"deep-date-summary.items.{key}")
        for label, record in (("deep-date", row), ("deep-date-summary", item)):
            if record.get("name") != canonical.get("name") or record.get("tier") != canonical.get("tier"):
                raise RuntimeError(f"Lifecycle identity mismatch: {label}.{key}")
        if _lifecycle_reward_signature(row, key) != tuple(
            sorted((reward["name"], reward["rarity"], reward.get("urlName", ""))
                   for reward in canonical.get("rewards", []))
        ):
            raise RuntimeError(f"Lifecycle canonical reward mismatch: {key}")

        verified_status = verified_tau_rotation_status(key, canonical)
        if verified_status is not None and row.get("status") not in (verified_status, "baro"):
            raise RuntimeError(f"Lifecycle verified rotation status mismatch: {key}")

        events = row.get("events")
        if not isinstance(events, list):
            raise RuntimeError(f"Lifecycle events must be a list: {key}")
        for event in events:
            if not isinstance(event, dict):
                raise RuntimeError(f"Malformed lifecycle event: {key}")
            timestamp = event.get("ts")
            if timestamp:
                from datetime import datetime, timedelta
                utc = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
                beijing = (utc + timedelta(hours=8)).date().isoformat()
                if event.get("gameDateTZ") != "UTC+8" or event.get("gameDate") != beijing:
                    raise RuntimeError(f"Lifecycle timestamp/date mismatch: {key}")

        for field, value in lifecycle_summary(row).items():
            if item.get(field) != value:
                raise RuntimeError(f"Lifecycle summary mismatch: {key}.{field}")
        if bool(row.get("varzia")) != (key in varzia_keys):
            raise RuntimeError(f"Lifecycle Varzia flag mismatch: {key}")

    return len(expected)


def _atomic_write_json(path: Path, value: dict, indent: int | None) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=indent)
    os.replace(temporary, path)


def _read_previous_output(path: Path):
    try:
        return json.loads(path.read_bytes())
    except (FileNotFoundError, UnicodeError, ValueError):
        return None


def _same_generated_content(previous, current: dict) -> bool:
    if not isinstance(previous, dict):
        return False
    generated = previous.get("generated")
    if not isinstance(generated, str):
        return False
    try:
        datetime.strptime(generated, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return False

    # Normalize object-key order, never list order or nested event timestamps.
    def content(value):
        return json.dumps({k: v for k, v in value.items() if k != "generated"}, sort_keys=True)

    return content(previous) == content(current)


def preserve_lifecycle_events(previous: dict, full: dict) -> None:
    def index(events, key):
        by_version = {}
        for event in events:
            kind, version = event.get("type"), event.get("version")
            if kind not in ("released", "vaulted") or not isinstance(version, str) or not version:
                raise RuntimeError(f"Invalid lifecycle event identity for {key}")
            identity = (kind, version)
            if identity in by_version:
                raise RuntimeError(f"Repeated lifecycle event identity for {key}: {identity}")
            by_version[identity] = event
        return by_version

    precision = {None: 0, "US-ET": 1, "UTC+8": 2}
    rows = full["relics"]
    for old_key, old_row in previous["relics"].items():
        key = old_key
        if key not in rows:
            approved = APPROVED_KEY_RENAMES.get(old_key, {})
            key = approved.get("target")
            if key not in rows or any(old_row[field] != approved[field] for field in ("name", "tier")):
                raise RuntimeError(f"Missing previous lifecycle identity {old_key}; manual review required")
        row = rows[key]
        if any(old_row[field] != row[field] for field in ("name", "tier")):
            raise RuntimeError(f"Lifecycle identity changed for {key}; manual review required")
        old_events = index(old_row["events"], key)
        candidate = index(row["events"], key)
        old_releases = {identity for identity, old in old_events.items() if identity[0] == "released" and old.get("gameDate")}
        if old_releases and any(identity[0] == "released" and identity not in old_events for identity in candidate):
            raise RuntimeError(f"Introduced version conflict for {key}; manual review required")
        for identity, old in old_events.items():
            new = candidate.get(identity)
            old_precision = precision.get(old.get("gameDateTZ"), 0) if old.get("gameDate") else 0
            new_precision = precision.get(new.get("gameDateTZ"), 0) if new and new.get("gameDate") else 0
            if new is None or new_precision < old_precision:
                candidate[identity] = old
            elif old_precision and new_precision == old_precision:
                dates = ("gameDate", "gameDateTZ", "ts")
                if any(old.get(field) != new.get(field) for field in dates):
                    raise RuntimeError(f"Conflicting lifecycle date for {key} {identity}; manual review required")
                candidate[identity] = old
        row["events"] = sorted(candidate.values(), key=lambda event: (
            event.get("gameDate") or "9999-12-31", event["type"] != "released",
        ))


def write_lifecycle_outputs(data_dir: Path, relics: dict, full: dict, summary: dict, cache: dict) -> None:
    """Validate new data, retaining the exact old bytes for semantic no-ops."""
    _sync_tau_hotfix_lifecycle_events(relics, full["relics"], summary["items"])
    validate_lifecycle_release(relics, full, summary)
    full_path = data_dir / "relic-deep-date.json"
    summary_path = data_dir / "relic-deep-date-summary.json"
    old_full = old_summary = None
    if full_path.exists() or summary_path.exists():
        try:
            old_full = json.loads(full_path.read_bytes())
            old_summary = json.loads(summary_path.read_bytes())
            # Compare the old pair against its own identities. The current
            # definitions can include new rewards and newly introduced relics.
            validate_lifecycle_release(old_full["relics"], old_full, old_summary)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
            raise RuntimeError("Cannot verify the previous lifecycle release; preserving existing files") from exc
        preserve_lifecycle_events(old_full, full)
        summary["items"] = {key: lifecycle_summary(row) for key, row in full["relics"].items()}
        validate_lifecycle_release(relics, full, summary)
    if not (_same_generated_content(old_full, full)
            and _same_generated_content(old_summary, summary)
            and old_full["generated"] == old_summary["generated"]):
        _atomic_write_json(full_path, full, indent=1)
        _atomic_write_json(summary_path, summary, indent=None)
    else:
        print("Lifecycle content unchanged; retained the existing full/summary pair.")

    cache_path = data_dir / "update-versions.json"
    if not _same_generated_content(_read_previous_output(cache_path), cache):
        _atomic_write_json(cache_path, cache, indent=1)
    else:
        print("Version cache content unchanged; retained existing bytes.")


def validate_data_dir(
    data_dir: Path,
    migrate: bool = False,
    refresh_official_rewards: bool = False,
    previous_relics_path: Path | None = None,
) -> int:
    relics_path = data_dir / "relics.json"
    full_path = data_dir / "relic-deep-date.json"
    summary_path = data_dir / "relic-deep-date-summary.json"
    relics = json.loads(relics_path.read_text(encoding="utf-8"))
    full = json.loads(full_path.read_text(encoding="utf-8"))
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    original_full = copy.deepcopy(full)
    original_summary = copy.deepcopy(summary)
    previous_relics = None
    if previous_relics_path is not None:
        previous_relics = json.loads(previous_relics_path.read_text(encoding="utf-8"))
    if migrate:
        migrate_approved_lifecycle_keys(
            relics,
            full,
            summary,
            refresh_official_rewards=refresh_official_rewards,
            previous_relics=previous_relics,
        )
    elif refresh_official_rewards:
        updated = refresh_official_reward_snapshots(relics, full)
        if updated:
            print(
                "Refreshed official reward snapshots while preserving lifecycle history: "
                + ", ".join(updated)
            )
    count = validate_lifecycle_release(relics, full, summary)
    if full != original_full:
        _atomic_write_json(full_path, full, indent=1)
    if summary != original_summary:
        _atomic_write_json(summary_path, summary, indent=None)
    print(f"Validated {count} non-Requiem relic identities and lifecycle records.")
    return count


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--migrate-approved-key-renames",
        action="store_true",
        help="apply the exact approved relic lifecycle key correction, then validate",
    )
    parser.add_argument(
        "--previous-relics",
        type=Path,
        help="pre-build canonical relic database used to distinguish additions from lost lifecycle history",
    )
    parser.add_argument(
        "--refresh-official-reward-snapshots",
        action="store_true",
        help="refresh only reward snapshots from validated official relic tables, preserving lifecycle history",
    )
    args = parser.parse_args()
    data_dir = Path(__file__).resolve().parent.parent / "data"
    validate_data_dir(
        data_dir,
        migrate=args.migrate_approved_key_renames,
        refresh_official_rewards=args.refresh_official_reward_snapshots,
        previous_relics_path=args.previous_relics,
    )


if __name__ == "__main__":
    main()
