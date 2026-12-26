import os

from embit import bech32, hashes, script
from embit.psbt import PSBT
from embit.transaction import SIGHASH
from embit.util import secp256k1


PSBT_GLOBAL_TX_MODIFIABLE = b"\x06"
PSBT_GLOBAL_SP_ECDH_SHARE = b"\x07"  # + 33-byte scan key
PSBT_GLOBAL_SP_DLEQ = b"\x08"        # + 33-byte scan key
PSBT_IN_SP_ECDH_SHARE = b"\x1d"      # + 33-byte scan key
PSBT_IN_SP_DLEQ = b"\x1e"            # + 33-byte scan key
PSBT_OUT_SP_V0_INFO = b"\x09"        # 33-byte scan key + 33-byte spend key
PSBT_OUT_SP_V0_LABEL = b"\x0a"       # 4-byte little-endian uint32

K_MAX = 2323
ORDER = 0xfffffffffffffffffffffffffffffffebaaedce6af48a03bbfd25e8cd0364141
G = bytes.fromhex("0279be667ef9dcbbac55a06295ce870b07029bfcdb2dce28d959f2815b16f81798")
# BIP-341 provably unspendable internal key; BIP-352 excludes taproot inputs using it
NUMS_H = bytes.fromhex("50929b74c1a04954b78b4b6035e97a5e078a5a0f28ec96d547bfee9ace803ac0")


class SilentPaymentError(ValueError):
    pass


def _scalar_bytes(value: int) -> bytes:
    if not 0 < value < ORDER:
        raise SilentPaymentError("Scalar out of range")
    return value.to_bytes(32, "big")


def _parse_compressed_pubkey(point: bytes):
    if not isinstance(point, (bytes, bytearray)) or len(point) != 33 or point[0] not in (2, 3):
        raise SilentPaymentError("Invalid compressed public key")
    try:
        return secp256k1.ec_pubkey_parse(bytes(point))
    except ValueError as e:
        raise SilentPaymentError("Invalid secp256k1 point") from e


def point_mul(point: bytes, scalar: int) -> bytes:
    pub = _parse_compressed_pubkey(point)
    secp256k1.ec_pubkey_tweak_mul(pub, _scalar_bytes(scalar))
    return secp256k1.ec_pubkey_serialize(pub)


def point_add(a: bytes, b: bytes) -> bytes:
    pub_a = _parse_compressed_pubkey(a)
    pub_b = _parse_compressed_pubkey(b)
    try:
        return secp256k1.ec_pubkey_serialize(secp256k1.ec_pubkey_combine(pub_a, pub_b))
    except ValueError as e:
        raise SilentPaymentError("Point addition resulted in infinity") from e


def point_sum(points: list[bytes]) -> bytes:
    if not points:
        raise SilentPaymentError("Cannot sum empty point list")
    parsed = [_parse_compressed_pubkey(p) for p in points]
    try:
        return secp256k1.ec_pubkey_serialize(secp256k1.ec_pubkey_combine(*parsed))
    except ValueError as e:
        raise SilentPaymentError("Point sum resulted in infinity") from e


def _negate_point(point: bytes) -> bytes:
    _parse_compressed_pubkey(point)
    return bytes([point[0] ^ 1]) + point[1:]


def generate_dleq_proof(a: int, B: bytes, r: bytes, G: bytes = G, m: bytes = b"") -> bytes:
    """BIP-374 GenerateProof: proves a*G and a*B share discrete log a."""
    if not 0 < a < ORDER:
        raise SilentPaymentError("Invalid DLEQ secret")
    if len(r) != 32:
        raise SilentPaymentError("DLEQ aux randomness must be 32 bytes")
    A = point_mul(G, a)
    C = point_mul(B, a)
    t = bytes(x ^ y for x, y in zip(_scalar_bytes(a), hashes.tagged_hash("BIP0374/aux", r)))
    k = int.from_bytes(hashes.tagged_hash("BIP0374/nonce", t + A + C + m), "big") % ORDER
    if k == 0:
        raise SilentPaymentError("Invalid DLEQ nonce")
    R1 = point_mul(G, k)
    R2 = point_mul(B, k)
    e = int.from_bytes(hashes.tagged_hash("BIP0374/challenge", A + B + C + G + R1 + R2 + m), "big") % ORDER
    s = (k + e * a) % ORDER
    proof = e.to_bytes(32, "big") + s.to_bytes(32, "big")
    if not verify_dleq_proof(A, B, C, proof, G, m):
        raise SilentPaymentError("DLEQ proof failed self-verification")
    return proof


