import json
from pathlib import Path
import pytest

from embit import bip32, ec, hashes, script
from embit.psbt import PSBT, DerivationPath, InputScope, OutputScope
from embit.transaction import SIGHASH, Transaction, TransactionInput, TransactionOutput, Witness

from base import FlowTest, FlowStep
from seedsigner.helpers import silent_payments as sp
from seedsigner.models.psbt_parser import (
    PSBTParser,
    PSBTSeedCannotSignError,
    PSBTSilentPaymentError,
)
from seedsigner.models.seed import Seed
from seedsigner.models.settings import SettingsConstants
from seedsigner.views import psbt_views
from seedsigner.views.view import MainMenuView


VECTORS_PATH = Path(__file__).parent / "data" / "silent_payments_vectors.json"
VECTORS = json.loads(VECTORS_PATH.read_text())

SEED = Seed(["abandon"] * 11 + ["about"])
OTHER_SEED = Seed(["zoo"] * 11 + ["wrong"])
ROOT = bip32.HDKey.from_seed(SEED.seed_bytes)
OTHER_ROOT = bip32.HDKey.from_seed(OTHER_SEED.seed_bytes)

# Deterministic receiver scan & spend keys for unit/flow tests
SCAN_PRIV = ec.PrivateKey((0x1111).to_bytes(32, "big"))
SPEND_PRIV = ec.PrivateKey((0x2222).to_bytes(32, "big"))
SCAN_KEY = SCAN_PRIV.get_public_key()
SPEND_KEY = SPEND_PRIV.get_public_key()

SCAN_PRIV_2 = ec.PrivateKey((0x3333).to_bytes(32, "big"))
SPEND_PRIV_2 = ec.PrivateKey((0x4444).to_bytes(32, "big"))
SCAN_KEY_2 = SCAN_PRIV_2.get_public_key()
SPEND_KEY_2 = SPEND_PRIV_2.get_public_key()


def _funding_tx(output_script: script.Script, value: int, seed_byte: int = 1) -> Transaction:
    prev_in = TransactionInput(bytes([seed_byte]) * 32, 0)
    return Transaction(version=2, vin=[prev_in], vout=[TransactionOutput(value, output_script)])


def _build_input(
    root: bip32.HDKey,
    script_type: str,
    index: int = 0,
    value: int = 100_000,
    zero_fingerprint: bool = False,
) -> InputScope:
    fp = b"\x00\x00\x00\x00" if zero_fingerprint else root.my_fingerprint
    if script_type == "p2wpkh":
        path = [84 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 0, index]
        child = root.derive(path)
        pub = child.get_public_key()
        spk = script.p2wpkh(pub)
        inp = InputScope(unknown={})
        inp.txid = bytes([index + 1]) * 32
        inp.vout = index
        inp.sequence = 0xFFFFFFFD
        inp.witness_utxo = TransactionOutput(value, spk)
        inp.bip32_derivations[pub] = DerivationPath(fp, path)
        return inp

    if script_type == "p2sh-p2wpkh":
        path = [49 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 0, index]
        child = root.derive(path)
        pub = child.get_public_key()
        redeem = script.p2wpkh(pub)
        spk = script.p2sh(redeem)
        inp = InputScope(unknown={})
        inp.txid = bytes([index + 11]) * 32
        inp.vout = index
        inp.sequence = 0xFFFFFFFD
        inp.witness_utxo = TransactionOutput(value, spk)
        inp.redeem_script = redeem
        inp.bip32_derivations[pub] = DerivationPath(fp, path)
        return inp

    if script_type == "p2pkh":
        path = [44 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 0, index]
        child = root.derive(path)
        pub = child.get_public_key()
        spk = script.p2pkh(pub)
        prev_tx = _funding_tx(spk, value, seed_byte=index + 21)
        inp = InputScope(unknown={})
        inp.txid = prev_tx.txid()
        inp.vout = 0
        inp.sequence = 0xFFFFFFFD
        inp.non_witness_utxo = prev_tx
        inp.bip32_derivations[pub] = DerivationPath(fp, path)
        return inp

    if script_type == "p2tr":
        path = [86 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 0, index]
        child = root.derive(path)
        pub = child.get_public_key()
        tweaked = child.key.taproot_tweak(b"")
        spk = script.Script(b"\x51\x20" + tweaked.xonly())
        inp = InputScope(unknown={})
        inp.txid = bytes([index + 31]) * 32
        inp.vout = index
        inp.sequence = 0xFFFFFFFD
        inp.witness_utxo = TransactionOutput(value, spk)
        inp.taproot_internal_key = pub
        inp.taproot_bip32_derivations[pub] = ([], DerivationPath(fp, path))
        return inp

    raise ValueError(f"Unsupported script_type {script_type}")


