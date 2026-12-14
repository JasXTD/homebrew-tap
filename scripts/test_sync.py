"""Network-free regression tests for the tap release checks."""
import hashlib
import importlib.util
from io import BytesIO
import json
import os
from pathlib import Path
import plistlib
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

spec = importlib.util.spec_from_file_location("sync", Path(__file__).with_name("sync.py"))
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)

OWNER_RUN = dict(GITHUB_REPOSITORY=sync.TAP, GITHUB_REPOSITORY_ID=str(sync.TAP_ID),
                 GITHUB_ACTOR_ID=str(sync.OWNER_ID), GITHUB_EVENT_NAME="workflow_dispatch",
                 GITHUB_REF="refs/heads/main")


def sample(version="3.23.0", suffix="-preview"):
    def asset(name, digest):
        return dict(name=name, state="uploaded", size=100, uploader=dict(id=sync.OWNER_ID),
                    digest="sha256:" + digest, browser_download_url=(
                        f"https://github.com/{sync.APP}/releases/download/v{version}/{name}"))
    assets = [asset(f"DownloadEngine-{version}-macos-{arch}{suffix}.zip", char * 64)
              for arch, char in zip(sync.ARCHES, "ab")]
    assets.append(asset("SHA256SUMS-" + version, "c" * 64))
    return dict(id=123, tag_name="v" + version, author=dict(id=sync.OWNER_ID), published_at="present",
                prerelease=False, draft=False, assets=assets)


def bundle(extra=None, version="3.23.0"):
    data = BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        root = "Download Engine.app/Contents/"
        z.writestr(root + "Info.plist", plistlib.dumps(dict(
            CFBundleIdentifier="com.xetro.downloadengine", CFBundleExecutable="de",
            CFBundleShortVersionString=version, CFBundleVersion=version)))
        for path in ("MacOS/de", "MacOS/de-cli", "MacOS/de-host", "MacOS/de-torrent",
                     "Resources/tools/ffmpeg/ffmpeg", "Resources/tools/ffmpeg/lame"):
            file = zipfile.ZipInfo(root + path)
            file.external_attr = 0o100755 << 16
            z.writestr(file, bytes.fromhex("cffaedfe0c000001"))
        if extra:
            z.writestr(extra, b"data")
    return data