def verify_dleq_proof(A: bytes, B: bytes, C: bytes, proof: bytes, G: bytes = G, m: bytes = b"") -> bool:
    """BIP-374 VerifyProof."""
    if not isinstance(proof, (bytes, bytearray)) or len(proof) != 64:
        return False
    e = int.from_bytes(proof[:32], "big")
    s = int.from_bytes(proof[32:], "big")
    if not 0 < e < ORDER or not 0 < s < ORDER:
        return False
    try:
        R1 = point_add(point_mul(G, s), _negate_point(point_mul(A, e)))
        R2 = point_add(point_mul(B, s), _negate_point(point_mul(C, e)))
    except (SilentPaymentError, ValueError):
        return False
    expected = hashes.tagged_hash("BIP0374/challenge", A + B + C + G + R1 + R2 + m)
    return e == int.from_bytes(expected, "big") % ORDER


def encode_address(scan_key: bytes, spend_key: bytes, mainnet: bool = True) -> str:
    _parse_compressed_pubkey(scan_key)
    _parse_compressed_pubkey(spend_key)
    data = [0] + bech32.convertbits(scan_key + spend_key, 8, 5)
    return bech32.bech32_encode(bech32.Encoding.BECH32M, "sp" if mainnet else "tsp", data)


def decode_address(address: str) -> tuple[bytes, bytes, bool]:
    if not address or len(address) > 1023:
        raise SilentPaymentError("Invalid silent payment address")
    if any(ord(x) < 33 or ord(x) > 126 for x in address) or (address.lower() != address and address.upper() != address):
        raise SilentPaymentError("Invalid silent payment address")
    addr = address.lower()
    pos = addr.rfind("1")
    if pos < 1 or pos + 7 > len(addr):
        raise SilentPaymentError("Invalid silent payment address")
    hrp = addr[:pos]
    if hrp not in ("sp", "tsp") or not all(x in bech32.CHARSET for x in addr[pos + 1:]):
        raise SilentPaymentError("Invalid silent payment address")
    data = [bech32.CHARSET.find(x) for x in addr[pos + 1:]]
    if bech32.bech32_verify_checksum(hrp, data) != bech32.Encoding.BECH32M:
        raise SilentPaymentError("Invalid silent payment address checksum")
    payload = data[:-6]
    if not payload or payload[0] != 0:
        raise SilentPaymentError("Unsupported silent payment address version")
    raw = bytes(bech32.convertbits(payload[1:], 5, 8, False) or [])
    if len(raw) != 66:
        raise SilentPaymentError("Invalid silent payment address length")
    scan_key, spend_key = raw[:33], raw[33:]
    _parse_compressed_pubkey(scan_key)
    _parse_compressed_pubkey(spend_key)
    return scan_key, spend_key, hrp == "sp"


def compute_output_keys_from_shares(
    A_sum: bytes,
    smallest_outpoint: bytes,
    ecdh_shares: dict[bytes, bytes],
    recipients: list[tuple[bytes, bytes]],
) -> list[bytes]:
    """
    BIP-352 output key derivation from combined input pubkey A_sum and per-scan-key
    ECDH shares (a_sum * B_scan). Returns x-only output keys in recipient order.
    """
    _parse_compressed_pubkey(A_sum)
    input_hash = int.from_bytes(hashes.tagged_hash("BIP0352/Inputs", smallest_outpoint + A_sum), "big")
    if not 0 < input_hash < ORDER:
        raise SilentPaymentError("Invalid input hash")

    groups: dict[bytes, list[tuple[bytes, int]]] = {}
    for index, (scan_key, spend_key) in enumerate(recipients):
        groups.setdefault(scan_key, []).append((spend_key, index))

    results: list[bytes] = [b""] * len(recipients)
    for scan_key, members in groups.items():
        if len(members) > K_MAX:
            raise SilentPaymentError("Too many outputs for one recipient")
        if scan_key not in ecdh_shares:
            raise SilentPaymentError("Missing ECDH share for scan key")
        shared_secret = point_mul(ecdh_shares[scan_key], input_hash)
        # BIP-375 assigns k in lexicographic order of spend_key, then output index
        for k, (spend_key, index) in enumerate(sorted(members)):
            t_k = int.from_bytes(hashes.tagged_hash("BIP0352/SharedSecret", shared_secret + k.to_bytes(4, "big")), "big")
            if not 0 < t_k < ORDER:
                raise SilentPaymentError("Invalid output tweak")
            results[index] = point_add(spend_key, point_mul(G, t_k))[1:]
    return results


