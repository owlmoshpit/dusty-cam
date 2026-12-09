#!/usr/bin/env python3
"""Package a verified ESP-IDF camera build for ESP Web Tools.

Everything camera-specific -- the public artifact name, the label and chip
the flasher shows, and the expected flash map -- comes from the camera's
`camera.toml [release]` table, so a second browser-flashable camera needs a
manifest entry rather than an edit here.

    tools/release/package_esp_web.py --camera cameras/xiaocam1 \\
        --merged <merged.bin> --output-dir <dir>
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import tomllib
from pathlib import Path


EMPTY_IDENTITY_KEYS = (
    "CONFIG_DUSTY_DEVICE",
    "CONFIG_DUSTY_WIFI_SSID",
    "CONFIG_DUSTY_WIFI_PASS",
    "CONFIG_DUSTY_SERVER_HOST",
    "CONFIG_DUSTY_BLOB_TOKEN",
    "CONFIG_DUSTY_BLE_KEY",
)

def load_release(camera_dir: Path):
    """(id, [release] table), with the checks this script depends on."""
    m = tomllib.loads((camera_dir / "camera.toml").read_text(encoding="utf-8"))
    rel = m.get("release")
    if not rel:
        raise ValueError(f"{camera_dir}/camera.toml has no [release] table")
    if rel.get("flasher") != "esp-web-tools":
        raise ValueError(
            f"{m['id']} is flasher={rel.get('flasher')!r}; this packager only "
            "builds ESP Web Tools images")
    if not rel.get("flash"):
        raise ValueError(f"{m['id']} [release.flash] is empty")
    return m["id"], rel
VERSION_RE = re.compile(r"^v[0-9]{8}-[0-9]{6}$")


def sdkconfig_values(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


def require_blank_identity(path: Path) -> None:
    if not path.is_file():
        raise ValueError(f"missing generated config: {path}")
    values = sdkconfig_values(path)
    for key in EMPTY_IDENTITY_KEYS:
        if values.get(key) != '""':
            raise ValueError(f"{path}: {key} must be empty for a public fleet image")


def package(camera_dir: Path, merged: Path, output_dir: Path) -> dict[str, object]:
    camera_dir = camera_dir.resolve()
    dev_id, rel = load_release(camera_dir)
    expected_flash = dict(rel["flash"])
    app_dir = (camera_dir / "software" / "app").resolve()
    build_dir = app_dir / "build"
    merged = merged.resolve()

    require_blank_identity(app_dir / "sdkconfig.secrets")
    require_blank_identity(app_dir / "sdkconfig")

    args = json.loads((build_dir / "flasher_args.json").read_text(encoding="utf-8"))
    if args.get("flash_files") != expected_flash:
        raise ValueError(f"unexpected flash map: {args.get('flash_files')!r}")
    chip = rel["chip_family"].lower().replace("-", "")
    if args.get("extra_esptool_args", {}).get("chip") != chip:
        raise ValueError(f"browser image must target {chip}")
    expected_settings = {"flash_mode": "dio", "flash_size": "8MB", "flash_freq": "80m"}
    if args.get("flash_settings") != expected_settings:
        raise ValueError(f"unexpected flash settings: {args.get('flash_settings')!r}")

    for offset, relative in expected_flash.items():
        part = build_dir / relative
        if not part.is_file() or part.stat().st_size == 0:
            raise ValueError(f"missing flash part at {offset}: {part}")

    data = merged.read_bytes()
    if not data or len(data) > 8 * 1024 * 1024:
        raise ValueError("merged image is empty or larger than the XIAO's 8 MB flash")
    if data[0] != 0xE9 or data[0x20000] != 0xE9:
        raise ValueError("merged image is missing an ESP bootloader or app image")
    if any(byte != 0xFF for byte in data[0xD000:0x13000]):
        raise ValueError("merged image writes into the NVS identity partition")
    if b"DUSTYCAM_RELEASE_SENTINEL" in data:
        raise ValueError("merged image contains a release-build credential canary")

    version = (camera_dir / rel["version_file"]).read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"unexpected firmware version: {version!r}")

    output_dir.mkdir(parents=True, exist_ok=True)
    asset_name = f"{rel['artifact']}-{version}.bin"
    asset = output_dir / asset_name
    shutil.copyfile(merged, asset)
    digest = hashlib.sha256(data).hexdigest()

    manifest = {
        "name": rel["label"],
        "version": version,
        "new_install_prompt_erase": False,
        "new_install_improv_wait_time": 0,
        "builds": [
            {
                "chipFamily": rel["chip_family"],
                "serialType": rel["serial_type"],
                "parts": [{"path": asset_name, "offset": 0}],
            }
        ],
    }
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )

    release = {
        "schema": 1,
        "board": "Seeed Studio XIAO ESP32S3 Sense",
        "firmware": "DustyCam wildlife camera",
        "version": version,
        "file": asset_name,
        "bytes": len(data),
        "sha256": digest,
        "full_chip_erase": True,
        "provision_after_flash": "DustyCam Android app over BLE",
        "source_flash_map": expected_flash,
    }
    (output_dir / "release.json").write_text(
        json.dumps(release, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "SHA256SUMS").write_text(f"{digest}  {asset_name}\n", encoding="utf-8")
    return release


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--camera", type=Path, required=True,
                        help="camera directory holding camera.toml")
    parser.add_argument("--merged", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    release = package(args.camera, args.merged, args.output_dir)
    print(
        f"web firmware -> {args.output_dir} "
        f"({release['bytes']} bytes, sha256 {release['sha256']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