class ReleaseTests(unittest.TestCase):
    def test_dispatch_pins_the_published_release(self):
        release = sample()
        sums = sync.release_plan(release)[3]
        sha = "d" * 40
        pins = dict(release_tag="v3.23.0", release_id="123", commit_sha=sha, manifest_sha256="c" * 64)
        for valid in (pins, {}, dict.fromkeys(pins, "")):
            sync.check_dispatch(valid, release, sha, sums)
        for invalid in [None, {"ref": "other"}, {"release_tag": "v3.23.0"},
                        *(pins | {key: "changed"} for key in pins)]:
            with self.subTest(inputs=invalid), self.assertRaises(ValueError):
                sync.check_dispatch(invalid, release, sha, sums)

    def test_channels(self):
        for suffix in ("", "-preview"):
            v, channel, macs, _ = sync.release_plan(sample(suffix=suffix))
            cask = sync.render(v, channel, macs).decode()
            self.assertIn('arch arm: "arm64", intel: "x64"', cask)
            self.assertIn('app "Download Engine.app"', cask)
            self.assertIn('macos-#{arch}' + suffix + '.zip', cask)
            self.assertEqual("notarized" in cask, bool(suffix))

    def test_invalid_releases(self):
        for change in (dict(tag_name='v1.2.3";exit'), dict(tag_name="v1.2.3-rc.1"),
                       dict(tag_name="v03.23.0"), dict(draft=True), dict(prerelease=True),
                       dict(published_at=None), dict(author=dict(id=0))):
            with self.subTest(change=change), self.assertRaises(ValueError):
                sync.release_plan(sample() | change)

    def test_asset_provenance(self):
        for change in (dict(browser_download_url="https://example.org/file.zip"),
                       dict(state="pending"), dict(uploader=dict(id=0)), dict(size=0),
                       dict(size=sync.MAX_ZIP + 1), dict(digest=None),
                       dict(digest="sha256:" + "x" * 64), dict(digest="sha256:" + "b" * 64)):
            release = sample()
            release["assets"][0].update(change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                sync.release_plan(release)

    def test_incomplete_ambiguous_or_mixed_release(self):
        arm, intel, sums = sample()["assets"]
        signed = sample(suffix="")["assets"][1]
        for assets in ([arm, sums], [intel, arm], [arm, intel, sums, arm],
                       [arm, signed, sums], [arm, intel, signed, sums]):
            with self.assertRaises(ValueError):
                sync.release_plan(sample() | {"assets": assets})

    def test_checksum_manifest(self):
        _, _, macs, _ = sync.release_plan(sample())
        data = "".join(a["digest"][7:] + "  " + a["name"] + "\n" for a in macs).encode()
        sync.check_manifest(data, macs)
        for bad in (b"", data + data, data[1:], b"f" + data[1:], data + b"extra"):
            with self.assertRaises(ValueError):
                sync.check_manifest(bad, macs)

    def test_bundle(self):
        sync.check_zip(bundle(), "arm64", "3.23.0")
        link = zipfile.ZipInfo("Download Engine.app/link")
        link.external_attr = 0o120777 << 16
        for data, arch in [(bundle(), "x64"), (bundle(version="0.0.0"), "arm64"),
                           (bundle(link), "arm64"), (bundle("../bad"), "arm64"),
                           (bundle("Download Engine.app/../escape"), "arm64")]:
            with self.assertRaises(ValueError):
                sync.check_zip(data, arch, "3.23.0")

    def test_pinning_and_version_order(self):
        v, channel, macs, sums = sync.release_plan(sample())
        candidate = sync.render(v, channel, macs)
        self.assertFalse(sync.changed(candidate, v, candidate, sums))
        self.assertTrue(sync.changed(candidate, "3.100.0", b"new", sums))
        for old, new in [(candidate, "3.22.9"), (candidate, v), (None, v)]:
            with self.assertRaises(ValueError):
                sync.changed(old, new, b"other", sums)

    def test_refuses_untrusted_context_before_network(self):
        for invalid in (dict(GITHUB_REPOSITORY="fork/homebrew-tap"), dict(GITHUB_ACTOR_ID="1"),
                        dict(GITHUB_REPOSITORY_ID="1"), dict(GITHUB_REF="refs/heads/other"),
                        dict(GITHUB_EVENT_NAME="schedule"), dict(GITHUB_EVENT_NAME="pull_request")):
            with self.subTest(invalid=invalid), patch.dict(os.environ, OWNER_RUN | invalid), \
                 patch.object(sys, "argv", ["sync"]), patch.object(sync, "api") as api:
                with self.assertRaises(ValueError):
                    sync.main()
                api.assert_not_called()

    def test_unmerged_tag(self):
        for status in ("behind", "diverged"):
            with patch.object(sync, "api", side_effect=[
                    {"object": {"type": "commit", "sha": "a" * 40}}, {"status": status}]):
                with self.assertRaises(ValueError):
                    sync.check_tag("v3.23.0")

    def test_publisher_rechecks_digest_and_only_updates_cask(self):
        old = sync.render(*sync.release_plan(sample())[:3])
        new = sample("3.24.0", "")
        candidate = sync.render(*sync.release_plan(new)[:3])
        expected = hashlib.sha256(candidate).hexdigest()
        sha = "d" * 40
        repo = dict(id=sync.APP_ID, owner=dict(id=sync.OWNER_ID), full_name=sync.APP, default_branch="main")
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, OWNER_RUN, GITHUB_SHA=sha):
            event = Path(tmp) / "event.json"
            os.environ["GITHUB_EVENT_PATH"] = str(event)
            path = Path(tmp) / "cask.rb"
            path.write_bytes(old)
            for digest, head, tag in [(expected, sha, "v3.24.0"), ("0" * 64, sha, "v3.24.0"),
                                      (expected, "1" * 40, "v3.24.0"), (expected, sha, "v3.23.0")]:
                pins = dict(release_tag=tag, release_id="123", commit_sha=sha, manifest_sha256="c" * 64)
                event.write_text(json.dumps({"inputs": pins}), encoding="utf-8")
                responses = [repo, new, {"object": {"type": "commit", "sha": sha}},
                             {"status": "identical", "merge_base_commit": {"sha": sha}},
                             {"object": {"sha": head}}, {"commit": {"sha": "updated"}}]
                with patch.object(sync, "api", side_effect=responses) as api, \
                     patch.object(sync, "Path", return_value=path), \
                     patch.object(sys, "argv", ["sync", "--publish", digest]):
                    if digest == expected and head == sha and tag == new["tag_name"]:
                        with patch("builtins.print"):
                            sync.main()
                        where, payload = api.call_args.args
                        self.assertEqual(where, "JasXTD/homebrew-tap/contents/Casks/download-engine.rb")
                        self.assertEqual(payload["branch"], "main")
                        self.assertEqual(sync.base64.b64decode(payload["content"]), candidate)
                        self.assertEqual(payload["sha"], hashlib.sha1(b"blob %d\0" % len(old) + old).hexdigest())
                    else:
                        with self.assertRaises(ValueError):
                            sync.main()
                        self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))


if __name__ == "__main__":
    unittest.main(verbosity=2)
