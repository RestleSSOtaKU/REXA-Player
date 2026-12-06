# REXA — Reflectionless Engine for X-dimensional Audio

A zero-echo, real-time **HRTF (Head-Related Transfer Function)** binaural audio player powered by a native **Rust** DSP engine (`hrtf_core`) with a **Python / PySide6** desktop app and a crimson-midnight **Android** edition.

| Glass 2.0 |
| :---: |
| ![Glass 2.0 Theme](docs/preview-glass.png) |

| Classic (Dark) | Light |
| :---: | :---: |
| ![Classic Theme](docs/preview-classic.png) | ![Light Theme](docs/preview-light.png) |

## Highlights

- **Anechoic Engine (`hrtf_core`):** zero-echo 4-channel partitioned-FFT HRIR convolution with biquad shelving, Tonal Match, and a real-time-safe callback shared by desktop and Android.
- **Driver-free macOS system audio (`Go Live`):** user-space CoreAudio Process Tap (`macos_tap/huq_tap.m`) with native sample-rate locking and adaptive Tonal Match.
- **Unified gain model:** one attenuate-only `track_gain = min(1, −1.0 dBFS / source_peak)` applied equally to DSP and bypass, on both platforms. Volume is post-gain, so DSP On/Off and Float/Hard Clip A/B comparisons are level-matched.
- **Bit Perfect:** left-click ramps exactly 2.0 s to 100% before locking; right-click jumps instantly. Bit Perfect bypasses DSP, track gain, and volume for a unity pass-through.
- **Library that scales:** album/artist grouping, ranked search, “Go to Album”, persistent cover thumbnails, and 60 FPS spectrum + compact peak scope.
- **Formats:** FLAC, WAV, MP3, M4A, OGG, and Opus via FFmpeg.

## Platform Status

| Platform | Status | Asset |
| --- | --- | --- |
| **macOS Apple Silicon** | Primary target; works | `REXA-macOS-AppleSilicon.dmg` |
| **Android arm64** | Active REXA edition; works with caveats | `REXA-Android-arm64-v8a-debug.apk` |
| **Windows** | Build path retained, not part of the v0.6.0 release | `REXA-Windows.zip` |

