from types import SimpleNamespace
from unittest.mock import patch

import pytest

# Load the test hardware stubs before importing screen classes.
from base import BaseTest

from embit import bip39
from qrcode import QRCode, constants, util
from seedsigner.gui.screens.screen import BaseScreen, WarningEdgesMixin
from seedsigner.gui.screens.seed_screens import (
    SeedTranscribeSeedQRWholeQRScreen,
    SeedTranscribeSeedQRZoomedInScreen,
)
from seedsigner.helpers.qr import QR
from seedsigner.models.decode_qr import DecodeQR, DecodeQRStatus
from seedsigner.models.encode_qr import CompactSeedQrEncoder, SeedQrEncoder


class TestSeedQRTranscription(BaseTest):
    @pytest.mark.parametrize(
        "entropy_bytes,encoder,modules,mode,ecc",
        [
            (16, SeedQrEncoder, 25, util.MODE_NUMBER, constants.ERROR_CORRECT_Q),
            (32, SeedQrEncoder, 29, util.MODE_NUMBER, constants.ERROR_CORRECT_M),
            (16, CompactSeedQrEncoder, 21, util.MODE_8BIT_BYTE, constants.ERROR_CORRECT_L),
            (32, CompactSeedQrEncoder, 25, util.MODE_8BIT_BYTE, constants.ERROR_CORRECT_L),
        ],
    )
    def test_whole_and_zoomed_screens_encode_the_same_grid(self, entropy_bytes, encoder, modules, mode, ecc):
        mnemonic = bip39.mnemonic_from_bytes(bytes(range(entropy_bytes))).split()
        data = encoder(mnemonic=mnemonic).next_part()
        symbols = []

        def record_symbol(*args, **kwargs):
            symbol = QRCode(*args, **kwargs)
            symbols.append(symbol)
            return symbol

        # Supply dimensions without invoking hardware-dependent screen setup.
        def whole_screen_setup(screen):
            screen.canvas_width = 240
            screen.buttons = [SimpleNamespace(screen_y=214)]
            screen.top_nav = SimpleNamespace(height=48)
            screen.paste_images = []

        def zoom_screen_setup(screen):
            screen.canvas_width = screen.canvas_height = 240

        with (
            patch("seedsigner.helpers.qr.qrcode.QRCode", side_effect=record_symbol),
            patch.object(WarningEdgesMixin, "__post_init__", whole_screen_setup),
            patch.object(BaseScreen, "__post_init__", zoom_screen_setup),
        ):
            whole = SeedTranscribeSeedQRWholeQRScreen(qr_data=data, num_modules=modules)
            zoom = SeedTranscribeSeedQRZoomedInScreen(qr_data=data, num_modules=modules)

        assert whole.paste_images[0][0].width > 0
        assert zoom.qr_image.width == (modules + 2 * zoom.num_qr_border_modules) * zoom.pixels_per_module
        overview, detail = symbols
        assert overview.modules == detail.modules
        for symbol in symbols:
            assert symbol.modules_count == modules
            assert symbol.error_correction == ecc
            assert [part.mode for part in symbol.data_list] == [mode]

        # Decode the actual generated matrix with a standard white quiet zone.
        overview.border = 4
        image = overview.make_image().get_image().convert("RGB")
        decoder = DecodeQR()
        assert decoder.add_image(image) == DecodeQRStatus.COMPLETE
        assert decoder.get_seed_phrase() == mnemonic

    def test_generic_numeric_qr_keeps_default_error_correction(self):
        original = QRCode
        with patch("seedsigner.helpers.qr.qrcode.QRCode", side_effect=original) as factory:
            QR().qrimage("0" * 48)
        assert factory.call_args.kwargs["error_correction"] == constants.ERROR_CORRECT_L
