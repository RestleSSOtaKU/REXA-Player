# Android Rebuild Handoff

## Decisions (2026-11-28)
- Rebuild `android_app/` + `android_core/` from scratch rather than patching the `0.3.7` prototype.
- Identity: **REXA Android**, crimson-midnight edition. ASCII `REXA` in launcher label, top bar, package, and native library. No `ɦuk`/`huq` branding remains in Android sources.
- Package/applicationId: `com.rexa.player`. This is a **fresh install identity**; the old `com.restlessotaku.huq` app can stay installed side by side. Do not migrate old `huq_library` prefs.
- Native library: `librexa_android.so`; JNI symbols are `Java_com_rexa_player_NativeEngine_*`.
- HRIR asset magic is `REXH` (bundled `default.hrir` header patched with the Rust parser/tests).
- Library: **full library in a left drawer** — recursive SAF folder scan, persisted library, sorting/search, A–Z index, cover thumbnails. Open by top-left button or swipe from the left edge.
- Player: desktop-reminiscent, de-bloated. Large cover in the middle, track/artist below it, input/output stream cards below that, and a large bottom playback bar (seek, prev/play/next, volume, DSP).
- DSP: **full engine, one UI toggle**. Keep the desktop-safe DSP path (HRTF, Tonal Match, limiter/auto-trim, Bit-Perfect semantics internally) but expose only `DSP On/Off` in v1. No settings screen and no graphs.
- Other-app audio: include **limited capture now** (see platform limit below). The capture button lives in the top app bar, not a large player card.

## Android audio-capture limit
Android has no transparent system-audio tap equivalent to macOS `CATapDescription`. The public API is `AudioPlaybackCapture` + one-time `MediaProjection` consent:
- Requires `RECORD_AUDIO` and user approval of `createScreenCaptureIntent()`.
- Only captures `USAGE_MEDIA`, `USAGE_GAME`, or `USAGE_UNKNOWN` playback.
- Source apps can opt out via `allowAudioPlaybackCapture` / `AudioAttributes` capture policy; work-profile isolation applies.
- It captures a copy; the original app still plays. REXA cannot silence another app. UI must say “mute the source app” when capture starts.
- Therefore the UI must say “Capture supported apps”, never “process all system audio”.

## Target architecture
### `android_core/`
- Thin JNI wrapper around the shared `hrtf_core` crate; no duplicate DSP math.
- Real-time-safe Oboe callback: preallocated input/output buffers, no per-block `Vec`/`to_vec`, no decoder work in the callback.
- HRIR spectra built on the JNI/coroutine thread and swapped into the engine; raw references stay unextended for the analyzer contract.
- Track decoding on a background thread; the callback itself must not allocate.
- Send `hard_clip=False` to Rust and implement the desktop `-0.5 dBFS` auto-trim limiter in the host, so DSP On is safe on hot masters.
- JNI surface for local playback, capture-process, seek/progress, and DSP On/Off. No `getVizSamples()`.

### `android_app/`
- Jetpack Compose Material 3, crimson-midnight theme (`RexaColors` / `RexaTheme`), no graph/scope page and no `Visualizer.kt`.
- `MainActivity.kt`: state, playback/capture launchers, `ModalNavigationDrawer` + top app bar + bottom playback bar.
- `LibraryUi.kt`: library drawer content with search/sort/Files/Folder, `LazyColumn`, cover thumbnails, and right-edge A–Z jump rail.
- `PlayerUi.kt`: centered cover, track metadata, INPUT/OUTPUT stream info cards, and the large bottom `PlaybackBar`.
- `LibraryStore.kt`: SAF scan, persisted roots/tracks/volume/DSP in `rexa_library` SharedPreferences. Never persist temporary capture state.
- `CaptureService.kt`: foreground service + MediaProjection consent + `AudioRecord` with `AudioPlaybackCaptureConfiguration`, feeding PCM to the shared Rust DSP and playing processed output.
- Launcher icon: adaptive vector `REXA` monogram with crimson waveform over midnight; notification small icon is `ic_stat_rexa`.

## Build notes
- `cargo-ndk` is available. SDK root is `/opt/homebrew/share/android-commandlinetools`; `platforms;android-34`, `build-tools;34.0.0`, `ndk;27.2.12479018`, and platform-tools are installed there. JDK 17 is `/opt/homebrew/opt/openjdk@17`. `android_app/local.properties` is gitignored and points at the SDK root.
- `android_app/gradlew` is pinned to Gradle 8.9 and `gradle.properties` disables the daemon so no local-network permission prompt is needed for builds.
- Oboe links `c++_shared`; `NativeEngine` loads `c++_shared` before `librexa_android.so`. Bundle `libc++_shared.so` into `android_app/app/src/main/jniLibs/arm64-v8a/` after cargo-ndk builds.
- `cargo ndk` also drops an unnecessary `libhrtf_core.so` into `jniLibs`; remove it before the Gradle clean build so only `libc++_shared.so` and `librexa_android.so` ship.
- Keep `arm64-v8a` as the first ABI. Add x86_64 emulator support only if needed for testing.
- Android rebuild uses `versionName = "0.2.0"`, `versionCode = 3`; desktop stays `0.5.3`.

