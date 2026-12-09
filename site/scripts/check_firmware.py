#!/usr/bin/env python3
"""Validate the pinned XIAO browser-flashing bundle.

The .bin is not in git: release.json pins which release it comes from and
`make fetch` downloads it. So the pin itself is always checked, and the
image is checked whenever it is present -- which it always is before
`make image`, because that target depends on fetch.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "firmware" / "xiao-wildlife"


def main() -> int:
    manifest = json.loads((BUNDLE / "manifest.json").read_text(encoding="utf-8"))
    release = json.loads((BUNDLE / "release.json").read_text(encoding="utf-8"))
    problems: list[str] = []

    builds = manifest.get("builds", [])
    if len(builds) != 1:
        problems.append("manifest must contain exactly one build")
        builds = [{}]
    build = builds[0]
    if build.get("chipFamily") != "ESP32-S3":
        problems.append("manifest chipFamily must be ESP32-S3")
    if build.get("serialType") != "cdc":
        problems.append("manifest must select the XIAO native USB CDC path")
    parts = build.get("parts", [])
    if len(parts) != 1 or parts[0].get("offset") != 0:
        problems.append("manifest must flash one merged factory image at offset 0")
        parts = [{"path": ""}]
    if manifest.get("new_install_prompt_erase") is not False:
        problems.append("factory install must force a full erase before flashing")
    if manifest.get("version") != release.get("version"):
        problems.append("manifest and release versions differ")

    filename = parts[0].get("path", "")
    if filename != release.get("file") or not filename.startswith("xiao-wildlife-v"):
        problems.append("manifest does not reference the versioned release image")
    # The pin must be complete enough to fetch and verify the image.
    for field in ("version", "file", "bytes", "sha256"):
        if not release.get(field):
            problems.append(f"release.json is missing {field}")
    if not release.get("release_tag"):
        problems.append("release.json has no release_tag; run scripts/pin_firmware.py")

    digest = release.get("sha256", "")
    expected_sum = f"{digest}  {filename}\n"
    if (BUNDLE / "SHA256SUMS").read_text(encoding="utf-8") != expected_sum:
        problems.append("SHA256SUMS does not match the pinned sha256")

    # The image itself is optional here: it is fetched, not committed. When it
    # IS present it must match the pin exactly, byte for byte.
    image = BUNDLE / filename
    present = image.is_file()
    if present:
        data = image.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            problems.append("fetched image does not match the pinned sha256")
        if len(data) != release.get("bytes"):
            problems.append("fetched image size does not match release.json")
        if data[0] != 0xE9 or data[0x20000] != 0xE9:
            problems.append("merged image is missing its ESP32-S3 bootloader or app")
        if any(byte != 0xFF for byte in data[0xD000:0x13000]):
            problems.append("merged image writes into the NVS identity partition")

    vendor = ROOT / "assets" / "vendor" / "esp-web-tools-10.4.0"
    for required in ("install-button.js", "LICENSE"):
        if not (vendor / required).is_file():
            problems.append(f"missing vendored ESP Web Tools file: {required}")

    if problems:
        print("Firmware validation failed:")
        for problem in problems:
            print(f"  - {problem}")
        return 1
    where = "image present and verified" if present else "pin only; run `make fetch`"
    print(f"Validated XIAO firmware {manifest['version']} "
          f"({release['bytes']} bytes, sha256 {digest}) -- {where}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
