from decimal import Decimal
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from base import BaseTest
from seedsigner.gui.renderer import Renderer
from seedsigner.gui.screens.psbt_screens import PSBTMathScreen


class TestPSBTMathScreen(BaseTest):
    @pytest.mark.parametrize(
        "total,fee,expected_fee",
        [
            (1_000_000, 1_234, "1,234"),
            (1_000_001, 1, "0.00000001"),
            (1_200_000, 1_234, "0.00001234"),
            (1_200_000, 0, "0.00000000"),
        ],
    )
    def test_fee_uses_same_unit_as_transaction_amounts(self, monkeypatch, total, fee, expected_fee):
        canvas = Image.new("RGB", (240, 240))
        renderer = SimpleNamespace(
            canvas=canvas, draw=ImageDraw.Draw(canvas),
            canvas_width=240, canvas_height=240,
        )
        monkeypatch.setattr(Renderer, "get_instance", lambda: renderer)
        recipient = total // 2
        screen = PSBTMathScreen(
            input_amount=total, spend_amount=recipient, fee_amount=fee,
            change_amount=total - recipient - fee, num_inputs=1, num_recipients=1,
        )

        assert screen.fee_amount.strip() == expected_fee
        total, recipient, fee, change = (
            Decimal(value.strip().replace(",", ""))
            for value in (screen.input_amount, screen.spend_amount, screen.fee_amount, screen.change_amount)
        )
        assert total == recipient + fee + change
