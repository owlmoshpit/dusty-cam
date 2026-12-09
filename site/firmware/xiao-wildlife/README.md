# XIAO wildlife-camera browser firmware

This directory contains the credential-free factory image used by the browser
installer. It was produced from the firmware tree (`firmware/` in this repo)
with:

```sh
make -C firmware/cameras/xiaocam1/software/app web-release
```

The image itself is not in git: `release.json` pins the release it comes from
(tag, sha256, size) and `make -C site fetch` downloads and verifies it.

The release target generates blank identity defaults, builds the ESP-IDF app,
checks that owner credentials are absent, merges the bootloader, custom
partition table, initial OTA data, and application into one image, and emits
the manifest plus checksums found here.

Installation performs a full onboard-flash erase. The firmware contains no
device identity or network credentials; use DustyPhone over BLE to provision
the camera after flashing.
