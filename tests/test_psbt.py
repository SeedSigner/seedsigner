import pytest

from binascii import a2b_base64, b2a_base64
from embit import ec, script
from embit.psbt import OutputScope
from embit.transaction import Transaction, TransactionInput, TransactionOutput

from seedsigner.models.decode_qr import DecodeQR
from seedsigner.models.psbt import PSBT
from seedsigner.models.psbt_parser import PSBTParser
from seedsigner.models.settings_definition import SettingsConstants

from psbt_testing_util import PSBTTestData, foreign_public_key


TX_FIELDS = [
    (2, 0xFFFFFFFD, 800_000),
    (2, 0, 800_000),
    (0, 0, 0),
]


def build_psbt(version: int, sequence: int, locktime: int) -> tuple[bytes, Transaction]:
    """
    Returns the serialized psbt and the transaction it describes, built straight from
    the raw fields rather than through PSBT.tx.
    """
    psbt = PSBT.parse(a2b_base64(PSBTTestData.SINGLE_SIG_NATIVE_SEGWIT_1_INPUT))
    psbt.outputs.append(OutputScope(vout=TransactionOutput(60_000_000, script.p2wpkh(foreign_public_key()))))
    psbt.tx_version = version
    psbt.locktime = locktime
    psbt.inputs[0].sequence = sequence

    expected_tx = Transaction(
        version=version,
        locktime=locktime,
        vin=[TransactionInput(inp.txid, inp.vout, sequence=sequence) for inp in psbt.inputs],
        vout=[out.vout for out in psbt.outputs],
    )
    raw = psbt.serialize()
    assert expected_tx.serialize() in raw
    return raw, expected_tx


@pytest.mark.parametrize("version, sequence, locktime", TX_FIELDS)
def test_parse_keeps_the_transaction_unchanged(version, sequence, locktime):
    raw, expected_tx = build_psbt(version, sequence, locktime)
    assert PSBT.parse(raw).tx.serialize() == expected_tx.serialize()


@pytest.mark.parametrize("version, sequence, locktime", TX_FIELDS)
def test_decoder_keeps_the_transaction_unchanged(version, sequence, locktime):
    raw, expected_tx = build_psbt(version, sequence, locktime)
    decoder = DecodeQR()
    decoder.add_data(b2a_base64(raw).strip().decode())
    assert decoder.get_psbt().tx.serialize() == expected_tx.serialize()


@pytest.mark.parametrize("version, sequence, locktime", TX_FIELDS)
def test_signature_commits_to_the_original_transaction(version, sequence, locktime):
    raw, expected_tx = build_psbt(version, sequence, locktime)
    psbt = PSBT.parse(raw)
    psbt_parser = PSBTParser(psbt, PSBTTestData.seed, network=SettingsConstants.REGTEST)
    psbt.sign_with(psbt_parser.root)
    trimmed_psbt = PSBTParser.trim(psbt)

    assert trimmed_psbt.tx.serialize() == expected_tx.serialize()

    inp = trimmed_psbt.inputs[0]
    public_key, signature = next(iter(inp.partial_sigs.items()))
    sighash = expected_tx.sighash_segwit(
        0,
        script.p2pkh_from_p2wpkh(psbt.inputs[0].utxo.script_pubkey),
        psbt.inputs[0].utxo.value,
        sighash=signature[-1],
    )
    assert public_key.verify(ec.Signature.parse(signature[:-1]), sighash)


def test_missing_fields_use_the_defaults():
    psbt = PSBT(Transaction(vin=[TransactionInput(b"\x01" * 32, 0)], vout=[]))
    psbt.tx_version = None
    psbt.locktime = None
    psbt.inputs[0].sequence = None

    assert psbt.tx.version == 2
    assert psbt.tx.locktime == 0
    assert psbt.tx.vin[0].sequence == 0xFFFFFFFF
