from unittest.mock import MagicMock, patch

import pytest
from PIL import Image, ImageDraw

# Install the hardware mocks before importing SeedSigner.
from base import BaseTest

from seedsigner.gui.components import SeedSignerIconConstants
from seedsigner.gui.renderer import Renderer
from seedsigner.gui.screens.screen import RET_CODE__BACK_BUTTON
from seedsigner.gui.screens.seed_screens import (
    SeedBIP85SelectChildIndexScreen,
    SeedExportXpubCustomDerivationScreen,
)
from seedsigner.hardware.buttons import HardwareButtons, HardwareButtonsConstants as Buttons


class TestCustomDerivationKeyboard(BaseTest):
    def build_screen(self, screen_class, initial_value, events):
        renderer = MagicMock()
        renderer.canvas_width = renderer.canvas_height = 240
        renderer.canvas = Image.new("RGB", (240, 240))
        renderer.draw = ImageDraw.Draw(renderer.canvas)

        inputs = iter(events)

        # HardwareButtons.wait_for only delivers keys the screen asks for.
        def wait_for(allowed):
            for event in inputs:
                if event in allowed:
                    return event
            pytest.fail("The screen did not accept the remaining button presses")

        hardware = MagicMock()
        hardware.wait_for.side_effect = wait_for
        with (
            patch.object(Renderer, "get_instance", return_value=renderer),
            patch.object(HardwareButtons, "get_instance", return_value=hardware),
        ):
            return screen_class(initial_value=initial_value)

    @pytest.fixture(autouse=True)
    def directional_buttons(self):
        with patch.object(
            Buttons, "KEYS__LEFT_RIGHT_UP_DOWN",
            [Buttons.KEY_LEFT, Buttons.KEY_RIGHT, Buttons.KEY_UP, Buttons.KEY_DOWN],
        ):
            yield

    @pytest.mark.parametrize("select_key", [Buttons.KEY_PRESS, Buttons.KEY1])
    def test_selects_highlighted_character_and_saves(self, select_key):
        screen = self.build_screen(
            SeedExportXpubCustomDerivationScreen, "m/",
            [Buttons.KEY_DOWN, select_key, Buttons.KEY3],
        )

        assert screen.display() == "m/4"

    def test_upper_right_button_does_not_activate_the_back_button(self):
        screen = self.build_screen(
            SeedExportXpubCustomDerivationScreen, "m/",
            [Buttons.KEY_UP, Buttons.KEY1, Buttons.KEY_PRESS],
        )

        assert screen.display() == RET_CODE__BACK_BUTTON

    def test_upper_right_button_applies_the_selected_delete_key(self):
        screen = self.build_screen(
            SeedExportXpubCustomDerivationScreen, "m/4",
            [Buttons.KEY1, Buttons.KEY3],
        )
        screen.keyboard.set_selected_key(selected_letter="DEL")

        assert screen.display() == "m/"

    def test_add_button_is_visible_between_the_path_field_and_save(self):
        screen = self.build_screen(
            SeedExportXpubCustomDerivationScreen, "m/", [Buttons.KEY3],
        )
        add_button = next(
            component for component in screen.components
            if getattr(component, "icon_name", None) == SeedSignerIconConstants.PLUS
        )

        assert add_button.screen_y >= screen.text_entry_display.rect[3]
        assert add_button.screen_y + add_button.height <= screen.save_button.screen_y

    def test_other_keyboards_do_not_capture_the_upper_right_button(self):
        screen = self.build_screen(
            SeedBIP85SelectChildIndexScreen, "2",
            [Buttons.KEY1, Buttons.KEY3],
        )

        assert screen.display() == "2"
        assert Buttons.KEY1 not in screen.hw_inputs.wait_for.call_args.args[0]
