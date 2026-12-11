"""Exercise the normal relic builder against an offline fixed Assets release."""

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_relic_db as builder


class FixedAssetInputTests(unittest.TestCase):
    sha = "a" * 40
    paths = {"wm-items": "data/item/wm-items.json", "drops-index": "data/item/drops-index.json"}

    def build(self, *, stale_market=False, raw_market_failed=False, wrong_path=False):
        payloads = {
            "wm-items": json.dumps({"items": [{"en": str(i), "slug": str(i)} for i in range(1500)]}).encode(),
            "drops-index": json.dumps({"items": {str(i): {"sources": []} for i in range(2000)}}).encode(),
        }
        manifest = json.dumps({
            "schema_version": 1,
            "source_repository": "Ws-Web",
            "assets_release_path": "data/item/item-release.json",
            "release_id": "b" * 40,
            "artifacts": {key: {
                "path": "data/item/another.json" if wrong_path and key == "wm-items" else self.paths[key],
                "bytes": len(value), "sha256": hashlib.sha256(value).hexdigest(),
            } for key, value in payloads.items()},
        }).encode()
        seen = []

        def response(request, **kwargs):
            url = request.full_url
            endpoint = urlsplit(url).path.split("/")[-1]
            seen.append(url)
            if endpoint == "Relics.json":
                return io.BytesIO(b"[]")
            if urlsplit(url).netloc == "api.github.com":
                return io.BytesIO(json.dumps({"sha": self.sha, "object": {"sha": self.sha}}).encode())
            if endpoint == "item-release.json":
                return io.BytesIO(manifest)
            for key, relative in self.paths.items():
                if endpoint == relative.split("/")[-1]:
                    if key == "wm-items":
                        if stale_market or (raw_market_failed and "raw.githubusercontent.com" in url):
                            # Semantically equal JSON deliberately differs from the release bytes.
                            return io.BytesIO(payloads[key] + b" ")
                    return io.BytesIO(payloads[key])
            raise AssertionError(f"Unexpected fixture request {url}")

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            with (
                patch.multiple(builder, DATA_DIR=folder, LOCAL_RELIC_PATH=str(root / "absent.json")),
                patch.object(builder.urllib.request, "urlopen", side_effect=response),
            ):
                if stale_market or wrong_path:
                    with self.assertRaises(RuntimeError):
                        builder.build()
                    self.assertEqual(list(root.iterdir()), [])
                else:
                    builder.build()
                    self.assertTrue((root / "relics.json").is_file())
        return seen

    def test_one_assets_revision_binds_manifest_and_both_payloads(self):
        urls = self.build()
        self.assertEqual(sum(urlsplit(url).netloc == "api.github.com" for url in urls), 1)
        assets = [url for url in urls if "Ws-Web-assets" in url and "/data/item/" in url]
        self.assertEqual(len(assets), 3)
        self.assertTrue(all(self.sha in url for url in assets))

    def test_valid_but_stale_market_bytes_fail_before_writing(self):
        self.build(stale_market=True)

    def test_mismatch_may_retry_only_on_the_same_commit(self):
        urls = self.build(raw_market_failed=True)
        catalog = [url for url in urls if url.endswith("/wm-items.json")]
        self.assertEqual(len(catalog), 2)
        self.assertTrue(all(self.sha in url for url in catalog))

    def test_unexpected_manifest_path_stops_before_writing(self):
        self.build(wrong_path=True)
