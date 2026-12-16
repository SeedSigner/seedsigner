from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from base import BaseTest
from seedsigner.gui.components import BtcAmount
from seedsigner.gui.renderer import Renderer
from seedsigner.models.settings import Settings, SettingsConstants


class TestBtcAmountFit(BaseTest):
    @pytest.mark.parametrize(
        "total,expected",
        [
            (9_999_999_999, "99.99999999"),
            (10_000_000_000, "100.0"),
            (10_000_000_001, "100.00000001"),
            (999_900_000_001, "9,999.00000001"),
            (2_099_999_999_999_999, "20,999,999.99..."),
        ],
    )
    def test_btc_digits_are_kept_when_they_fit(self, monkeypatch, total, expected):
        Settings.get_instance().set_value(
            SettingsConstants.SETTING__BTC_DENOMINATION, SettingsConstants.BTC_DENOMINATION__BTC,
        )
        canvas = Image.new("RGB", (240, 240))
        renderer = SimpleNamespace(
            canvas=canvas, draw=ImageDraw.Draw(canvas), canvas_width=240, canvas_height=240,
        )
        monkeypatch.setattr(Renderer, "get_instance", lambda: renderer)
        drawn = []
        real_text = ImageDraw.ImageDraw.text

        def record_text(self, xy, text, *args, **kwargs):
            if text[:1].isdigit():
                drawn.append(text)
            return real_text(self, xy, text, *args, **kwargs)

        monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
        amount = BtcAmount(total_sats=total, screen_y=0)
        amount.render()
        assert drawn == [expected]
        assert amount.paste_image.width <= canvas.width
