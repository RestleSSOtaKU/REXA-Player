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
- Android release is `versionName = "0.6.0"`, `versionCode = 6`; desktop `APP_VERSION` also `0.6.0`.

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

## USB DAC path (usbfs, direct)
- Direct USB isochronous streaming to an external DAC (e.g. ADI-2), bypassing Android's mixer. Kotlin owns the `UsbDeviceConnection` fd; Rust parses descriptors and submits URBs and never closes the fd.
- Key facts learned on 2109119DG (Android 11 / SDK 30, MIUI):
  - AudioControl interface subclass is `0x01` (`USB_SUBCLASS_AUDIOCONTROL`); `0x02` is AudioStreaming.
  - ADI-2 OUT endpoint is high-speed isochronous: `bInterval=1` (125 µs microframes), 32-bit subslot / 2 ch (8 bytes/frame), EP `0x02` max packet `776`, plus feedback IN EP `0x82` (not serviced; nominal-rate pacing used).
  - Class control requests require the target interface to be claimed by the same usbfs fd — Kotlin force-claims all audio interfaces (0/1/2/4) before handing the fd to Rust.
  - usbfs `proc_control` rejects `wLength > PAGE_SIZE` and auto-claims unclaimed interfaces via `checkintf`.
  - `USBDEVFS_SETINTERFACE` ioctl direction is `ior(8,4)` (not `iow`).
  - Config descriptor: read two-stage (small buffer, then full), with a `find_config_in_raw` fallback over Kotlin's raw descriptors (`UsbDeviceConnection.rawDescriptors`).
  - UAC2 SET_CUR is the primary rate control: `bRequestType=0x21`, `bRequest=0x01`, `wValue=0x0100`, `wIndex = ac_interface | (clock_id << 8)`, 4-byte LE. UAC1 endpoint-style fallback only when no AC clock sources exist. GET_CUR readback is used to verify.
  - Decimation: only on the output (URB/DAC) side, integer powers of two (e.g. 384k → 192k, 352800 → 176400), floor 8000 Hz. The DSP pipeline is never resampled.
  - Bit Perfect and USB DAC are independent (never force each other off). In USB mode the toggle drives the engine-level bit-perfect path (volume 100% + limiter bypass), not the Android preferred-mixer route, which is detached while we own the device.
  - `UsbDacManager.release()`: stop the Rust USB renderer first (fd still valid), release interface + close connection, then a delayed output restart picks a real output device (speaker) once the stale USB route has settled — never reopen Oboe into the detached USB card.
  - Content-provider (SAF) access is serialized through a single `contentProviderLock` (observed Android 11 libbinder SIGSEGV from concurrent `acquireUnstableProvider`).
  - URB ring: on close, `USBDEVFS_DISCARDURB` on every queued URB, drain, and leak (never free) any buffers still in flight.

## Unified gain model (attenuate-only)
Both editions share one rule so Float, Hard Clip, and DSP/Bypass are directly comparable:

```
decode → f32 stereo @ track rate
      → DSP (HRTF + EQ + Tonal Match; linear)
      → out *= track_gain * volume      (post-DSP on desktop and Android)
      → Hard Clip only: clamp to ±0.94406 (-0.5 dBFS)
      → output (PortAudio f32 / Oboe f32 / USB s16|s24|s32)
```

- ONE `track_gain = min(1.0, SAFE_TARGET / source_peak)` with `SAFE_TARGET = 0.89125` (-1.0 dBFS) on both platforms, computed from the **source** (dry) peak. Tracks are only trimmed when the source exceeds the target; quieter tracks play at natural level (no upward normalization, no full-track DSP scan).
- The same `track_gain` is applied to DSP and Bypass. HRTF processing preserves RMS but raises peaks (~4.7 dB higher crest factor on real music), so per-path peak normalization made DSP quieter; a shared source-peak gain keeps DSP/Bypass loudness-matched (measured <0.2 dB RMS difference) and Float/Hard Clip identical.
- Volume is applied **after** `track_gain` on both platforms, so the slider means the same listening level everywhere.
- Float and Hard Clip use the **same** `track_gain`; they differ only in the final clamp, so switching is level-matched.
- Trade-off: on a hot master at 100% volume the DSP path's peaks can exceed 0 dBFS (Hard Clip clamps, Float passes them). Normal listening (~44%) is clamp-free; Bit Perfect stays raw at 100%.
- Bit Perfect stays raw: no `track_gain`, no volume, DSP bypassed (volume locked at 100%). Its level is the source peak, intentionally different from the DSP path.
- Android Oboe/Rust: `final_gain = state.output_gain * params.volume`; emergency clamp at `PEAK_CEILING = 0.94406`. USB DAC converts the same f32 frames to the descriptor subslot width and only decimates (power-of-2) when the DAC rate is below the track rate.

Android mixer routing after USB-off: wait ~600 ms for snd-usb-audio/AudioPolicy to re-bind, then reopen on the current output in priority order **USB → Bluetooth → wired → speaker** (never force the speaker when a DAC/BT is still connected).

## Verification status
- Passed: `cargo test --lib` in `android_core` (12 tests: HRIR parse/spectra, IR wrap clamp, PCM ring, limiter ceiling/ramp, render ring, arbitrary callback bursts, defaults, USB DAC helpers).
- Passed: host numerical render of `Jeremy Soule - Dragonborn.flac` through the exact Android DSP chain. Before the IR clamp, the right channel had 18 sample jumps `>500`, all at `sample % 4096 == 0`; after the clamp it has 0 jumps `>500`, 0 boundary jumps, and max jump `472`. The desktop reference clip has no jumps `>500`.
- Passed: `cargo ndk -t arm64-v8a -o android_app/app/src/main/jniLibs build --release -p rexa_android`.
- Passed: `./gradlew clean :app:assembleDebug --no-daemon`; APK contains only `libc++_shared.so` and `librexa_android.so`.
- Passed: `adb install -r` to `2109119DG (lisa, 2b3f931a)` and launch `com.rexa.player/.MainActivity` with no logcat crash/UnsatisfiedLinkError.
- Passed: debug recorder end-to-end on device after the IR clamp fix. `logcat -s REXA:V` reported `Oboe burst 1772 frames, fixed 4096-frame DSP in callback`; the pulled WAV had `563784` frames / `12.784 s`, 0 sample jumps `>500`, 0 jumps at `sample % 4096 == 0`, and max jump `419`. Normalized correlation against the desktop WAV reached `1.000` at the previously crackling passage with only a `14` LSB step there. This confirms the tap sees the real Oboe callback frames and that the app-side seam is gone.
- Passed (2026-12-06): direct USB DAC enable on 2109119DG → ADI-2 DAC. Descriptor parse, UAC2 clock program (44100 verified), alt setting, and isochronous output stream work; Bit Perfect remains independent and uses the engine-level path while USB is active.
- Passed: `UsbDacManager.release()` stops the Rust renderer first, releases all claimed interfaces, waits ~600 ms, then reopens the current mixer output instead of forcing the speaker.
- Known caveats for the next session: verify 96k / 176.4k / 192k tracks and the 384k → 192k output decimation, USB permission dialog on first attach, capture with the source app muted, rotate/relaunch persistence, and long-run USB stability. The USB path is output-only decimation; the shared DSP pipeline is never resampled.