Downloads are on the [Releases](https://github.com/RestleSSOtaKU/REXA-Player/releases) page.

## Desktop UI

- **Four themes:** `Classic` (deep slate), `Light`, `Glass`, and `Glass 2.0` (native macOS `NSGlassEffectView` on the window and individual cards; Windows DWM Acrylic fallback).
- **Glass 2.0 stages:** `Dark` and `Light` only, with per-stage Native Tint / Panel Scrim / Native Style overrides. macOS has no public blur-radius API; those sliders are best-effort native/backdrop values. Double-click `Glass Stage:` to sync the public macOS/Windows appearance signal.
- **Layout:** default `1160×880`; the cover and top controls keep stock proportions while the library grows on taller windows. DSP panels open inside a transparent scroll area instead of squashing the cover.
- **Ambient color:** the sampled cover color drives the background wash, accent, buttons, and lava palette in one pass. In Glass 2.0 it is blended into the native window and per-card tints, scaled by Ambient Glow.
- **Peak scope:** compact square scope with dancing peak dots (~0.6 s linger), 0 dBFS / −0.5 dBFS / +6 dB guides, and float-vs-integer output awareness. The `Peak:` readout is peak-hold (instant up, smooth ~6 dB/s decay) so it no longer flickers; the reserved width is 224 px.
- **Output-format awareness:** CoreAudio's active stream format is read via `player_ui/output_format.py`. Float output shows neutral headroom; an integer-only path marks the real ceiling in amber/red. `+6 dB 32f` is a display range, not a claim that the DAC accepts float.

## Library, grouping, and covers

- **Grouped rows** omit the artist (the album header already shows it) and append `(feat. Guest)` only when the title does not already declare the guest.
- **Multi-artist albums** group under one canonical album artist per folder (`Bring Me The Horizon/ AURORA` stays under `Bring Me The Horizon`), so an album is never split into several headers.
- **Search ranks by name starts first:** artist/album/title prefixes, then word-boundary matches, then mid-word substrings. Clearing search returns to the track you picked — or the top only if you picked nothing.
- **Right-click → Go to Album** clears search, switches to Artist • Album, and scrolls/selects the exact track under its album header.
- **Cover cache:** thumbnails are decoded once to exact 88×88 squares and persisted in `~/.hrtf_audio_player/cover_thumbs/` (content PNGs plus path→content maps keyed by file and folder stamps). Repeat launches resolve covers with two `stat`s and a tiny PNG read — no tag parsing. Albums with no artwork get an accent-colored “no cover” tile so they are not confused with pending loads.

## Audio Pipeline & Gain Model

```
decode → f32 stereo @ track rate
      → DSP (HRTF + EQ + Tonal Match; linear)
      → out *= track_gain * volume      (post-DSP, desktop and Android)
      → Hard Clip only: clamp to ±0.94406 (−0.5 dBFS)
      → output (PortAudio f32 / Oboe f32 / USB s16|s24|s32)
```

- `SAFE_TARGET = 0.89125` (−1.0 dBFS) on both platforms, computed from the **dry source peak**; quieter tracks play at natural level (no upward normalization).
- The same `track_gain` is used for DSP and bypass, and for Float and Hard Clip. Volume is applied after it, so the slider means the same listening level everywhere.
- Bit Perfect is intentionally different: raw source, no gain, no volume, DSP bypassed, locked at 100%.
- On macOS the DAW/HAL format is `float32`; the ADI-2-class DAC still receives 32-bit integer PCM, so values above 0 dBFS cannot reach the analog output as extra headroom. The difference between Float and Hard Clip is the app's −0.5 dBFS clamp vs full-scale conversion.
- Exports now mirror the live path: `output_makeup_gain × volume`, then the same −0.5 dBFS clamp in Hard Clip, so exported A/B files are honest.

## Android Edition

`android_app/` (Kotlin, Compose, `com.rexa.player`, `librexa_android.so`) is the REXA crimson-midnight edition: full library drawer, shared Rust DSP, DSP On/Off only, no graphs or DSP settings, plus limited `AudioPlaybackCapture`.

- **Direct USB DAC path:** Kotlin owns the `UsbDeviceConnection` fd and interface lifetime; Rust parses descriptors, programs the UAC2 clock, and submits isochronous URBs. This bypasses Android's mixer and follows the track rate. If the DAC cannot run the exact rate, only the output stream is decimated by integer powers of two (e.g. 384k → 192k), never the DSP pipeline.
- **Bit Perfect and USB DAC are independent.** In USB mode, Bit Perfect uses the engine-level path (volume 100% + limiter bypass) rather than the Android preferred-mixer route.
- **Safe exit:** USB off stops the renderer, releases interfaces/connection, waits for the stale route to settle, then reopens the currently connected output (USB → Bluetooth → wired → speaker).
- **Capture limits:** Android has no transparent system-audio tap. `AudioPlaybackCapture` requires MediaProjection consent, only captures `USAGE_MEDIA`/`USAGE_GAME`/`USAGE_UNKNOWN`, and cannot silence the source app. The UI says “Capture supported apps”, never “process all system audio”.
- **Debug tools:** on-device USB DAC log dialog, `DebugLog`, and a non-export WAV tap of the exact post-DSP/post-limiter frames. See `docs/ANDROID_REBUILD_HANDOFF.md`.

## Build From Source

### Desktop (macOS)

```bash
cd hrtf_core && cargo build --release && cd ..
python3 -m venv .venv && . .venv/bin/activate
pip install numpy scipy sounddevice soundfile pyfar pyqtgraph mutagen PySide6 pyqt-liquidglass
.venv/bin/python player_ui/main.py
```

The bundled `player_ui/default_sofa.npz` profile means first launch does not need to parse a SOFA file.

### Android (arm64 debug)

```bash
cd android_core && \
ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
ANDROID_NDK_HOME=/opt/homebrew/share/android-commandlinetools/ndk/27.2.12479018 \
cargo ndk -t arm64-v8a -o "../android_app/app/src/main/jniLibs" build --release -p rexa_android

cd ../android_app && \
JAVA_HOME=/opt/homebrew/opt/openjdk@17 \
ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
./gradlew :app:assembleDebug --no-daemon
```

Install with `adb install -r app/build/outputs/apk/debug/app-debug.apk`.

## Release Automation

- `player_ui/threads/_common.py` `APP_VERSION` is the single in-app version string; the Android `versionName` mirrors it.
- Pushing a `v*` tag triggers `.github/workflows/build-release.yml`. For **v0.6.0** it publishes macOS (`REXA-macOS-AppleSilicon.dmg`) and Android (`REXA-Android-arm64-v8a-debug.apk`); the Windows job is skipped for this tag.
- Tags, pushes, and releases require explicit approval before they are sent.

## What's New in v0.6.0

- **Android direct USB DAC:** UAC2 clock/rate control, descriptor-driven isochronous streaming, output-only power-of-two decimation, independent Bit Perfect, safe mixer fallback, and debug log/dialog.
- **Unified attenuate-only gain** on desktop and Android; Float/Hard Clip and DSP On/Off are level-matched at the same volume.
- **New peak scope:** compact square, dancing peak dots, 0 dBFS / limiter / 32f guides, float-vs-integer output detection, and a stable peak-hold readout with 224 px reserved width.
- **Library overhaul:** multi-artist albums stay together, grouped rows stop repeating the artist, featured guests are shown after the title, search ranks name starts first, closing search keeps your track focused, and **Go to Album** jumps to the album header.
- **Cover performance:** fixed the non-square decode crash, exact 88×88 crops, persistent disk thumbnails plus path maps (near-instant relaunch), shared per-album decoding, and accent-colored “no cover” tiles.
- **Export parity:** exports include the shared track gain and the same −0.5 dBFS Hard Clip ceiling.
- **Version:** desktop and Android `0.6.0`.

## Earlier Releases

- **v0.5.5:** Android library polish, immediate track rows with background metadata enrichment.
- **v0.5.3:** Glass 2.0 panel stability, seamless zoom/fullscreen geometry, sustainable 60 FPS graph target, cleaner light-stage text, faster cover scrolling.
- **v0.5.2:** browser Last.fm scrobbling, in-app updater, album-grouped library, cover inspector, pre-baked HRTF profile.
- **v0.3.8:** Android REXA edition and shared Rust DSP foundation.

## Documentation

- `AGENTS.md` — conventions and invariants for contributors/AI agents.
- `docs/ARCHITECTURE.md` — module map.
- `docs/ANDROID_REBUILD_HANDOFF.md` — Android build, USB DAC, and verification details.
- `docs/LIQUID_GLASS_HANDOFF.md` — Glass 2.0 / native macOS glass notes.
