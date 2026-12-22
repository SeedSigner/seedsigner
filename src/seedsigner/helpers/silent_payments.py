"""
Sending to BIP-352 silent payment addresses, using the BIP-375 PSBT fields.

Scope is deliberately narrow: the loaded single-sig seed owns every input, so one
global ECDH share and one BIP-374 DLEQ proof per scan key cover the transaction.
Receiving, silent payment change and multi-party sends are not handled.

Requires embit's libsecp256k1 bindings for point multiplication.
"""
import os
from binascii import hexlify

from embit import bech32, ec, hashes, script
from embit.psbt import PSBT
from embit.transaction import SIGHASH
from embit.util import secp256k1

PSBT_GLOBAL_TX_MODIFIABLE = b"\x06"
PSBT_GLOBAL_SP_ECDH_SHARE = b"\x07"  # + 33 byte scan key
PSBT_GLOBAL_SP_DLEQ = b"\x08"        # + 33 byte scan key
PSBT_IN_SP_ECDH_SHARE = b"\x1d"
PSBT_IN_SP_DLEQ = b"\x1e"
PSBT_OUT_SP_V0_INFO = b"\x09"
PSBT_OUT_SP_V0_LABEL = b"\x0a"

K_MAX = 2323  # BIP-352 limit on outputs per scan key
ORDER = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141
G = bytes.fromhex("0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798")


class SilentPaymentError(ValueError):
    pass


def _scalar(value: int) -> bytes:
    return value.to_bytes(32, "big")


def point_mul(point: bytes, scalar: int) -> bytes:
    pub = secp256k1.ec_pubkey_parse(point)
    secp256k1.ec_pubkey_tweak_mul(pub, _scalar(scalar))
    return secp256k1.ec_pubkey_serialize(pub)


def point_add(a: bytes, b: bytes) -> bytes:
    return secp256k1.ec_pubkey_serialize(
        secp256k1.ec_pubkey_combine(secp256k1.ec_pubkey_parse(a), secp256k1.ec_pubkey_parse(b))
    )


def _negate_point(point: bytes) -> bytes:
    return bytes([point[0] ^ 1]) + point[1:]


def generate_dleq_proof(a: int, B: bytes, r: bytes, G: bytes = G, m: bytes = b"") -> bytes:
    """BIP-374 GenerateProof: proves that a*G and a*B share the discrete log a"""
    if not 0 < a < ORDER:
        raise SilentPaymentError("Invalid DLEQ secret")
    A = point_mul(G, a)
    C = point_mul(B, a)
    t = bytes(x ^ y for x, y in zip(_scalar(a), hashes.tagged_hash("BIP0374/aux", r)))
    k = int.from_bytes(hashes.tagged_hash("BIP0374/nonce", t + A + C + m), "big") % ORDER
    if k == 0:
        raise SilentPaymentError("Invalid DLEQ nonce")
    R1 = point_mul(G, k)
    R2 = point_mul(B, k)
    e = int.from_bytes(hashes.tagged_hash("BIP0374/challenge", A + B + C + G + R1 + R2 + m), "big") % ORDER
    s = (k + e * a) % ORDER
    proof = _scalar(e) + _scalar(s)
    if not verify_dleq_proof(A, B, C, proof, G, m):
        raise SilentPaymentError("DLEQ proof failed self-verification")
    return proof


def verify_dleq_proof(A: bytes, B: bytes, C: bytes, proof: bytes, G: bytes = G, m: bytes = b"") -> bool:
    e = int.from_bytes(proof[:32], "big")
    s = int.from_bytes(proof[32:], "big")
    if len(proof) != 64 or not 0 < e < ORDER or not 0 < s < ORDER:
        return False
    try:
        R1 = point_add(point_mul(G, s), _negate_point(point_mul(A, e)))
        R2 = point_add(point_mul(B, s), _negate_point(point_mul(C, e)))
    except ValueError:
        return False
    expected = hashes.tagged_hash("BIP0374/challenge", A + B + C + G + R1 + R2 + m)
    return e == int.from_bytes(expected, "big") % ORDER


def encode_address(scan_key: bytes, spend_key: bytes, mainnet: bool = True) -> str:
    data = [0] + bech32.convertbits(scan_key + spend_key, 8, 5)
    return bech32.bech32_encode(bech32.Encoding.BECH32M, "sp" if mainnet else "tsp", data)


def compute_output_keys(a_sum: int, smallest_outpoint: bytes, recipients: list) -> list:
    """
    BIP-352 output creation. `recipients` is a list of (scan_key, spend_key) in output
    order; returns the x-only output key for each one, in the same order.
    """
    if a_sum % ORDER == 0:
        raise SilentPaymentError("Input keys sum to zero")
    a_sum %= ORDER
    A_sum = point_mul(G, a_sum)
    input_hash = int.from_bytes(hashes.tagged_hash("BIP0352/Inputs", smallest_outpoint + A_sum), "big")
    if not 0 < input_hash < ORDER:
        raise SilentPaymentError("Invalid input hash")

    groups = {}
    for index, (scan_key, spend_key) in enumerate(recipients):
        groups.setdefault(scan_key, []).append((spend_key, index))

    results = [None] * len(recipients)
    for scan_key, members in groups.items():
        if len(members) > K_MAX:
            raise SilentPaymentError("Too many outputs for one recipient")
        shared = point_mul(point_mul(scan_key, a_sum), input_hash)
        # BIP-375: k follows the lexicographic order of the codes, then output index
        for k, (spend_key, index) in enumerate(sorted(members)):
            t_k = int.from_bytes(hashes.tagged_hash("BIP0352/SharedSecret", shared + k.to_bytes(4, "big")), "big")
            if not 0 < t_k < ORDER:
                raise SilentPaymentError("Invalid output tweak")
            results[index] = point_add(spend_key, point_mul(G, t_k))[1:]
    return results