def build_sp_psbt(
    input_types=("p2wpkh",),
    recipients=((SCAN_KEY.sec(), SPEND_KEY.sec()),),
    seed: Seed = SEED,
    output_value: int = 90_000,
    modifiable: bytes | None = b"\x03",
    zero_fingerprint: bool = False,
) -> PSBT:
    root = bip32.HDKey.from_seed(seed.seed_bytes)
    p = PSBT(unknown={}, version=2)
    p.tx_version = 2
    p.locktime = 0
    if modifiable is not None:
        p.unknown[sp.PSBT_GLOBAL_TX_MODIFIABLE] = modifiable
    for idx, st in enumerate(input_types):
        p.inputs.append(_build_input(root, st, index=idx, value=100_000, zero_fingerprint=zero_fingerprint))
    for scan_bytes, spend_bytes in recipients:
        out = OutputScope(unknown={})
        out.unknown[sp.PSBT_OUT_SP_V0_INFO] = scan_bytes + spend_bytes
        out.value = output_value
        p.outputs.append(out)
    return PSBT.parse(p.serialize())


def _receiver_scan_output(
    psbt: PSBT,
    scan_priv: ec.PrivateKey,
    spend_priv: ec.PrivateKey,
    A_sum: bytes,
    k: int = 0,
) -> tuple[bytes, int]:
    """
    Independent BIP-352 receiver-side scan: computes expected x-only output pubkey
    and the receiver's private spending scalar for output index k.
    """
    smallest_outpoint = min(bytes(reversed(inp.txid)) + inp.vout.to_bytes(4, "little") for inp in psbt.inputs)
    input_hash = int.from_bytes(hashes.tagged_hash("BIP0352/Inputs", smallest_outpoint + A_sum), "big")
    b_scan = int.from_bytes(scan_priv.secret, "big")
    b_spend = int.from_bytes(spend_priv.secret, "big")
    ecdh_shared = sp.point_mul(sp.point_mul(A_sum, b_scan), input_hash)
    t_k = int.from_bytes(hashes.tagged_hash("BIP0352/SharedSecret", ecdh_shared + k.to_bytes(4, "big")), "big")
    spend_scalar = (b_spend + t_k) % sp.ORDER
    output_pub = sp.point_mul(sp.G, spend_scalar)
    return output_pub[1:], spend_scalar


# --- Official BIP-374 DLEQ proof test vectors ---

@pytest.mark.parametrize("vec", VECTORS["bip374_generate"], ids=lambda v: f"gen_{v['index']}_{v['comment']}")
def test_bip374_generate_vectors(vec):
    G = bytes.fromhex(vec["point_G"])
    a = int(vec["scalar_a"], 16)
    B = b"" if vec["point_B"] == "INFINITY" else bytes.fromhex(vec["point_B"])
    r = bytes.fromhex(vec["auxrand_r"])
    m = bytes.fromhex(vec["message"]) if vec["message"] else b""
    expected = vec["result_proof"]

    if expected == "INVALID":
        with pytest.raises(sp.SilentPaymentError):
            sp.generate_dleq_proof(a, B, r, G=G, m=m)
    else:
        proof = sp.generate_dleq_proof(a, B, r, G=G, m=m)
        assert proof.hex() == expected


@pytest.mark.parametrize("vec", VECTORS["bip374_verify"], ids=lambda v: f"ver_{v['index']}_{v['comment']}")
def test_bip374_verify_vectors(vec):
    G = bytes.fromhex(vec["point_G"])
    A = bytes.fromhex(vec["point_A"])
    B = bytes.fromhex(vec["point_B"])
    C = bytes.fromhex(vec["point_C"])
    proof = bytes.fromhex(vec["proof"])
    m = bytes.fromhex(vec["message"]) if vec["message"] else b""
    expected = vec["result_success"] == "TRUE"
    assert sp.verify_dleq_proof(A, B, C, proof, G=G, m=m) is expected


