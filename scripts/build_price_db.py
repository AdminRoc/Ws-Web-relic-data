#!/usr/bin/env python3
"""Build Database B: rolling 72h price database for relic reward items.

For each tradable reward item, fetches WM /top sell orders,
computes a price snapshot (skip the lowest, average the next two),
appends to rolling history, purges entries >72h old.

Computes:
  - recent_avg: most recent price snapshot
  - three_day_avg: average of all snapshots within 72h

Outputs:
  data/prices.json       — price history with computed averages
  data/item-categories.json — item urlName -> category mapping
"""

import json
from hashlib import sha256
import math
import os
import sys
import subprocess
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from tempfile import TemporaryDirectory

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(SCRIPT_DIR)
DATA_DIR = os.path.join(REPO_ROOT, "data")

WM_API = "https://api.warframe.market"
MAX_HISTORY_HOURS = 72
REQUEST_DELAY = 0.35  # seconds between API calls (~2.8 req/s under the 3/s limit)
MAX_FETCH_RETRIES = 4  # attempts per API request, including the initial attempt
MAX_BACKOFF_SECONDS = 30
MAX_ITEMS_PER_RUN = 0  # 0 = all items
QUOTE_FILES = ("prices.json", "prices-summary.json", "item-categories.json")
QUOTE_PENDING = ".quote-group-pending"
MAX_ISOLATED_REWARDS = 3

# Item name -> category classification patterns
# Based on known Warframe item naming and WM tags
CATEGORY_KEYWORDS = {
    "warframe": [
        "Chassis Blueprint", "Neuroptics Blueprint", "Systems Blueprint",
        "Harness Blueprint", "Wings Blueprint",
    ],
    "primary": [
        "Upper Limb", "Lower Limb", "String", "Grip",
    ],
    "secondary": [
        "Link",
    ],
    "melee": [
        "Blade", "Handle", "Hilt", "Guard", "Gauntlet", "Disc",
        "Chain", "Head", "Boot", "Ornament",
    ],
}

# WM API tag -> our category (tags field of /v2/items)
TAG_CATEGORY = {
    "warframe": "warframe",
    "primary": "primary",
    "secondary": "secondary",
    "melee": "melee",
}

# 部件名后缀（用于名称推导：去掉后缀得到武器基名，查蓝图/套装 tags）
PART_SUFFIXES = [
    'Blueprint', 'Receivers', 'Receiver', 'Barrels', 'Barrel', 'Stocks', 'Stock',
    'Blades', 'Blade', 'Handles', 'Handle', 'Links', 'Link', 'Strings', 'String',
    'Grips', 'Grip', 'Upper Limb', 'Lower Limb', 'Limbs', 'Heads', 'Head',
    'Guards', 'Guard', 'Gauntlets', 'Gauntlet', 'Discs', 'Disc', 'Chains', 'Chain',
    'Boots', 'Boot', 'Hilts', 'Hilt', 'Ornaments', 'Ornament', 'Pouches', 'Pouch',
    'Stars', 'Motor', 'Carapace', 'Cerebrum', 'Systems', 'Chassis', 'Neuroptics',
    'Harness', 'Wings', 'Collar', 'Band', 'Buckle',
]
SIDE_WORDS = (' Right', ' Left')

WM_ITEMS_URL = "https://api.warframe.market/v2/items"