def has_silent_payment_outputs(psbt: PSBT) -> bool:
    return any(PSBT_OUT_SP_V0_INFO in out.unknown for out in psbt.outputs)


def _input_private_key(inp, root) -> int:
    """
    The key this input contributes to the shared secret. Raises unless the seed derives a
    key that the spent scriptPubKey really commits to.
    """
    if inp.witness_utxo is None and inp.non_witness_utxo is None:
        raise SilentPaymentError("Input has no utxo data")
    if inp.non_witness_utxo is not None and (
        inp.non_witness_utxo.txid() != inp.txid or inp.vout >= len(inp.non_witness_utxo.vout)
    ):
        raise SilentPaymentError("Input utxo does not match its outpoint")
    script_pubkey = inp.script_pubkey

    if script_pubkey.script_type() == "p2tr":
        for pub, (leaf_hashes, derivation) in inp.taproot_bip32_derivations.items():
            if leaf_hashes:
                continue
            key = root.derive(derivation.derivation).key
            if key.xonly() != pub.xonly():
                continue
            tweaked = key.taproot_tweak(inp.taproot_merkle_root or b"")
            if script.Script(b"\x51\x20" + tweaked.xonly()) != script_pubkey:
                continue
            secret = int.from_bytes(tweaked.secret, "big")
            # BIP-352 uses the even-y form of a taproot output key
            return secret if tweaked.sec()[0] == 2 else ORDER - secret

    else:
        for pub, derivation in inp.bip32_derivations.items():
            key = root.derive(derivation.derivation).key
            if key.sec() != pub.sec():
                continue
            p2wpkh = script.p2wpkh(key.get_public_key())
            if script_pubkey in (p2wpkh, script.p2sh(p2wpkh), script.p2pkh(key.get_public_key())):
                return int.from_bytes(key.secret, "big")

    raise SilentPaymentError("Every input must be a single-sig input of this seed")


def add_silent_payment_outputs(psbt: PSBT, root, mainnet: bool = True, aux_rand=os.urandom) -> dict:
    """
    Fills in the output scripts, ECDH shares and DLEQ proofs of a BIP-375 psbt, in place.
    Returns {output index: silent payment address}; empty if there is nothing to do.
    Pass a copy of the psbt if the original must stay untouched.
    """
    if not has_silent_payment_outputs(psbt):
        return {}
    if psbt.version != 2:
        raise SilentPaymentError("Silent payments require PSBTv2")

    for inp in psbt.inputs:
        allowed = (None, SIGHASH.ALL, SIGHASH.DEFAULT) if inp.is_taproot else (None, SIGHASH.ALL)
        if inp.sighash_type not in allowed:
            raise SilentPaymentError("Silent payments require SIGHASH_ALL")
        if inp.partial_sigs or inp.final_scriptwitness or inp.final_scriptsig or inp.taproot_sigs or b"\x13" in inp.unknown:
            raise SilentPaymentError("Inputs are already signed")
        if any(key[:1] in (PSBT_IN_SP_ECDH_SHARE, PSBT_IN_SP_DLEQ) for key in inp.unknown):
            raise SilentPaymentError("Multi-party silent payments are not supported")

    indices, recipients = [], []
    for index, out in enumerate(psbt.outputs):
        info = out.unknown.get(PSBT_OUT_SP_V0_INFO)
        if info is None:
            if PSBT_OUT_SP_V0_LABEL in out.unknown or out.script_pubkey is None:
                raise SilentPaymentError("Malformed output")
            continue
        if len(info) != 66:
            raise SilentPaymentError("Malformed silent payment output")
        if out.bip32_derivations or out.taproot_bip32_derivations:
            raise SilentPaymentError("Silent payment change is not supported")
        for key in (info[:33], info[33:]):
            try:
                secp256k1.ec_pubkey_parse(key)
            except ValueError:
                raise SilentPaymentError("Invalid key in silent payment output")
        indices.append(index)
        recipients.append((info[:33], info[33:]))

    a_sum = sum(_input_private_key(inp, root) for inp in psbt.inputs) % ORDER
    smallest_outpoint = min(inp.txid[::-1] + inp.vout.to_bytes(4, "little") for inp in psbt.inputs)
    output_keys = compute_output_keys(a_sum, smallest_outpoint, recipients)

    for index, output_key in zip(indices, output_keys):
        computed = script.Script(b"\x51\x20" + output_key)
        existing = psbt.outputs[index].script_pubkey
        if existing is not None and existing != computed:
            raise SilentPaymentError("Output script does not pay the silent payment address")
        psbt.outputs[index].script_pubkey = computed

    for scan_key in sorted({scan for scan, _ in recipients}):
        share = point_mul(scan_key, a_sum)
        # Anything the coordinator supplied is replaced by our own share and proof
        psbt.unknown[PSBT_GLOBAL_SP_ECDH_SHARE + scan_key] = share
        psbt.unknown[PSBT_GLOBAL_SP_DLEQ + scan_key] = generate_dleq_proof(a_sum, scan_key, aux_rand(32))

    # The computed scripts depend on the inputs and outputs, so both are now frozen
    modifiable = psbt.unknown.get(PSBT_GLOBAL_TX_MODIFIABLE)
    if modifiable:
        psbt.unknown[PSBT_GLOBAL_TX_MODIFIABLE] = bytes([modifiable[0] & ~0b11]) + modifiable[1:]

    return {index: encode_address(scan, spend, mainnet) for index, (scan, spend) in zip(indices, recipients)}
