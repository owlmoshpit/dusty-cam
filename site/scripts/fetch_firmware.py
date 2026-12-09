#!/usr/bin/env python3
"""Download the pinned firmware image and verify it against the pin.

    scripts/fetch_firmware.py [--artifact xiao-wildlife]

The image is not in git (see pin_firmware.py). This puts it next to the pin so
`docker build` can COPY it. It is fetched with `gh`, not curl, because the
firmware repo is private -- an unauthenticated URL 404s, and baking a token
into the image build would be worse than fetching outside it.

Exits non-zero if the downloaded bytes do not match the sha256 in release.json,
so a mismatched image can never reach the flasher.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--artifact", default="xiao-wildlife")
    args = ap.parse_args()

    dest = ROOT / "firmware" / args.artifact
    release = json.loads((dest / "release.json").read_text())
    name, want = release["file"], release["sha256"]
    target = dest / name

    if target.is_file():
        have = hashlib.sha256(target.read_bytes()).hexdigest()
        if have == want:
            print("%s already present and matches the pin" % name)
            return 0
        print("%s does not match the pin; refetching" % name)
        target.unlink()

    tag, repo = release.get("release_tag"), release.get("release_repo")
    if not tag:
        sys.exit("release.json has no release_tag; run scripts/pin_firmware.py first")

    out = subprocess.run(["gh", "release", "download", tag, "--repo", repo,
                          "--dir", str(dest), "--pattern", name, "--clobber"],
                         capture_output=True, text=True)
    if out.returncode:
        sys.exit("download failed: %s" % out.stderr.strip())

    have = hashlib.sha256(target.read_bytes()).hexdigest()
    if have != want:
        target.unlink()
        sys.exit("sha256 mismatch for %s\n  pinned:     %s\n  downloaded: %s"
                 % (name, want, have))

    print("fetched %s (%d bytes, sha256 verified)" % (name, target.stat().st_size))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
