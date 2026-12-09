#!/usr/bin/env bash
# Vendor the LoRa line grammar from the dusty core.
#
#   tools/sync-mesh-contract.sh            # from $DUSTY_CORE, else ../dusty
#   DUSTY_CORE=/path/to/dusty tools/sync-mesh-contract.sh
#
# contracts/mesh/lines.toml is canonical in the dusty core repo
# (dusty/contracts/mesh/lines.toml); this repo keeps a copy because the camera
# firmware and contracts/gen derive constants from it. Never edit the copy here:
# change the core first, then run this. Contract order is "receivers before
# senders": dusty/contracts -> hub-side parsers -> dusty-cam.
set -euo pipefail

HERE=$(cd "$(dirname "$0")/.." && pwd)
CORE=${DUSTY_CORE:-$HERE/../dusty}
SRC=$CORE/contracts/mesh/lines.toml
DEST=$HERE/contracts/mesh/lines.toml

if [ ! -f "$SRC" ]; then
  echo "sync-mesh-contract: no $SRC" >&2
  echo "  clone https://github.com/owlmoshpit/dusty next to this repo, or set DUSTY_CORE" >&2
  exit 1
fi

if cmp -s "$SRC" "$DEST"; then
  echo "contracts/mesh/lines.toml already matches $SRC"
else
  cp "$SRC" "$DEST"
  echo "copied $SRC -> contracts/mesh/lines.toml"
fi

# The MESH_* constants in contracts/gen (and the firmware/phone copies) derive
# from that file: regenerate, then prove nothing is stale.
python3 "$HERE/contracts/tools/contractgen"
python3 "$HERE/contracts/tools/contractgen" --check
