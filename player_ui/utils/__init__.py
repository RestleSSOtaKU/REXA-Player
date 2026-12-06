"""
Utility modules for REXA player.
"""

from .helpers import (
    _get_pyfar,
    _get_resample_poly,
    _get_mutagen,
    graph_fps_target,
    graph_fps_interval,
    is_light_surface,
    muted_text_color,
    is_glass_theme,
    _scrim_slider_to_alpha,
    _alpha_to_scrim_slider,
    GLASS_THEMES,
    THEME_ORDER,
    THEME_LABELS,
    _DEFAULT_WINDOW_WIDTH,
    _DEFAULT_WINDOW_HEIGHT,
    _LIBRARY_BASE_HEIGHT,
    _PEAK_LABEL_WIDTH,
    _SCRIM_SLIDER_MIN,
    _SCRIM_SLIDER_MAX,
    GRAPH_FPS_TARGETS,
    GRAPH_FPS_INTERVALS_MS,
    GRAPH_FPS_DEFAULT_INDEX,
    _GRAPH_PERF_WINDOW_SEC,
    _GRAPH_PERF_SMOOTHING,
)

from .dsp_helpers import (
    _fast_fftconvolve,
    _fast_welch,
    _fast_uniform_filter1d,
    _fast_firwin2,
    _fast_resample,
    _fast_sosfilt,
    _low_shelf_sos,
    _high_shelf_sos,
)

from .cover_cache import (
    _thumb_cache_get,
    _thumb_cache_set,
    _decode_mini_thumb,
    _mini_thumb_for_path,
    _cover_stamp,
    _cover_cache_get,
    _cover_cache_set,
    _cached_image_bytes,
    _folder_cover_image,
    _extract_cover_bytes,
)

from .resources import (
    get_binary_path,
    get_resource_path,
    SUBPROCESS_FLAGS,
)

from .mac_tap import _get_mac_tap

from .performance import performance_advice

__all__ = [
    # helpers
    "_get_pyfar",
    "_get_resample_poly",
    "_get_mutagen",
    "graph_fps_target",
    "graph_fps_interval",
    "is_light_surface",
    "muted_text_color",
    "is_glass_theme",
    "_scrim_slider_to_alpha",
    "_alpha_to_scrim_slider",
    "GLASS_THEMES",
    "THEME_ORDER",
    "THEME_LABELS",
    "_DEFAULT_WINDOW_WIDTH",
    "_DEFAULT_WINDOW_HEIGHT",
    "_LIBRARY_BASE_HEIGHT",
    "_PEAK_LABEL_WIDTH",
    "_SCRIM_SLIDER_MIN",
    "_SCRIM_SLIDER_MAX",
    "GRAPH_FPS_TARGETS",
    "GRAPH_FPS_INTERVALS_MS",
    "GRAPH_FPS_DEFAULT_INDEX",
    "_GRAPH_PERF_WINDOW_SEC",
    "_GRAPH_PERF_SMOOTHING",
    # dsp_helpers
    "_fast_fftconvolve",
    "_fast_welch",
    "_fast_uniform_filter1d",
    "_fast_firwin2",
    "_fast_resample",
    "_fast_sosfilt",
    "_low_shelf_sos",
    "_high_shelf_sos",
    # cover_cache
    "_thumb_cache_get",
    "_thumb_cache_set",
    "_decode_mini_thumb",
    "_mini_thumb_for_path",
    "_cover_stamp",
    "_cover_cache_get",
    "_cover_cache_set",
    "_cached_image_bytes",
    "_folder_cover_image",
    "_extract_cover_bytes",
    # resources
    "get_binary_path",
    "get_resource_path",
    "SUBPROCESS_FLAGS",
    # mac_tap
    "_get_mac_tap",
    # performance
    "performance_advice",
]