def compute_output_keys(
    a_sum: int,
    smallest_outpoint: bytes,
    recipients: list[tuple[bytes, bytes]],
) -> list[bytes]:
    a_sum %= ORDER
    if a_sum == 0:
        raise SilentPaymentError("Input keys sum to zero")
    A_sum = point_mul(G, a_sum)
    ecdh_shares = {scan: point_mul(scan, a_sum) for scan, _ in recipients}
    return compute_output_keys_from_shares(A_sum, smallest_outpoint, ecdh_shares, recipients)


def has_silent_payment_outputs(psbt: PSBT) -> bool:
    return any(PSBT_OUT_SP_V0_INFO in out.unknown for out in psbt.outputs)


def _is_input_signed(inp) -> bool:
    return bool(
        inp.partial_sigs
        or inp.final_scriptwitness
        or inp.final_scriptsig
        or inp.taproot_sigs
        or b"\x13" in inp.unknown
    )


def _is_nums_taproot(inp) -> bool:
    return inp.taproot_internal_key is not None and inp.taproot_internal_key.xonly() == NUMS_H


def _owned_input_private_key(inp, root) -> int | None:
    """
    Returns this input's BIP-352 private key scalar if the loaded seed owns it as a
    single-sig eligible input, or None if the seed does not own it.
    """
    script_pubkey = inp.script_pubkey
    script_type = script_pubkey.script_type()

    if script_type == "p2tr":
        if _is_nums_taproot(inp):
            return None
        for pub, (leaf_hashes, derivation) in inp.taproot_bip32_derivations.items():
            if leaf_hashes:
                continue
            if derivation.fingerprint != root.my_fingerprint:
                continue
            key = root.derive(derivation.derivation).key
            if key.xonly() != pub.xonly():
                continue
            tweaked = key.taproot_tweak(inp.taproot_merkle_root or b"")
            if script.Script(b"\x51\x20" + tweaked.xonly()) != script_pubkey:
                continue
            secret = int.from_bytes(tweaked.secret, "big")
            # BIP-352 uses the even-y form of the taproot output key
            return secret if tweaked.sec()[0] == 2 else ORDER - secret
        return None

    if script_type in ("p2wpkh", "p2sh", "p2pkh"):
        for pub, derivation in inp.bip32_derivations.items():
            if derivation.fingerprint != root.my_fingerprint:
                continue
            key = root.derive(derivation.derivation).key
            if key.sec() != pub.sec():
                continue
            pubkey = key.get_public_key()
            p2wpkh = script.p2wpkh(pubkey)
            if script_type == "p2wpkh" and script_pubkey == p2wpkh:
                return int.from_bytes(key.secret, "big")
            if script_type == "p2sh" and script_pubkey == script.p2sh(p2wpkh):
                if inp.redeem_script is not None and inp.redeem_script != p2wpkh:
                    continue
                return int.from_bytes(key.secret, "big")
            if script_type == "p2pkh" and script_pubkey == script.p2pkh(pubkey):
                return int.from_bytes(key.secret, "big")
    return None


