from embit import psbt
from embit.transaction import TransactionInput


class InputScope(psbt.InputScope):
    @property
    def vin(self):
        return TransactionInput(
            self.txid,
            self.vout,
            sequence=0xFFFFFFFF if self.sequence is None else self.sequence,
        )


class PSBT(psbt.PSBT):
    """
    embit falls back to its defaults whenever nSequence or the tx version is 0, so it
    signs a different transaction than the one it was given. Only fall back when the
    value is actually missing.
    """
    PSBTIN_CLS = InputScope

    @property
    def tx(self):
        return self.TX_CLS(
            version=2 if self.tx_version is None else self.tx_version,
            locktime=0 if self.locktime is None else self.locktime,
            vin=[inp.vin for inp in self.inputs],
            vout=[out.vout for out in self.outputs],
        )
