from decimal import Decimal
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from base import BaseTest
from seedsigner.gui.components import BtcAmount
from seedsigner.gui.renderer import Renderer
from seedsigner.models.settings import Settings, SettingsConstants


class TestBtcAmount(BaseTest):
    @pytest.mark.parametrize(
        "total,expected",
        [
            (999_999, ("999,999",)),
            (1_000_000, ("0.01",)),
            (1_000_001, ("0.01", "|", "1")),
            (1_000_999, ("0.01", "|", "999")),
            (1_001_000, ("0.01", "|", "1,000")),
            (1_999_999, ("0.01", "|", "999,999")),
            (2_000_000, ("0.02",)),
            (100_000_001, ("1.00", "|", "1")),
            (9_999_999_999, ("99.99", "|", "999,999")),
            (10_000_000_000, ("100.0",)),
        ],
    )
    def test_hybrid_amount_draws_exact_satoshi_remainder(self, monkeypatch, total, expected):
        settings = Settings.get_instance()
        settings.set_value(
            SettingsConstants.SETTING__BTC_DENOMINATION,
            SettingsConstants.BTC_DENOMINATION__BTCSATSHYBRID,
        )
        canvas = Image.new("RGB", (240, 240))
        renderer = SimpleNamespace(
            canvas=canvas, draw=ImageDraw.Draw(canvas), canvas_width=240, canvas_height=240,
        )
        monkeypatch.setattr(Renderer, "get_instance", lambda: renderer)

        drawn = []
        real_text = ImageDraw.ImageDraw.text

        def record_text(self, xy, text, *args, **kwargs):
            if text == "|" or any(character.isdecimal() for character in text):
                drawn.append(text)
            return real_text(self, xy, text, *args, **kwargs)

        monkeypatch.setattr(ImageDraw.ImageDraw, "text", record_text)
        BtcAmount(total_sats=total, screen_y=0).render()

        assert tuple(drawn) == expected
        if len(drawn) == 3:
            btc, _, sats = drawn
            assert Decimal(btc.replace(",", "")) * 100_000_000 + int(sats.replace(",", "")) == total
