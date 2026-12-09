# DustyCam landing site

The camera pages: a dependency-free static site with the landing page, the
experimental XIAO browser flasher (`flash/`), the setup configurator
(`configurator/`) and the phone-app explainer (`docs/phone-app.html`). It is
planned to be served under `/cam/` on the dusty site in a later phase.

## Check and preview

```sh
make check      # local page, asset and fragment links + the firmware pin
make serve      # http://127.0.0.1:18081 (Python's stdlib server, loopback only)
make dist       # assemble what the container serves into dist/
```

## Container

```sh
make fetch      # download the pinned firmware image and verify its sha256
make image      # podman build -t dusty-cam-landing:local .  (ENGINE=docker works too)
podman compose up            # serves on 127.0.0.1:${LANDING_PORT:-18081}
```

The image is Caddy (`Caddyfile`) serving the static files on port 8080 inside
the container; `compose.yaml` publishes it to loopback only, so a reverse proxy
in front provides TLS and external access.

## The XIAO browser flasher

The installer lives at the deliberately unlinked `/flash/` path, hidden from
navigation and search indexing. It self-hosts ESP Web Tools 10.4.0
(`assets/vendor/`) and the credential-free, merged ESP32-S3 factory image
under `/firmware/`. Web Serial requires HTTPS.

The `.bin` is never committed. `firmware/xiao-wildlife/release.json` pins the
release it comes from (tag, size, sha256):

```sh
make pin TAG=xiaocam1-v20260101-120000   # record a new release (uses gh)
make fetch                                # download + sha256-verify it
```

`make check` verifies the manifest, checksum, flash layout and blank NVS region,
and the image itself whenever it has been fetched. A sha mismatch fails the check.

Releases are cut from this repo by `.github/workflows/release-xiaocam1.yml` on
an `xiaocam1-v*` tag (`make -C firmware/cameras/xiaocam1/software/app web-release`).