# --- Official BIP-352 sending test vectors ---

def _extract_bip352_vector_a_sum(vin: list[dict]) -> int | None:
    """
    Computes the BIP-352 input private key sum for vectors whose eligible inputs
    all contribute single-sig keys (taproot even-y negation applied for p2tr).
    """
    total = 0
    eligible = 0
    for inp in vin:
        spk = bytes.fromhex(inp["scriptPubKey"])
        priv_hex = inp["private_key"]
        if not priv_hex:
            continue
        priv = int(priv_hex, 16)
        pub = sp.point_mul(sp.G, priv)
        if len(spk) == 34 and spk[:2] == b"\x51\x20":
            # Skip NUMS taproot script-path spends (BIP-352 exclusion)
            if spk[2:] != pub[1:]:
                continue
            eligible += 1
            total = (total + (priv if pub[0] == 2 else sp.ORDER - priv)) % sp.ORDER
        elif len(spk) == 22 and spk[:2] == b"\x00\x14":
            if hashes.hash160(pub) == spk[2:]:
                eligible += 1
                total = (total + priv) % sp.ORDER
        elif len(spk) == 23 and spk[:2] == b"\xa9\x14" and spk[-1:] == b"\x87":
            redeem = b"\x00\x14" + hashes.hash160(pub)
            if hashes.hash160(redeem) == spk[2:22]:
                eligible += 1
                total = (total + priv) % sp.ORDER
        elif len(spk) == 25 and spk[:3] == b"\x76\xa9\x14" and spk[-2:] == b"\x88\xac":
            if hashes.hash160(pub) == spk[3:23]:
                eligible += 1
                total = (total + priv) % sp.ORDER
    return total if eligible > 0 and total != 0 else None


@pytest.mark.parametrize("vec", VECTORS["bip352_sending"], ids=lambda v: v["comment"])
def test_bip352_sending_vectors(vec):
    a_sum = _extract_bip352_vector_a_sum(vec["vin"])
    if a_sum is None or vec["expected"] == [[]]:
        pytest.skip("Vector is not a positive single-sig sending case")

    smallest_outpoint = min(
        bytes.fromhex(v["txid"])[::-1] + v["vout"].to_bytes(4, "little")
        for v in vec["vin"]
    )
    recipients = [sp.decode_address(addr)[:2] for addr in vec["recipients"]]
    output_keys = [k.hex() for k in sp.compute_output_keys(a_sum, smallest_outpoint, recipients)]
    expected_sets = [set(group) for group in vec["expected"]]
    assert set(output_keys) in expected_sets


# --- Address encode / decode ---

def test_address_roundtrip_mainnet_and_testnet():
    sp_addr = sp.encode_address(SCAN_KEY.sec(), SPEND_KEY.sec(), mainnet=True)
    tsp_addr = sp.encode_address(SCAN_KEY.sec(), SPEND_KEY.sec(), mainnet=False)
    assert sp_addr.startswith("sp1q")
    assert tsp_addr.startswith("tsp1q")
    assert sp.decode_address(sp_addr) == (SCAN_KEY.sec(), SPEND_KEY.sec(), True)
    assert sp.decode_address(tsp_addr) == (SCAN_KEY.sec(), SPEND_KEY.sec(), False)

    with pytest.raises(sp.SilentPaymentError):
        sp.decode_address("bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4")


# --- Single-signer BIP-375 across all 4 input types + receiver scan ---

