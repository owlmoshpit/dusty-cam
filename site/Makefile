.PHONY: check dist serve image fetch pin clean

# Ports stay off the live services' 8080: preview on 18081.
PORT  ?= 18081
IMAGE ?= dusty-cam-landing:local
# podman (rootless) by default; `make image ENGINE=docker` also works.
ENGINE ?= podman

check:
	python3 scripts/check_site.py
	python3 scripts/check_firmware.py

# Assemble exactly what the container serves into dist/ (same list as the
# Dockerfile's COPY lines). The firmware .bin is included only if fetched.
dist: check
	rm -rf dist && mkdir -p dist
	cp -r index.html robots.txt docs assets flash configurator firmware dist/
	@echo "dist/ ready ($$(find dist -type f | wc -l) files)"

# Download the pinned image next to its release.json and verify its sha256.
# Not in git: see scripts/pin_firmware.py.
fetch:
	python3 scripts/fetch_firmware.py

# Point the site at a new firmware release: make pin TAG=xiaocam1-v20260101-120000
pin:
	python3 scripts/pin_firmware.py $(TAG)

serve: check
	python3 -m http.server $(PORT) --bind 127.0.0.1

image: fetch check
	$(ENGINE) build -t $(IMAGE) .

clean:
	rm -rf dist