def _foreign_input_public_key(inp) -> bytes | None:
    """
    Extracts the BIP-352 eligible public key for an input not owned by this seed.
    Returns None for ineligible script types (e.g. NUMS taproot, p2wsh).
    Raises SilentPaymentError if an eligible input's public key cannot be verified.
    """
    script_pubkey = inp.script_pubkey
    script_type = script_pubkey.script_type()

    if script_type == "p2tr":
        if _is_nums_taproot(inp):
            return None
        return b"\x02" + script_pubkey.data[2:34]

    if script_type == "p2sh":
        # Only p2sh-p2wpkh is BIP-352 eligible; p2sh-p2wsh / bare multisig are not
        if inp.redeem_script is not None and inp.redeem_script.script_type() != "p2wpkh":
            return None

    if script_type in ("p2wpkh", "p2sh", "p2pkh"):
        for pub in inp.bip32_derivations:
            pub_sec = pub.sec()
            if len(pub_sec) != 33:
                continue
            p2wpkh = script.p2wpkh(pub)
            if script_type == "p2wpkh" and script_pubkey == p2wpkh:
                return pub_sec
            if script_type == "p2sh" and script_pubkey == script.p2sh(p2wpkh):
                if inp.redeem_script is None or inp.redeem_script == p2wpkh:
                    return pub_sec
            if script_type == "p2pkh" and script_pubkey == script.p2pkh(pub):
                return pub_sec
        if script_type == "p2sh" and inp.redeem_script is None:
            return None
        raise SilentPaymentError("Cannot verify public key for foreign input")

    return None