@pytest.mark.parametrize("script_type", ["p2wpkh", "p2sh-p2wpkh", "p2pkh", "p2tr"])
def test_single_signer_all_input_types_and_receiver_scan(script_type):
    psbt = build_sp_psbt(input_types=(script_type,))
    parser = PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)

    expected_addr = sp.encode_address(SCAN_KEY.sec(), SPEND_KEY.sec(), mainnet=False)
    assert parser.destination_addresses == [expected_addr]
    assert parser.destination_amounts == [90_000]
    assert parser.fee_amount == 10_000

    # Verify global ECDH share, DLEQ proof, and cleared modifiable flags
    derived = parser.psbt
    assert derived.unknown[sp.PSBT_GLOBAL_TX_MODIFIABLE] == b"\x00"
    share = derived.unknown[sp.PSBT_GLOBAL_SP_ECDH_SHARE + SCAN_KEY.sec()]
    proof = derived.unknown[sp.PSBT_GLOBAL_SP_DLEQ + SCAN_KEY.sec()]

    # Recompute A_sum independently and verify DLEQ + receiver scan
    priv = sp._owned_input_private_key(derived.inputs[0], ROOT)
    A_sum = sp.point_mul(sp.G, priv)
    assert sp.verify_dleq_proof(A_sum, SCAN_KEY.sec(), share, proof)

    scanned_xonly, _ = _receiver_scan_output(derived, SCAN_PRIV, SPEND_PRIV, A_sum, k=0)
    assert derived.outputs[0].script_pubkey == script.Script(b"\x51\x20" + scanned_xonly)

    # Sign and verify trimming preserves PSBTv2 + BIP-375 fields and reduces size
    signed = PSBT.parse(derived.serialize())
    signed.sign_with(ROOT)
    assert PSBTParser.sig_count(signed) == 1
    trimmed = PSBTParser.trim(signed)
    assert trimmed.version == 2
    assert len(trimmed.serialize()) < len(signed.serialize())
    reparsed = PSBT.parse(trimmed.serialize())
    assert reparsed.version == 2
    assert PSBTParser.sig_count(reparsed) == 1
    assert reparsed.unknown[sp.PSBT_GLOBAL_SP_ECDH_SHARE + SCAN_KEY.sec()] == share
    assert reparsed.unknown[sp.PSBT_GLOBAL_SP_DLEQ + SCAN_KEY.sec()] == proof
    assert reparsed.outputs[0].script_pubkey == derived.outputs[0].script_pubkey
    assert reparsed.inputs[0].witness_utxo is None
    assert reparsed.inputs[0].non_witness_utxo is None


def test_taproot_even_and_odd_y_keys_both_scan():
    """Find both an even-y and odd-y tweaked taproot input and confirm receiver scan succeeds."""
    found = {}
    for idx in range(30):
        path = [86 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 0, idx]
        internal = ROOT.derive(path).key
        parity = internal.sec()[0]
        if parity not in found:
            found[parity] = idx
        if len(found) == 2:
            break
    assert set(found.keys()) == {2, 3}

    for parity, idx in found.items():
        p = PSBT(unknown={}, version=2)
        p.tx_version = 2
        p.locktime = 0
        p.inputs.append(_build_input(ROOT, "p2tr", index=idx, value=100_000))
        out = OutputScope(unknown={})
        out.unknown[sp.PSBT_OUT_SP_V0_INFO] = SCAN_KEY.sec() + SPEND_KEY.sec()
        out.value = 90_000
        p.outputs.append(out)
        psbt = PSBT.parse(p.serialize())

        parser = PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)
        A_sum = b"\x02" + parser.psbt.inputs[0].script_pubkey.data[2:34]
        scanned_xonly, _ = _receiver_scan_output(parser.psbt, SCAN_PRIV, SPEND_PRIV, A_sum, k=0)
        assert parser.psbt.outputs[0].script_pubkey == script.Script(b"\x51\x20" + scanned_xonly)


