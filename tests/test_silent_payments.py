import json
import os
from io import BytesIO

import pytest
from embit import bip32, ec, hashes, script
from embit.psbt import PSBT, DerivationPath, InputScope, OutputScope
from embit.transaction import SIGHASH, Transaction, TransactionInput, TransactionOutput

from base import FlowTest, FlowStep

from seedsigner.helpers import silent_payments as sp
from seedsigner.models.psbt_parser import PSBTParser, PSBTSeedCannotSignError, PSBTSilentPaymentError
from seedsigner.models.seed import Seed
from seedsigner.models.settings import SettingsConstants
from seedsigner.views import psbt_views
from seedsigner.views.view import MainMenuView


with open(os.path.join(os.path.dirname(__file__), "data", "silent_payments_vectors.json")) as f:
    VECTORS = json.load(f)

SEED = Seed(["abandon"] * 11 + ["about"])

# Receiver keys; only the public halves ever reach the signer
SCAN_KEY = ec.PrivateKey(bytes([0x11]) * 32)
SPEND_KEY = ec.PrivateKey(bytes([0x22]) * 32)
SP_INFO = SCAN_KEY.sec() + SPEND_KEY.sec()

SCRIPT_TYPES = {"p2wpkh": 84, "p2sh-p2wpkh": 49, "p2pkh": 44, "p2tr": 86}



@pytest.mark.parametrize("vector", VECTORS["bip352_sending"], ids=lambda v: v["comment"])
def test_bip352_sending_vectors(vector):
    recipients = []
    for scan_key, spend_key, count, address in vector["recipients"]:
        recipients += [(bytes.fromhex(scan_key), bytes.fromhex(spend_key))] * count
        assert sp.encode_address(bytes.fromhex(scan_key), bytes.fromhex(spend_key)) == address
    outpoint = min(bytes.fromhex(txid)[::-1] + vout.to_bytes(4, "little") for txid, vout in vector["outpoints"])
    a_sum = int(vector["a_sum"], 16)

    if vector["outputs"] == [[]]:
        with pytest.raises(sp.SilentPaymentError):
            sp.compute_output_keys(a_sum, outpoint, recipients)
        return

    computed = sorted(key.hex() for key in sp.compute_output_keys(a_sum, outpoint, recipients))
    assert computed in [sorted(expected) for expected in vector["outputs"]]



@pytest.mark.parametrize("vector", VECTORS["bip374_generate_proof"], ids=lambda v: v["comment"])
def test_bip374_generate_proof_vectors(vector):
    def point(value):
        return bytes(33) if value == "INFINITY" else bytes.fromhex(value)

    args = dict(
        a=int(vector["scalar_a"], 16),
        B=point(vector["point_B"]),
        r=bytes.fromhex(vector["auxrand_r"]),
        G=point(vector["point_G"]),
        m=bytes.fromhex(vector["message"]),
    )
    if vector["result_proof"] == "INVALID":
        with pytest.raises(ValueError):
            sp.generate_dleq_proof(**args)
    else:
        assert sp.generate_dleq_proof(**args).hex() == vector["result_proof"]



def test_bip375_input_proof_vectors():
    for v in VECTORS["bip375_input_proofs"]:
        A, B, C, proof = (bytes.fromhex(v[k]) for k in ("A", "B", "C", "proof"))
        assert sp.verify_dleq_proof(A, B, C, proof)
        assert not sp.verify_dleq_proof(A, B, C, proof[:-1] + bytes([proof[-1] ^ 1]))



def build_psbt(script_types=("p2wpkh",), num_sp_outputs=1, seed=SEED) -> PSBT:
    """An unsigned PSBTv2 paying SP_INFO, with one input per entry in script_types"""
    root = bip32.HDKey.from_seed(seed.seed_bytes)
    psbt = PSBT(version=2)
    psbt.tx_version = 2
    psbt.locktime = 0
    psbt.unknown = {b"\x06": b"\x03"}

    for i, script_type in enumerate(script_types):
        path = bip32.parse_path(f"m/{SCRIPT_TYPES[script_type]}h/0h/0h/0/{i}")
        pub = root.derive(path).key.get_public_key()
        derivation = DerivationPath(root.my_fingerprint, path)
        redeem_script = None
        if script_type == "p2wpkh":
            script_pubkey = script.p2wpkh(pub)
        elif script_type == "p2sh-p2wpkh":
            redeem_script = script.p2wpkh(pub)
            script_pubkey = script.p2sh(redeem_script)
        elif script_type == "p2pkh":
            script_pubkey = script.p2pkh(pub)
        else:
            script_pubkey = script.p2tr(pub)

        previous = Transaction(
            vin=[TransactionInput(bytes([i + 1]) * 32, 0)],
            vout=[TransactionOutput(100_000, script_pubkey)],
        )
        inp = InputScope(unknown={})
        inp.txid = previous.txid()
        inp.vout = 0
        inp.sequence = 0xfffffffd
        inp.redeem_script = redeem_script
        if script_type == "p2pkh":
            inp.non_witness_utxo = previous
        else:
            inp.witness_utxo = previous.vout[0]
        if script_type == "p2tr":
            inp.taproot_bip32_derivations[pub] = ([], derivation)
        else:
            inp.bip32_derivations[pub] = derivation
        psbt.inputs.append(inp)

    for _ in range(num_sp_outputs):
        out = OutputScope(unknown={})
        out.value = 96_000 // num_sp_outputs
        out.unknown = {sp.PSBT_OUT_SP_V0_INFO: SP_INFO}
        psbt.outputs.append(out)

    return PSBT.parse(psbt.serialize())