### Build + install
```bash
cd "/Users/max/Projects/REXA copy/android_core" && \
ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
ANDROID_NDK_HOME=/opt/homebrew/share/android-commandlinetools/ndk/27.2.12479018 \
cargo ndk -t arm64-v8a -o "/Users/max/Projects/REXA copy/android_app/app/src/main/jniLibs" build --release -p rexa_android && \
rm -f "/Users/max/Projects/REXA copy/android_app/app/src/main/jniLibs/arm64-v8a/libhrtf_core.so" && \
cp /opt/homebrew/share/android-commandlinetools/ndk/27.2.12479018/toolchains/llvm/prebuilt/darwin-x86_64/sysroot/usr/lib/aarch64-linux-android/libc++_shared.so \
  "/Users/max/Projects/REXA copy/android_app/app/src/main/jniLibs/arm64-v8a/" && \
cd "/Users/max/Projects/REXA copy/android_app" && \
JAVA_HOME=/opt/homebrew/opt/openjdk@17 ANDROID_HOME=/opt/homebrew/share/android-commandlinetools \
./gradlew clean :app:assembleDebug --no-daemon && \
/opt/homebrew/share/android-commandlinetools/platform-tools/adb -s 2b3f931a install -r \
  "/Users/max/Projects/REXA copy/android_app/app/build/outputs/apk/debug/app-debug.apk"
```

## Implementation status (2026-11-28)
- `android_core/` rewritten: JNI now calls only shared `hrtf_core`; HRIR spectra built on the control thread with windowed-sinc resampling, desktop-order HF extension, and raw references preserved; capture PCM is ring-buffered; host limiter uses `hard_clip=false` and the `-0.5 dBFS` ceiling; `getVizSamples()` is gone.
- Crackle fix (2026-11-28): the Oboe callback renders fixed `4096`-frame DSP blocks synchronously and queues surplus frames in `AudioState.ready`, so arbitrary burst sizes observed on device (`886`, `1772`, `5759` frames) can never cut a DSP block and no render ring can underrun. Oboe uses `PerformanceMode::None` for a larger, steadier shared-mode buffer. DSP block/FFT remain desktop parity (`4096 / 8192`) instead of `2048 / 16384`, cutting FFT work ~4x.
- Remaining `4096`-periodic click root cause: Tonal Match is a zero-phase magnitude curve, so its time-domain ringing lands near the end of the 8192-point circular buffer and wraps into the next block. Android was missing desktop's `_clamp_ir_fft`; it now truncates every processed/raw spectrum to `fft_size - block_size` and fades the last 64 taps after tonal EQ and HF extension. This removes the boundary click without changing the `4096 / 8192` CPU profile.
- Limiter now mirrors desktop exactly: one gain target per block and a linear ramp, not a per-transient running-max gain that stepped 1–2 dB on loud peaks. Engine overlap/trim state is reset on pause, seek, DSP toggle, capture stop, and track load; ring audio is flushed so no stale tail leaks after a control change.
- `android_app/` rewritten: REXA launcher label/icon, left library drawer, top app bar, large bottom playback controls, centered cover, INPUT/OUTPUT stream cards, one DSP switch, and limited capture UI. `Visualizer.kt`, graph/scope pages, and DSP settings sliders were removed.
- `CaptureService.kt` implements MediaProjection consent result handling, `AudioPlaybackCaptureConfiguration` for media/game/unknown, PCM16 stereo `AudioRecord`, and a REXA foreground-service notification that tells the user to mute the source app.
- Debug output recorder (diagnostic only, not an export feature): top-bar `REC` / `REC ■` toggles a WAV tap on the exact post-DSP/post-limiter frames handed to Oboe. Files are written to `context.getExternalFilesDir(null)` as `rexa_output_debug_*.wav`. This is **pre-system-mixer**; it cannot capture Android's post-mixer/device output. Pull with:
  ```bash
  adb -s 2b3f931a pull /sdcard/Android/data/com.rexa.player/files/rexa_output_debug_<timestamp>.wav ~/Downloads/
  ```
  Use one recording with DSP On and one with DSP Off for A/B comparison. Keep `REC` visible in v1 only as a compact debug affordance; never present it as export or sharing.

## Verification status
- Passed: `cargo test --manifest-path android_core/Cargo.toml` (10 tests: HRIR parse/spectra, IR wrap clamp, PCM ring, limiter ceiling/ramp, render ring, arbitrary callback bursts, defaults).
- Passed: host numerical render of `Jeremy Soule - Dragonborn.flac` through the exact Android DSP chain. Before the IR clamp, the right channel had 18 sample jumps `>500`, all at `sample % 4096 == 0`; after the clamp it has 0 jumps `>500`, 0 boundary jumps, and max jump `472`. The desktop reference clip has no jumps `>500`.
- Passed: `cargo ndk -t arm64-v8a -o android_app/app/src/main/jniLibs build --release -p rexa_android`.
- Passed: `./gradlew clean :app:assembleDebug --no-daemon`; APK contains only `libc++_shared.so` and `librexa_android.so`.
- Passed: `adb install -r` to `2109119DG (lisa, 2b3f931a)` and launch `com.rexa.player/.MainActivity` with no logcat crash/UnsatisfiedLinkError.
- Passed: debug recorder end-to-end on device after the IR clamp fix. `logcat -s REXA:V` reported `Oboe burst 1772 frames, fixed 4096-frame DSP in callback`; the pulled WAV had `563784` frames / `12.784 s`, 0 sample jumps `>500`, 0 jumps at `sample % 4096 == 0`, and max jump `419`. Normalized correlation against the desktop WAV reached `1.000` at the previously crackling passage with only a `14` LSB step there. This confirms the tap sees the real Oboe callback frames and that the app-side seam is gone.
- Pending user listening checks: bass/echo cracking on the device speaker/headphones, tonal parity vs desktop, resume after Home, capture with source muted, rotate/relaunch persistence. The tap is pre-system-mixer, so a remaining device-only crackle would point after the app output stage.
- Pending user A/B: record the same passage with DSP On and DSP Off, then compare/send the WAVs. If the WAV is clean but device output crackles, the fault is after the app's output stage; if the WAV crackles, it is in the app DSP/delivery path.
