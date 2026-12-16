"""Inspect a scanned transaction without entering the PSBT signing flow."""

from gettext import gettext as _
from textwrap import wrap

from embit.base import EmbitError
from embit.networks import NETWORKS

from seedsigner.gui.screens.psbt_screens import PSBTReviewScreen
from seedsigner.gui.screens.screen import RET_CODE__BACK_BUTTON, ButtonListScreen, ButtonOption
from seedsigner.models.psbt_review import fee_amount, input_amount, output_seed_match
from seedsigner.models.settings import SettingsConstants
from seedsigner.views.view import BackStackView, Destination, MainMenuView, View


class PSBTReviewSelectSeedView(View):
    WITHOUT_SEED = ButtonOption("Review without seed")

    def run(self):
        network = self.settings.get_value(SettingsConstants.SETTING__NETWORK)
        buttons = [self.WITHOUT_SEED]
        buttons += [ButtonOption(seed.get_fingerprint(network)) for seed in self.controller.storage.seeds]
        selected = self.run_screen(ButtonListScreen, title=_("Check with seed"), button_data=buttons)
        if selected == RET_CODE__BACK_BUTTON:
            return Destination(BackStackView)
        return Destination(PSBTReviewView, view_args={"seed_num": selected - 1 if selected else None})


class PSBTReviewView(View):
    INPUTS = ButtonOption("View inputs")
    OUTPUTS = ButtonOption("View outputs")
    DONE = ButtonOption("Done")

    def __init__(self, seed_num=None):
        super().__init__()
        self.seed_num = seed_num

    def run(self):
        psbt = self.controller.psbt
        if psbt is None:
            return Destination(MainMenuView)

        fee = fee_amount(psbt)
        lines = [
            _("Inputs: {}").format(len(psbt.inputs)),
            _("Outputs: {}").format(len(psbt.outputs)),
            _("PSBT fee: {} sats").format(f"{fee:,}") if fee is not None else _("Fee unavailable"),
        ]
        buttons = []
        if psbt.inputs:
            buttons.append(self.INPUTS)
        if psbt.outputs:
            buttons.append(self.OUTPUTS)
        if not buttons:
            buttons.append(self.DONE)
        selected = self.run_screen(
            PSBTReviewScreen, title=_("Read-only review"), lines=tuple(lines), button_data=buttons
        )
        if selected == RET_CODE__BACK_BUTTON:
            return Destination(BackStackView)
        if buttons[selected] == self.DONE:
            return Destination(MainMenuView)
        return Destination(PSBTReviewDetailView, view_args={
            "seed_num": self.seed_num,
            "is_input": buttons[selected] == self.INPUTS,
        })


class PSBTReviewDetailView(View):
    NEXT = ButtonOption("Next")
    DONE = ButtonOption("Done")
    HEX_CHARS_PER_PAGE = 88

    def __init__(self, is_input, seed_num=None, index=0, page=0):
        super().__init__()
        self.is_input = is_input
        self.seed_num = seed_num
        self.index = index
        self.page = page

    def run(self):
        psbt = self.controller.psbt
        if psbt is None:
            return Destination(MainMenuView)

        index = self.index
        has_next_page = False
        if self.is_input:
            count = len(psbt.inputs)
            scope = psbt.inputs[index]
            txin = scope.vin
            title = _("Input {}/{}").format(index + 1, count)
            amount = input_amount(scope, txin)
            lines = [
                _("Previous output: {}").format(txin.vout),
                _("PSBT value: {} sats").format(f"{amount:,}") if amount is not None else _("Value unavailable"),
                _("Previous transaction ID"),
            ]
            detail = txin.txid.hex()
        else:
            count = len(psbt.outputs)
            scope = psbt.outputs[index]
            txout = scope.vout
            title = _("Output {}/{}").format(index + 1, count)
            lines = [
                _("{} sats").format(f"{txout.value:,}"),
                self._ownership(scope, txout.script_pubkey),
            ]
            network = self.settings.get_value(SettingsConstants.SETTING__NETWORK)
            try:
                detail = txout.script_pubkey.address(NETWORKS[SettingsConstants.map_network_to_embit(network)])
            except (EmbitError, ValueError):
                hex_data = txout.script_pubkey.data.hex()
                page_size = self.HEX_CHARS_PER_PAGE
                pages = max(1, (len(hex_data) + page_size - 1) // page_size)
                has_next_page = self.page + 1 < pages
                lines.append(_("Script hex {}/{}").format(self.page + 1, pages) if hex_data else _("Empty script"))
                detail = hex_data[self.page * page_size:(self.page + 1) * page_size]

        has_next_output = self.is_input and bool(psbt.outputs)
        has_next = has_next_page or index + 1 < count or has_next_output
        selected = self.run_screen(
            PSBTReviewScreen,
            title=title,
            lines=tuple(lines),
            detail="\n".join(wrap(detail, width=22)),
            button_data=[self.NEXT if has_next else self.DONE],
        )
        if selected == RET_CODE__BACK_BUTTON:
            return Destination(BackStackView)
        if not has_next:
            return Destination(MainMenuView)

        args = {"seed_num": self.seed_num, "is_input": self.is_input, "index": index}
        if has_next_page:
            args["page"] = self.page + 1
        elif index + 1 < count:
            args["index"] = index + 1
        else:
            args.update(is_input=False, index=0)
        return Destination(PSBTReviewDetailView, view_args=args)

    def _ownership(self, scope, script_pubkey):
        if self.seed_num is not None:
            seed = self.controller.storage.seeds[self.seed_num]
            network = self.settings.get_value(SettingsConstants.SETTING__NETWORK)
            match = output_seed_match(scope, script_pubkey, seed, network)
            if match == "single":
                return _("Matches seed {}").format(seed.get_fingerprint(network))
            if match == "cosigner":
                return _("{} is a cosigner").format(seed.get_fingerprint(network))
        return _("Ownership unverified")
