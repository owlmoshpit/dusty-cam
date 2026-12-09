# Test fixtures

Frozen. The real fixtures were pulled once, read-only, from the database of the
private home hub these cameras report to; the script that did it depended on
that database and is not part of this repo. Each real fixture is a verbatim
`X-Meta` payload except for the `ip` key, which was replaced with a
documentation address (`192.0.2.x`, RFC 5737). Do not regenerate them from a
live hub without the same scrub.

## `meta/*.json` — real, from the hub's `blobs.meta`

| File | Camera | `ts` (epoch s) | fw (`v`) | `why` | Notes |
|---|---|---|---|---|---|
| `xiaocam1-v20260912-000000-motion.json` | xiaocam1 | 1789950291 | v20260912-000000 (xiaocam1's only fw) | motion | |
| `xiaocam1-v20260912-000000-interval.json` | xiaocam1 | 1789960443 | v20260912-000000 | interval | `seq: 110`, the frame immediately before the reboot below |
| `xiaocam1-v20260912-000000-boot.json` | xiaocam1 | 1789960765 | v20260912-000000 | boot | `seq: 0` — wraps from `seq: 110` above after a reboot. This pair is why frame dedupe keys on body sha256, never `(camera, ts, seq)` |
| `n6cam-2.2.2-n6-watch.json` | n6cam | 1789337097 | 2.2.2-n6 (newest n6cam ran) | watch | `seq: 235`; n6cam sends a low-res "watch" companion under the same `ts` as its full-res frame, one `seq` apart — this is the `seq` used to disambiguate |
| `n6cam-2.2.2-n6-boot.json` | n6cam | 1789325630 | 2.2.2-n6 | boot | `seq: 164` |
| `n6cam-1.7-nowhy.json` | n6cam | 1788441291 | 1.7 | *(none)* | no `why` key at all — pre-standard firmware shape |
| `rt1062cam-2.0.8-rt-heartbeat.json` | rt1062cam | 1788478790 | 2.0.8-rt (newest rt1062cam ran) | heartbeat | |
| `rt1062cam-2.0.8-rt-boot.json` | rt1062cam | 1788463335 | 2.0.8-rt | boot | |
| `rt1062cam-1.6-rt-nowhy.json` | rt1062cam | 1788412630 | 1.6-rt | *(none)* | no `why` key at all |

## `meta/synthetic-*.json` — hand-authored, not from the DB

- `synthetic-v2-unknown-keys.json` — a v2-shaped meta (all `contracts/meta.toml` v1 keys plus the
  documented v2 additions: `score`, `clock`, `lum`, `det`, `night_s`, `audit`) that also carries
  keys the hub has never defined (`battery_mv`, `wifi_rssi`, `experimental_flag`, `sensor_pack`),
  to prove unknown keys get stored rather than rejected.
- `synthetic-malformed.json` — **not valid JSON** (truncated mid-object, mid-string). Stored as a
  `.json` file anyway; the hub must still answer 200 and keep the raw text in `meta_raw`, never
  400 (a poison-pill 400 would wedge the camera's upload queue — the hub's
  "four protocol rules").

## `frame.jpg` — real frame body

Extracted verbatim (not synthesized) from the smallest real frame in the DB: an n6cam frame,
`n6cam/20260812/051214-000-frame.jpg` on the hub's blob store, 4,895 bytes, 640x400 JPEG.
Picked for size, not content — it's a real camera-produced JPEG, not a placeholder.

## Observed real-data distribution (2026-09-27 snapshot)

Counts are over all `blobs` rows with `kind='frame'` for each camera (`xiaocam1`: 687,
`n6cam`: 6196, `rt1062cam`: 752).

`why` values:

| Camera | motion | interval | boot | manual | watch | heartbeat | *(missing)* |
|---|---|---|---|---|---|---|---|
| xiaocam1 | 619 | 54 | 13 | 1 | - | - | 0 |
| n6cam | 938 | 8 | 45 | 15 | 907 | 70 | 4213 |
| rt1062cam | 156 | - | 8 | 5 | - | 146 | 437 |

Total why-less frames across the three cameras: 4,650.

Firmware (`v`) per camera, by frame count (top values):

- **xiaocam1**: only ever ran `v20260912-000000` (687/687).
- **n6cam**: `1.7` (3648), `2.2.2-n6` (573, newest), `2.0.10-n6` (513), `lp-1.0` (374),
  `2.1.9-n6` (277), `2.1.7-n6` (253), `2.0.1-n6` (208), `1.6` (67), `2.2.1-n6` (60),
  *(missing `v`)* (35), plus smaller older versions.
- **rt1062cam**: `2.0.4-rt` (173), `2.0.8-rt` (126, newest), `1.6-rt` (106), `1.2-rt` (104),
  `1.3-rt` (104), `1.4-rt` (56), `1.0-rt` (24), `1.5-rt` (22), `1.1-rt` (21), plus a handful of
  `2.0.x-rt` patch versions.
