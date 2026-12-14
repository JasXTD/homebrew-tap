"""Validate a Download Engine release, then update only its Homebrew cask."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import tempfile
from urllib.parse import urlsplit
import zipfile

APP = "JasXTD/Download-Engine"
TAP = "JasXTD/homebrew-tap"
OWNER_ID = 268453345
APP_ID = 1434735919
TAP_ID = 1496608747
PATH = "Casks/download-engine.rb"
ARCHES = ("arm64", "x64")
VERSION = r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){2}"
DIGEST = r"[a-f0-9]{64}"
MAX_ZIP = 256 * 1024 * 1024
# Only the initially reviewed release may create a missing cask.
BOOTSTRAP = ("3.23.0", "08393b42236dca9465aa70f9a72188374d131d20f04374815c9c958414d19221")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def api(path, body=None):
    """Send the job token only to GitHub's API. Never follow API redirects."""
    conn = http.client.HTTPSConnection("api.github.com", timeout=30)
    headers = {"Authorization": "Bearer " + os.environ["GH_TOKEN"],
               "Accept": "application/vnd.github+json", "User-Agent": "Download-Engine-Tap",
               "X-GitHub-Api-Version": "2022-11-28"}
    try:
        if body is not None:
            require(path == f"{TAP}/contents/{PATH}", "Unexpected write target")
            headers["Content-Type"] = "application/json"
        conn.request("GET" if body is None else "PUT", "/repos/" + path,
                     None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        require(response.status in (200, 201), f"GitHub API error {response.status} at {path}")
        data = response.read(4_194_305)
        require(len(data) <= 4_194_304, "Oversized API response")
        return json.loads(data)
    finally:
        conn.close()


def check_tag(tag):
    obj = api(f"{APP}/git/ref/tags/{tag}")["object"]
    if obj["type"] == "tag":
        require(re.fullmatch("[0-9a-f]{40}", obj["sha"]), "Invalid annotated tag")
        obj = api(f"{APP}/git/tags/{obj['sha']}")["object"]
    sha = obj["sha"]
    require(obj["type"] == "commit" and re.fullmatch("[0-9a-f]{40}", sha), "Invalid tag target")
    comparison = api(f"{APP}/compare/{sha}...main?per_page=1")
    require(comparison["status"] in ("ahead", "identical") and
            comparison["merge_base_commit"]["sha"] == sha, "Release is outside main")
    return sha


def check_dispatch(inputs, release, sha, sums):
    # The owner's manual Run workflow button may leave all fields empty.
    # A release command must pin everything, in both the verifier and the writer.
    expected = {"release_tag": release["tag_name"], "release_id": str(release["id"]),
                "commit_sha": sha, "manifest_sha256": sums["digest"][7:]}
    require(isinstance(inputs, dict) and inputs.keys() <= expected.keys() and
            (all(value == "" for value in inputs.values()) or inputs == expected),
            "Dispatch does not match the latest published release")


def release_plan(release):
    tag = release["tag_name"]
    require(re.fullmatch("v" + VERSION, tag) and release["draft"] is False and
            release["prerelease"] is False and release["published_at"] and
            release["author"]["id"] == OWNER_ID, "Expected a published owner release vX.Y.Z")
    version = tag[1:]
    files = {asset["name"]: asset for asset in release["assets"]}
    require(len(files) == len(release["assets"]), "Duplicate release asset")
    prefix = f"DownloadEngine-{version}-macos-"
    names = {name for name in files if name.lower().endswith(".zip") and "-macos-" in name.lower()}
    for suffix in ("", "-preview"):
        if names == {prefix + arch + suffix + ".zip" for arch in ARCHES}:
            break
    else:
        raise ValueError("Expected exactly one matching pair of Mac ZIPs")
    selected = [files[prefix + arch + suffix + ".zip"] for arch in ARCHES]
    sums = files.get("SHA256SUMS-" + version)
    require(sums and 0 < sums["size"] <= 65536, "Missing or oversized checksum manifest")
    for asset in [*selected, sums]:
        url = f"https://github.com/{APP}/releases/download/{tag}/{asset['name']}"
        require(asset["browser_download_url"] == url and asset["state"] == "uploaded"
                and asset["uploader"]["id"] == OWNER_ID and 0 < asset["size"] <= MAX_ZIP
                and re.fullmatch("sha256:" + DIGEST, asset["digest"] or ""),
                "Expected complete GitHub assets uploaded by the owner with SHA-256 digests")
    require(selected[0]["digest"] != selected[1]["digest"], "Repeated Mac artifact")
    return version, suffix, selected, sums


def download(asset, output):
    # Only fetch exact release paths checked in release_plan, without credentials.
    url = urlsplit(asset["browser_download_url"])
    for hop in range(2):
        host = "github.com" if hop == 0 else "release-assets.githubusercontent.com"
        require(url.scheme == "https" and url.netloc == host and not url.fragment,
                "Unexpected release download host")
        conn = http.client.HTTPSConnection(host, timeout=60)
        try:
            conn.request("GET", url.path + (("?" + url.query) if url.query else ""),
                         headers={"User-Agent": "Download-Engine-Tap"})
            response = conn.getresponse()
            if hop == 0 and response.status in (301, 302, 303, 307, 308):
                url = urlsplit(response.getheader("Location"))
                continue
            require(response.status == 200, f"Asset download HTTP {response.status}")
            size = 0
            digest = hashlib.sha256()
            while chunk := response.read(1024 * 256):
                size += len(chunk)
                require(size <= asset["size"], "Asset larger than expected")
                digest.update(chunk)
                output.write(chunk)
            require(size == asset["size"] and "sha256:" + digest.hexdigest() == asset["digest"],
                    "Downloaded bytes do not match the GitHub digest")
            output.seek(0)
            return
        finally:
            conn.close()


def check_manifest(data, macs):
    sums = {}
    for line in data.decode("ascii").splitlines():
        match = re.fullmatch(f"({DIGEST})  ([A-Za-z0-9][A-Za-z0-9._-]*)", line)
        require(match and match[2] not in sums, "Invalid or duplicate checksum line")
        sums[match[2]] = "sha256:" + match[1]
    for asset in macs:
        require(sums.get(asset["name"]) == asset["digest"], "Published checksums do not match")


def check_zip(stream, arch, version):
    root = "Download Engine.app/Contents/"
    cpu = {"arm64": "cffaedfe0c000001", "x64": "cffaedfe07000001"}[arch]
    with zipfile.ZipFile(stream) as archive:
        entries = archive.infolist()
        require(len(entries) <= 12000 and sum(f.file_size for f in entries) <= 512 * 1024**2,
                "Unexpected archive size")
        seen = set()
        for item in entries:
            path = item.filename.rstrip("/")
            require((path == "Download Engine.app" or path.startswith("Download Engine.app/"))
                    and "\\" not in path and not {"", ".", ".."}.intersection(path.split("/"))
                    and not stat.S_ISLNK(item.external_attr >> 16) and path.casefold() not in seen,
                    "Unexpected bundle path, link or duplicate")
            seen.add(path.casefold())
        plist = archive.getinfo(root + "Info.plist")
        require(plist.file_size <= 65536, "Oversized Info.plist")
        info = plistlib.loads(archive.read(plist))
        require(info["CFBundleIdentifier"] == "com.xetro.downloadengine" and
                info["CFBundleExecutable"] == "de" and
                info["CFBundleShortVersionString"] == info["CFBundleVersion"] == version,
                "Wrong app identity or version")
        binaries = ["MacOS/" + name for name in ("de", "de-cli", "de-host", "de-torrent")]
        binaries.extend("Resources/tools/ffmpeg/" + name for name in ("ffmpeg", "lame"))
        for binary in binaries:
            entry = archive.getinfo(root + binary)
            with archive.open(entry) as handle:
                require(entry.external_attr >> 16 & 0o111 and handle.read(8).hex() == cpu,
                        "Wrong executable permissions or architecture for " + binary)


def render(version, suffix, macs):
    arm, intel = [a["digest"].removeprefix("sha256:") for a in macs]
    require(re.fullmatch(VERSION, version) and suffix in ("", "-preview") and
            all(re.fullmatch(DIGEST, value) for value in (arm, intel)), "Unsafe cask fields")
    notice = """
  caveats <<~EOS
    This preview is ad-hoc signed and has not been notarized by Apple.
    macOS may prevent it from opening.
  EOS
""" if suffix else ""
    return f'''cask "download-engine" do
  arch arm: "arm64", intel: "x64"

  version "{version}"
  sha256 arm:   "{arm}",
         intel: "{intel}"

  url "https://github.com/JasXTD/Download-Engine/releases/download/v#{{version}}/DownloadEngine-#{{version}}-macos-#{{arch}}{suffix}.zip",
      verified: "github.com/JasXTD/Download-Engine/"
  name "Download Engine"
  desc "Download manager for files, videos and torrents"
  homepage "https://jasxtd.github.io/Download-Engine/"

  depends_on macos: ">= :big_sur"

  app "Download Engine.app"
{notice}end
'''.encode()


def changed(current, version, candidate, sums):
    if current is None:
        require((version, sums["digest"][7:]) == BOOTSTRAP, "Unapproved initial cask")
        return True
    previous = re.search(r'^  version "(' + VERSION + r')"$', current.decode(), re.MULTILINE)
    require(previous, "Invalid current version")
    if previous[1] == version:
        require(candidate == current, "Existing version changed. Review manually.")
        return False
    require(tuple(map(int, version.split("."))) > tuple(map(int, previous[1].split("."))),
            "Refusing to downgrade")
    return True


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--publish", metavar="VERIFIED_SHA256")
    args = parser.parse_args()
    env = os.environ
    require(env["GITHUB_REPOSITORY"] == TAP and env["GITHUB_REPOSITORY_ID"] == str(TAP_ID)
            and env["GITHUB_REF"] == "refs/heads/main"
            and env["GITHUB_EVENT_NAME"] in ("schedule", "workflow_dispatch")
            and env["GITHUB_ACTOR_ID"] == str(OWNER_ID), "Unexpected workflow context")
    upstream = api(APP)
    require(upstream["id"] == APP_ID and upstream["owner"]["id"] == OWNER_ID
            and upstream["full_name"] == APP and upstream["default_branch"] == "main",
            "Source repository changed")
    release = api(APP + "/releases/latest")
    version, suffix, macs, sums = release_plan(release)
    candidate = render(version, suffix, macs)
    path = Path(PATH)
    original = path.read_bytes() if path.exists() else None
    update = changed(original, version, candidate, sums)
    if not update and env["GITHUB_EVENT_NAME"] == "schedule":
        print("Already current at", version)
        return
    sha = check_tag(release["tag_name"])
    if env["GITHUB_EVENT_NAME"] == "workflow_dispatch":
        with open(env["GITHUB_EVENT_PATH"], encoding="utf-8") as event:
            check_dispatch(json.load(event).get("inputs", {}), release, sha, sums)
    digest = hashlib.sha256(candidate).hexdigest()
    if args.publish is None:
        with tempfile.TemporaryFile() as stream:
            download(sums, stream)
            check_manifest(stream.read(), macs)
        for arch, asset in zip(ARCHES, macs):
            with tempfile.TemporaryFile() as stream:
                download(asset, stream)
                check_zip(stream, arch, version)
            print("Verified", asset["name"], asset["digest"])
        with open(env["GITHUB_OUTPUT"], "a", encoding="ascii") as outputs:
            print("version=" + version, file=outputs)
            if update:
                print("candidate=" + digest, file=outputs)
        if not update:
            print("Already current at", version)
        return

    # The writer independently renders from typed metadata. No release file is
    # opened here, and only a digest crosses the job boundary.
    require(update and args.publish == digest, "Release changed after verification")
    require(api(TAP + "/git/ref/heads/main")["object"]["sha"] == env["GITHUB_SHA"],
            "Tap changed after verification")
    payload = {"message": "Update Download Engine to " + version, "branch": "main",
               "content": base64.b64encode(candidate).decode("ascii")}
    if original is not None:
        payload["sha"] = hashlib.sha1(b"blob %d\0" % len(original) + original).hexdigest()
    result = api(TAP + "/contents/" + PATH, payload)
    print("Published", version, result["commit"]["sha"])


if __name__ == "__main__":
    main()
