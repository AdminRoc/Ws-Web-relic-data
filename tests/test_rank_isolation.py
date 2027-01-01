"""Offline /top order selection, failure retention and window regression."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_price_db as q


def sell(price, rank=3, **extra):
    return dict(type="sell", platinum=price, rank=rank, **extra)


GOOD = [sell(24), sell(5, 0), sell(20, 2)]
BAD = sell(1, 7)
NOW = "2027-01-02T01:00:00Z"
OLD = "2027-01-01T22:00:00Z"


class RankIsolation(unittest.TestCase):
    def batch(self, cases, fixed=3, old_time=OLD):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            names = {k: {"id": "id-" + k} for k in cases}
            market = [dict(slug=k, maxRank=3, **names[k]) for k in cases]
            ranks = root / "limits.json"
            ranks.write_text(json.dumps({v["id"]: fixed for v in names.values()}))
            (root / "item-names-zh.json").write_text(json.dumps(names))
            (root / "reward-items.json").write_text(json.dumps([dict(name=k, urlName=k) for k in cases]))
            previous = dict(generated=old_time, items={k: dict(name=k, recent_avg=10, three_day_avg=10,
                            sampledAt=old_time, history=[dict(price=10,time=old_time)]) for k in cases})
            q.write_group(root, (previous, q.summarize_quotes(previous), {k:"other" for k in cases}))
            calls = []

            def get(url):
                calls.append(url)
                if url == q.WM_ITEMS_URL:
                    return {"data":market}
                return {"data":{"sell":cases[url.split("/")[-2]]}}

            with patch.dict(q.os.environ, {"RELIC_RANK_CATALOG":str(ranks),
                                            "GITHUB_STEP_SUMMARY":str(root / "summary")}), patch.multiple(
                    q, DATA_DIR=folder, fetch_json=get, now_iso=lambda:NOW), patch.object(q.time,"sleep"), patch.object(
                    q, "is_expired", return_value=False):
                q.build()
            self.assertEqual(calls, [q.WM_ITEMS_URL] + [q.WM_API+"/v2/orders/item/"+k+"/top" for k in cases])
            prices, summary, _ = q.read_group(root)
            self.assertEqual(prices["observations"], summary["observations"])
            return prices

    def test_clean_and_filtered_quotes_have_identical_prices_and_times(self):
        data = self.batch({"dirty":[BAD]+GOOD, "clean":GOOD, "short":[BAD]+GOOD[:2], "empty":[]})
        clean, dirty = (data["items"][k] for k in ("clean","dirty"))
        self.assertEqual(dirty["history"],clean["history"])
        self.assertEqual(dirty["history"],[dict(price=10,time=OLD),dict(price=22,time=NOW)])
        self.assertEqual((dirty["three_day_avg"],dirty["sample_count"]),(16,2))
        self.assertEqual(data["observations"]["dirty"]["rankExcluded"],1)
        self.assertNotIn("rankExcluded",data["observations"]["clean"])
        for slug in ("short","empty"):
            item = data["items"][slug]
            self.assertEqual(item["sampleState"],"insufficient-orders")
            self.assertEqual((item["sampledAt"],item["sample_count"],item["three_day_avg"]),(OLD,1,10))

    def test_cutoff_does_not_extend_old_quotes_after_isolation(self):
        cases = {"short": [BAD]+GOOD[:2], "dirty": [BAD]+GOOD}
        exact = self.batch(cases, old_time="2026-12-30T01:00:00Z")
        self.assertNotIn("short", exact["items"])
        self.assertEqual(exact["items"]["dirty"]["three_day_avg"], 22)
        inside = self.batch(cases, old_time="2026-12-30T01:00:01Z")
        self.assertEqual(inside["items"]["short"]["sampledAt"], "2026-12-30T01:00:01Z")
        self.assertEqual(inside["items"]["dirty"]["three_day_avg"], 16)

    def test_all_bad_and_late_identity_conflict_do_not_hide_unaffected_observation(self):
        data = self.batch({"allbad":[BAD], "mixed":[BAD]+GOOD+[sell(8,itemId="other")], "ok":GOOD})
        self.assertEqual(data["items"]["ok"]["recent_avg"],22)
        for key in ("allbad","mixed"):
            self.assertEqual(data["observations"][key]["state"],"error")
            self.assertEqual(data["items"][key]["sampleState"],"error-retained")
            self.assertEqual(data["items"][key]["sampledAt"],OLD)

    def test_widespread_outliers_withhold_only_affected_samples(self):
        data = self.batch({"ok":GOOD, "short":[BAD]+GOOD[:2], **{k:[BAD]+GOOD for k in "abc"}})
        self.assertEqual(data["items"]["ok"]["sample_count"],2)
        for key in ("a","b","c","short"):
            self.assertEqual(data["observations"][key]["state"],"error")
            self.assertEqual(data["items"][key]["history"],[dict(price=10,time=OLD)])

    def test_malformed_rank_identity_and_uncertain_limit_fail_closed(self):
        market = dict(id="x",maxRank=3)
        for bad in [sell(4,rank=k) for k in (None,True,-1,"3",3.1)] + [
                sell(3,mod_rank=5),sell(1,visible=False),sell(0),sell(2,itemId="other"),dict(sell(4),type="buy")]:
            with self.assertRaises(ValueError):
                q.clean_top_sells(GOOD+[BAD,bad],market,"x",{"x":3})
        for uid, fixed in [("x",{}),("x",{"x":2}),("other",{"x":3}),("x",{"x":True})]:
            with self.assertRaises(ValueError):
                q.clean_top_sells([BAD]+GOOD,market,uid,fixed)
        with self.assertRaises(ValueError):
            q.clean_top_sells([BAD]+GOOD,{"id":"x"},"x",{"x":None})
        with self.assertRaises(RuntimeError):
            self.batch({"sample":GOOD}, fixed=2)

    def test_unranked_and_ranked_selection_preserve_original_price_algorithm(self):
        offers = [dict(platinum=v) for v in [12, 13, 27, 2, 200]]
        for limit in (None, 3):
            rows = offers if not limit else [dict(order, rank=i%4) for i,order in enumerate(offers)]
            clean, removed = q.clean_top_sells(rows, dict(id="id",maxRank=limit), "id", {"id":limit})
            self.assertEqual((clean, removed), (rows, 0))
            self.assertEqual(q.compute_price_snapshot(clean), 12.5)
        with self.assertRaisesRegex(q.OrderConflict, "predominant_rank_conflict"):
            q.clean_top_sells([BAD, BAD, GOOD[0]], dict(id="x",maxRank=3), "x", {"x":3})

    def test_duplicates_and_false_isolation_metadata_are_rejected(self):
        for dup in [dict(id="y",slug="a"),dict(id="x",slug="b")]:
            with patch.object(q,"fetch_json",return_value={"data":[dict(id="x",slug="a"),dup]}):
                with self.assertRaises(RuntimeError):
                    q.build_wm_classifier()
        cats = {"a":"other"}
        for val in (0,True,-1,"2",2.5):
            doc = dict(items={},generated=NOW,categoriesSha256=q.category_digest(cats),
                       observations={"a":dict(state="insufficient-orders",observedAt=NOW,rankExcluded=val)})
            with self.assertRaises(RuntimeError):
                q.validate_quotes(doc,q.summarize_quotes(doc),cats)