def test_multiple_outputs_same_and_different_recipients():
    # Two outputs to the same scan key (different spend keys, out of lexicographic order)
    # plus a third output to a second distinct recipient.
    spend_hi = max(SPEND_KEY.sec(), SPEND_KEY_2.sec())
    spend_lo = min(SPEND_KEY.sec(), SPEND_KEY_2.sec())
    psbt = build_sp_psbt(
        input_types=("p2wpkh", "p2wpkh"),
        recipients=(
            (SCAN_KEY.sec(), spend_hi),
            (SCAN_KEY.sec(), spend_lo),
            (SCAN_KEY_2.sec(), SPEND_KEY_2.sec()),
        ),
        output_value=50_000,
    )
    parser = PSBTParser(psbt, seed=SEED, network=SettingsConstants.MAINNET)
    derived = parser.psbt

    # Both scan keys have global shares and valid DLEQ proofs
    for sk in (SCAN_KEY.sec(), SCAN_KEY_2.sec()):
        assert sp.PSBT_GLOBAL_SP_ECDH_SHARE + sk in derived.unknown
        assert sp.PSBT_GLOBAL_SP_DLEQ + sk in derived.unknown

    # Verify k=0 was assigned to spend_lo (output 1) and k=1 to spend_hi (output 0)
    a_sum = sum(sp._owned_input_private_key(inp, ROOT) for inp in derived.inputs) % sp.ORDER
    A_sum = sp.point_mul(sp.G, a_sum)
    smallest_outpoint = min(bytes(reversed(inp.txid)) + inp.vout.to_bytes(4, "little") for inp in derived.inputs)
    input_hash = int.from_bytes(hashes.tagged_hash("BIP0352/Inputs", smallest_outpoint + A_sum), "big")
    shared = sp.point_mul(sp.point_mul(SCAN_KEY.sec(), a_sum), input_hash)
    t0 = int.from_bytes(hashes.tagged_hash("BIP0352/SharedSecret", shared + (0).to_bytes(4, "big")), "big")
    t1 = int.from_bytes(hashes.tagged_hash("BIP0352/SharedSecret", shared + (1).to_bytes(4, "big")), "big")
    assert derived.outputs[1].script_pubkey == script.Script(b"\x51\x20" + sp.point_add(spend_lo, sp.point_mul(sp.G, t0))[1:])
    assert derived.outputs[0].script_pubkey == script.Script(b"\x51\x20" + sp.point_add(spend_hi, sp.point_mul(sp.G, t1))[1:])
    assert len(parser.destination_addresses) == 3
    assert all(a.startswith("sp1q") for a in parser.destination_addresses)


def test_missing_fingerprint_filled_before_sp_derivation():
    psbt = build_sp_psbt(input_types=("p2wpkh",), zero_fingerprint=True)
    parser = PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)
    assert parser.destination_addresses == [sp.encode_address(SCAN_KEY.sec(), SPEND_KEY.sec(), mainnet=False)]


# --- Collaborative / multi-party BIP-375 ---

def test_collaborative_per_input_shares_and_dleq_verification():
    p = PSBT(unknown={}, version=2)
    p.tx_version = 2
    p.locktime = 0
    # Input 0: foreign party's p2wpkh input with valid per-input ECDH share + DLEQ proof
    foreign_inp = _build_input(OTHER_ROOT, "p2wpkh", index=0, value=100_000)
    foreign_priv = sp._owned_input_private_key(foreign_inp, OTHER_ROOT)
    foreign_share = sp.point_mul(SCAN_KEY.sec(), foreign_priv)
    foreign_proof = sp.generate_dleq_proof(foreign_priv, SCAN_KEY.sec(), b"\x42" * 32)
    foreign_inp.unknown[sp.PSBT_IN_SP_ECDH_SHARE + SCAN_KEY.sec()] = foreign_share
    foreign_inp.unknown[sp.PSBT_IN_SP_DLEQ + SCAN_KEY.sec()] = foreign_proof
    p.inputs.append(foreign_inp)

    # Input 1: our seed's p2wpkh input
    own_inp = _build_input(ROOT, "p2wpkh", index=1, value=100_000)
    p.inputs.append(own_inp)

    out = OutputScope(unknown={})
    out.unknown[sp.PSBT_OUT_SP_V0_INFO] = SCAN_KEY.sec() + SPEND_KEY.sec()
    out.value = 180_000
    p.outputs.append(out)
    psbt = PSBT.parse(p.serialize())

    parser = PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)
    derived = parser.psbt

    # Collaborative path emits per-input shares on our input and no global share
    assert sp.PSBT_GLOBAL_SP_ECDH_SHARE + SCAN_KEY.sec() not in derived.unknown
    assert sp.PSBT_IN_SP_ECDH_SHARE + SCAN_KEY.sec() in derived.inputs[1].unknown
    assert sp.PSBT_IN_SP_DLEQ + SCAN_KEY.sec() in derived.inputs[1].unknown

    # Receiver scans combined A_sum and gets the exact derived output script
    own_priv = sp._owned_input_private_key(derived.inputs[1], ROOT)
    A_sum = sp.point_add(sp.point_mul(sp.G, foreign_priv), sp.point_mul(sp.G, own_priv))
    scanned_xonly, _ = _receiver_scan_output(derived, SCAN_PRIV, SPEND_PRIV, A_sum, k=0)
    assert derived.outputs[0].script_pubkey == script.Script(b"\x51\x20" + scanned_xonly)

    # Tampered foreign DLEQ proof must be rejected
    bad = PSBT.parse(p.serialize())
    bad.inputs[0].unknown[sp.PSBT_IN_SP_DLEQ + SCAN_KEY.sec()] = bytes([foreign_proof[0] ^ 1]) + foreign_proof[1:]
    with pytest.raises(PSBTSilentPaymentError):
        PSBTParser(bad, seed=SEED, network=SettingsConstants.REGTEST)

    # Missing foreign ECDH share must be rejected
    missing = PSBT.parse(p.serialize())
    del missing.inputs[0].unknown[sp.PSBT_IN_SP_ECDH_SHARE + SCAN_KEY.sec()]
    with pytest.raises(PSBTSilentPaymentError):
        PSBTParser(missing, seed=SEED, network=SettingsConstants.REGTEST)


