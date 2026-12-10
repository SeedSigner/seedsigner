"""Read-only transaction data and output ownership checks for PSBT inspection."""

from embit import bip32, script
from embit.base import EmbitError
from embit.networks import NETWORKS
from embit.psbt import InputScope, OutputScope, PSBT
from embit.transaction import TransactionInput

from seedsigner.models.psbt_parser import PSBTParser
from seedsigner.models.seed import Seed
from seedsigner.models.settings import SettingsConstants


MAX_MONEY = 21_000_000 * 100_000_000


def input_amount(scope: InputScope, txin: TransactionInput) -> int | None:
    """Return the input value supplied in the PSBT, if usable."""
    utxo = scope.witness_utxo
    if scope.non_witness_utxo is not None:
        prev_tx = scope.non_witness_utxo
        if prev_tx.txid() != txin.txid or not 0 <= txin.vout < len(prev_tx.vout):
            return None
        prev_output = prev_tx.vout[txin.vout]
        if utxo is not None and (
            utxo.value != prev_output.value or utxo.script_pubkey.data != prev_output.script_pubkey.data
        ):
            return None
        utxo = prev_output

    if utxo is not None and 0 <= utxo.value <= MAX_MONEY:
        return utxo.value
    return None


def fee_amount(psbt: PSBT) -> int | None:
    """Calculate the fee from supplied prevouts, without consulting the chain."""
    tx = psbt.tx
    if not tx.vin or not tx.vout:
        return None

    total_in = 0
    seen = set()
    for scope, txin in zip(psbt.inputs, tx.vin):
        outpoint = (txin.txid, txin.vout)
        amount = input_amount(scope, txin)
        if amount is None or outpoint in seen:
            return None
        seen.add(outpoint)
        total_in += amount

    total_out = sum(out.value for out in tx.vout)
    if 0 <= total_out <= total_in <= MAX_MONEY:
        return total_in - total_out
    return None


def output_seed_match(
    scope: OutputScope, script_pubkey: script.Script, seed: Seed, network: str
) -> str | None:
    """Return the kind of proven match for an output, independent of any inputs.

    Derivation records are hints. A single-key match requires reconstructing the
    actual locking script. A multisig match proves cosigner participation only.
    """
    script_type = script_pubkey.script_type()
    root = bip32.HDKey.from_seed(
        seed.seed_bytes, version=NETWORKS[SettingsConstants.map_network_to_embit(network)]["xprv"]
    )
    if script_type == "p2tr":
        for pubkey, (leaf_hashes, path) in scope.taproot_bip32_derivations.items():
            if leaf_hashes:
                continue
            try:
                key = root.derive(path.derivation).get_public_key()
            except (EmbitError, ValueError):
                continue
            if key.xonly() == pubkey.xonly() and script.p2tr(key).data == script_pubkey.data:
                return "single"
        return None

    multisig_script = None
    if script_type == "p2sh":
        if scope.witness_script and script.p2sh(script.p2wsh(scope.witness_script)).data == script_pubkey.data:
            multisig_script = scope.witness_script
        elif scope.redeem_script and script.p2sh(scope.redeem_script).data == script_pubkey.data:
            multisig_script = scope.redeem_script
        script_type = "p2sh-p2wpkh"
    elif script_type == "p2wsh":
        if scope.witness_script and script.p2wsh(scope.witness_script).data == script_pubkey.data:
            multisig_script = scope.witness_script

    for pubkey, path in scope.bip32_derivations.items():
        try:
            key = root.derive(path.derivation).get_public_key()
            if key.sec() != pubkey.sec():
                continue
            if script_type in ("p2pkh", "p2wpkh", "p2sh-p2wpkh"):
                if PSBTParser._build_singlesig_script(script_type, key).data == script_pubkey.data:
                    return "single"
            if multisig_script and PSBTParser._multisig_script_contains_key(multisig_script, key):
                return "cosigner"
        except (EmbitError, ValueError):
            continue
    return None