def fetch_json(url):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Ws-Web-relic/1.0",
        "Platform": "pc",
        "Accept": "application/json",
    })
    for attempt in range(MAX_FETCH_RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            retryable = error.code in (408, 425, 429) or 500 <= error.code <= 599
            if not retryable or attempt + 1 >= MAX_FETCH_RETRIES:
                error.close()
                raise
            retry_after = error.headers.get("Retry-After") if error.headers else None
            error.close()
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError,
                json.JSONDecodeError, UnicodeDecodeError):
            if attempt + 1 >= MAX_FETCH_RETRIES:
                raise
            retry_after = None

        delay = min(2 ** attempt, MAX_BACKOFF_SECONDS)
        if retry_after:
            try:
                header_seconds = float(retry_after)
                if math.isfinite(header_seconds) and header_seconds > 0:
                    delay = max(delay, header_seconds)
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=timezone.utc)
                    delay = max(delay, (retry_at - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
        delay = max(0.0, delay)
        print(f"  WM API transient failure; retry {attempt + 2}/{MAX_FETCH_RETRIES} after {delay:.1f}s", flush=True)
        time.sleep(delay)
    raise RuntimeError("WM API retry loop exhausted")


def _slugify(name):
    import re
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")


def _base_name(part_name):
    """去掉部件后缀，返回武器基名；失败返回 None。"""
    for sfx in PART_SUFFIXES:
        if part_name.endswith(" " + sfx):
            base = part_name[: -(len(sfx) + 1)]
            for side in SIDE_WORDS:
                if base.endswith(side):
                    base = base[: -len(side)]
            return base
    return None


def _cat_from_tags(tags):
    for t in tags or []:
        if t in TAG_CATEGORY:
            return TAG_CATEGORY[t]
    return None


def build_wm_classifier():
    """Fetch WM /v2/items, build a classifier based on WM tags.

    Strategy:
      1. Item's own tags: warframe/primary/secondary/melee -> direct match
      2. Weapon components only carry 'weapon' tag -> strip the part
         suffix from the name and look up the weapon blueprint/set tags
         (e.g. 'Redeemer Prime Blade' -> redeemer_prime_blueprint -> melee)
      3. Fallback: keyword heuristic on the item name
    Return classifier and the same catalog for identity and rank checks.
    """
    data = fetch_json(WM_ITEMS_URL)
    items = data.get("data", [])
    if not items or not all(isinstance(it, dict) and it.get("slug") for it in items):
        raise RuntimeError("Invalid WM item manifest")
    by_slug = {}
    ids = set()
    for it in items:
        uid = it.get("id")
        if not isinstance(uid, str) or not uid or uid in ids or it["slug"] in by_slug:
            raise RuntimeError("Missing or ambiguous WM identity")
        ids.add(uid)
        by_slug[it["slug"]] = it

    def classify(url_name):
        it = by_slug.get(url_name)
        if not it:
            raise RuntimeError(f"Reward missing from WM item manifest: {url_name}")
        c = _cat_from_tags(it.get("tags"))
        if c:
            return c
        if {"archwing", "sentinel", "skin"}.intersection(it.get("tags") or []):
            return "other"
        if "weapon" in (it.get("tags") or []):
            en_name = (it.get("i18n") or {}).get("en", {}).get("name") or ""
            base = _base_name(en_name)
            if base:
                root_slug = _slugify(base)
                root = by_slug.get(root_slug + "_blueprint") or by_slug.get(root_slug + "_set")
                if root:
                    c = _cat_from_tags(root.get("tags"))
                    if c:
                        return c
        return classify_item(url_name) if url_name else "other"

    return classify, by_slug


def classify_item(item_name):
    """Fallback keyword heuristic: classify item into warframe/primary/secondary/melee/other"""
    name_lower = (item_name or "").lower()

    for kw in CATEGORY_KEYWORDS["warframe"]:
        if kw.lower() in name_lower:
            return "warframe"
    for kw in CATEGORY_KEYWORDS["melee"]:
        if kw.lower() in name_lower:
            return "melee"
    for kw in CATEGORY_KEYWORDS["secondary"]:
        if kw.lower() in name_lower:
            return "secondary"
    for kw in CATEGORY_KEYWORDS["primary"]:
        if kw.lower() in name_lower:
            return "primary"

    if "blueprint" in name_lower:
        weapon_parts = ["barrel", "receiver", "stock", "blade", "handle", "link",
                        "string", "grip", "limb", "guard", "gauntlet", "disc",
                        "chain", "head", "boot", "hilt", "ornament"]
        if not any(p in name_lower for p in weapon_parts):
            return "warframe"

    return "other"


class OrderConflict(ValueError):
    """Only fixed reason codes, never an order payload or a response body."""


def clean_top_sells(orders, market, expected_id, fixed_limits):
    """Keep /top selection intact. Only confirmed rank outliers can be removed."""
    uid = market.get("id")
    if not uid or expected_id != uid or not isinstance(orders, list):
        raise OrderConflict("invalid_identity_or_sell_array")
    limit = market.get("maxRank")
    if limit is None:
        limit = 0
    if type(limit) is not int or limit < 0:
        raise OrderConflict("invalid_catalog_limit")
    fixed = fixed_limits.get(uid)
    if uid in fixed_limits:
        fixed = 0 if fixed is None else fixed
        if type(fixed) is not int or fixed != limit:
            raise OrderConflict("catalog_limit_mismatch")
    clean = []
    for order in orders:
        if (not isinstance(order, dict) or order.get("type", "sell") != "sell"
                or order.get("visible", True) is not True
                or order.get("itemId", uid) != uid or type(order.get("platinum")) is not int
                or order["platinum"] <= 0):
            raise OrderConflict("invalid_sell_order")
        rank = order.get("rank")
        if ((rank is not None and (type(rank) is not int or rank < 0))
                or (limit and rank is None)
                or (order.get("mod_rank") is not None and
                    (type(order["mod_rank"]) is not int or order["mod_rank"] != rank))):
            raise OrderConflict("invalid_rank_fields")
        if rank is None or rank <= limit:
            clean.append(order)
    excluded = len(orders) - len(clean)
    if excluded and (not limit or fixed != limit):
        raise OrderConflict("unconfirmed_rank_limit")
    if excluded > len(clean):
        raise OrderConflict("predominant_rank_conflict")
    return clean, excluded


def compute_price_snapshot(sell_orders):
    """去掉最低价后，取紧随其后的 2 个最低价做平均。返回 float 或 None。"""
    if not sell_orders:
        return None
    prices = sorted([o["platinum"] for o in sell_orders if o.get("platinum")])
    if len(prices) < 3:
        return None
    # 去掉最低价
    prices = prices[1:]
    # 取紧随其后的 2 个最低价做平均
    top2 = prices[:2]
    if not top2:
        return None
    return round(sum(top2) / len(top2), 2)


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_expired(ts_str):
    """Check if a timestamp is older than MAX_HISTORY_HOURS"""
    try:
        ts = datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        age = datetime.now(timezone.utc) - ts
        return age >= timedelta(hours=MAX_HISTORY_HOURS)
    except Exception:
        return True


def summarize_quotes(prices):
    fields = ("recent_avg", "three_day_avg", "sampledAt", "sampleState")
    items = {
        slug: {"name": item.get("name") or slug, **{key: item[key] for key in fields if key in item}}
        for slug, item in prices["items"].items()
    }
    return {"generated": prices["generated"], "items": items,
            **{key: prices[key] for key in ("observations", "categoriesSha256") if key in prices}}


def category_digest(categories):
    encoded = json.dumps(categories, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return sha256(encoded).hexdigest()


def validate_quotes(prices, summary, categories):
    if not all(isinstance(doc, dict) for doc in (prices, summary, categories)) or (
        not isinstance(prices.get("items"), dict) or not isinstance(prices.get("generated"), str) or
        any(not isinstance(category, str) or not category for category in categories.values()) or
        not prices["items"].keys() <= categories.keys()
    ):
        raise RuntimeError("Invalid relic quote group coverage")
    if summary != summarize_quotes(prices):
        raise RuntimeError("Relic quote body and summary differ")
    observations = prices.get("observations")
    if observations is not None or "categoriesSha256" in prices:
        if prices.get("categoriesSha256") != category_digest(categories) or not isinstance(observations, dict):
            raise RuntimeError("Relic quote classification differs from the sampled batch")
        for slug, observation in observations.items():
            if (slug not in categories or not isinstance(observation, dict)
                    or observation.get("state") not in ("sampled", "insufficient-orders", "error")
                    or not isinstance(observation.get("observedAt"), str)):
                raise RuntimeError(f"Invalid quote observation for {slug}")
        isolated = [obs for obs in observations.values() if "rankExcluded" in obs]
        if len(isolated) > MAX_ISOLATED_REWARDS or any(
                type(obs["rankExcluded"]) is not int or obs["rankExcluded"] <= 0
                or obs["state"] == "error" for obs in isolated):
            raise RuntimeError("Invalid relic rank isolation counts")
    for slug, item in prices["items"].items():
        history = item.get("history")
        if not isinstance(history, list) or not history:
            raise RuntimeError(f"Quote history missing for {slug}")
        for sample in history:
            if not isinstance(sample, dict) or not isinstance(sample.get("time"), str) or (
                type(sample.get("price")) not in (int, float) or
                not math.isfinite(sample["price"]) or sample["price"] <= 0
            ):
                raise RuntimeError(f"Invalid quote sample for {slug}")
        try:
            end = datetime.strptime(prices["generated"], "%Y-%m-%dT%H:%M:%SZ")
            times = [datetime.strptime(h["time"], "%Y-%m-%dT%H:%M:%SZ") for h in history]
        except ValueError as error:
            raise RuntimeError(f"Invalid sample time for {slug}") from error
        if ((("sample_count" in item or observations is not None) and
                (type(item.get("sample_count")) is not int or item["sample_count"] != len(history)))
                or times[-1] > end or end - times[0] >= timedelta(hours=MAX_HISTORY_HOURS)
                or any(a >= b for a,b in zip(times, times[1:]))
                or type(item.get("three_day_avg")) not in (int, float)
                or item["three_day_avg"] != round(sum(h["price"] for h in history) / len(history), 2)):
            raise RuntimeError(f"Quote statistics do not match history for {slug}")
        if item.get("recent_avg") != history[-1]["price"] or (
            "sampledAt" in item and item["sampledAt"] != history[-1]["time"]
        ):
            raise RuntimeError(f"Recent quote does not match its sample for {slug}")


def read_group(root):
    if not any((root / name).exists() for name in QUOTE_FILES):
        return None
    previous = tuple(json.loads((root / name).read_bytes()) for name in QUOTE_FILES)
    if previous[0].get("ct") and os.environ.get("PRICE_DATA_SECRET"):
        import crypto_price
        previous = (crypto_price.load_json(str(root / QUOTE_FILES[0])), *previous[1:])
    validate_quotes(*previous)
    return previous


def write_group(root, docs, *, previous_raw=None):
    validate_quotes(*docs)
    marker = root / QUOTE_PENDING
    if marker.exists() and previous_raw is None:
        raise RuntimeError("An interrupted quote write must be recovered before a new build")
    replaced = []
    before = {name: (root / name).read_bytes() if (root / name).exists() else None for name in QUOTE_FILES}
    def digest(raw):
        return sha256(raw).hexdigest() if raw is not None else None

    if marker.exists():
        journal = json.loads(marker.read_bytes())
        if (journal.get("schema") != 1 or any(
            digest(before[name]) not in (digest(previous_raw[name]), journal["before"][name], journal["after"][name])
            for name in QUOTE_FILES
        )):
            raise RuntimeError("The interrupted quote group has external edits")
    with TemporaryDirectory(dir=root, prefix=".relic-quotes-") as folder:
        stage = Path(folder)
        for name, document in zip(QUOTE_FILES, docs):
            if previous_raw is None:
                with open(stage / name, "w", encoding="utf-8", newline="\n") as handle:
                    json.dump(document, handle, ensure_ascii=False, indent=2)
                    handle.flush()
                    os.fsync(handle.fileno())
            else:
                (stage / name).write_bytes(previous_raw[name])
        validate_quotes(*(json.loads((stage / name).read_bytes()) for name in QUOTE_FILES))
        candidates = {name: (stage / name).read_bytes() for name in QUOTE_FILES}
        if not marker.exists():
            with marker.open("x", encoding="utf-8") as handle:
                json.dump({"schema": 1,
                           "before": {name: digest(raw) for name, raw in before.items()},
                           "after": {name: digest(raw) for name, raw in candidates.items()}}, handle)
                handle.flush()
                os.fsync(handle.fileno())
        try:
            for name in QUOTE_FILES:
                target = root / name
                if (target.read_bytes() if target.exists() else None) != before[name]:
                    raise RuntimeError(f"Quote target changed: {name}")
                if before[name] != candidates[name]:
                    os.replace(stage / name, target)
                    replaced.append(name)
            if any((root / name).read_bytes() != candidates[name] for name in QUOTE_FILES):
                raise RuntimeError("Quote group readback changed during installation")
        except BaseException:
            for name in reversed(replaced):
                target = root / name
                if target.read_bytes() != candidates[name]:
                    raise RuntimeError(f"Quote recovery needs review: {name}")
                if before[name] is None:
                    target.unlink()
                else:
                    original = stage / (name + ".backup")
                    original.write_bytes(before[name])
                    os.replace(original, target)
            if previous_raw is None:
                marker.unlink()
            raise
        marker.unlink()


def restore_committed_quotes():
    """Use the previous Git release verified by its manifest after a failed refresh."""
    def committed(name):
        return subprocess.check_output(["git", "show", f"HEAD:data/{name}"], cwd=REPO_ROOT)

    manifest = json.loads(committed("release-manifest.json"))
    if manifest.get("schema_version") != 1 or manifest.get("repository") != "AdminRoc/Ws-Web-relic-data":
        raise RuntimeError("Invalid previous relic release manifest")
    blobs = {name: committed(name) for name in QUOTE_FILES}
    for name, raw in blobs.items():
        if manifest.get("files", {}).get(name) != {"sha256": sha256(raw).hexdigest(), "bytes": len(raw)}:
            raise RuntimeError(f"Previous relic quote is not the committed manifest member: {name}")
    root = Path(DATA_DIR)
    docs = tuple(json.loads(blobs[name]) for name in QUOTE_FILES)
    validate_quotes(*docs)
    if (root / QUOTE_PENDING).exists():
        write_group(root, docs, previous_raw=blobs)
    elif any((root / name).read_bytes() != raw for name, raw in blobs.items()):
        raise RuntimeError("Quotes differ from the committed release without a matching recovery journal")
    print("Retained previous verified quote body, summary and classification.")


def build():
    os.makedirs(DATA_DIR, exist_ok=True)

    # Load reward items
    reward_path = os.path.join(DATA_DIR, "reward-items.json")
    if not os.path.exists(reward_path):
        print("ERROR: reward-items.json not found. Run build_relic_db.py first.")
        sys.exit(1)

    with open(reward_path, "r", encoding="utf-8-sig") as f:
        reward_items = json.load(f)
    print(f"Loaded {len(reward_items)} reward items")

    # 迁移期间可读取旧密文；正常生产始终写明文。
    previous = read_group(Path(DATA_DIR))
    prices_data = previous[0] if previous else {"generated": now_iso(), "items": {}}

    # Filter to items with valid urlName (tradable)
    tradable_items = [it for it in reward_items if it.get("urlName")]
    print(f"  {len(tradable_items)} tradable items to fetch prices for")

    if MAX_ITEMS_PER_RUN > 0:
        tradable_items = tradable_items[:MAX_ITEMS_PER_RUN]
        print(f"  Limited to {MAX_ITEMS_PER_RUN} items for this run")

    # Purge expired entries first
    items_data = prices_data.get("items", {})
    purged = 0
    for url_name, item_data in list(items_data.items()):
        item_data["sampleState"] = "retained"
        history = item_data.get("history", [])
        valid_history = [h for h in history if not is_expired(h.get("time", ""))]
        if len(valid_history) != len(history):
            purged += len(history) - len(valid_history)
            item_data["history"] = valid_history
            if not valid_history:
                del items_data[url_name]
    if purged:
        print(f"  Purged {purged} expired price entries")

    # Fetch prices for each item
    errors = 0
    skipped = 0
    categories = {}

    # Build WM-tags based classifier (fetch /v2/items once)
    print("Fetching WM items manifest for classification...")
    try:
        classify, market = build_wm_classifier()
        names = json.loads(Path(DATA_DIR, "item-names-zh.json").read_bytes())
        rank_path = os.getenv("RELIC_RANK_CATALOG")
        fixed_limits = json.loads(Path(rank_path).read_bytes()) if rank_path else {}
        if rank_path and (not isinstance(fixed_limits, dict)
                          or set(fixed_limits) != {row["id"] for row in names.values()}):
            raise RuntimeError("Fixed reward catalog does not match the names map")
        print("  Classifier ready (WM tags + set inheritance)")
    except Exception as e:
        raise RuntimeError("Market classification unavailable; retaining the published categories") from e

    # Keep the manifest request and the first order request inside the same
    # serialized <=3 requests/second budget as the per-item loop.
    time.sleep(REQUEST_DELAY)

    observations = {}
    samples = {}
    isolated = {}
    for i, item in enumerate(tradable_items):
        url_name = item["urlName"]
        item_name = item["name"]

        # Classify
        category = classify(url_name)
        categories[url_name] = category

        # Fetch top orders
        try:
            api_url = f"{WM_API}/v2/orders/item/{url_name}/top"
            data = fetch_json(api_url)
            payload = data.get("data", data) if isinstance(data, dict) else None
            sell_orders = payload.get("sell") if isinstance(payload, dict) else None
            sell_orders, excluded = clean_top_sells(
                sell_orders, market[url_name], names[url_name]["id"], fixed_limits)
            if excluded:
                isolated[url_name] = excluded
                print(f"::warning::Relic rank isolation {url_name} max={market[url_name]['maxRank']} "
                      f"excluded={excluded} kept={len(sell_orders)}")
        except Exception as e:
            reason = str(e) if isinstance(e, OrderConflict) else type(e).__name__
            print(f"  [{i+1}/{len(tradable_items)}] ERROR {url_name}: {reason}")
            errors += 1
            observations[url_name] = {"state": "error", "observedAt": now_iso()}
            if url_name in items_data:
                items_data[url_name]["sampleState"] = "error-retained"
            time.sleep(REQUEST_DELAY)
            continue

        price = compute_price_snapshot(sell_orders)
        if price is None:
            skipped += 1
            observations[url_name] = {"state": "insufficient-orders", "observedAt": now_iso()}
            if url_name in items_data:
                items_data[url_name]["sampleState"] = "insufficient-orders"
            time.sleep(REQUEST_DELAY)
            continue

        # Capture time belongs to the request, not to the end of the pass.
        snapshot = {"price": price, "time": now_iso()}
        observations[url_name] = {"state": "sampled", "observedAt": snapshot["time"]}
        samples[url_name] = (item_name, snapshot)

        if (i + 1) % 20 == 0:
            print(f"  [{i+1}/{len(tradable_items)}] Fetched {len(samples)} prices, {errors} errors, {skipped} skipped")

        time.sleep(REQUEST_DELAY)

    # Preserve the original per-request timestamps. Delay history mutation
    # until the whole pass can distinguish isolated rows from a schema change.
    if len(isolated) > MAX_ISOLATED_REWARDS:
        for slug in isolated:
            if samples.pop(slug, None) is None:
                skipped -= 1
            observations[slug]["state"] = "error"
            if slug in items_data:
                items_data[slug]["sampleState"] = "error-retained"
        errors += len(isolated)
        print(f"::warning::Relic widespread rank conflict: withheld {len(isolated)} rewards")
    else:
        for slug, count in isolated.items():
            observations[slug]["rankExcluded"] = count
    for slug, (name, sample) in samples.items():
        row = items_data.setdefault(slug, {"history": []})
        row["name"] = name
        row["history"].append(sample)
        row["sampleState"] = "sampled"
    new_snapshots = len(samples)
    print(f"  Done: {new_snapshots} new price snapshots, {errors} errors, {skipped} skipped")
    if errors:
        print(f"::warning::Relic incomplete quote capture: {errors} failed, never treated as new samples")
    if (errors and not new_snapshots) or errors > max(20, len(tradable_items) // 4):
        raise RuntimeError(f"WM order API failed for {errors}/{len(tradable_items)} items; keeping previous price data")

    # Use a single cutoff for both retention and publication.
    generated = now_iso()
    cutoff = (datetime.strptime(generated, "%Y-%m-%dT%H:%M:%SZ") -
              timedelta(hours=MAX_HISTORY_HOURS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    # Compute averages
    for url_name, item_data in items_data.items():
        history = item_data.get("history", [])
        valid_history = [h for h in history if h.get("time", "") > cutoff]
        item_data["history"] = valid_history

        if valid_history:
            item_data["recent_avg"] = valid_history[-1]["price"]
            item_data["sampledAt"] = valid_history[-1]["time"]
            item_data["three_day_avg"] = round(
                sum(h["price"] for h in valid_history) / len(valid_history), 2
            )
            item_data["sample_count"] = len(valid_history)
        else:
            item_data.pop("recent_avg", None)
            item_data.pop("three_day_avg", None)
            item_data.pop("sample_count", None)

    # Remove items with no valid history
    items_data = {k: v for k, v in items_data.items() if v.get("history")}

    prices_data["generated"] = generated
    prices_data["items"] = items_data

    if previous:
        for slug in set(items_data).difference(categories):
            categories[slug] = previous[2][slug]
    prices_data["observations"] = observations
    prices_data["categoriesSha256"] = category_digest(categories)
    write_group(Path(DATA_DIR), (prices_data, summarize_quotes(prices_data), categories))
    print(f"  Installed the verified quote group ({len(items_data)} items)")
    if os.getenv("GITHUB_STEP_SUMMARY"):
        retained = sum(v.get("sampleState") in ("error-retained", "insufficient-orders")
                       for v in items_data.values())
        try:
            with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf8") as summary:
                print(f"等级越界涉及 {len(isolated)} 件奖励，剔除 {sum(isolated.values())} 条订单。", file=summary)
                print(f"### Relic · 本轮报价\n新增采样 {new_snapshots} · 订单不足 {skipped} · "
                      f"请求错误 {errors} · 保留历史报价 {retained}", file=summary)
        except OSError:
            print("::warning::Relic quote summary unavailable")
    print("Done.")


if __name__ == "__main__":
    if sys.argv[1:] == ["--restore-committed"]:
        restore_committed_quotes()
    elif sys.argv[1:] == ["--verify"]:
        if (Path(DATA_DIR) / QUOTE_PENDING).exists() or read_group(Path(DATA_DIR)) is None:
            raise SystemExit("No complete relic quote group can be verified")
    else:
        build()