# --- Negative / adversarial cases ---

def test_prefilled_output_script_match_accepted_and_mismatch_rejected():
    psbt = build_sp_psbt()
    derived = PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST).psbt

    # Matching pre-filled script is accepted
    matching = build_sp_psbt()
    matching.outputs[0].script_pubkey = derived.outputs[0].script_pubkey
    PSBTParser(matching, seed=SEED, network=SettingsConstants.REGTEST)

    # Substituted output script (malicious coordinator) is rejected
    tampered = build_sp_psbt()
    tampered.outputs[0].script_pubkey = script.Script(b"\x51\x20" + b"\xaa" * 32)
    with pytest.raises(PSBTSilentPaymentError):
        PSBTParser(tampered, seed=SEED, network=SettingsConstants.REGTEST)


@pytest.mark.parametrize("mutator", [
    lambda p: setattr(p.inputs[0], "sighash_type", SIGHASH.NONE),
    lambda p: setattr(p.inputs[0], "sighash_type", SIGHASH.ALL | SIGHASH.ANYONECANPAY),
    lambda p: p.inputs[0].partial_sigs.__setitem__(ROOT.get_public_key(), b"\x30\x06"),
    lambda p: setattr(p.inputs[0], "final_scriptwitness", Witness([b"\x01" * 64])),
    lambda p: p.outputs[0].unknown.__setitem__(sp.PSBT_OUT_SP_V0_INFO, b"\x02" * 65),
    lambda p: p.outputs[0].unknown.__setitem__(sp.PSBT_OUT_SP_V0_INFO, b"\x00" * 66),
    lambda p: p.outputs[0].unknown.__setitem__(sp.PSBT_OUT_SP_V0_LABEL, b"\x00\x00"),
    lambda p: p.outputs[0].bip32_derivations.__setitem__(ROOT.derive([84 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 1, 0]).get_public_key(), DerivationPath(ROOT.my_fingerprint, [84 + bip32.HARDENED_INDEX, 1 + bip32.HARDENED_INDEX, 0 + bip32.HARDENED_INDEX, 1, 0])),
    lambda p: p.unknown.__setitem__(sp.PSBT_GLOBAL_TX_MODIFIABLE, b"\x03\x00"),
    lambda p: (p.outputs.append(OutputScope(unknown={})), p.outputs[-1].unknown.__setitem__(sp.PSBT_OUT_SP_V0_LABEL, b"\x00\x00\x00\x00")),
])
def test_invalid_sp_psbt_rejected(mutator):
    psbt = build_sp_psbt()
    mutator(psbt)
    with pytest.raises(PSBTSilentPaymentError):
        PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)


