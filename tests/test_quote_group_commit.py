"""The normal quote builder must preserve all three outputs on an injected fault."""

import builtins
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_price_db as quotes


FILES = ("prices.json", "prices-summary.json", "item-categories.json")


class QuotePublicationTests(unittest.TestCase):
    def run_builder(self, fault=None):
        key = "sample_prime_blueprint"
        previous_time = "2026-12-11T04:40:00Z"
        docs = {
            "reward-items.json": [{"name": "Sample", "urlName": key}],
            "item-names-zh.json": {key: {"id": "stable"}},
            FILES[0]: {"generated": previous_time, "items": {key: {"name": "Sample",
                       "history": [{"time": previous_time, "price": 7}], "recent_avg": 7, "three_day_avg": 7}}},
            FILES[1]: {"generated": previous_time, "items": {key: {"name": "Sample", "recent_avg": 7, "three_day_avg": 7}}},
            FILES[2]: {key: "old-category"},
        }
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name, data in docs.items():
                (root / name).write_text(json.dumps(data), encoding="utf-8")
            originals = {name: (root / name).read_bytes() for name in FILES}

            def inject(file, mode="r", *args, **kwargs):
                if "w" in mode and Path(file).name == fault:
                    raise OSError(f"fault before {fault}")
                return builtins.open(file, mode, *args, **kwargs)

            with (
                patch.multiple(quotes, DATA_DIR=folder, now_iso=lambda: "2026-12-11T09:00:00Z",
                               is_expired=lambda *_: False, build_wm_classifier=lambda: (lambda *_: "other", {key: {"id": "stable"}}),
                               fetch_json=lambda *_: {"data": {"sell": [{"platinum": p} for p in [20, 24, 28]]}}),
                patch.object(quotes, "open", inject, create=True),
                patch.object(quotes.time, "sleep"),
            ):
                if fault:
                    with self.assertRaises(OSError):
                        quotes.build()
                    self.assertEqual({name: (root / name).read_bytes() for name in FILES}, originals)
                else:
                    quotes.build()
                    self.assertTrue(all((root / name).read_bytes() != originals[name] for name in FILES))
                    sample = json.loads((root / FILES[1]).read_bytes())["items"][key]
                    self.assertEqual(sample["sampledAt"], "2026-12-11T09:00:00Z")

    def test_all_three_old_files_survive_every_staging_failure(self):
        for file in FILES:
            with self.subTest(file=file):
                self.run_builder(file)

    def test_complete_quote_group_and_actual_sample_time(self):
        self.run_builder()

    def test_failed_third_install_preserves_all_quotes_and_independent_relic_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            prior = {"generated": "2026-12-10T12:00:00Z", "items": {}}
            old = (prior, quotes.summarize_quotes(prior), {"sample": "prime"})
            quotes.write_group(root, old)
            originals = {name: (root / name).read_bytes() for name in FILES}
            relics = root / "relics.json"
            relics.write_bytes(b'{"fixture":"new independently verified definition"}')
            after = {**prior, "generated": "2026-12-11T10:00:00Z"}
            replacement = (after, quotes.summarize_quotes(after), {"sample": "other"})
            replace = quotes.os.replace

            def isolated_failure(source, target):
                if Path(source).name == FILES[2]:
                    raise OSError("third quote file is unavailable")
                return replace(source, target)

            with patch.object(quotes.os, "replace", side_effect=isolated_failure):
                with self.assertRaisesRegex(OSError, "third quote"):
                    quotes.write_group(root, replacement)
            self.assertEqual({name: (root / name).read_bytes() for name in FILES}, originals)
            self.assertTrue(relics.read_bytes().endswith(b'definition"}'))
            self.assertFalse((root / quotes.QUOTE_PENDING).exists())

    def test_new_summary_cannot_accept_a_stale_classification_with_the_same_keys(self):
        categories = {"sample": "new-category"}
        full = {"generated": "2026-12-11T09:00:00Z", "items": {},
                "categoriesSha256": quotes.category_digest(categories),
                "observations": {"sample": {"state": "insufficient-orders", "observedAt": "2026-12-11T08:59:00Z"}}}
        summary = quotes.summarize_quotes(full)
        quotes.validate_quotes(full, summary, categories)
        with self.assertRaisesRegex(RuntimeError, "classification differs"):
            quotes.validate_quotes(full, summary, {"sample": "old-category"})

class IndependentQuoteTests(unittest.TestCase):
    def test_matching_summary_cannot_mask_bad_history(self):
        for fault in ('avg','count','duplicate','expired','future','valid'):
            times = ['2026-12-11T01:00:00Z','2026-12-11T02:00:00Z']
            if fault == 'expired':
                times[0] = '2026-12-08T03:00:00Z'
            if fault == 'future':
                times[1] = '2026-12-11T04:00:00Z'
            if fault == 'duplicate':
                times[0] = times[1]
            row = dict(history=[dict(time=t,price=v) for t,v in zip(times,[4,6])],
                       three_day_avg=99 if fault=='avg' else 5, recent_avg=6,
                       sample_count=0 if fault=='count' else 2)
            full = dict(generated='2026-12-11T03:00:00Z',items={'sample':row})
            args = full,quotes.summarize_quotes(full),{'sample':'part'}
            if fault=='valid':
                quotes.validate_quotes(*args)
            else:
                with self.assertRaises(RuntimeError):
                    quotes.validate_quotes(*args)
