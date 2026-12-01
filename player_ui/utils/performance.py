"""
Performance advice for REXA player.
Provides status and tips based on achieved vs target graph FPS.
"""


def performance_advice(target, achieved, *, low_end_mode=False,
                       spectrum_fill=True, theme=""):
    """
    Return (status, tip, color) for an achieved/target graph FPS pair.
    
    Args:
        target: Target FPS from Graph FPS selector
        achieved: Actual achieved FPS from update_graph() callbacks
        low_end_mode: Whether Low-End CPU Mode is enabled
        spectrum_fill: Whether Spectrum Gradient Fill is enabled
        theme: Current theme name
    
    Returns:
        Tuple of (status_string, tip_string, color_hex)
    """
    ratio = float(achieved) / float(max(1, target))
    if ratio >= 0.90:
        return ("Full speed", "Graph updates are keeping up with the selected target.",
                "#34c759")

    tips = []
    if target >= 120:
        tips.append("switch to the 60 FPS graph target for a steadier display")
    if spectrum_fill:
        tips.append("disable Spectrum Gradient Fill to cut full-screen paint cost")
    if not low_end_mode:
        tips.append("enable Low-End CPU Mode if glass still stutters (Rust DSP stays active)")
    if theme == "macos27_glass":
        tips.append("Glass 2.0 adds per-card native blur, so 120 FPS is best-effort")
    if not tips:
        tips.append("close unused dialogs and lower Ambient Glow")
    status = "Near target" if ratio >= 0.70 else "Below target"
    color = "#ff9500" if ratio >= 0.70 else "#ff3b30"
    return (status, "Try: " + "; ".join(tips[:4]) + ".", color)