def test_k_max_exceeded_rejected():
    recipients = [(SCAN_KEY.sec(), SPEND_KEY.sec())] * (sp.K_MAX + 1)
    with pytest.raises(sp.SilentPaymentError):
        sp.compute_output_keys(1, b"\x00" * 36, recipients)


def test_psbtv0_with_sp_output_rejected():
    psbt = build_sp_psbt()
    psbt.version = 0
    with pytest.raises(sp.SilentPaymentError):
        sp.add_silent_payment_outputs(psbt, ROOT)


def test_wrong_seed_raises_seed_cannot_sign_not_sp_error():
    psbt = build_sp_psbt(seed=OTHER_SEED)
    with pytest.raises(PSBTSeedCannotSignError):
        PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)


def test_valid_sp_label_is_accepted_and_preserved_on_trim():
    psbt = build_sp_psbt()
    psbt.outputs[0].unknown[sp.PSBT_OUT_SP_V0_LABEL] = (0).to_bytes(4, "little")
    parser = PSBTParser(psbt, seed=SEED, network=SettingsConstants.REGTEST)
    signed = PSBT.parse(parser.psbt.serialize())
    signed.sign_with(ROOT)
    trimmed = PSBTParser.trim(signed)
    assert trimmed.outputs[0].unknown[sp.PSBT_OUT_SP_V0_LABEL] == (0).to_bytes(4, "little")


# --- End-to-end UI FlowTests ---

class TestSilentPaymentFlows(FlowTest):

    def _start_flow(self, psbt: PSBT):
        self.controller.storage.set_pending_seed(SEED)
        self.controller.storage.finalize_pending_seed()
        self.settings.set_value(SettingsConstants.SETTING__NETWORK, SettingsConstants.REGTEST)
        self.controller.psbt = psbt
        return [FlowStep(psbt_views.PSBTSelectSeedView, screen_return_value=0)]

    def test_silent_payment_send_flow(self):
        self.run_sequence(self._start_flow(build_sp_psbt()) + [
            FlowStep(psbt_views.PSBTOverviewView),
            FlowStep(psbt_views.PSBTWarningView, screen_return_value=0),  # no change
            FlowStep(psbt_views.PSBTWarningView, is_redirect=True),
            FlowStep(psbt_views.PSBTMathView),
            FlowStep(psbt_views.PSBTAddressDetailsView, button_data_selection=0),
            FlowStep(psbt_views.PSBTFinalizeView, button_data_selection=psbt_views.PSBTFinalizeView.APPROVE_PSBT),
            FlowStep(psbt_views.PSBTSignedQRDisplayView, before_run=self._verify_signed_psbt),
            FlowStep(MainMenuView),
        ])

    def _verify_signed_psbt(self, view):
        signed = PSBT.parse(self.controller.psbt.serialize())
        assert signed.version == 2
        assert sp.PSBT_GLOBAL_SP_ECDH_SHARE + SCAN_KEY.sec() in signed.unknown
        assert sp.PSBT_GLOBAL_SP_DLEQ + SCAN_KEY.sec() in signed.unknown
        assert sp.PSBT_OUT_SP_V0_INFO in signed.outputs[0].unknown
        assert signed.outputs[0].script_pubkey is not None
        assert signed.inputs[0].witness_utxo is None  # trimmed
        assert PSBTParser.sig_count(signed) == 1

    def test_wrong_seed_flow_returns_to_seed_selection(self):
        psbt = build_sp_psbt(seed=OTHER_SEED)
        self.run_sequence(self._start_flow(psbt) + [
            FlowStep(psbt_views.PSBTOverviewView, is_redirect=True),
            FlowStep(psbt_views.PSBTSeedCannotSignView, screen_return_value=0),
            FlowStep(psbt_views.PSBTSelectSeedView),
        ])

    def test_invalid_silent_payment_flow_discards_psbt(self):
        psbt = build_sp_psbt()
        psbt.inputs[0].sighash_type = SIGHASH.NONE
        self.run_sequence(self._start_flow(psbt) + [
            FlowStep(psbt_views.PSBTOverviewView, is_redirect=True),
            FlowStep(psbt_views.PSBTSilentPaymentFailedView, screen_return_value=0),
            FlowStep(MainMenuView),
        ])