def parse(psbt: PSBT) -> PSBTParser:
    return PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)


def receiver_expected_keys(psbt: PSBT, count: int) -> list:
    """What the receiver's scan would find, using only public input keys"""
    A_sum = None
    for inp in psbt.inputs:
        if inp.is_taproot:
            A = b"\x02" + inp.utxo.script_pubkey.data[2:]
        else:
            A = list(inp.bip32_derivations)[0].sec()
        A_sum = A if A_sum is None else sp.point_add(A_sum, A)
    outpoint = min(inp.txid[::-1] + inp.vout.to_bytes(4, "little") for inp in psbt.inputs)
    input_hash = int.from_bytes(hashes.tagged_hash("BIP0352/Inputs", outpoint + A_sum), "big")
    shared = sp.point_mul(sp.point_mul(A_sum, int.from_bytes(SCAN_KEY.secret, "big")), input_hash)
    keys = []
    for k in range(count):
        t_k = int.from_bytes(hashes.tagged_hash("BIP0352/SharedSecret", shared + k.to_bytes(4, "big")), "big")
        d = (int.from_bytes(SPEND_KEY.secret, "big") + t_k) % sp.ORDER
        keys.append(ec.PrivateKey(d.to_bytes(32, "big")).sec()[1:])
    return keys


@pytest.mark.parametrize("script_types", [
    ("p2wpkh",),
    ("p2sh-p2wpkh",),
    ("p2pkh",),
    ("p2tr",),
    ("p2tr", "p2tr", "p2tr", "p2tr"),
    ("p2wpkh", "p2wpkh", "p2wpkh"),
])
def test_parse_and_sign(script_types):
    original = build_psbt(script_types, num_sp_outputs=2)
    before = original.serialize()
    parser = parse(original)

    # The caller's psbt is left alone; the parser holds the completed copy
    assert original.serialize() == before
    signed = PSBT.parse(parser.psbt.serialize())

    address = sp.encode_address(SCAN_KEY.sec(), SPEND_KEY.sec(), mainnet=False)
    assert address.startswith("tsp1q")
    assert parser.destination_addresses == [address, address]
    assert parser.spend_amount == 96_000

    # The receiver finds both outputs
    found = [out.script_pubkey.data[2:] for out in signed.outputs]
    assert sorted(found) == sorted(receiver_expected_keys(signed, 2))

    # Global share and a valid proof for it; outputs are now frozen
    A_sum = None
    for inp in signed.inputs:
        A = b"\x02" + inp.utxo.script_pubkey.data[2:] if inp.is_taproot else list(inp.bip32_derivations)[0].sec()
        A_sum = A if A_sum is None else sp.point_add(A_sum, A)
    share = signed.unknown[sp.PSBT_GLOBAL_SP_ECDH_SHARE + SCAN_KEY.sec()]
    proof = signed.unknown[sp.PSBT_GLOBAL_SP_DLEQ + SCAN_KEY.sec()]
    assert sp.verify_dleq_proof(A_sum, SCAN_KEY.sec(), share, proof)
    assert signed.unknown[sp.PSBT_GLOBAL_TX_MODIFIABLE] == b"\x00"

    signed.sign_with(parser.root)
    assert PSBTParser.sig_count(signed) == len(script_types)


def test_change_is_still_recognized():
    psbt = build_psbt()
    root = bip32.HDKey.from_seed(SEED.seed_bytes)
    path = bip32.parse_path("m/84h/0h/0h/1/0")
    pub = root.derive(path).key.get_public_key()
    change = OutputScope(unknown={})
    change.value = 3_000
    change.script_pubkey = script.p2wpkh(pub)
    change.bip32_derivations[pub] = DerivationPath(root.my_fingerprint, path)
    psbt.outputs.append(change)

    parser = parse(PSBT.parse(psbt.serialize()))

    assert parser.change_amount == 3_000
    assert parser.spend_amount == 96_000
    assert parser.fee_amount == 1_000


def mutate_bad_vout(psbt):
    psbt.inputs[0].witness_utxo = None
    psbt.inputs[0].non_witness_utxo = Transaction(vin=[TransactionInput(bytes([9]) * 32, 0)], vout=[TransactionOutput(1, script.Script(b"\x6a"))])

