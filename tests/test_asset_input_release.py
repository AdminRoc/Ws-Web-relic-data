"""Exercise the normal relic builder against an offline fixed Assets release."""

import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_relic_db as builder


class FixedAssetInputTests(unittest.TestCase):
    sha = "a" * 40
    paths = {"wm-items": "data/item/wm-items.json", "drops-index": "data/item/drops-index.json"}

    def build(self, *, stale_market=False, raw_market_failed=False, wrong_path=False, wrong_ref=False,
              missing_manifest=False, wrong_identity=False, wrong_count=False):
        payloads = {
            "wm-items": json.dumps({"count": 1500, "items": [{"en": str(i), "slug": str(i)} for i in range(1500)]}).encode(),
            "drops-index": json.dumps({"count": 2001 if wrong_count else 2000,
                                       "items": {str(i): {"sources": []} for i in range(2000)}}).encode(),
        }
        descriptor = {
            "schema_version": 1,
            "source_repository": "Ws-Web",
            "assets_release_path": "data/item/item-release.json",
            "artifacts": {key: {
                "path": "data/item/another.json" if wrong_path and key == "wm-items" else self.paths[key],
                "bytes": len(value), "sha256": hashlib.sha256(value).hexdigest(),
            } for key, value in payloads.items()},
        }
        canonical = json.dumps(descriptor, sort_keys=True, separators=(",", ":")).encode()
        descriptor["release_id"] = "b" * 40 if wrong_identity else hashlib.sha256(canonical).hexdigest()[:40]
        manifest = json.dumps(descriptor).encode()
        seen = []

        def response(request, **kwargs):
            url = request.full_url
            endpoint = urlsplit(url).path.split("/")[-1]
            seen.append(url)
            if endpoint == "Relics.json":
                return io.BytesIO(b"[]")
            if urlsplit(url).netloc == "api.github.com":
                raise HTTPError(url, 403, "rate limit exceeded", hdrs=None, fp=None)
            if endpoint == "item-release.json":
                if missing_manifest:
                    raise TimeoutError("raw manifest unavailable")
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
            ref = "refs/heads/staging" if wrong_ref else "refs/heads/main"
            with (
                patch.multiple(builder, DATA_DIR=folder, LOCAL_RELIC_PATH=str(root / "absent.json")),
                patch.object(builder.urllib.request, "urlopen", side_effect=response),
                patch.object(builder, "read_manifest_from_git", return_value=manifest) as git_manifest,
                patch.object(subprocess, "check_output", return_value=f"{self.sha}\t{ref}\n") as resolve_ref,
            ):
                if stale_market or wrong_path or wrong_ref or wrong_identity or wrong_count:
                    with self.assertRaises(RuntimeError):
                        builder.build()
                    self.assertEqual(list(root.iterdir()), [])
                else:
                    builder.build()
                    self.assertTrue((root / "relics.json").is_file())
            if missing_manifest:
                git_manifest.assert_called_once_with(self.sha)
            else:
                git_manifest.assert_not_called()
            resolve_ref.assert_called_once_with(
                ["git", "ls-remote", "--exit-code", "https://github.com/AdminRoc/Ws-Web-assets.git", "refs/heads/main"],
                text=True, timeout=30,
            )
        return seen

    def test_one_assets_revision_binds_manifest_and_both_payloads(self):
        urls = self.build()
        self.assertFalse(any(urlsplit(url).netloc == "api.github.com" for url in urls))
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

    def test_transport_loss_uses_the_resolved_git_object_without_resolving_main_again(self):
        urls = self.build(missing_manifest=True)
        self.assertTrue(all(self.sha in url for url in urls if "Ws-Web-assets" in url))

    def test_wrong_release_identity_or_declared_count_stops_before_writing(self):
        urls = self.build(wrong_identity=True)
        self.assertFalse(any(url.endswith("/wm-items.json") for url in urls))
        self.build(wrong_count=True)

    def test_git_fallback_requires_the_exact_object_before_reading_manifest(self):
        with patch.object(subprocess, "check_output", side_effect=[b"", b"", b"", b"b" * 40]) as git:
            with self.assertRaisesRegex(RuntimeError, "resolved commit"):
                builder.read_manifest_from_git(self.sha)
            self.assertFalse(any("show" in call.args[0] for call in git.call_args_list))

    def test_rate_limit_and_permission_denial_do_not_trigger_another_github_read(self):
        for status in (403, 429, 509):
            with (patch.object(subprocess, "check_output", return_value=f"{self.sha}\trefs/heads/main\n"),
                  patch.object(builder, "fetch_bytes", side_effect=HTTPError("mock", status, "", {}, None)),
                  patch.object(builder, "read_manifest_from_git") as fallback, self.assertRaises(HTTPError)):
                builder.fetch_shared_assets()
            fallback.assert_not_called()

    def test_unexpected_manifest_path_stops_before_writing(self):
        self.build(wrong_path=True)

    def test_unexpected_remote_ref_stops_before_writing(self):
        urls = self.build(wrong_ref=True)
        self.assertFalse(any("Ws-Web-assets" in url for url in urls))
