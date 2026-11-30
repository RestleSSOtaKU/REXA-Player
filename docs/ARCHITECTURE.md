# REXA — Architecture Map

AI-oriented guide to the REXA (`REXA-Player`, powered by the Anechoic Engine) codebase.
For conventions and invariants see `AGENTS.md` — do not regress those.

## High-level layout

```
hrtf_core/     Rust cdylib DSP engine (zero-echo real-time HRIR binaural)
player_ui/     Python PySide6 desktop app (Windows + macOS Apple Silicon)
  main.py      Entry point: MainWindow, SettingsDialog, AudioEngine, threads, widgets (~5.8k lines)
  liquid_glass.py  Glass/theme engine (Glass 2.0, macOS native glass, lava overlay) (~1.5k lines)
  glass_lens.py    WebGPU-style GlassLensOverlay (original Glass theme only)
  dsp_bridge.py    ctypes bridge to Rust hrtf_core
  utils/       Extracted helpers (untracked, in progress)
  threads/     Extracted thread modules (untracked, INCOMPLETE/BROKEN)
  assets/      Bundled icons/images
  default_sofa.npz  Pre-baked HRTF profile (skips pyfar on first boot)
android_app/   Kotlin Android edition (com.rexa.player)
android_core/  Rust android_core (player/hrir/decoder/capture)
macos_tap/     huq_tap.m CoreAudio process tap -> libhuq_tap.dylib
docs/          Handoff docs + this file
```

## Desktop dependency graph

```
main.py
  ├── dsp_bridge.py            (RustDspBridge, DspParams) ──> hrtf_core/ (cdylib)
  ├── liquid_glass.py          (make_glass_card, build_liquid_qss, LavaLampOverlay, ...)
  │     └── glass_lens.py?     (no; glass_lens imported by main.py)
  ├── glass_lens.py            (GlassLensOverlay)
  ├── utils/                   (helpers, dsp_helpers, cover_cache, resources, mac_tap, performance)
  └── (inline) threads, widgets, SettingsDialog, AudioEngine, MainWindow

hrtf_core/src/lib.rs  ──> hrtf_core/src/biquad.rs
player_ui/threads/*   (incomplete; main.py does NOT import them yet)
```

## `player_ui/main.py` — internal map (line ranges, approximate)

| Lines | Contents |
|---|---|
| 1–89 | Imports, constants |
| 90–419 | Widget primitives: ResetSlider, SystemSyncLabel/Slider, ClickSeekSlider, DeviceComboBox, RightClickPushButton, MarqueeLabel, MarqueeDelegate, MarqueeListWidget, HoverPlotWidget |
| 420–462 | `_read_audio_tags` |
| 463–598 | Threads: MetadataRepairThread, ScannerThread, LoaderThread, ExportThread |
| 599–617 | RustDspLogFilter, _FastSofaData, _FastSofaCoords |
| 618–1322 | AudioEngine (Rust DSP orchestration, SOFA load, filters, callbacks) |
| 1323–1415 | reset_macos_window_opaque, _urlopen_resilient, _ssl_context, _parse_ver |
| 1416–1608 | ScrobbleWorker, UpdateCheckThread, UpdateInstallThread |
| 1609–1822 | StereoAnalyzerWidget, PeakSchemeWidget, FloatSchemeButton |
| 1823–2409 | SettingsDialog |
| 2410–5792 | MainWindow (init_ui, playback, DSP wiring, graph, scrobble/update, layout) |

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

- `player_ui/threads/` is **untracked and incomplete**: `__init__.py` imports `.metadata`, `.scrobble`,
  `.updater` which do not exist yet. `main.py` still defines those threads inline and does not import
  `threads/`. Do not import `threads/` until the missing modules exist.
- `player_ui/utils/` is untracked but **imported by main.py** — it is the in-progress extraction.
- `main.py` still contains all classes/functions; the split is not done.
- Working tree has uncommitted changes (Android rebuild, main.py extraction, docs). Do not commit
  others' changes; commit only your own files.
