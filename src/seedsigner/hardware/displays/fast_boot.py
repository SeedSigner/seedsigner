"""Static non-interactive splash; no seed, camera, RNG or network access."""
import json
import os

_early_display = None
_panel_config = "st7789_240x240"
_asset_dir = os.path.join(os.path.dirname(__file__), "..", "..", "resources", "img")


def splash_asset_name(show_partners):
    return "fast_boot_partner.png" if show_partners else "fast_boot.png"


def _read_display_preferences():
    # Match the original device's defaults without initializing the Settings singleton
    # ahead of its normal Controller/MicroSD startup sequence.
    if os.uname().nodename != "seedsigner-os":
        return None
    try:
        with open("/mnt/microsd/settings.json", "r") as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    if not isinstance(data, dict):
        return None
    if data.get("display_config", _panel_config) != _panel_config:
        return None
    return (data.get("partner_logos", "E") == "E", data.get("color_inverted", "D") == "E")


def show_early_splash():
    """Initialize the original display once in the main process; no background writer."""
    global _early_display
    if _early_display is not None:
        return
    preferences = _read_display_preferences()
    if preferences is None:
        return
    partners, inverted = preferences
    # Use the original driver's tested on-device pixel conversion, avoiding
    # any host/target byte-order or Pillow-version differences.
    from PIL import Image
    asset = os.path.join(_asset_dir, "logo_black_240.png")
    with Image.open(asset) as image:
        if image.size != (240, 240):
            raise ValueError("Fast Boot asset dimensions are invalid")
        frame = image.convert("RGBA")
        background = Image.new("RGB", (240, 240), "black")
        background.paste(frame, (0, -56 if partners else 0), frame)
        frame = background

    from seedsigner.hardware.displays.ST7789 import ST7789
    display = ST7789(_width=240, _height=240)
    try:
        if inverted:
            display.invert()
        display.show_image(frame, 0, 0)
    except Exception:
        display.cleanup()
        raise
    _early_display = display


def claim_early_display(display_type, width, height):
    """Transfer the sole SPI driver to the renderer exactly once."""
    global _early_display
    display, _early_display = _early_display, None
    if display is None:
        return None
    if (display_type, width, height) == ("st7789", 240, 240):
        return display
    display.cleanup()
    return None