def mutate_missing_derivation(psbt):
    psbt.inputs[0].bip32_derivations.clear()

def mutate_foreign_input(psbt):
    psbt.inputs[1].witness_utxo = TransactionOutput(100_000, script.p2wpkh(SPEND_KEY.get_public_key()))

def mutate_sighash(psbt):
    psbt.inputs[0].sighash_type = SIGHASH.SINGLE

def mutate_substituted_script(psbt):
    psbt.outputs[0].script_pubkey = script.Script(b"\x51\x20" + SPEND_KEY.xonly())

def mutate_bad_length(psbt):
    psbt.outputs[0].unknown[sp.PSBT_OUT_SP_V0_INFO] = SP_INFO[:-1]

def mutate_bad_key(psbt):
    psbt.outputs[0].unknown[sp.PSBT_OUT_SP_V0_INFO] = bytes(66)

def mutate_multi_party(psbt):
    psbt.inputs[0].unknown[sp.PSBT_IN_SP_ECDH_SHARE + SCAN_KEY.sec()] = SPEND_KEY.sec()

def mutate_sp_change(psbt):
    psbt.outputs[0].bip32_derivations = dict(psbt.inputs[0].bip32_derivations)

def mutate_version_0(psbt):
    psbt.outputs[0].script_pubkey = script.p2tr(SPEND_KEY.get_public_key())
    psbt.version = None


@pytest.mark.parametrize("mutate", [
    mutate_bad_vout,
    mutate_missing_derivation,
    mutate_foreign_input,
    mutate_sighash,
    mutate_substituted_script,
    mutate_bad_length,
    mutate_bad_key,
    mutate_multi_party,
    mutate_sp_change,
])
def test_rejected(mutate):
    psbt = build_psbt(("p2wpkh", "p2wpkh"))
    mutate(psbt)
    with pytest.raises(PSBTSilentPaymentError):
        parse(psbt)


def test_wrong_seed_is_not_reported_as_a_silent_payment_problem():
    psbt = build_psbt(seed=Seed(["zoo"] * 11 + ["wrong"]))
    with pytest.raises(PSBTSeedCannotSignError):
        parse(psbt)


def test_version_0_is_rejected():
    psbt = build_psbt()
    mutate_version_0(psbt)
    with pytest.raises(sp.SilentPaymentError):
        sp.add_silent_payment_outputs(psbt, bip32.HDKey.from_seed(SEED.seed_bytes))



class TestSilentPaymentFlows(FlowTest):

    def flow_to_psbt(self, psbt):
        """A scanned psbt, then the user picks the already loaded seed"""
        self.controller.storage.set_pending_seed(SEED)
        self.controller.storage.finalize_pending_seed()
        self.settings.set_value(SettingsConstants.SETTING__NETWORK, SettingsConstants.REGTEST)
        self.controller.psbt = psbt

        return [FlowStep(psbt_views.PSBTSelectSeedView, screen_return_value=0)]

    def test_send(self):
        self.run_sequence(self.flow_to_psbt(build_psbt()) + [
            FlowStep(psbt_views.PSBTOverviewView),
            FlowStep(psbt_views.PSBTWarningView, screen_return_value=0),  # no change
            FlowStep(psbt_views.PSBTWarningView, is_redirect=True),
            FlowStep(psbt_views.PSBTMathView),
            FlowStep(psbt_views.PSBTAddressDetailsView, button_data_selection=0),
            FlowStep(psbt_views.PSBTFinalizeView, button_data_selection=psbt_views.PSBTFinalizeView.APPROVE_PSBT),
            FlowStep(psbt_views.PSBTSignedQRDisplayView, before_run=self.check_signed_psbt),
            FlowStep(MainMenuView),
        ])

    def check_signed_psbt(self, view):
        signed = PSBT.parse(self.controller.psbt.serialize())
        assert signed.version == 2
        assert sp.PSBT_GLOBAL_SP_DLEQ + SCAN_KEY.sec() in signed.unknown
        assert sp.PSBT_OUT_SP_V0_INFO in signed.outputs[0].unknown
        assert PSBTParser.sig_count(signed) == 1

    def test_wrong_seed_returns_to_seed_selection(self):
        psbt = build_psbt(seed=Seed(["zoo"] * 11 + ["wrong"]))

        self.run_sequence(self.flow_to_psbt(psbt) + [
            FlowStep(psbt_views.PSBTOverviewView, is_redirect=True),
            FlowStep(psbt_views.PSBTSeedCannotSignView, screen_return_value=0),
            FlowStep(psbt_views.PSBTSelectSeedView),
        ])

    def test_unsupported_psbt_is_discarded(self):
        psbt = build_psbt()
        mutate_sighash(psbt)

        self.run_sequence(self.flow_to_psbt(psbt) + [
            FlowStep(psbt_views.PSBTOverviewView, is_redirect=True),
            FlowStep(psbt_views.PSBTSilentPaymentFailedView, screen_return_value=0),
            FlowStep(MainMenuView),
        ])