def add_silent_payment_outputs(psbt: PSBT, root, mainnet: bool = True, aux_rand=os.urandom) -> dict[int, str]:
    """
    Derives and populates BIP-352 output scripts, BIP-375 ECDH shares, and BIP-374 DLEQ
    proofs in place on a PSBTv2. Returns {output_index: sp1.../tsp1... address}.
    Pass a copy of the PSBT if the caller needs the original left unmodified.
    """
    if not has_silent_payment_outputs(psbt):
        return {}
    if psbt.version != 2:
        raise SilentPaymentError("Silent payments require PSBTv2")
    if not psbt.inputs:
        raise SilentPaymentError("Transaction has no inputs")

    indices: list[int] = []
    recipients: list[tuple[bytes, bytes]] = []
    has_missing_sp_script = False
    for index, out in enumerate(psbt.outputs):
        info = out.unknown.get(PSBT_OUT_SP_V0_INFO)
        label = out.unknown.get(PSBT_OUT_SP_V0_LABEL)
        if info is None:
            if label is not None or out.script_pubkey is None:
                raise SilentPaymentError("Malformed output")
            continue
        if len(info) != 66:
            raise SilentPaymentError("Malformed silent payment output")
        if label is not None and len(label) != 4:
            raise SilentPaymentError("Malformed silent payment label")
        if out.bip32_derivations or out.taproot_bip32_derivations:
            raise SilentPaymentError("Silent payment change derivation is not supported")
        scan_key, spend_key = info[:33], info[33:]
        _parse_compressed_pubkey(scan_key)
        _parse_compressed_pubkey(spend_key)
        if out.script_pubkey is None:
            has_missing_sp_script = True
        indices.append(index)
        recipients.append((scan_key, spend_key))

    unique_scan_keys = sorted({scan for scan, _ in recipients})

    owned_inputs: list[tuple[int, int]] = []
    foreign_pubkeys: list[bytes] = []
    foreign_shares: dict[bytes, list[bytes]] = {scan: [] for scan in unique_scan_keys}

    for i, inp in enumerate(psbt.inputs):
        if inp.witness_utxo is None and inp.non_witness_utxo is None:
            raise SilentPaymentError("Input has no utxo data")
        if inp.non_witness_utxo is not None and (
            inp.non_witness_utxo.txid() != inp.txid or inp.vout >= len(inp.non_witness_utxo.vout)
        ):
            raise SilentPaymentError("Input utxo does not match its outpoint")
        allowed = (None, SIGHASH.ALL, SIGHASH.DEFAULT) if inp.is_taproot else (None, SIGHASH.ALL)
        if inp.sighash_type not in allowed:
            raise SilentPaymentError("Silent payments require SIGHASH_ALL")

        signed = _is_input_signed(inp)
        priv = _owned_input_private_key(inp, root)
        if priv is not None:
            if signed:
                raise SilentPaymentError("Owned input is already signed")
            owned_inputs.append((i, priv))
        else:
            if signed and has_missing_sp_script:
                raise SilentPaymentError("Inputs are already signed before outputs were computed")
            pub = _foreign_input_public_key(inp)
            if pub is not None:
                foreign_pubkeys.append(pub)
                for scan_key in unique_scan_keys:
                    share = inp.unknown.get(PSBT_IN_SP_ECDH_SHARE + scan_key)
                    proof = inp.unknown.get(PSBT_IN_SP_DLEQ + scan_key)
                    if share is None or proof is None:
                        raise SilentPaymentError("Missing ECDH share or DLEQ proof on foreign input")
                    if not verify_dleq_proof(pub, scan_key, share, proof):
                        raise SilentPaymentError("Invalid DLEQ proof on foreign input")
                    foreign_shares[scan_key].append(share)

    if not owned_inputs:
        raise SilentPaymentError("Seed does not own any eligible silent payment inputs")

    smallest_outpoint = min(bytes(reversed(inp.txid)) + inp.vout.to_bytes(4, "little") for inp in psbt.inputs)

    if not foreign_pubkeys:
        # Single-signer path: one global ECDH share and DLEQ proof per scan key
        a_sum = sum(priv for _, priv in owned_inputs) % ORDER
        if a_sum == 0:
            raise SilentPaymentError("Input keys sum to zero")
        A_sum = point_mul(G, a_sum)
        ecdh_shares: dict[bytes, bytes] = {}
        for inp in psbt.inputs:
            for key in [k for k in inp.unknown if k[:1] in (PSBT_IN_SP_ECDH_SHARE, PSBT_IN_SP_DLEQ)]:
                del inp.unknown[key]
        for scan_key in unique_scan_keys:
            share = point_mul(scan_key, a_sum)
            ecdh_shares[scan_key] = share
            psbt.unknown[PSBT_GLOBAL_SP_ECDH_SHARE + scan_key] = share
            psbt.unknown[PSBT_GLOBAL_SP_DLEQ + scan_key] = generate_dleq_proof(a_sum, scan_key, aux_rand(32))
    else:
        # Collaborative path: combine verified foreign shares with per-input shares for our inputs
        for key in [k for k in psbt.unknown if k[:1] in (PSBT_GLOBAL_SP_ECDH_SHARE, PSBT_GLOBAL_SP_DLEQ)]:
            del psbt.unknown[key]
        all_pubkeys = list(foreign_pubkeys)
        combined_shares: dict[bytes, list[bytes]] = {scan: list(foreign_shares[scan]) for scan in unique_scan_keys}
        for i, priv in owned_inputs:
            all_pubkeys.append(point_mul(G, priv))
            for scan_key in unique_scan_keys:
                share = point_mul(scan_key, priv)
                proof = generate_dleq_proof(priv, scan_key, aux_rand(32))
                psbt.inputs[i].unknown[PSBT_IN_SP_ECDH_SHARE + scan_key] = share
                psbt.inputs[i].unknown[PSBT_IN_SP_DLEQ + scan_key] = proof
                combined_shares[scan_key].append(share)
        A_sum = point_sum(all_pubkeys)
        ecdh_shares = {scan_key: point_sum(combined_shares[scan_key]) for scan_key in unique_scan_keys}

    output_keys = compute_output_keys_from_shares(A_sum, smallest_outpoint, ecdh_shares, recipients)

    for index, output_key in zip(indices, output_keys):
        computed = script.Script(b"\x51\x20" + output_key)
        existing = psbt.outputs[index].script_pubkey
        if existing is not None and existing != computed:
            raise SilentPaymentError("Output script does not pay the silent payment address")
        psbt.outputs[index].script_pubkey = computed

    modifiable = psbt.unknown.get(PSBT_GLOBAL_TX_MODIFIABLE)
    if modifiable is not None:
        if len(modifiable) != 1:
            raise SilentPaymentError("Invalid PSBT_GLOBAL_TX_MODIFIABLE")
        psbt.unknown[PSBT_GLOBAL_TX_MODIFIABLE] = bytes([modifiable[0] & ~0b11])

    return {index: encode_address(scan, spend, mainnet) for index, (scan, spend) in zip(indices, recipients)}
