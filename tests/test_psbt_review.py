from copy import deepcopy

import pytest
from embit import script
from embit.psbt import DerivationPath, OutputScope, PSBT
from embit.transaction import Transaction, TransactionInput, TransactionOutput

from psbt_testing_util import PSBTTestData, root_for_seed
from seedsigner.models.psbt_review import fee_amount, output_seed_match
from seedsigner.models.settings import SettingsConstants


def test_review_fee_requires_consistent_input_values():
    locking_script = script.p2wpkh(root_for_seed(PSBTTestData.recipient_seed).get_public_key())
    prev_tx = Transaction(vin=[TransactionInput(b"\x01" * 32, 0)], vout=[
        TransactionOutput(15_000, locking_script),
    ])
    psbt = PSBT(Transaction(vin=[TransactionInput(prev_tx.txid(), 0)], vout=[
        TransactionOutput(14_000, locking_script),
    ]))
    inp = psbt.inputs[0]
    assert fee_amount(psbt) is None

    inp.witness_utxo = TransactionOutput(15_000, locking_script)
    assert fee_amount(psbt) == 1_000
    inp.non_witness_utxo = prev_tx
    assert fee_amount(psbt) == 1_000
    inp.witness_utxo.value += 1
    assert fee_amount(psbt) is None
    inp.witness_utxo = None
    assert fee_amount(psbt) == 1_000
    inp.non_witness_utxo = deepcopy(prev_tx)
    inp.non_witness_utxo.vout[0].value += 1
    assert fee_amount(psbt) is None
    inp.non_witness_utxo = prev_tx
    psbt.outputs[0].value = 16_000
    assert fee_amount(psbt) is None


@pytest.mark.parametrize("build_script", [
    script.p2pkh, script.p2wpkh, lambda key: script.p2sh(script.p2wpkh(key)), script.p2tr,
])
def test_review_single_key_output_requires_script_and_derivation_match(build_script):
    seed = PSBTTestData.recipient_seed
    path = [0x80000000, 0, 3]
    root = root_for_seed(seed)
    key = root.derive(path).get_public_key()
    foreign_key = root.derive([4]).get_public_key()
    output = build_script(key)
    scope = OutputScope()
    network = SettingsConstants.MAINNET

    assert output_seed_match(scope, output, seed, network) is None
    claim = DerivationPath(root.my_fingerprint, path)
    if output.script_type() == "p2tr":
        scope.taproot_bip32_derivations[key] = ([], claim)
    else:
        scope.bip32_derivations[key] = claim
    assert output_seed_match(scope, output, seed, network) == "single"
    assert output_seed_match(scope, build_script(foreign_key), seed, network) is None
    claim.derivation = [4]
    assert output_seed_match(scope, output, seed, network) is None


@pytest.mark.parametrize("wrap_script", [script.p2sh, script.p2wsh, lambda sc: script.p2sh(script.p2wsh(sc))])
def test_review_multisig_proves_cosigner_only(wrap_script):
    seed = PSBTTestData.recipient_seed
    root = root_for_seed(seed)
    cosigner = root.derive([1]).get_public_key()
    other_keys = [root.derive([2]).get_public_key(), root.derive([3]).get_public_key()]
    multisig = script.multisig(2, [cosigner, other_keys[0]])
    output = wrap_script(multisig)
    scope = OutputScope()
    scope.bip32_derivations[cosigner] = DerivationPath(root.my_fingerprint, [1])
    scope.redeem_script = multisig
    scope.witness_script = multisig
    network = SettingsConstants.MAINNET

    assert output_seed_match(scope, output, seed, network) == "cosigner"
    assert output_seed_match(scope, wrap_script(script.multisig(2, other_keys)), seed, network) is None
