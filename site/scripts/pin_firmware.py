#!/usr/bin/env python3
"""Pin a firmware release into this site, without committing the binary.

    scripts/pin_firmware.py xiaocam1-v20260922-000000

Reads the GitHub release in the firmware repo, and rewrites
firmware/<artifact>/{release.json,manifest.json,SHA256SUMS} from its assets.
The .bin itself is NOT stored here: `make fetch` downloads it next to them at
build time and checks it against the sha recorded in release.json.

Why the binary stays out of git (docs/REPO_PLAN.md in the firmware repo, §3):
it was previously copied by hand into this repo and committed, which put a
2.3 MB blob in the history on every firmware release and made it possible for
the site to serve a build that no longer matched any tag.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIRMWARE_REPO = "owlmoshpit/dusty-cam"


def gh(*args: str) -> str:
    out = subprocess.run(["gh", *args], capture_output=True, text=True)
    if out.returncode:
        sys.exit("gh %s failed: %s" % (" ".join(args), out.stderr.strip()))
    return out.stdout


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("tag", help="release tag in %s, e.g. xiaocam1-v20260101-120000" % FIRMWARE_REPO)
    ap.add_argument("--repo", default=FIRMWARE_REPO)
    ap.add_argument("--artifact", default="xiao-wildlife",
                    help="directory under firmware/ to pin into")
    args = ap.parse_args()

    dest = ROOT / "firmware" / args.artifact
    if not dest.is_dir():
        sys.exit("no such bundle directory: %s" % dest)

    rel = json.loads(gh("release", "view", args.tag, "--repo", args.repo,
                        "--json", "tagName,assets"))
    names = {a["name"] for a in rel["assets"]}
    for want in ("release.json", "manifest.json", "SHA256SUMS"):
        if want not in names:
            sys.exit("release %s has no %s asset" % (args.tag, want))

    tmp = dest / ".pin"
    tmp.mkdir(exist_ok=True)
    gh("release", "download", args.tag, "--repo", args.repo, "--dir", str(tmp),
       "--pattern", "release.json", "--pattern", "manifest.json",
       "--pattern", "SHA256SUMS", "--clobber")

    release = json.loads((tmp / "release.json").read_text())
    # What `make fetch` needs to get the image, and what check_firmware.py
    # verifies it against.
    release["release_tag"] = rel["tagName"]
    release["release_repo"] = args.repo
    (dest / "release.json").write_text(json.dumps(release, indent=2) + "\n")
    for name in ("manifest.json", "SHA256SUMS"):
        (dest / name).write_text((tmp / name).read_text())
    for f in tmp.iterdir():
        f.unlink()
    tmp.rmdir()

    print("pinned %s -> %s (%s, %s bytes, sha256 %s)"
          % (rel["tagName"], args.artifact, release["version"],
             release["bytes"], release["sha256"][:16] + "..."))
    print("run `make fetch` to download the image next to it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
