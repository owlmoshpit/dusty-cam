# dustyphone build/install/run — bare Android toolchain on the host JDK,
# no docker, no Gradle, no Android Studio. See README.md.

# The Android SDK: $ANDROID_HOME (or $ANDROID_SDK_ROOT). Needs build-tools/34.0.0
# and platforms/android-34 (see tools/build.sh).
SDK     ?= $(or $(ANDROID_HOME),$(ANDROID_SDK_ROOT))
ADB     ?= $(if $(SDK),$(SDK)/platform-tools/adb,adb)
PKG     := com.dustycam.phone
# The SDK's d8/apksigner wrapper scripts just `exec java ...` resolved from
# PATH (no JAVA_HOME support) and throw internally under JDK 21 — pin JDK 17
# for the build step, matching the JDK the project was originally verified on.
JDK17   ?= /usr/lib/jvm/java-17-openjdk-amd64

.PHONY: build test install run log clean

build:
	@test -n "$(SDK)" || { echo "set ANDROID_HOME to the Android SDK (or make SDK=/path/to/sdk)"; exit 1; }
	PATH="$(JDK17)/bin:$$PATH" SDK=$(SDK) bash tools/build.sh

# Framer and Crypto are pure Java (no Android imports) — compiled and run
# with the plain host JDK, no android.jar on the classpath.
test:
	set -e; \
	rm -rf build/test && mkdir -p build/test; \
	PATH="$(JDK17)/bin:$$PATH" javac --release 11 -d build/test \
		src/com/dustycam/phone/Contract.java \
		src/com/dustycam/phone/ble/Framer.java \
		src/com/dustycam/phone/ble/Crypto.java \
		tests/FramerTest.java \
		tests/CryptoTest.java; \
	PATH="$(JDK17)/bin:$$PATH" java -cp build/test com.dustycam.phone.ble.FramerTest; \
	PATH="$(JDK17)/bin:$$PATH" java -cp build/test com.dustycam.phone.ble.CryptoTest

install:
	$(ADB) install -r Dusty.apk
	$(ADB) shell pm grant $(PKG) android.permission.BLUETOOTH_SCAN || true
	$(ADB) shell pm grant $(PKG) android.permission.BLUETOOTH_CONNECT || true

run:
	$(ADB) shell am start -n $(PKG)/.ScanActivity

log:
	$(ADB) logcat -s Dusty

clean:
	rm -rf build Dusty.apk Dusty.apk.idsig
