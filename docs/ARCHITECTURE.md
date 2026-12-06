# REXA — Architecture Map

AI-oriented guide to the REXA (`REXA-Player`, powered by the Anechoic Engine) codebase.
For conventions and invariants see `AGENTS.md` — do not regress those.

## High-level layout

```
hrtf_core/     Rust cdylib DSP engine (zero-echo real-time HRIR binaural)
player_ui/     Python PySide6 desktop app (Windows + macOS Apple Silicon)
  main.py      Entry point: MainWindow + RustDspLogFilter (~3.5k lines)
  settings_dialog.py  SettingsDialog (~625 lines)
  scope_widgets.py    StereoAnalyzerWidget, PeakSchemeWidget, FloatSchemeButton, FullScaleScopeWidget
  widgets.py   Widget primitives (ResetSlider, SystemSync*, ClickSeekSlider, DeviceComboBox,
               RightClickPushButton, Marquee*, HoverPlotWidget) (~344 lines)
  audio_engine.py  AudioEngine + _FastSofaData/_FastSofaCoords (~745 lines)
  liquid_glass.py  Glass/theme engine (Glass 2.0, macOS native glass, lava overlay,
                   reset_macos_window_opaque) (~1.5k lines)
  glass_lens.py    WebGPU-style GlassLensOverlay (original Glass theme only)
  dsp_bridge.py    ctypes bridge to Rust hrtf_core
  output_format.py best-effort CoreAudio output stream format probe (float/int)
  utils/       Extracted helpers (helpers, dsp_helpers, cover_cache, resources, mac_tap, performance)
  threads/     Extracted thread modules (_common, metadata, scanner, loader, export, scrobble, updater)
  assets/      Bundled icons/images
  default_sofa.npz  Pre-baked HRTF profile (skips pyfar on first boot)
android_app/   Kotlin Android edition (com.rexa.player; UsbDacManager, BitPerfectManager,
               DebugLog/DebugDialog, library drawer, Compose player)
android_core/  Rust android_core (player/hrir/decoder/capture/usb_dac)
macos_tap/     huq_tap.m CoreAudio process tap -> libhuq_tap.dylib
docs/          Handoff docs + this file
```

## Desktop dependency graph

```
main.py
  ├── audio_engine.py          (AudioEngine, _FastSofaData/_FastSofaCoords)
  │     └── dsp_bridge.py      (RustDspBridge, DspParams) ──> hrtf_core/ (cdylib)
  ├── settings_dialog.py       (SettingsDialog)
  ├── scope_widgets.py         (StereoAnalyzerWidget, PeakSchemeWidget, FloatSchemeButton,
  │                             FullScaleScopeWidget)
  ├── output_format.py         (macOS CoreAudio stream-format probe)
  ├── widgets.py               (ResetSlider, SystemSync*, ClickSeekSlider, DeviceComboBox,
  │                             RightClickPushButton, Marquee*, HoverPlotWidget)
  ├── threads/                 (MetadataRepairThread, ScannerThread, LoaderThread,
  │                             ExportThread, ScrobbleWorker, UpdateCheck/InstallThread)
  ├── liquid_glass.py          (make_glass_card, build_liquid_qss, LavaLampOverlay, ...)
  ├── glass_lens.py            (GlassLensOverlay)
  └── utils/                   (helpers, dsp_helpers, cover_cache, resources, mac_tap, performance)

hrtf_core/src/lib.rs  ──> hrtf_core/src/biquad.rs
```

## `player_ui/main.py` — internal map

| Contents |
|---|
| Imports, RustDspLogFilter, MainWindow (init_ui, playback, DSP wiring, graph, scrobble/update, layout) |

## `player_ui/liquid_glass.py` — internal map

Theme/glass engine. Key exports: `make_glass_card`, `windows_transparency_enabled`,
`glass_opacity_state`, `normalize_glass_overrides`, `canonical_glass_material`,
`glass_material_profile`, `read_system_glass_preferences`, `apply_windows_glass`,
macOS glass (`_MacosGlassScaleFilter`, `configure_macos_glass`, `configure_macos_panel_glass`,
`remove_macos_panel_glass`, `schedule_macos_panel_glass_sync`, `clear_macos_glass_state`),
`apply_seamless_titlebar`, `sample_ambient_rgb`, `build_liquid_qss`, `WindowDragFilter`,
`sample_ambient_palette`, `LavaLampOverlay`.

## Android map

- `android_core/src/lib.rs` (252) — FFI entry points
- `android_core/src/player.rs` (845) — playback engine
- `android_core/src/hrir.rs` (635) — HRIR loading/processing
- `android_core/src/decoder.rs` (72), `capture.rs` (102)
- `android_app/app/src/main/java/com/rexa/player/` — MainActivity.kt (717), LibraryUi.kt (651),
  PlayerUi.kt (302), LibraryStore.kt (277), PlayerComponents.kt (246), CaptureService.kt (207), RexaIcons.kt (175)

## Where to change what

- **DSP behavior / Rust engine** → `hrtf_core/src/`, then `dsp_bridge.py` (ctypes), then `AudioEngine` in `main.py`.
- **Theme / glass look** → `liquid_glass.py` + `build_liquid_qss`; theme gating in `SettingsDialog`.
- **Layout / window sizing** → `MainWindow.init_ui` + `_sync_main_content_height` (see AGENTS.md rules).
- **Spectrum graph** → `update_graph` in MainWindow + `update_graph` FPS tracking; utils/performance.py.
- **Android** → `android_core` (Rust) + `android_app` (Kotlin); see `docs/ANDROID_REBUILD_HANDOFF.md`.
- **macOS system audio** → `macos_tap/huq_tap.m` + `toggle_go_live` in MainWindow.

## Known issues / in-progress work

- `player_ui/utils/` and `player_ui/threads/` are untracked but **imported by main.py** — they are the
  in-progress extraction. Do not delete or rename them without updating all imports.
- `main.py` is now MainWindow-only (~3.5k lines); the split is essentially done. Remaining large
  module: `liquid_glass.py` (~1.5k lines), intentionally left as one coherent theme engine.
- Working tree has uncommitted changes (Android rebuild, main.py extraction, docs). Do not commit
  others' changes; commit only your own files.
