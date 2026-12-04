import logging
from binascii import hexlify
from embit import psbt, script, ec, bip32
from embit.descriptor import Descriptor
from embit.descriptor.errors import ArgumentError
from embit.networks import NETWORKS
from embit.psbt import PSBT, DerivationPath, InputScope, OutputScope, PSBTError
from embit.ec import PublicKey
from embit.transaction import SIGHASH
from io import BytesIO
from typing import List

from seedsigner.models.seed import Seed
from seedsigner.models.settings import SettingsConstants

logger = logging.getLogger(__name__)

class OPCODES:
    OP_RETURN = 106

    # Opcodes 0x01-0x4b are themselves the number of bytes to push, so 75 is the largest
    # payload a direct push can carry.
    OP_PUSHDATA_MAX_DIRECT = 75
    OP_PUSHDATA1 = 76
    OP_PUSHDATA2 = 77
    OP_PUSHDATA4 = 78
    OP_16 = 96



class PSBTVerificationError(Exception):
    """
    Base for the checks that reject a psbt outright while it is being parsed.

    A psbt that trips one of these is never shown to the user. The view layer should catch
    these exceptions and route to a warning (the severity of which and the allowed next
    steps are determined by the specific subclass error encountered).
    """
    pass


class PSBTFidelityBondError(PSBTVerificationError, ValueError):
    """
    A fidelity bond redemption that this seed will not sign: anything other than a lone
    BIP-46 bond input, at this seed's BIP-46 path for that locktime, spent to one output
    with the bond's own timelocks.

    Also a ValueError, which is what these checks raised before they had a type.
    """
    pass



class PSBTOutputOwnershipClaimError(PSBTVerificationError):
    """
    An output claims this seed's fingerprint on a key the seed does not derive.

    This is asserting that an output belongs to this seed when it does not. We treat this
    deception as an attack.
    """
    pass


class PSBTInputOwnershipClaimError(PSBTVerificationError):
    """
    An input claims this seed's fingerprint on a key the seed does not derive.

    The same type of false claim as the output case above, but a forged input claim simply
    renders the psbt unsignable (embit re-derives the real key and will refuse to sign on
    a mismatch).
    """
    pass


class PSBTSurplusDerivationPathsError(PSBTVerificationError):
    """
    Raised for three similar cases:
      * single sig: output has more than one derivation path entry.
      * multisig: an output confirmed to pay this seed claims more derivation path
        entries than its committed script has keys.
      * taproot: output has more than one derivation path entry claiming to be its
        internal key (i.e. claiming no leaf hashes).

    For single sig this is clearly a structural error and is not expected to be seen in
    the real world but it's worth the sanity check.

    For multisig, this could be an attempt to deceive the user, but we do not try to
    adjudicate that.
    """
    pass


class PSBTMixedDerivationPathTypesError(PSBTVerificationError):
    """
    An input or output declares derivation paths in both the ecdsa and the taproot key
    maps (bip32_derivations and taproot_bip32_derivations).

    This is a correctness problem (not expected to be seen in the real world) or
    potentially a weak form of deception, but we do not try to adjudicate that.
    """
    pass


class PSBTOutputOwnershipContradictionError(PSBTVerificationError):
    """
    The psbt's account of who an output pays contradicts which key(s) the output
    actually commits to.

    For multisig, it's one of:
      * The output claims one of our keys, but the script the psbt supplied for it does
        not match what the output actually commits to (the output's scriptPubKey).
      * The output claims that one of our keys is part of the multisig that owns the
        output, but that key is not part of the scriptPubKey commitment.
      * Our seed owns a key that is part of the scriptPubKey commitment, but the output
        claims a different seed in our place, by fingerprint or by listed public key.

    Single sig supplies no script, so both contradictions come from the rebuild alone: the
    output claims our key but commits to another key, or it commits to our key while
    claiming a different fingerprint in our place.

    We treat any of these deceptions as an attack.
    """
    pass


class PSBTInputOwnershipContradictionError(PSBTVerificationError):
    """
    The psbt's account of which keys control an input contradicts the script that input
    commits to. It claims one of this seed's keys on the input. Our seed really does
    derive that key, but the committed script does not use it.

    We treat this deception as an attack.
    """
    pass


class PSBTInputAmountVerificationError(PSBTVerificationError):
    """
    An input's declared amount is unproven or false, so the fee displayed cannot be trusted.
    It's one of these:
      * The input has no non_witness_utxo and its sighash doesn't commit to its amount.
      * The input's non_witness_utxo doesn't hash to the txid the input references.
      * The input's witness_utxo contradicts the verified non_witness_utxo.

    We treat any of these as an attack.
    """
    pass


class PSBTMissingInputUtxoError(PSBTVerificationError):
    """
    An input is missing its utxo, which holds its amount. A psbt supplies the amount in
    the witness_utxo or non_witness_utxo field, and without either there is no amount to
    verify. This is a correctness problem rather than an attack.
    """
    pass


class PSBTMalformedOpReturnError(PSBTVerificationError):
    """
    An OP_RETURN output's script is not made of complete pushes: a push runs past the end
    of the script, or an opcode is not a push at all.

    This is a malformed psbt rather than a proven deception, so we do not treat it as an
    attack.
    """
    pass


class PSBTMissingInputScriptError(PSBTVerificationError):
    """
    An input is missing a required script.

    Required scripts:
      * p2wsh: witness_script
      * p2sh: redeem_script
      * p2sh-p2wsh (nested segwit multisig): witness_script and redeem_script

    This is a correctness problem rather than an attack.
    """
    pass


class PSBTInputScriptMismatchError(PSBTVerificationError):
    """
    An input supplied a script that doesn't match what the input actually commits to.

    This sort of misleading script can lead the parser to an incorrect determination of
    whether an output is our change.

    We treat this deception as an attack.
    """
    pass


class PSBTExtraneousInputScriptError(PSBTVerificationError):
    """
    An input commits to a specific script type but also supplies an extraneous script that
    is not used by that script type (e.g. a redeem script is meaningless for native
    segwit).

    We don't try to decide whether this is an attack or a mistake.
    """
    pass


class PSBTUnsupportedDerivationPathError(PSBTVerificationError):
    """
    An input or output claims one of this seed's keys at a derivation path too short for
    any wallet to use:
      * the empty path, which is the master key itself. That key is a derivation root
        rather than a key any wallet spends from or receives at.
      * on an input, a path of one level, too short to hold both a branch and an
        address index.

    We don't try to decide whether this is an attack or a mistake.
    """
    pass


class PSBTUnsupportedScriptPathError(PSBTVerificationError):
    """
    An input only lets this seed sign through a taproot script path spend. Script path
    spends are not yet supported.
    """
    pass


class PSBTChangeDerivationPathError(PSBTVerificationError):
    """
    An output pays one of this seed's keys at a derivation path that the user's
    coordinator software is unlikely to check. The coins still belong to the user's seed,
    but their coordinator might never find them.

    Derivation paths are assessed as:
      * [base path] / change / address_index
        * (note: embit refers to the "change" level as the "branch")

    A change output is refused if its derivation path:
      * is too short to hold both a "branch" and an "address_index",
      * pays to a different wallet (base path) than the user's inputs being spent,
      * specifies a "branch" other than receive or change (0 or 1),
      * or specifies a hardened "address_index".

    We treat this as an attack.
    """
    def __init__(self, derivation_path: List[int]):
        super().__init__(f"Output pays this seed at {bip32.path_to_str(derivation_path)}, a path coordinator software is unlikely to check")
        self.derivation_path = derivation_path


class PSBTUnsortedMultisigKeysError(PSBTVerificationError):
    """
    A multisig output that holds this seed's key, with the inputs' script type and m-of-n,
    lists its keys out of sorted (BIP-67) order.

    We only support sortedmulti() wallets, which sort the keys in every script they
    derive. The ordering affects the resulting address derived for this output, and the
    user's coordinator might not find coins sent to it.

    An honest multi() wallet, which keeps its keys in one fixed order, can also produce
    this. So we don't try to decide whether this is an attack or a mistake.
    """
    pass


class PSBTUnverifiableMixedInputBasePathsError(PSBTVerificationError):
    """
    The inputs of a single sig segwit v0 psbt that this seed owns are at different
    base paths and non_witness_utxo data was not provided.

    The change path rules require change to go back to the same wallet (base path) that
    the inputs spend from. But if non_witness_utxo data is not provided, segwit v0 inputs
    can't be verified as genuine when they come from different base paths.

    Some advanced coordinators can create a legitimate psbt with mixed base paths and no
    non_witness_utxo data, but we disallow it regardless.
    """
    pass


class PSBTSeedCannotSignError(PSBTVerificationError):
    """
    The selected seed holds no key that could sign any input.

    This is a mismatch rather than an attack: the usual cause is the user picking the
    wrong seed. It is raised so the flow can say so up front, instead of walking the user
    through reviewing and approving a transaction that would then produce no signatures.
    """
    pass


class PSBTNegativeFeeError(PSBTVerificationError):
    """
    The outputs spend more than the inputs bring in, so the fee is negative.

    This is a malformed psbt rather than a proven deception, so we do not treat it as an
    attack.
    """
    pass


class PSBTUnsupportedMultisigDescriptorError(PSBTVerificationError):
    """
    The user's multisig descriptor is in an unsupported form. We only verify a psbt
    against a sortedmulti() descriptor whose keys all end in "/{0,1}/*".

    An honest wallet can produce an unsupported descriptor (e.g. a multi() wallet). So we
    don't try to decide whether this is an attack or a mistake.
    """
    pass


class PSBTInputDescriptorMismatchError(PSBTVerificationError):
    """
    One of this seed's inputs doesn't belong to the wallet that the user's descriptor
    defines.

    The user may have loaded the wrong descriptor. So we don't try to decide whether this
    is an attack or a mistake.
    """
    pass


class PSBTChangeDescriptorMismatchError(PSBTVerificationError):
    """
    A multisig change output doesn't come back to the wallet that the user's descriptor
    defines.

    The user may have another multisig wallet that also holds this seed's key. An honest
    transfer into that wallet looks the same. So we don't try to decide whether this is an
    attack or a mistake.
    """
    def __init__(self, change_num: int):
        super().__init__()
        self.change_num = change_num


class PSBTUnresolvedCosigners(Exception):
    """
    We could not resolve a multisig script's cosigners.

    Resolving them means tracing every key in the script back to one of the psbt's global
    xpubs.

    The global xpubs and the derivation paths are optional psbt fields. A psbt that leaves
    them out can't resolve its cosigners either. So unresolved cosigners are never grounds
    to reject the psbt.
    """
    pass


class PSBTMixedPathScript(Exception):
    """
    A multisig script's keys are at different branches or address indices (a mixed-path
    script).

    Standard wallets don't generate a mixed-path script: they derive every key in an
    address at the same branch and address index. So we withhold the script's cosigners.
    """
    pass


class PSBTParser():
    """
    Reads a psbt on behalf of one seed and works out everything the signing flow shows the
    user before they approve: the wallet policy (script type, plus m-of-n and the
    cosigners for multisig), the amount coming in, what is being spent, what comes back as
    change, the fee, where the spend is going, and any OP_RETURN payloads.

    Constructing it with a seed parses immediately; see parse() for what that establishes
    in what order and which psbts it turns away.

    The parse fully processes the psbt, validates what it can, then stores the organized
    results in the instance attributes (spend_amount, fee_amount, destination_addresses,
    etc.). Note that change_data and change_amount cover EVERY output coming back to this
    seed, including self-transfers to a receive address. The view layer tells the two
    apart by the branch index in the derivation path.

    A psbt is written by an untrusted coordinator. The metadata it carries about keys
    (fingerprints, derivation paths, xpubs) is a claim, not a fact. The onus is on us to
    verify by re-deriving from the signing seed.

    For multisig, re-deriving from the signing seed only proves our own key. The other
    keys are verified through the cosigners' xpubs, taken from the psbt or from the user's
    descriptor (see parse()).

    This class makes the difference visible in its own names:

      claimed_...   coordinator-supplied metadata (fingerprints, derivation paths, xpubs).
                    Safe to read and display; never safe to make a decision on.
      verified_...  a fact this device proved by re-deriving from the signing seed and
                    matching real key material. Only assigned by code that performed that
                    derivation.

    Invariant: no verified_ value is ever assigned from a claimed_ value without an
    intervening re-derivation from self.root or from the user's known-good descriptor.
    """

    # Upper bound on how many levels of derivation a single parse will cache. 1000 is
    # just slightly under a 3-of-5 multisig consolidating 200 inputs, which costs roughly
    # 650 kilobytes. A psbt that needs more levels than that still parses correctly; it
    # just stops getting cache hits once the cache is full.
    MAX_CACHED_DERIVATIONS = 1000

    # Input types whose sighash does NOT commit to the input amount, so each must supply
    # a non_witness_utxo:
    #   * "p2pkh" and "p2sh": legacy. "p2sh" here is legacy p2sh only; nested segwit
    #     (p2sh-p2wpkh and p2sh-p2wsh) is segwit, and its sighash commits the amount.
    #   * `None`: an unrecognized script type, held to the same rule as legacy.
    UNCOMMITTED_AMOUNT_SCRIPT_TYPES = [None, "p2pkh", "p2sh"]
    
    # Warn when the fee exceeds this percentage of what is being sent (outputs other than
    # change). TODO: Possibly make this configurable via settings.
    HIGH_FEES_WARNING_THRESHOLD = 25

    # The maximum difference allowed between a change output's address index and the
    # smallest address index of the relevant inputs being spent.
    CHANGE_ADDRESS_INDEX_WINDOW = 10_000

    # The non-fatal findings that can be recorded in self.warnings
    WARNING__OP_RETURN_BURN = "op_return_burn"
    WARNING__HIGH_FEE = "high_fee"
    WARNING__NO_CHANGE = "no_change"
    WARNING__CHANGE_ADDRESS_INDEX_BEYOND_WINDOW = "change_address_index_beyond_window"


    def __init__(self, p: PSBT, seed: Seed, network: str = SettingsConstants.MAINNET):
        self.psbt: PSBT = p
        self.seed = seed
        self.network = network

        self.policy = None
        self.spend_amount = 0
        self.change_amount = 0
        self.change_data = []
        self.fee_amount = 0
        self.verified_input_amount = 0
        self.num_inputs = 0
        self.destination_addresses = []
        self.destination_amounts = []

        # One entry per OP_RETURN output, in output order. Consensus allows more than one,
        # and Bitcoin Core v30 dropped the one-per-transaction relay rule.
        self.op_return_data: List[bytes] = []

        # The value on each OP_RETURN output, in the same order, and their total. Sats
        # sent to an OP_RETURN are burned so they get their own total.
        self.op_return_amounts: List[int] = []
        self.burn_amount: int = 0

        # Whether the fee is high relative to what is being sent; see has_high_fee().
        # Computed once at the end of parse() so the views can read it without each
        # re-walking the outputs.
        self.is_high_fee: bool = False

        # The psbt's non-fatal findings, as WARNING__* constants, most serious first
        self.warnings: List[str] = []

        # Contains one entry per input in psbt.inputs and per output in psbt.outputs. Each
        # entry lists every derivation path the seed genuinely owns there, in the order
        # the psbt lists them. On an input, the key at each listed path is also one the
        # input's committed script spends with. An input or output that does not claim
        # any of our keys gets an empty list, as does an input carrying a held finding.
        self.verified_input_derivation_paths: List[List[DerivationPath]] = []
        self.verified_output_derivation_paths: List[List[DerivationPath]] = []

        # The findings held until later in the parse, in the order they were found, and
        # the index of each output that carries one.
        self.held_input_findings: List[PSBTVerificationError] = []
        self.held_output_findings: List[PSBTVerificationError] = []
        self.held_output_indices: List[int] = []

        # The verified derivation paths of multisig outputs that pay a multisig our seed
        # is part of, but that we count as spends. Either their cosigners differ from the
        # inputs' cosigners (or the output's policy has none), or their script's keys are
        # unsorted.
        self.verified_spend_output_derivation_paths: List[DerivationPath] = []

        # The user's multisig descriptor, once it has been verified against the psbt's
        # inputs and change.
        self.verified_multisig_descriptor: Descriptor | None = None

        self.root = None

        if self.seed is not None:
            self.parse()


    def get_change_data(self, change_num: int) -> dict:
        if change_num < len(self.change_data):
            return self.change_data[change_num]


    @property
    def num_change_outputs(self):
        return len(self.change_data)


    @property
    def is_multisig(self):
        """
            Multisig psbts will have "m" and "n" defined in policy
        """
        return "m" in self.policy


    @property
    def are_cosigners_resolved(self):
        """
            Multisig psbts whose input keys all trace back to the global xpubs will have
            "cosigners" defined in policy
        """
        return "cosigners" in self.policy


    @property
    def num_destinations(self):
        return len(self.destination_addresses)


    @property
    def num_op_returns(self):
        return len(self.op_return_data)


    def _set_root(self):
        self.root = bip32.HDKey.from_seed(self.seed.seed_bytes, version=NETWORKS[SettingsConstants.map_network_to_embit(self.network)]["xprv"])


    def parse(self):
        """
        Establishes, in order:

          1. _fill_missing_fingerprints: backfills all-zero fingerprints, but only where
             the seed provably derives the key.

          2. _verify_claimed_output_derivation_paths: each output that claims to pay the
             seed declares a derivation path that must be verified.

          3. _verify_input_amounts_and_scripts: verifies each input's claimed amount, then
             totals them as verified_input_amount. Each input must also supply every
             script it commits to and no others.

          4. _parse_inputs: determines which inputs this seed can sign, and the wallet
             policy. An input's claims on this seed are verified. Each verified claim must
             also be a key that the input's committed script uses. Every input must
             resolve to the same policy otherwise a RuntimeError is raised (TODO: replace
             the RuntimeError with a PSBTVerificationError subclass so the View can
             deliberately catch this scenario and route accordingly).

             A policy is one of:
               - single-sig: the script type alone. Says nothing about keys.
               - multisig, cosigners resolved: script type, m-of-n, and the cosigner
                 xpubs that the script's keys trace back to. The keys all share one
                 branch and address index.
               - multisig, cosigners unresolved: script type and m-of-n only.

          5. _reject_if_seed_cannot_sign: rejects the psbt if none of the inputs can be
             signed by the seed. A mismatch rather than an attack, caught here so the flow
             can say so before showing a transaction.

          6. _parse_outputs: organizes the output data (amounts, destination_addresses,
             etc.) and verifies the ownership of the outputs that come back to this seed
             via:
             - single-sig: Rebuild the output script from the seed and match it against
               the committed scriptPubKey.
             - multisig: Match each of the seed's verified keys against the pubkeys in
               the script the output commits to.
             Every change_data entry after this point will carry a derivation path that
             our seed provably owns. Also rejects a psbt whose outputs spend more than its
             inputs bring in.

          7. _evaluate_change_derivation_paths: verifies that every output coming back to
             this seed uses what we consider a valid change derivation path. Also
             identifies any change address indices that are far past the indices of the
             spending wallet's inputs; they're flagged for the user to review.

          8. _evaluate_input_base_paths: verifies that a single sig segwit v0 psbt spends
             from a single wallet, unless each of those inputs supplies a
             non_witness_utxo. No-op for other script types.

        Held findings:
        The parse reports the most serious problem it finds. A finding we treat as an
        attack stops the parse at the step that finds it, since nothing found later can
        outrank it. Parsing may uncover other milder findings along the way. Those are
        held aside so that later checks can still find something more serious. Held
        findings can only wait up to the point where they must be raised to prevent
        subsequent checks from relying on the problematic data.

        Optimization via child_key_derivation_cache:
        Parsing traverses a derivation path down to an individual address one level at a
        time, over and over, and where that traversal begins depends on the wallet.

        Single-sig traverses the full path down from our own master key, on every OUTPUT
        the PSBT claims is ours.

        Multisig instead traverses just the last two levels down from each cosigner's
        account xpub, once per cosigner, on every INPUT and on every OUTPUT carrying the
        multisig script.

        Deriving each level costs a hash and an elliptic curve operation, and these
        traversals overlap heavily: everything in one account shares the same opening
        levels, differing only in the address at the end.

        So every level derived during this parse is kept in a cache and reused. See
        _derive_with_cache_via_indices.

        Note that the cache is only useful within a single parse so it is not preserved.
        """
        if self.psbt is None:
            logger.info(f"self.psbt is None!!")
            return False

        if not self.seed:
            logger.info("self.seed is None!")
            return False

        self._set_root()

        child_key_derivation_cache = {}

        # Try to fix missing fingerprints before parsing
        self._fill_missing_fingerprints(child_key_derivation_cache)

        # Work out which outputs this seed actually owns before anything below reads the
        # psbt's claims about them.
        self._verify_claimed_output_derivation_paths(child_key_derivation_cache)

        # Single source of truth for input amounts: each is verified before it is totaled
        self._verify_input_amounts_and_scripts()

        rt = self._parse_inputs(child_key_derivation_cache)
        if rt == False:
            return False

        self._reject_if_seed_cannot_sign()

        rt = self._parse_outputs(child_key_derivation_cache)
        if rt == False:
            return False

        if self.held_input_findings:
            # The checks to this point did not raise any attack-level exceptions, but a
            # milder input finding was held and is grounds for rejecting the psbt.
            raise self.held_input_findings[0]

        self._evaluate_change_derivation_paths()

        self._evaluate_input_base_paths()

        if self.held_output_findings:
            # A milder output finding that was held from earlier in the parse can now be
            # raised, rejecting the psbt.
            raise self.held_output_findings[0]

        # Every total is known now, so settle this once rather than per view.
        self.is_high_fee = self.has_high_fee()

        # Record the non-fatal findings, most serious first
        self.warnings = []
        if self.burn_amount > 0:
            self.warnings.append(PSBTParser.WARNING__OP_RETURN_BURN)

        if self.is_high_fee:
            self.warnings.append(PSBTParser.WARNING__HIGH_FEE)

        if self.change_amount == 0:
            self.warnings.append(PSBTParser.WARNING__NO_CHANGE)

        for change_output in self.change_data:
            if change_output["address_index_beyond_window"]:
                self.warnings.append(PSBTParser.WARNING__CHANGE_ADDRESS_INDEX_BEYOND_WINDOW)
                break

        return True


    def _verify_input_amounts_and_scripts(self):
        """
        Verifies each input's declared amount before it is added to the total. Also
        verifies that the input supplies every script it commits to and no others. This
        allows us to determine the input's script type; some types have specific utxo data
        requirements for verifying the input's amount.

        Since SeedSigner is airgapped, we can't look up what an input is actually worth.
        We're relying on what the coordinator declared. Unchecked, a compromised
        coordinator could declare false amounts and have us display any fee it liked. See
        the miner fee attack described in embit's InputScope.verify().

        Despite the name, an input's non_witness_utxo is the *entire* transaction that
        created the coin being spent, so we can hash it and confirm it produces the txid
        this input claims to spend. A witness_utxo is just the one output, with no such
        proof.

        Coordinators typically only supply the witness_utxo for segwit and taproot inputs,
        where the sighash commits the input amount. A lie there invalidates the signature
        instead of burning funds. Legacy sighashes (p2pkh and p2sh) commit no amount at
        all, so legacy inputs must supply a non_witness_utxo.

        Known limitation: that sighash protection is not absolute. BIP-143 commits only
        the amount of the input being signed. A coordinator who tricks a user into signing
        the same multi-input transaction more than once can understate different inputs in
        each round, so every round shows a normal-looking fee. It then combines each
        input's signature from a round where that input's amount was true, producing a
        valid transaction whose real fee is far higher than any round showed
        (CVE-2020-14199). Taproot is not affected: BIP-341 commits the amount of every
        input.

        We accept that risk for segwit rather than warn about it, because the data needed
        to close it isn't coming. Wallets generally provide non_witness_utxo *or*
        witness_utxo but not both, likely to keep psbts small for QR-based signers.
        Warning on it would therefore fire on nearly every ordinary multi-input segwit
        spend.

        Raises:
          * PSBTMissingInputUtxoError: An input's utxo is missing.
          * PSBTInputAmountVerificationError: An input's amount is unproven or false.
          * PSBTMissingInputScriptError: An input is missing a script it commits to.
          * PSBTInputScriptMismatchError: An input supplies the wrong script.
          * PSBTExtraneousInputScriptError: An input supplies an extraneous script.
        """
        verified_input_amount = 0
        for i, inp in enumerate(self.psbt.inputs):
            if inp.non_witness_utxo is None and inp.witness_utxo is None:
                # We have no utxo data at all. This PSBT is invalid: it tries to spend an
                # input whose source coin/value is completely unknown and unverifiable.
                raise PSBTMissingInputUtxoError(f"Input {i} has no utxo data")

            if inp.non_witness_utxo is not None:
                # Make sure inp.vout points to an output that exists in the
                # non_witness_utxo.
                if inp.vout >= len(inp.non_witness_utxo.vout):
                    raise PSBTMissingInputUtxoError(f"Input {i}: outpoint index {inp.vout} is out of range of its non_witness_utxo")

                try:
                    # verify() checks that the provided non_witness_utxo matches the txid
                    # this input spends.
                    inp.verify()
                except PSBTError as e:
                    # The provided non_witness_utxo is not the transaction that created
                    # this coin. As a result, we cannot trust the psbt's claims about the
                    # amount this input spends. We treat this as an attack.
                    raise PSBTInputAmountVerificationError(f"Input {i}: {e}")

                # With both non_witness_utxo and witness_utxo present, compare them.
                # verify() only proved the non_witness_utxo, so the witness_utxo must
                # match its output at inp.vout.
                if inp.witness_utxo is not None:
                    prevout = inp.non_witness_utxo.vout[inp.vout]
                    if prevout.value != inp.witness_utxo.value or prevout.script_pubkey.data != inp.witness_utxo.script_pubkey.data:
                        # The amounts or scripts contradict. Reject the psbt.
                        raise PSBTInputAmountVerificationError(f"Input {i}: witness_utxo doesn't match verified non_witness_utxo")

            # The next check relies on being able to trust the input's scripts. So we must
            # verify that the input supplies every script it commits to and no others.
            PSBTParser._verify_input_scripts(inp, inp.script_pubkey)

            if inp.non_witness_utxo is None:
                # Only a witness_utxo, so there is no previous transaction to hash. Raise
                # if the sighash does not commit to the amount: without that commitment,
                # the signature would still be valid for a false amount.
                script_type = PSBTParser._get_script_type(inp, inp.script_pubkey)
                if script_type in PSBTParser.UNCOMMITTED_AMOUNT_SCRIPT_TYPES:
                    raise PSBTInputAmountVerificationError(f"Input {i}: {script_type} input has no non_witness_utxo to verify against")

            # Every check passed, so this input amount is verified
            verified_input_amount += inp.utxo.value

        # Only assigned once every input has passed, so a rejected psbt leaves no partial
        # total.
        self.verified_input_amount = verified_input_amount


    def _parse_inputs(self, child_key_derivation_cache: dict):
        """
        Verifies each input's claims on this seed and determines the wallet policy.
        Perceived attacks are raised immediately. Milder errors are held; processing of
        the inputs continues uninterrupted. Every input must resolve to the same policy,
        otherwise a RuntimeError is raised.

        First we re-derive each key the input claims for our seed, which confirms that the
        key is ours. But the script an input commits to is what decides who can spend it;
        the coordinator could attach our key to an input that someone else owns. So we
        then confirm that the committed script does indeed use our key.

        We need to be certain which inputs are ours because they determine what a valid
        change output should look like.

        Note: when the cosigners can't be determined, the wallet policy only consists of
        the script type and m-of-n. So inputs from two multisig wallets with the same
        script type and m-of-n would be considered the same wallet. Only a user-provided
        descriptor can disambiguate the inputs.

        Holds:
          * PSBTInputOwnershipClaimError: An input carries a false claim on this seed.
          * PSBTMixedDerivationPathTypesError: An input has entries in both derivation
            path maps.
          * PSBTUnsupportedDerivationPathError: An input claims one of our keys at a
            derivation path too short for any wallet to use.
          * PSBTUnsupportedScriptPathError: An input only lets this seed sign through a
            taproot script path spend.
        """
        self.num_inputs = len(self.psbt.inputs)
        self.verified_input_derivation_paths = []
        for input_index, inp in enumerate(self.psbt.inputs):
            # Verify every entry on this input that claims our fingerprint
            try:
                verified_derivation_paths = PSBTParser._get_seed_derivation_paths(inp, self.root, child_key_derivation_cache)
            except (PSBTInputOwnershipClaimError, PSBTMixedDerivationPathTypesError, PSBTUnsupportedDerivationPathError) as e:
                # Held rather than raised, and this input is left with no verified
                # derivation paths.
                self.held_input_findings.append(e)
                verified_derivation_paths = []

            script_pubkey = inp.script_pubkey

            inp_policy = PSBTParser._get_policy(inp, script_pubkey, self.psbt.xpubs, child_key_derivation_cache)
            if inp_policy.get("fidelity_bond") and verified_derivation_paths:
                # Only an input this seed provably signs gets the bond rules. A false or
                # foreign claim is left to the ownership findings above, which outrank it.
                self._validate_fidelity_bond_input(input_index, inp, script_pubkey)
            if self.policy == None:
                self.policy = inp_policy
            else:
                if self.policy != inp_policy:
                    # TODO: Read the policy only from the user's own inputs. Requiring
                    # every input to share one policy rejects a collaborative spend whose
                    # other party spends from a different script type or multisig wallet,
                    # which is allowed by BIP-174 and BIP-78.
                    raise RuntimeError("Mixed inputs in the transaction")

            # Now check each verified claim against the input's committed script. We read
            # the entries from the input's own maps so that each taproot entry's leaf
            # hashes come with it.
            script_committed_derivation_paths = []
            has_leaf_key_claim = False

            for public_key, derivation_path_obj in inp.bip32_derivations.items():
                if derivation_path_obj not in verified_derivation_paths:
                    # We check only the claims on our seed that verified above
                    continue

                seed_public_key = PSBTParser._derive_with_cache_via_derivation_path(self.root, derivation_path_obj, child_key_derivation_cache).get_public_key()
                if not PSBTParser._input_spends_with_key(inp, inp_policy, script_pubkey, seed_public_key):
                    # The psbt said this input is controlled by our key at that path, but
                    # the input's committed script does not use that key. We treat this
                    # deception as an attack.
                    raise PSBTInputOwnershipContradictionError(f"Input claims this seed at {bip32.path_to_str(derivation_path_obj.derivation)} but its committed script does not use that key")

                script_committed_derivation_paths.append(derivation_path_obj)

            for public_key, (leaf_hashes, derivation_path_obj) in inp.taproot_bip32_derivations.items():
                if derivation_path_obj not in verified_derivation_paths:
                    # We check only the claims on our seed that verified above
                    continue

                seed_public_key = PSBTParser._derive_with_cache_via_derivation_path(self.root, derivation_path_obj, child_key_derivation_cache).get_public_key()
                if PSBTParser._input_spends_with_key(inp, inp_policy, script_pubkey, seed_public_key):
                    script_committed_derivation_paths.append(derivation_path_obj)

                elif leaf_hashes:
                    # This entry lists the script tree leaves its key appears in. Signing
                    # with a key in a leaf takes a script path spend, which we do not
                    # support yet, so this entry is dropped.
                    has_leaf_key_claim = True

                elif inp_policy["type"] == "p2tr" and inp.taproot_merkle_root is None:
                    # The psbt claims our key as this input's internal key. The input may
                    # commit to that key tweaked by a script tree, but the psbt did not
                    # supply the tree's merkle root, so we cannot rebuild the tweak. An
                    # omitted optional field is not a contradiction, so this entry is
                    # dropped.
                    pass

                else:
                    # The psbt said this input is controlled by our key at that path, but
                    # the input's committed script does not use that key. We treat this
                    # deception as an attack.
                    raise PSBTInputOwnershipContradictionError(f"Input claims this seed at {bip32.path_to_str(derivation_path_obj.derivation)} but its committed script does not use that key")

            if script_committed_derivation_paths == [] and has_leaf_key_claim:
                # None of our claims on this input passed. At least one of them is a key
                # in a script tree leaf, so this seed could only sign the input through a
                # script path spend. Held rather than raised.
                self.held_input_findings.append(PSBTUnsupportedScriptPathError("Input can only be signed through a taproot script path spend"))

            self.verified_input_derivation_paths.append(script_committed_derivation_paths)


    @staticmethod
    def _verify_input_scripts(inp: InputScope, script_pubkey: script.Script):
        """
        Checks that an input supplies exactly the scripts it commits to.

        **** For just p2sh or p2wsh inputs: ****
        A p2sh or p2wsh scriptPubKey holds only a hash of the script the input spends
        with. So we have to rebuild what the input commits to and compare our result
        against the input's scriptPubKey:
            p2wsh:       p2wsh(witness_script) == scriptPubKey
            p2sh:        p2sh(redeem_script)   == scriptPubKey
            p2sh-p2wpkh: p2sh(redeem_script)   == scriptPubKey

        Multisig nested segwit has TWO layers to check:
            p2sh-p2wsh:  p2sh(redeem_script)   == scriptPubKey
                         p2wsh(witness_script) == redeem_script

        **** For all script types: ****
        Each input commits to a specific script type. It should not include any extraneous
        scripts that are not required by that script type (e.g. a witness_script on a p2sh
        input). Such a script could distort the parser's understanding of the wallet being
        spent from, which would affect its determination of whether an output is the
        user's change. But it's also possible that a buggy coordinator just created an odd
        psbt. Either way, we reject the psbt.
        ****

        Raises:
          * PSBTMissingInputScriptError: An input is missing a script it commits to.
          * PSBTInputScriptMismatchError: An input supplies the wrong script.
          * PSBTExtraneousInputScriptError: An input supplies an extraneous script.
        """
        # TODO: Support finalized inputs, such as a payjoin receiver's input. Finalizing
        # an input clears its script fields and leaves the script only in its final
        # scriptSig or witness, so a finalized p2sh or p2wsh input is rejected here for
        # missing its script. Recover the script from the final fields, verify it the same
        # way, and read the policy from it.
        script_type = script_pubkey.script_type()
        expects_redeem_script = False
        expects_witness_script = False

        if script_type == "p2wsh":
            expects_witness_script = True

            if inp.witness_script is None:
                raise PSBTMissingInputScriptError("Input commits to a witness script it did not supply")

            # The scriptPubKey holds a hash of the witness script, so we rebuild the
            # scriptPubKey from the supplied one and compare.
            if script.p2wsh(inp.witness_script).data != script_pubkey.data:
                raise PSBTInputScriptMismatchError("Input's witness script is not the one its scriptPubKey commits to")

        elif script_type == "p2sh":
            expects_redeem_script = True

            if inp.redeem_script is None:
                raise PSBTMissingInputScriptError("Input commits to a redeem script it did not supply")

            # The scriptPubKey holds a hash of the redeem script, so we rebuild the
            # scriptPubKey from the supplied one and compare. For legacy p2sh multisig and
            # p2sh-p2wpkh, the redeem script is the only layer.
            if script.p2sh(inp.redeem_script).data != script_pubkey.data:
                raise PSBTInputScriptMismatchError("Input's redeem script is not the one its scriptPubKey commits to")

            # Nested segwit: the redeem script is itself a commitment to a witness script,
            # so p2sh-p2wsh has a second layer to check.
            if inp.redeem_script.script_type() == "p2wsh":
                expects_witness_script = True

                if inp.witness_script is None:
                    raise PSBTMissingInputScriptError("Nested segwit input commits to a witness script it did not supply")

                if script.p2wsh(inp.witness_script).data != inp.redeem_script.data:
                    raise PSBTInputScriptMismatchError("Nested segwit input's witness script is not the one its redeem script commits to")

        # Any script beyond the ones this input commits to is extraneous
        if inp.redeem_script is not None and not expects_redeem_script:
            raise PSBTExtraneousInputScriptError("Input supplied a redeem script its scriptPubKey does not commit to")

        if inp.witness_script is not None and not expects_witness_script:
            raise PSBTExtraneousInputScriptError("Input supplied a witness script its scriptPubKey does not commit to")


    @staticmethod
    def _input_spends_with_key(inp: InputScope, inp_policy: dict, script_pubkey: script.Script, public_key: PublicKey) -> bool:
        """
        Answers whether public_key is one of the keys that the input actually spends
        with.

        Single sig: rebuild the scriptPubKey from the key and compare it to the input's
        committed scriptPubKey.

        Taproot: a key path spend uses the internal key tweaked by the input's merkle root
        (an empty one when the psbt supplies none). That is the same tweak embit signs
        with, so we rebuild the scriptPubKey from the key tweaked that way. A key in a
        script tree leaf rebuilds some other scriptPubKey, so it gets False here.

        Multisig: look for the key among the pubkeys in the supplied script.
        _verify_input_scripts has already tied that script to the scriptPubKey, directly
        for p2wsh and legacy p2sh, and through the redeem script for nested segwit. So its
        pubkeys are the ones the input really spends with.
        """
        policy_type = inp_policy["type"]

        if inp_policy.get("fidelity_bond"):
            # A BIP-46 timelocked witness script spends with exactly one key, which
            # _get_policy read from the script _verify_input_scripts already checked.
            return inp_policy["pubkey"] == public_key.sec().hex()

        if policy_type == "p2tr":
            tweaked_public_key = public_key.taproot_tweak(inp.taproot_merkle_root or b"")
            OP_1 = b"\x51"  # segwit version byte
            OP_PUSHBYTES_32 = b"\x20"
            return OP_1 + OP_PUSHBYTES_32 + tweaked_public_key.xonly() == script_pubkey.data

        if policy_type in ("p2pkh", "p2sh-p2wpkh", "p2wpkh"):
            return PSBTParser._build_singlesig_script(policy_type, public_key).data == script_pubkey.data

        if policy_type in ("p2wsh", "p2sh-p2wsh"):
            multisig_script = inp.witness_script
        elif policy_type == "p2sh":
            multisig_script = inp.redeem_script
        else:
            # Safety catch-all: any new script types will need explicit handling
            # above. Note that embit reports unrecognized script types as `None`,
            # which is also caught here.
            raise RuntimeError(f"Unsupported policy type: {policy_type}")

        return PSBTParser._multisig_script_contains_key(multisig_script, public_key)


    def _hold_output_finding(self, output_index: int, finding: PSBTVerificationError):
        """
        Holds a finding along with the index of the output that carries it.
        """
        self.held_output_findings.append(finding)
        self.held_output_indices.append(output_index)


    def _parse_outputs(self, child_key_derivation_cache: dict):
        """
        Sorts each output into change coming back to this seed, an external spend, or
        OP_RETURN data, and totals the amounts for each. Note that self-transfer/receive
        outputs are also considered "change".

        Most of the work here is sorting through the psbt's claims about which, if any,
        outputs are paying a key that can be derived from our seed, and then doing all
        possible independent verifications for the given output data.

        Perceived attacks are raised immediately. Milder errors are held, and processing
        of the outputs continues uninterrupted.

        Holds:
          * PSBTSurplusDerivationPathsError: An output claims more derivation path entries
            than it can use.
          * PSBTUnsortedMultisigKeysError: A multisig output that holds this seed's key,
            with the inputs' script type and m-of-n, lists its keys out of sorted order.
        """

        """********************* How output ownership is determined *********************
        Many outputs are obviously NOT ours. An output is only considered possible
        change if its policy matches the inputs' policy "shape" (script type, plus m-of-n
        for multisig; see parse()); anything else is recorded as an external spend.

        The psbt will usually annotate which key(s) a change output pays (see embit's
        bip32_derivations and taproot_bip32_derivations), but this is just a claim
        supplied by the coordinator. These annotations are not authoritative. But such
        claims are significant; if our checks prove that the claim is false, we consider
        the deception an attack.

        -- Proving the claim --
        The output's scriptPubKey determines where the value ACTUALLY goes. But the
        scriptPubKey only contains a hash of the spending conditions (note: taproot uses a
        tweaked key instead), so we can't simply inspect the scriptPubKey to determine if
        the output is ours.

        We must build our own version of the scriptPubKey via:
          * single sig: derive a key from our seed using the claimed derivation path.
          * multisig: hash the claimed witness_script or redeem_script, then check that a
            key derived from our seed is among that script's keys.

        That leaves us holding two independent answers about the same output: which key it
        commits to (our rebuild, matched against the scriptPubKey), and which key the psbt
        says it commits to (the claim). We evaluate the output on those two facts:

                                     | claims this seed     | doesn't claim this seed
            -------------------------+----------------------+-------------------------
            commits to our key       | presumed change      | contradiction
            commits to another key   | contradiction        | presumed external spend

        If our two answers contradict each other, the psbt has been caught in a deception.
        We raise an exception and reject the psbt.

        Multisig change can't be fully verified until later in the process, so we use
        "presumed" to avoid conveying a false impression of certainty. Single sig carries
        its own note later in this function about its guarantees.

        (note one exception: no taproot mismatch is rejected. A script tree tweaks our
        internal key, so an honest taproot change output fails to match too, and we cannot
        yet tell that apart from an output that claims our key but pays someone else. All
        taproot mismatches pass as EXTERNAL spends and are never considered "change".)
        ******************************************************************************"""
        self.spend_amount = 0
        self.change_amount = 0
        self.change_data = []
        self.verified_spend_output_derivation_paths = []
        self.fee_amount = 0
        self.destination_addresses = []
        self.destination_amounts = []
        self.op_return_data = []
        self.op_return_amounts = []
        self.burn_amount = 0

        # Asking the PSBT for its transaction rebuilds that entire transaction from
        # scratch on every single request. The outputs are consulted a dozen times
        # over the course of the loop below, so grab them once now.
        vout = self.psbt.tx.vout

        for i, out in enumerate(self.psbt.outputs):
            out_policy = PSBTParser._get_policy(out, vout[i].script_pubkey, self.psbt.xpubs, child_key_derivation_cache)
            is_presumed_change = False

            # Is this output change? If this output's policy is superficially similar to
            # the spending wallet's policy (e.g. they're both 2-of-3 p2wsh), then it's a
            # candidate for being change. An output carrying a held finding is counted as
            # a spend instead.
            if i not in self.held_output_indices and self._is_change_candidate(out, out_policy):
                # Begin the extensive work to fully verify whether this output is indeed
                # change.

                # Each of these is a claim we build our proof from, then keep for the
                # follow-up check its signature type needs:
                #   * Single sig: the derivation path the seed derives a key at.
                #   * Multisig: the witness or redeem script the coordinator supplied.
                #     Only one of these will be needed, depending on the output type.
                singlesig_derivation_path = None
                multisig_script = None

                # Compared against the output's real scriptPubKey below
                rebuilt_script_pubkey = script.Script(b"")

                # multisig, we know witness script
                if self.policy["type"] == "p2wsh":
                    multisig_script = out.witness_script
                    rebuilt_script_pubkey = script.p2wsh(multisig_script)

                elif self.policy["type"] == "p2sh-p2wsh":
                    multisig_script = out.witness_script
                    rebuilt_script_pubkey = script.p2sh(script.p2wsh(multisig_script))

                # Arbitrary p2sh; includes pre-segwit multisig (m/45')
                elif self.policy["type"] == "p2sh":
                    multisig_script = out.redeem_script
                    rebuilt_script_pubkey = script.p2sh(multisig_script)

                # single-sig; taproot handled separately below.
                elif self.policy["type"] in ("p2pkh", "p2sh-p2wpkh", "p2wpkh"):
                    # Sanity check; a single sig output shouldn't have multiple derivation
                    # paths.
                    if len(out.bip32_derivations) > 1:
                        self._hold_output_finding(i, PSBTSurplusDerivationPathsError("Single-key output claims more than one derivation path"))

                    # Rebuild the scriptPubKey from the key at the claimed derivation path
                    elif len(out.bip32_derivations.values()) == 1:
                        singlesig_derivation_path = list(out.bip32_derivations.values())[0]
                        seed_public_key = PSBTParser._derive_with_cache_via_derivation_path(self.root, singlesig_derivation_path, child_key_derivation_cache).get_public_key()
                        rebuilt_script_pubkey = PSBTParser._build_singlesig_script(self.policy["type"], seed_public_key)
                    else:
                        # There's nothing for us to verify against so this output will be
                        # considered an external spend.
                        pass

                elif self.policy["type"] == "p2tr":
                    taproot_entries = list(out.taproot_bip32_derivations.values())

                    if len(taproot_entries) == 0:
                        # There's nothing for us to verify against so this output will be
                        # considered an external spend.
                        pass
                    else:
                        # A taproot output has exactly one internal key. So an output
                        # should not claim multiple derivation path entries for the
                        # internal key. However, taproot outputs can have additional
                        # entries for keys in script tree leaves. So we count just the
                        # internal key claims:
                        internal_key_claims = sum(1 for leaf_hashes, _ in taproot_entries if not leaf_hashes)
                        if internal_key_claims > 1:
                            self._hold_output_finding(i, PSBTSurplusDerivationPathsError("Taproot output claims more than one internal key"))

                        elif len(taproot_entries) == 1 and internal_key_claims == 1:
                            leaf_hashes, singlesig_derivation_path = taproot_entries[0]
                            seed_public_key = PSBTParser._derive_with_cache_via_derivation_path(self.root, singlesig_derivation_path, child_key_derivation_cache).get_public_key()
                            rebuilt_script_pubkey = PSBTParser._build_singlesig_script(self.policy["type"], seed_public_key)
                        else:
                            # This output has at least one derivation path entry for a key
                            # in a script tree leaf. But since we don't yet parse the
                            # script tree, we can't reconstruct the output's correct
                            # scriptPubKey. So this output will fail to match its
                            # scriptPubKey below, at which point it will be considered an
                            # external spend. This is the best we can do when we cannot
                            # verify ownership.
                            # TODO: Support keys in script tree leaves
                            pass

                else:
                    # Safety catch-all: any new script types will need explicit handling
                    # above. Note that embit reports unrecognized script types as `None`,
                    # which is also caught here.
                    raise RuntimeError(f"Unsupported policy type: {self.policy['type']}")

                verified_derivation_paths = self.verified_output_derivation_paths[i]

                if i in self.held_output_indices:
                    # The surplus check above held a finding, so we cannot tell which of
                    # this output's entries describes it. It is counted as a spend.
                    pass

                elif rebuilt_script_pubkey.data == vout[i].script_pubkey.data:
                    # The scriptPubKey we created using our own seed matched what this
                    # output is actually committing to.

                    if singlesig_derivation_path is not None:
                        if verified_derivation_paths == []:
                            # The output pays this seed but the psbt claimed a different
                            # fingerprint here. We treat this deception as an attack.
                            raise PSBTOutputOwnershipContradictionError(f"Output pays this seed at {bip32.path_to_str(singlesig_derivation_path.derivation)} but does not claim it there")

                        if verified_derivation_paths != [singlesig_derivation_path]:
                            # Shouldn't be able to reach here: the surplus check above
                            # allows only one entry, and the ownership scan sets aside a
                            # scope populating both derivation path maps, so the scan can
                            # only have verified this same path.
                            raise RuntimeError(f"Output {i} verified at a path it does not pay")

                        # We've now verified that the key we derived from our seed at the
                        # claimed path is the key this output pays. Despite the "presumed"
                        # variable name, the output IS provably ours.
                        is_presumed_change = True

                    elif multisig_script is not None:
                        if verified_derivation_paths == []:
                            # No entry claimed this seed's fingerprint, but we already
                            # have everything we need to see if our seed is actually in
                            # the output script.
                            for derivation_path_obj in out.bip32_derivations.values():
                                # Each entry pairs a derivation path with the public key
                                # the coordinator says sits there. Both are its own
                                # claims, so we read only the path and derive the key
                                # ourselves.
                                seed_public_key = PSBTParser._derive_with_cache_via_derivation_path(self.root, derivation_path_obj, child_key_derivation_cache).get_public_key()

                                if PSBTParser._multisig_script_contains_key(multisig_script, seed_public_key):
                                    # The output pays a multisig this seed is part
                                    # of, but the psbt did not claim our key there.
                                    # We treat this deception as an attack.
                                    raise PSBTOutputOwnershipContradictionError(f"Output's committed script holds this seed's key at {bip32.path_to_str(derivation_path_obj.derivation)} but the psbt claims another fingerprint and/or public key there")

                            # We have derived a key from our seed for every derivation
                            # path this output supplies, but none of our keys match any
                            # of the keys in this output's script. So we consider this
                            # output an external spend.
                            pass

                        else:
                            # This output claimed that our seed is part of the receiving
                            # multisig, at one or more specific paths. So now we verify
                            # that the key at every claimed path is in the committed
                            # script.
                            for verified_derivation_path in verified_derivation_paths:
                                seed_public_key = PSBTParser._derive_with_cache_via_derivation_path(self.root, verified_derivation_path, child_key_derivation_cache).get_public_key()
                                if not PSBTParser._multisig_script_contains_key(multisig_script, seed_public_key):
                                    # The psbt said this output was coming back to our
                                    # seed at that path, but the key there is not in the
                                    # committed script. We treat this deception as an
                                    # attack.
                                    raise PSBTOutputOwnershipContradictionError(f"Output claims this seed at {bip32.path_to_str(verified_derivation_path.derivation)} but its committed script does not hold that key")

                            # The output should not describe more keys than are actually
                            # used in its script. We check for the more serious deceptions
                            # before this so they can be surfaced first.
                            if len(out.bip32_derivations) > self.policy["n"]:
                                # We don't try to decide if this is an attack or a
                                # mistake. The finding is held and the output is counted
                                # as a spend.
                                self._hold_output_finding(i, PSBTSurplusDerivationPathsError("Multisig output claims more derivation paths than its script has keys"))

                            else:
                                # We now know that our key is in the committed script;
                                # this output does pay to a multisig that our seed is part
                                # of. But note that we do not know yet if this is truly
                                # change coming back to our wallet or if it is paying out
                                # to a different multisig that happens to include our
                                # seed. When the inputs' cosigners resolve, the checks
                                # below and the change path rules later in the parse
                                # settle whether this output is our change. Otherwise,
                                # final change verification can only happen if and when
                                # the user loads their "known-good" multisig descriptor.
                                is_presumed_change = True

                                # One thing we can rule out now: if the psbt supplied
                                # global xpubs (see _get_valid_cosigners), we can compare
                                # this output's cosigners to the inputs' cosigners. Real
                                # change should have the same cosigners; if this output's
                                # cosigners differ or its policy has none, we classify
                                # this output as NOT change.
                                input_cosigners = self.policy.get("cosigners")
                                output_cosigners = out_policy.get("cosigners")
                                if input_cosigners is not None and input_cosigners != output_cosigners:
                                    is_presumed_change = False

                                if not PSBTParser._multisig_script_has_sorted_keys(multisig_script):
                                    # We refuse a script with unsorted keys, whether or
                                    # not its cosigners match the inputs'. We only support
                                    # sortedmulti() wallets, which sort the keys (per
                                    # BIP-67) in every script they derive. The finding is
                                    # held. In the meantime, the output is counted as a
                                    # spend.
                                    is_presumed_change = False
                                    self._hold_output_finding(i, PSBTUnsortedMultisigKeysError("Multisig output lists its keys out of sorted order"))

                                if not is_presumed_change:
                                    # The output still pays our key, so we record where
                                    # that key is for the change path rules to check later
                                    # in the parse.
                                    self.verified_spend_output_derivation_paths.append(verified_derivation_paths[0])

                                elif input_cosigners is not None:
                                    # The descriptor check is now unnecessary for this
                                    # output; scanning the user's descriptor will not
                                    # provide any further guarantees. Whether the UX still
                                    # encourages loading the descriptor is out of scope
                                    # for the parser.
                                    pass

                elif verified_derivation_paths != [] and self.policy["type"] != "p2tr":
                    # The psbt claims one of this seed's keys on this output, yet the
                    # output does NOT pay what that claim describes. We treat this
                    # deception as an attack.
                    #   * single sig: verified that this output is not paying our seed at
                    #     the claimed derivation path.
                    #   * multisig: verified that the output's claimed script is not the
                    #     one the output commits to. Note that we haven't verified our
                    #     seed's participation in the claimed script; it's irrelevant if
                    #     that script isn't committed to in the scriptPubKey.
                    # Taproot is exempt: an output paying our internal key tweaked by
                    # a script tree fails the rebuild above even when the psbt claimed
                    # the seed truthfully, and from here that is indistinguishable
                    # from an output that claims our key and pays someone else.
                    # TODO: Parse PSBT_OUT_TAP_TREE, which embit leaves unparsed in
                    # the scope's `unknown` map. Its merkle root is what separates the
                    # two: a tree that tweaks our key to the committed key makes the
                    # output verifiable change, one that does not is a contradiction to
                    # refuse here, and an output supplying no tree stays exempt, since
                    # an omitted optional field is not a contradiction.
                    raise PSBTOutputOwnershipContradictionError(f"Output claims this seed at {bip32.path_to_str(verified_derivation_paths[0].derivation)} but its committed script contradicts that")

            script_data = vout[i].script_pubkey.data
            if script_data[:1] == bytes([OPCODES.OP_RETURN]):
                self.op_return_data.append(PSBTParser._parse_op_return_payload(script_data))
                self.op_return_amounts.append(vout[i].value)
                self.burn_amount += vout[i].value

            elif is_presumed_change:
                # Remember that "change" in this function is ANY output coming back to our
                # seed, receive addresses included. It is up to the View layer to use the
                # derivation path to determine if it should be displayed as change or
                # receive.
                addr = vout[i].script_pubkey.address(NETWORKS[SettingsConstants.map_network_to_embit(self.network)])
                self.change_data.append({
                    "output_index": i,
                    "address": addr,
                    "amount": vout[i].value,
                    "verified_derivation_path": self.verified_output_derivation_paths[i][0].derivation,
                    "address_index_beyond_window": False,  # initial default; evaluated later
                })
                self.change_amount += vout[i].value

            else:
                addr = vout[i].script_pubkey.address(NETWORKS[SettingsConstants.map_network_to_embit(self.network)])
                self.destination_addresses.append(addr)
                self.destination_amounts.append(vout[i].value)
                self.spend_amount += vout[i].value

        # embit computes the fee as inputs minus outputs and does not look at the sign of
        # the result. A negative fee means the outputs spend more than the inputs hold,
        # which no valid transaction can do. Zero is left alone: it is a pointless
        # transaction, but not a malformed one.
        self.fee_amount = self.psbt.fee()
        if self.fee_amount < 0:
            raise PSBTNegativeFeeError()

        return True


    @staticmethod
    def trim(tx):
        trimmed_psbt = psbt.PSBT(tx.tx)
        for i, inp in enumerate(tx.inputs):
            if inp.final_scriptwitness:
                # Taproot sign; trim to only final_scriptwitness
                # From BIP-371 and BIP-174, once final script witness is populated
                # it contains all necessary signatures
                trimmed_psbt.inputs[i].final_scriptwitness = inp.final_scriptwitness
            else:
                trimmed_psbt.inputs[i].partial_sigs = inp.partial_sigs
                if PSBTParser._is_fidelity_bond_scope(inp):
                    # JoinMarket's finalizer needs these fields to verify and build the
                    # final P2WSH witness from the returned partial signature.
                    trimmed_psbt.inputs[i].witness_utxo = inp.witness_utxo
                    trimmed_psbt.inputs[i].witness_script = inp.witness_script
                    trimmed_psbt.inputs[i].sighash_type = inp.sighash_type

        return trimmed_psbt


    @staticmethod
    def sig_count(tx):
        cnt = 0
        for i, inp in enumerate(tx.inputs):
            if inp.final_scriptwitness is not None:
                # Taproot sign
                cnt += 1
            else:
                cnt += len(list(inp.partial_sigs.keys()))

        return cnt


    @staticmethod
    def _parse_op_return_payload(script_data: bytes) -> bytes:
        """
        Extracts the data an OP_RETURN output carries, for every way the script can push
        it.

        Script pushes data with a variable-width opcode: opcodes 0x01 through 0x4b are
        themselves the byte count, while OP_PUSHDATA1, 2, and 4 are followed by a 1, 2,
        or 4 byte little-endian length. Bitcoin Core emits the minimal encoding, so a
        payload of 75 bytes or fewer arrives as a direct push.

        A script may hold more than one push after OP_RETURN. That is unusual but legal,
        and the pushes are concatenated here rather than returned separately, since where
        the encoder chose to break the data into pushes carries no consensus meaning.

        Bitcoin Core treats an OP_RETURN output as nonstandard unless everything after the
        opcode is a push. Raises PSBTMalformedOpReturnError for a push that runs past the
        end of the script or an opcode that is not a push. OP_0, OP_1NEGATE, OP_RESERVED,
        and OP_1 through OP_16 carry no data bytes but Core still counts them as pushes,
        so their opcode bytes are kept as-is. The caller gets raw bytes and decides how to
        render them.
        """
        pushes = []

        # Start after the OP_RETURN opcode itself
        i = 1
        while i < len(script_data):
            opcode = script_data[i]

            if 1 <= opcode <= OPCODES.OP_PUSHDATA_MAX_DIRECT:
                # The opcode is itself the length; no separate length field follows
                length_size = 0
            elif opcode == OPCODES.OP_PUSHDATA1:
                length_size = 1
            elif opcode == OPCODES.OP_PUSHDATA2:
                length_size = 2
            elif opcode == OPCODES.OP_PUSHDATA4:
                length_size = 4
            elif opcode <= OPCODES.OP_16:
                # No data bytes follow; keep the opcode byte itself so it is shown
                pushes.append(script_data[i:i + 1])
                i += 1
                continue
            else:
                # Not a push, so the script cannot be read as OP_RETURN data
                raise PSBTMalformedOpReturnError(f"OP_RETURN script holds non-push opcode 0x{opcode:02x}")

            if length_size == 0:
                length = opcode
            else:
                length_end = i + 1 + length_size
                if length_end > len(script_data):
                    # The length field itself is truncated, so the push size is unknown
                    raise PSBTMalformedOpReturnError("OP_RETURN push length field is truncated")
                length = int.from_bytes(script_data[i + 1:length_end], "little")

            data_start = i + 1 + length_size
            data_end = data_start + length
            if data_end > len(script_data):
                # The push claims more data than the script carries
                raise PSBTMalformedOpReturnError(f"OP_RETURN push declares {length} bytes but only {len(script_data) - data_start} remain")

            pushes.append(script_data[data_start:data_end])
            i = data_end

        return b"".join(pushes)


    @staticmethod
    def _get_script_type(scope, scriptpubkey) -> str:
        """Like script_type(), but tells nested segwit p2sh apart from legacy p2sh"""
        script_type = scriptpubkey.script_type()
        # p2sh can be either legacy multisig, or nested segwit multisig
        # or nested segwit singlesig
        if script_type == "p2sh":
            if scope.witness_script is not None:
                script_type = "p2sh-p2wsh"
            elif (
                scope.redeem_script is not None
                and scope.redeem_script.script_type() == "p2wpkh"
            ):
                script_type = "p2sh-p2wpkh"
        return script_type


    @staticmethod
    def _get_policy(scope, scriptpubkey, xpubs, child_key_derivation_cache: dict | None):
        """Parse scope and get policy"""
        # we don't know the policy yet, let's parse it
        script_type = PSBTParser._get_script_type(scope, scriptpubkey)
        policy = {"type": script_type}

        # expected multisig
        # TODO: rename this local. It shadows the embit `script` module for the rest of
        # this function, so script.p2wsh() and the other constructors are unreachable.
        script = None
        if script_type:
            if "p2wsh" in script_type and scope.witness_script is not None:
                script = scope.witness_script

            elif "p2sh" == script_type and scope.redeem_script is not None:
                script = scope.redeem_script

            if script is not None:
                if script_type == "p2wsh":
                    from seedsigner.helpers import fidelity_bonds
                    try:
                        bond = fidelity_bonds.parse_witness_script(script)
                        policy.update({
                            "fidelity_bond": True,
                            "locktime": bond.locktime,
                            "pubkey": bond.pubkey.sec().hex(),
                        })
                        return policy
                    except ValueError:
                        pass

                m, n, pubkeys = PSBTParser._parse_multisig(script)

                # check pubkeys are derived from cosigners
                try:
                    cosigners = PSBTParser._get_valid_cosigners(pubkeys, scope.bip32_derivations, xpubs, child_key_derivation_cache)
                    policy.update({"m": m, "n": n, "cosigners": cosigners})
                except (PSBTUnresolvedCosigners, PSBTMixedPathScript):
                    # We either could not resolve the cosigners or withheld them, so the
                    # policy carries only the m-of-n that the script itself provides.
                    policy.update({"m": m, "n": n})

        return policy


    def _is_change_candidate(self, out: OutputScope, out_policy: dict) -> bool:
        """
        Determines whether an output is worth the full ownership check in _parse_outputs.

        Returns True if the output's policy has the same "shape" as the inputs' policy:
        the script type, plus m-of-n for multisig.

        One outlier: Nested single sig (p2sh-p2wpkh). Its scriptPubKey is a p2sh hash of
        its redeem script, but per BIP-174 the redeem script itself is optional.
        When it is omitted, the output is superficially indistinguishable from plain p2sh.
        If the inputs are p2sh-p2wpkh, then such an output would fail the policy
        comparison test (p2sh != p2sh-p2wpkh) when it may have actually been possible to
        verify it as our change.

        So instead, when a p2sh output could be our own nested single sig change we let it
        through and leave it to the rebuild process to verify if the output really is our
        change.

        Note: A multisig's input or output policy can also include the cosigners if
        they're supplied in the global xpubs. But this function does not take the
        cosigners into account; comparing the cosigners here would let a psbt decide which
        of its own outputs get verified:
          * One misannotated derivation path would make that output's cosigners fail
            to resolve.
          * The output's missing cosigners would mean that it would not match the inputs'
            cosigners.
          * End result: the output would not be considered a change candidate and would
            not go through the same scrutiny that change candidates do.

        Cosigner information, if provided, is evaluated later.

        A fidelity bond redemption has no change: its single output is always shown as a
        spend.
        """
        if self.policy.get("fidelity_bond"):
            return False

        # The outlier: a single sig p2sh output when the inputs are p2sh-p2wpkh.
        if (
            self.policy["type"] == "p2sh-p2wpkh"    # Input is nested single sig
            and out_policy["type"] == "p2sh"        # Output parses as plain p2sh
            and out.redeem_script is None           # Output omits its redeem script
        ):
            return True

        # All other outputs must have the same policy shape as the inputs
        for field in ("type", "m", "n"):
            if out_policy.get(field) != self.policy.get(field):
                return False
        return True


    @staticmethod
    def _build_singlesig_script(policy_type: str, public_key: PublicKey) -> script.Script:
        """
        Builds the scriptPubKey that pays public_key under the given single-sig
        policy_type.
        """
        if policy_type == "p2pkh":
            return script.p2pkh(public_key)

        if policy_type == "p2sh-p2wpkh":
            return script.p2sh(script.p2wpkh(public_key))

        if policy_type == "p2wpkh":
            return script.p2wpkh(public_key)

        if policy_type == "p2tr":
            return script.p2tr(public_key)

        # Shouldn't be able to reach here. Just a guard against a future developer calling
        # this with invalid args.
        raise RuntimeError(f"Not a single-sig script type: {policy_type}")


    @staticmethod
    def _is_fidelity_bond_scope(scope) -> bool:
        if scope.witness_script is None:
            return False
        from seedsigner.helpers import fidelity_bonds
        try:
            fidelity_bonds.parse_witness_script(scope.witness_script)
        except ValueError:
            return False
        return True


    def _validate_fidelity_bond_input(self, input_index, inp, script_pubkey):
        from seedsigner.helpers import fidelity_bonds

        if len(self.psbt.inputs) != 1 or len(self.psbt.outputs) != 1:
            raise PSBTFidelityBondError("Fidelity bond redemption requires one input and one output")
        if inp.witness_utxo is None:
            raise PSBTFidelityBondError("Fidelity bond input requires a witness UTXO")
        if script.p2wsh(inp.witness_script) != script_pubkey:
            raise PSBTFidelityBondError("Fidelity bond witness script does not match the UTXO")
        if inp.sighash_type != SIGHASH.ALL:
            raise PSBTFidelityBondError("Fidelity bond input requires SIGHASH_ALL")

        # The review screens show no timelocks, so pin them: the locktime must be the
        # bond's own (any later value silently delays the redemption) and the sequence
        # must disable BIP 68, so it cannot add a hidden relative delay either.
        bond = fidelity_bonds.parse_witness_script(inp.witness_script)
        if self.psbt.tx.locktime < bond.locktime:
            raise PSBTFidelityBondError("Fidelity bond transaction locktime is too early")
        if self.psbt.tx.locktime > bond.locktime:
            raise PSBTFidelityBondError("Fidelity bond transaction locktime is later than the bond")
        sequence = self.psbt.tx.vin[input_index].sequence
        if sequence == 0xFFFFFFFF:
            raise PSBTFidelityBondError("Fidelity bond input sequence is final")
        if not sequence & 0x80000000:
            raise PSBTFidelityBondError("Fidelity bond input sequence sets a relative locktime")

        derivation = inp.bip32_derivations.get(bond.pubkey)
        if derivation is None or len(inp.bip32_derivations) != 1:
            raise PSBTFidelityBondError("Fidelity bond input requires its BIP32 derivation")
        path = bip32.path_to_str(derivation.derivation)
        try:
            parsed_path = fidelity_bonds.parse_derivation_path(path, self.network)
        except ValueError as e:
            raise PSBTFidelityBondError(f"Fidelity bond key is not at a BIP 46 path: {e}") from e
        if parsed_path.index != bond.index:
            raise PSBTFidelityBondError("Fidelity bond path does not match its locktime")
        if derivation.fingerprint != self.root.my_fingerprint:
            raise PSBTFidelityBondError("Fidelity bond fingerprint does not match the seed")
        if self.root.derive(derivation.derivation).to_public().key != bond.pubkey:
            raise PSBTFidelityBondError("Fidelity bond pubkey does not match the seed")


    @staticmethod
    def _parse_multisig(multisig_script):
        """Takes a script and extracts m,n and pubkeys from it"""
        # OP_m <len:pubkey> ... <len:pubkey> OP_n OP_CHECKMULTISIG
        # check min size
        if len(multisig_script.data) < 37 or multisig_script.data[-1] != 0xAE:
            raise ValueError("Not a multisig script")
        m = multisig_script.data[0] - 0x50
        if m < 1 or m > 16:
            raise ValueError("Invalid multisig script")
        n = multisig_script.data[-2] - 0x50
        if n < m or n > 16:
            raise ValueError("Invalid multisig script")
        s = BytesIO(multisig_script.data)
        # drop first byte
        s.read(1)
        # read pubkeys
        pubkeys = []
        for i in range(n):
            char = s.read(1)
            if char != b"\x21":
                raise ValueError("Invlid pubkey")
            pubkeys.append(ec.PublicKey.parse(s.read(33)))
        # check that nothing left
        if s.read() != multisig_script.data[-2:]:
            raise ValueError("Invalid multisig script")
        return m, n, pubkeys


    @staticmethod
    def _multisig_script_contains_key(multisig_script: script.Script, public_key: PublicKey) -> bool:
        """
        Determines whether multisig_script includes the provided public_key.
        """
        m, n, pubkeys = PSBTParser._parse_multisig(multisig_script)
        return any(pubkey.sec() == public_key.sec() for pubkey in pubkeys)


    @staticmethod
    def _multisig_script_has_sorted_keys(multisig_script: script.Script) -> bool:
        """
        Returns True if multisig_script's keys are in BIP-67 order: sorted by their
        compressed serialization, the order a sortedmulti() descriptor derives.
        """
        m, n, pubkeys = PSBTParser._parse_multisig(multisig_script)
        secs = [pubkey.sec() for pubkey in pubkeys]
        return secs == sorted(secs)


    @staticmethod
    def _derive_with_cache_via_indices(parent_key: bip32.HDKey, derivation_path: List[int], child_key_derivation_cache: dict | None = None) -> bip32.HDKey:
        """
        Derives the key that sits at the given derivation path below parent_key, reusing
        any levels along the way that have already been derived during this parse.

        A derivation path is traversed one level at a time, and two derivation paths that
        begin the same way share those opening levels. Each level reached is stored in the
        cache, so a later derivation running through that level picks it up instead of
        deriving it a second time.

        Entries are keyed on (id(parent_key), derivation_path_so_far), the path traversed
        down from that parent to reach this point. id() is the Python built-in for an
        object's identity; the parent belongs in the key because a multisig parse runs
        these same derivations below each cosigner's xpub in turn.

        Each entry also holds on to the parent it was derived from. id() is only the
        object's address, which Python is free to hand to a new object once the original
        is released. Keeping the parent means its address cannot be reused for as long as
        the entry it belongs to is alive.

        Keying on the parent's fingerprint was rejected: four bytes is small enough for a
        malicious coordinator to grind a deliberate collision, and the cosigner xpubs come
        from the psbt.

        The cache stops accepting new levels at MAX_CACHED_DERIVATIONS.
        """
        if child_key_derivation_cache is None:
            return parent_key.derive(derivation_path)

        derived_key = parent_key
        derivation_path_so_far = ()

        # Traverse the derivation path...
        for index in derivation_path:
            derivation_path_so_far += (index,)
            cache_key = (id(parent_key), derivation_path_so_far)
            cached_entry = child_key_derivation_cache.get(cache_key)
            if cached_entry is None:
                # First time deriving this level. Do the work to derive this level's child
                # and store it in the cache.
                already_derived = derived_key.child(index)
                if len(child_key_derivation_cache) < PSBTParser.MAX_CACHED_DERIVATIONS:
                    # Parent must also be stored to keep its id() from being reused
                    child_key_derivation_cache[cache_key] = (parent_key, already_derived)
            else:
                cached_parent, already_derived = cached_entry
            derived_key = already_derived
        return derived_key


    @staticmethod
    def _derive_with_cache_via_derivation_path(parent_key: bip32.HDKey, derivation_path: DerivationPath, child_key_derivation_cache: dict | None = None) -> bip32.HDKey:
        """
        _derive_with_cache_via_indices for a psbt entry: derives at the entry's full
        derivation path below parent_key.

        The DerivationPath.fingerprint is completely ignored; this function allows for
        deriving a key even when it's known that the fingerprint doesn't match (e.g. to
        catch a false claim).
        """
        return PSBTParser._derive_with_cache_via_indices(parent_key, derivation_path.derivation, child_key_derivation_cache)


    @staticmethod
    def _get_valid_cosigners(pubkeys, derivations, xpubs, child_key_derivation_cache: dict | None):
        """
        Validates the cosigners for a multisig input or output, then returns their xpubs
        as a sorted list of base58 strings. The cosigners are considered valid when every
        key that defines the input or output traces back to one of the psbt's global xpubs
        and all of those keys are at the same branch and address index (e.g. .../1/5 for
        each key).

        Args:
          * pubkeys: The keys that actually appear in an input's or output's script (the
            witness script for segwit; the redeem script for legacy p2sh). Extracted by
            _get_policy(). One per cosigner.

          * derivations: (embit's bip32_derivations) Each pubkey's associated fingerprint
            and full derivation path (e.g. m/48'/0'/0'/2'/1/5). A dict keyed on each
            pubkey.

          * xpubs: aka "global xpubs". The account-level xpub, with its associated
            fingerprint and derivation path, but only down to the account level (e.g.
            m/48'/0'/0'/2'). A dict keyed on each xpub.

        The derivations and xpubs are unproven claims provided by the coordinator. So we
        take each pubkey's claimed derivation path and check whether one of the xpubs
        really derives that pubkey.

        The resulting cosigners list consists of each xpub that provably derives each of
        the script's keys. But that is ALL it proves. We have no way to verify who those
        xpubs actually belong to; the coordinator can list any xpubs it likes.

        The list is sorted so that two scripts holding the same wallet's keys in a
        different order resolve to the same cosigners.

        Raises one of the following two exceptions when it can't return valid cosigners.
        Neither is an error (so their names omit the "Error" suffix); the exceptions are
        just to ensure that the caller explicitly handles these cases.
          * PSBTUnresolvedCosigners: raised when a key can't be traced back to one of the
            global xpubs. The bip32_derivations and the global xpubs are both optional
            psbt fields, so either may be omitted or incomplete.

          * PSBTMixedPathScript: raised when the keys are at different branches or address
            indices (a mixed-path script), even if each key traces back to one of the
            xpubs. BIP-383 requires the shared address index. The shared branch follows
            BIP-45. A standard wallet doesn't generate a mixed-path script. If we returned
            such a script's cosigners, an output paying to one would match the inputs'
            cosigners and pass as change, even though a standard wallet wouldn't find
            those funds. So we withhold a mixed-path script's cosigners.
        """
        # Early-out if the optional data is omitted. Not actually an error: raising is
        # how this function reports that a complete cosigner list can't be built.
        if not xpubs:
            raise PSBTUnresolvedCosigners("No global xpubs supplied")
        if not derivations:
            raise PSBTUnresolvedCosigners("No derivation paths supplied")

        cosigners = []
        shared_branch_and_address_index = None
        for i, pubkey in enumerate(pubkeys):
            # For each pubkey, get the claimed fingerprint and full derivation path
            if pubkey not in derivations:
                raise PSBTUnresolvedCosigners("Missing derivation path")
            der = derivations[pubkey]

            # The last two indices are the branch and address index; must be the same for
            # every key.
            branch_and_address_index = der.derivation[-2:]
            if shared_branch_and_address_index is None:
                shared_branch_and_address_index = branch_and_address_index
            elif branch_and_address_index != shared_branch_and_address_index:
                raise PSBTMixedPathScript("Keys at different branches or address indices")

            # An xpub can only derive non-hardened children
            for index in branch_and_address_index:
                if index >= bip32.HARDENED_INDEX:
                    # It's inherently impossible to resolve this cosigner from an xpub
                    raise PSBTUnresolvedCosigners("Key at a hardened branch or address index")

            # Scan the xpubs for one whose derivation path matches the claim.
            for xpub in xpubs:
                origin_der = xpubs[xpub]
                # The full derivation path goes two indices deeper than the xpub's so we
                # omit those last two when comparing.
                if origin_der.derivation == der.derivation[:-2]:
                    # Derive the child key that sits two indices below the xpub (i.e. at
                    # the full derivation path).
                    derived_key = PSBTParser._derive_with_cache_via_indices(xpub, der.derivation[-2:], child_key_derivation_cache)

                    # Finally, compare that key with the target pubkey
                    if derived_key.key == pubkey:
                        # Append as strings so they can be sorted and compared
                        cosigners.append(xpub.to_base58())
                        break

        # Every key in the script has to trace back to an xpub for the result to mean
        # anything.
        if len(cosigners) != len(pubkeys):
            raise PSBTUnresolvedCosigners("Could not resolve every cosigner")
        return sorted(cosigners)


    @staticmethod
    def has_matching_input_fingerprint(psbt: PSBT, seed: Seed, network: str = SettingsConstants.MAINNET):
        """
            Extracts the claimed fingerprint from each psbt input. Returns True if any
            match the provided seed.

            This is merely a routing hint to help the user select a seed that looks like
            it should be able to sign the psbt; it verifies nothing. Actual verification
            only begins once a seed has been selected and passed into a PSBTParser
            instance.
        """
        seed_fingerprint = seed.get_fingerprint(network)

        def check_fingerprint_match(public_key: PublicKey, derivation_path_obj: DerivationPath, is_taproot: bool):
            """Check fingerprint match with missing fingerprint fallback"""

            # If exact fingerprint match
            if hexlify(derivation_path_obj.fingerprint).decode() == seed_fingerprint:
                return True

            # Missing fingerprint fallback
            if derivation_path_obj.fingerprint == b"\x00\x00\x00\x00":
                root = bip32.HDKey.from_seed(seed.seed_bytes, version=NETWORKS[SettingsConstants.map_network_to_embit(network)]["xprv"])
                try:
                    return PSBTParser.seed_owns_pubkey(root, derivation_path_obj.derivation, public_key, child_key_derivation_cache=None, is_taproot=is_taproot)
                except Exception as e:
                    logger.debug("Fingerprint fallback derive failed: %s", e, exc_info=True)
            return False

        # Check all derivations in all inputs
        for input in psbt.inputs:
            # Check regular BIP32 derivations
            for public_key, derivation_path_obj in input.bip32_derivations.items():
                if check_fingerprint_match(public_key, derivation_path_obj, is_taproot=False):
                    return True

            # Check Taproot derivations
            for public_key, (leaf_hashes, derivation_path_obj) in input.taproot_bip32_derivations.items():
                if check_fingerprint_match(public_key, derivation_path_obj, is_taproot=True):
                    return True

        return False


    @staticmethod
    def seed_owns_pubkey(root: bip32.HDKey, claimed_derivation_path: List[int], public_key: PublicKey, child_key_derivation_cache: dict | None, is_taproot: bool = False) -> bool:
        """
        Returns True if the signing seed (root) really does derive public_key at
        claimed_derivation_path.

        This is the canonical ownership check. The fingerprint a psbt or a descriptor
        carries alongside a key is metadata that whoever wrote the file chose, so it can
        say anything. Ownership is established here and only here, by deriving the key
        again from the seed and comparing the actual key material.
        """
        derived_public_key = PSBTParser._derive_with_cache_via_indices(root, claimed_derivation_path, child_key_derivation_cache).get_public_key()

        if is_taproot:
            # A psbt carries a taproot key as its bare 32-byte x coordinate, but embit
            # rebuilds a full key from it by just assuming even parity. The key derived
            # from the seed carries its real parity, so a naive full-key comparison
            # succeeds only when that real parity happens to be even, wrongly rejecting
            # roughly half of the keys this seed genuinely owns. Only the x coordinate is
            # real information: compare x-only.
            return derived_public_key.xonly() == public_key.xonly()

        # For ecdsa the parity byte IS part of the identity, so compare the full key.
        # This is deliberately stricter than embit, whose sign_with compares x-only even
        # for ecdsa. embit would sign a psbt whose entry names the parity-flipped twin of
        # our real key. The flipped key is still one this seed does NOT derive, and the
        # signature embit produces under it is one no standard finalizer can use. So this
        # extra strictness only rejects transactions that could never actually complete.
        return derived_public_key == public_key


    @staticmethod
    def _get_seed_derivation_paths(scope: InputScope | OutputScope, root: bip32.HDKey, child_key_derivation_cache: dict) -> List[DerivationPath]:
        """
        Scans the derivation path(s) in the provided input or output scope to determine
        which, if any, are provably derived from the signing seed (for multisig a path is
        provided per key; if the seed is part of the multisig, one of the n paths will
        match). Returns every verified DerivationPath entry, in the order the psbt lists
        them. An input or output that does not claim any of our keys yields an empty list.

        Every key in the scope that claims this seed's fingerprint is re-derived and
        checked. A false claim raises PSBT[Output|Input]OwnershipClaimError.

        A further check is then enforced: a scope carrying entries in the
        bip32_derivations AND taproot_bip32_derivations maps raises
        PSBTMixedDerivationPathTypesError. Taproot keys are exclusively x-only while
        non-taproot keys always carry their parity byte; there is no script type that can
        make use of both types of keys so it is nonsensical for a scope to provide both.

        Note that neither BIP-174 nor BIP-371 forbids the combination. And embit will
        parse and even sign such a psbt. We disallow it by opinionated choice.

        One edge case: A scope may carry more than one entry that verifies against this
        seed.
          * Foolish as it may be, a multisig could honestly use this seed in two cosigner
            slots, each at its own derivation path.
          * More importantly: a malicious psbt could list a second claim of ours as a
            decoy, at a path our seed really does derive but whose key the committed
            script has no use for.

        This function only checks and returns the DerivationPath entry for each key that
        derives from our seed. What those entries mean for the psbt is determined
        elsewhere.

        The path itself is still whatever the psbt supplied, so a last check refuses one
        too short for any wallet to use: the empty path, which is the master key itself,
        and on an input a path of one level. Each raises
        PSBTUnsupportedDerivationPathError. Any longer path that derives from the seed
        passes, whatever its shape. Whether the path is one the user's wallet would ever
        look at is a separate question.
        """
        seed_fingerprint = root.my_fingerprint
        verified_derivation_paths = []

        def _check_claim(public_key: PublicKey, derivation_path_obj: DerivationPath, is_taproot: bool):
            if derivation_path_obj.fingerprint != seed_fingerprint:
                # Claims to belong to some other key. Nothing to prove or disprove here.
                return

            if not PSBTParser.seed_owns_pubkey(root, derivation_path_obj.derivation, public_key, child_key_derivation_cache, is_taproot=is_taproot):
                error_class = (PSBTInputOwnershipClaimError if isinstance(scope, InputScope) else PSBTOutputOwnershipClaimError)
                raise error_class(f"Key at {bip32.path_to_str(derivation_path_obj.derivation)} claims this seed's fingerprint but does not derive from it")

            verified_derivation_paths.append(derivation_path_obj)

        # Note that both loops check EVERY claim
        for public_key, derivation_path_obj in scope.bip32_derivations.items():
            _check_claim(public_key, derivation_path_obj, is_taproot=False)

        for public_key, (leaf_hashes, derivation_path_obj) in scope.taproot_bip32_derivations.items():
            # TODO: Support keys in script tree leaves
            _check_claim(public_key, derivation_path_obj, is_taproot=True)

        # The derivation path maps cannot both be populated in the same scope. Checked
        # after the loops so that a false ownership claim, the more serious finding, is
        # still the one reported.
        if scope.bip32_derivations and scope.taproot_bip32_derivations:
            raise PSBTMixedDerivationPathTypesError("Scope declares both ecdsa and taproot derivation paths")

        # Also checked after the loops, for the same reason
        for verified_derivation_path in verified_derivation_paths:
            if len(verified_derivation_path.derivation) == 0:
                # A path with no levels is the master key itself. That key is a derivation
                # root, never a spending key. No wallet writes an entry at that path. We
                # refuse the psbt rather than skip the entry, on inputs and outputs alike
                # (embit would sign an input built on it).
                raise PSBTUnsupportedDerivationPathError("The psbt claims this seed's master key, which is not a spending key")

            if len(verified_derivation_path.derivation) == 1 and isinstance(scope, InputScope):
                # A one-level path is too short to hold both a branch and an address
                # index. No wallet spends from a path that short.
                raise PSBTUnsupportedDerivationPathError(f"Input claims this seed at {bip32.path_to_str(verified_derivation_path.derivation)}, a path too short for a wallet")

        return verified_derivation_paths


    def _verify_claimed_output_derivation_paths(self, child_key_derivation_cache: dict):
        """
        Verifies every derivation path entry on an output that claims this seed's
        fingerprint. The result, stored in verified_output_derivation_paths, is the list
        of verified DerivationPath entries for each output (empty where no entry claimed
        this seed).

        The coordinator-supplied fingerprints cannot be trusted as-is. We must derive and
        verify the ownership of each one that claims to belong to this seed.

        Outputs are verified before the inputs' claims are, later in the parse; a false
        claim on an output (e.g. fake-change forgery) is likely an attack whereas a false
        claim on an input is merely unsignable.

        Raises PSBTOutputOwnershipClaimError on the first false claim detected.

        Holds:
          * PSBTMixedDerivationPathTypesError: An output has entries in both derivation
            path maps.
          * PSBTUnsupportedDerivationPathError: An output claims the master key itself.
        """
        self.verified_output_derivation_paths = []
        for i, out in enumerate(self.psbt.outputs):
            try:
                verified_derivation_paths = PSBTParser._get_seed_derivation_paths(out, self.root, child_key_derivation_cache)
            except (PSBTMixedDerivationPathTypesError, PSBTUnsupportedDerivationPathError) as e:
                self._hold_output_finding(i, e)
                verified_derivation_paths = []
            self.verified_output_derivation_paths.append(verified_derivation_paths)


    def _reject_if_seed_cannot_sign(self):
        """
        Rejects the psbt when none of its inputs rely on a key derived by this seed.

        We detect it here, early, so the psbt can be rejected without sending the user
        through the full verification flow only for signing to fail at the end anyway.

        (embit's sign_with is marginally more permissive: it also signs an input whose
        script names the master key directly, with no derivation. That runs against how HD
        wallets are built. The master key is a derivation root, not a spending key, so no
        standard wallet produces such a psbt. We deliberately ignore this case.)
        """
        # An input claims a key at a derivation path. _parse_inputs proved that the seed
        # derives that key and that the input's committed script uses it (single-sig: one
        # such key; multisig: one per cosigner, ours among them). One verified input path
        # is enough for the psbt to be signable.
        for verified_derivation_paths in self.verified_input_derivation_paths:
            if len(verified_derivation_paths) > 0:
                return

        if self.held_input_findings or self.held_output_findings:
            # The held finding is the one to report rather than "wrong seed". parse()
            # raises it once the outputs have been read.
            return

        # There's nothing for this seed to sign
        raise PSBTSeedCannotSignError()


    @staticmethod
    def _get_base_path(derivation_path: List[int]) -> List[int]:
        """
        Returns derivation_path's base path (its wallet): every level before the "branch"
        and "address_index".

        Several security checks on change outputs and inputs depend on the base path.
        Extracting it is trivial, but each check needs a guarantee that it is extracted
        correctly. So every check shares this one definition.
        """
        return derivation_path[:-2]


    def _get_verified_input_derivation_paths_matching_base_path(self, base_path: List[int]) -> List[DerivationPath]:
        """
        Returns every verified input derivation path whose base path matches base_path.
        """
        matching_derivation_paths = []
        for verified_derivation_paths in self.verified_input_derivation_paths:
            for verified_derivation_path in verified_derivation_paths:
                if PSBTParser._get_base_path(verified_derivation_path.derivation) == base_path:
                    matching_derivation_paths.append(verified_derivation_path)
        return matching_derivation_paths


    def _is_wallet_change_derivation_path(self, change_derivation_path: List[int]) -> bool:
        """
        Determines whether a change derivation path is standard enough for the user's
        coordinator software to find the change output.

        A typical single-sig derivation path consists of:
            m / purpose' / coin_type' / account' / change / address_index

        The levels before "change" are what we call the "base path". Regardless of the
        structure of the full derivation path, we simplify our evaluation to:
            [base path] / change / address_index

        Note: embit refers to the "change" level as the "branch".

        The derivation path must:
          * be long enough to hold both a "branch" and an "address_index".
          * match a base path that this transaction spends from.
            * Note: a transaction can spend inputs from more than one base path. The
              change output may match any of them.
          * only use the non-hardened receive (0) or change (1) "branch".
          * use a non-hardened "address_index".

        Rationales:
        * A coordinator should send change back to the same wallet that the coins are
          being spent from. For our purposes, we define a wallet as its base path.
          Therefore a change output going to a different base path is viewed as being sent
          to a different wallet.

        * We expect coordinator software to follow the derivation path standards that
          define the valid "branch" and "address_index" values.
        """
        if len(change_derivation_path) < 2:
            # Too short to hold both a branch and an address index
            return False

        base_path = PSBTParser._get_base_path(change_derivation_path)
        branch = change_derivation_path[-2]
        address_index = change_derivation_path[-1]

        # The change has to come back to a base path the coins are leaving from
        if not self._get_verified_input_derivation_paths_matching_base_path(base_path):
            return False

        # Coordinators scan only the non-hardened receive (0) and change (1) branches
        if branch not in (0, 1):
            return False

        # A hardened address index cannot appear on the receive or change branch
        if address_index >= bip32.HARDENED_INDEX:
            return False

        return True


    def _is_change_address_index_within_window(self, change_derivation_path: List[int]) -> bool:
        """
        Determines whether a change output's address index is within
        CHANGE_ADDRESS_INDEX_WINDOW of the smallest non-hardened address index among the
        inputs that match the output's base path.

        A malicious coordinator might attempt to add an input that would skew our
        accounting of the address indices being spent. This would alter our range for the
        change indices we would flag. But by constraining our rule to calculate the index
        window from the smallest input index, we protect against deceptive large indices
        skewing our safety check.

        Expects a path that already passed the change path rules.
        """
        base_path = PSBTParser._get_base_path(change_derivation_path)
        address_index = change_derivation_path[-1]

        smallest_input_address_index = None
        for derivation_path in self._get_verified_input_derivation_paths_matching_base_path(base_path):
            input_address_index = derivation_path.derivation[-1]
            if input_address_index < bip32.HARDENED_INDEX and (smallest_input_address_index is None or input_address_index < smallest_input_address_index):
                smallest_input_address_index = input_address_index

        if smallest_input_address_index is None:
            # Edge case: every matching input is at a hardened address index. So
            # measure from 0, which gives the narrowest window.
            smallest_input_address_index = 0

        return address_index <= smallest_input_address_index + PSBTParser.CHANGE_ADDRESS_INDEX_WINDOW


    def _evaluate_change_derivation_paths(self):
        """
        Runs two checks on each change output's derivation path:
        * Valid change derivation path: a path the user's coordinator software is
          unlikely to check is refused and the parse stops.
        * Address index window: an address index beyond the window is flagged on the
          change output (address_index_beyond_window = True) and the parse continues. The
          window is a guess, so the user decides: a coordinator spending an old, low-index
          coin may legitimately have handed out change addresses far beyond that coin's
          address index.

        When the psbt spends inputs from multiple wallets (different base paths) owned by
        this seed, each valid change output will pay back to a specific source wallet. The
        output's address index window is only evaluated against its source wallet's input
        indices.

        The rules only measure change against our own inputs. In a collaborative spend
        (payjoin, coinjoin), the other parties' inputs are ignored by these checks. Those
        external wallets (base paths) are irrelevant here. Similarly, their inputs'
        address indices do not factor into the index window check.

        Raises:
          * PSBTChangeDerivationPathError: An output pays this seed at a derivation path
            the user's coordinator software is unlikely to check.

        Edge case note:
        Coordinators typically only annotate outputs that are coming back to the wallet
        being spent from (e.g. change outputs). So even when a user transfers funds into a
        different wallet that they also own, that output has no annotations (i.e. it
        doesn't claim that it's owned by our seed); it's presented to us as an external
        spend. The notable exception is Bitcoin Core, which can annotate an output
        regardless of which wallet is being spent from. So a transfer to a different
        wallet that our seed also controls (e.g. different "account" index) would still
        claim our seed but the output's base path won't match any of our inputs' base
        path(s). So this otherwise valid output is rejected.

        TODO: Possibly add a separate output category for outputs paying one of our keys
        in another wallet or another quorum, shown to the user with a warning to confirm
        the transfer is intended. An honest transfer into another of the user's own
        wallets would then get that warning rather than this refusal.

        TODO: Possibly add a verified_ attribute that this step fills in, such as
        verified_change_data, so the attribute's name records that each change output's
        derivation path passed these checks.
        """
        # Check all single sig / multisig change outputs
        for change_data in self.change_data:
            change_derivation_path = change_data["verified_derivation_path"]

            if not self._is_wallet_change_derivation_path(change_derivation_path):
                raise PSBTChangeDerivationPathError(derivation_path=change_derivation_path)

            if not self._is_change_address_index_within_window(change_derivation_path):
                change_data["address_index_beyond_window"] = True

        # Check the multisig outputs that pay our key but were counted as SPENDS (see
        # _parse_outputs). They must pass the same rules. (the address index window check
        # only applies to change, already checked above)
        for verified_derivation_path in self.verified_spend_output_derivation_paths:
            if not self._is_wallet_change_derivation_path(verified_derivation_path.derivation):
                raise PSBTChangeDerivationPathError(derivation_path=verified_derivation_path.derivation)


    def _evaluate_input_base_paths(self):
        """
        A check for single sig segwit v0 inputs that this seed owns. The inputs must
        either:
          * Only spend from a single wallet (every input this seed owns must be at the
            same base path).
          * Or each input must supply a non_witness_utxo.

        Segwit v0 (any segwit type before taproot) has a combination of weaker guarantees
        about its inputs that differentiate it from legacy inputs and taproot inputs:
          * Versus legacy inputs:
              * Legacy inputs must provide the full previous transaction (the
                non_witness_utxo) that created the utxo being spent.
              * A segwit v0 input may provide just a witness_utxo, which only describes a
                utxo without the transaction context; without the non_witness_utxo, we
                cannot verify that the coordinator has honestly described the input we're
                being asked to spend.
          * Versus taproot inputs:
              * Each taproot signature commits to ALL inputs' details (scriptPubKeys and
                amounts); any faked detail in one input would invalidate the other inputs'
                signatures.
              * But segwit v0 signatures commit to just their own input's details.

        A consequence of segwit v0's weaker guarantees is that the coordinator can add one
        of its own utxos but provide a faked witness_utxo that makes it look like the
        input is owned by one of our keys. Our validation rules for change outputs rely on
        the base paths of our inputs. So if we were to accept that faked input's base
        path as being valid for our change, we could end up sending our change to a
        derivation path that our wallet would never check.

        But for a valid transaction, we do have at least one crucial guarantee we can
        depend on that emerges from the following facts:
          * The coordinator needs valid signatures on all of our genuine inputs in order
            to spend them.
          * Our signature on an input is valid only if that input is described correctly
            (its real scriptPubKey and amount).

        So in this scenario, while a malicious coordinator can try to add its own faked
        inputs, it still has to describe our genuine inputs truthfully. Which means
        that at least one of the supplied base paths is correct.

        But if we're presented with segwit v0 inputs that have different base paths, how
        are we to know which one is correct? Where should we allow our change to go? We
        have no way to determine that, so the check here simply requires that all of our
        inputs in a segwit v0 transaction have the same base path (outsiders' inputs in a
        collaborative spend are irrelevant here).

        However, an input that supplies a non_witness_utxo has already been verified
        against the txid it spends. Faking it would mean making up its previous
        transaction, which would leave the transaction we sign unable to confirm. So when
        all of our inputs supply a non_witness_utxo, we allow our inputs to be at
        different base paths.

        Multisig is exempt because its change has its own checks, based on the full set of
        cosigners.

        Edge case note: some software allows users to build a psbt with inputs from
        different wallets for the same seed by merging psbts by hand (Bitcoin Core's
        joinpsbts, Electrum's "Join inputs/outputs"). Such psbts could present segwit v0
        inputs with multiple base paths and no non_witness_utxo. They will be rejected
        even though they were legitimately constructed.

        Note: a Bitcoin Core wallet built from more than one of this seed's base paths
        (e.g. different "account" derivation paths) can also spend from all of them in one
        psbt. Core includes the non_witness_utxo on each segwit v0 input from its own
        wallet, so its psbts pass this check.
        """
        # We're only concerned with single sig segwit v0 inputs; early exit for all
        # others.
        if self.policy["type"] not in ("p2wpkh", "p2sh-p2wpkh"):
            return

        input_base_paths = set()
        has_witness_only_input = False
        for i, verified_derivation_paths in enumerate(self.verified_input_derivation_paths):
            if not verified_derivation_paths:
                # Another party's input, in a collaborative spend for example
                continue

            # We know it's single sig; directly access its one derivation path
            input_base_path = PSBTParser._get_base_path(verified_derivation_paths[0].derivation)

            # The set needs a hashable type; convert the list to string
            input_base_paths.add(bip32.path_to_str(input_base_path))

            if self.psbt.inputs[i].non_witness_utxo is None:
                # Only a witness_utxo, so this input's details could be faked
                has_witness_only_input = True

        if len(input_base_paths) > 1 and has_witness_only_input:
            # Our inputs are at more than one base path and at least one input could be
            # faked. By rule we reject the psbt.
            raise PSBTUnverifiableMixedInputBasePathsError(f"Inputs are at {len(input_base_paths)} base paths and at least one has no non_witness_utxo")


    @staticmethod
    def is_change_branch(derivation_path: List[int]) -> bool:
        """
        Returns True if the next-to-last element of the derivation path is the change
        branch (1).
        """
        return len(derivation_path) >= 2 and derivation_path[-2] == 1


    def verify_multisig_output(self, descriptor: Descriptor, change_num: int) -> bool:
        """
        Returns True if the descriptor derives the address of the change output at
        change_num.
        """
        change_data = self.get_change_data(change_num)
        i = change_data["output_index"]
        output = self.psbt.outputs[i]
        is_owner = PSBTParser._descriptor_owns(descriptor, output)
        return is_owner


    def verify_multisig_descriptor(self, descriptor: Descriptor):
        """
        Checks the user's multisig descriptor against this psbt and records it in
        verified_multisig_descriptor if it passes.

        Verifying the user's multisig descriptor unifies the inputs' facts with the change
        outputs' claims by proving that both belong to the same wallet.
          * The user loads the descriptor, which lists the cosigners' xpubs and derivation
            paths that define the wallet.
          * We check that the descriptor is in a supported form: sortedmulti(), with every
            key ending in "/{0,1}/*".
          * We confirm that the descriptor derives the addresses of the psbt's inputs.
          * Then we verify that it also derives the addresses of the change outputs.

        We cannot just accept the descriptor at face value; a compromised coordinator
        could supply a forged descriptor. A forged descriptor can list the seed's real key
        but replace the cosigners with the attacker's keys. A malicious coordinator can
        create the psbt with change outputs built from that forged descriptor. So a
        "does the descriptor derive the change?" check alone is not sufficient.

        The inputs are different. A forged descriptor would not be able to derive the
        addresses for the wallet's genuine inputs. So by requiring the descriptor to match
        the inputs, we know that it describes the correct wallet. We can then safely use
        the descriptor to verify the change outputs (and apply other correctness checks).

        Note: in a collaborative transaction, another party's inputs belong to their own
        wallet, so we only check the inputs this seed owns.
        """
        from seedsigner.helpers import embit_utils
        if not embit_utils.is_supported_multisig_descriptor(descriptor):
            raise PSBTUnsupportedMultisigDescriptorError("Unsupported multisig descriptor form")

        if not self.is_multisig:
            # We shouldn't be able to get here with a single sig psbt; just a precaution
            return

        # First the input side: loop over the inputs using their verified derivation
        # paths. Every input has an entry, in input order.
        num_inputs_checked = 0
        for i, verified_derivation_paths in enumerate(self.verified_input_derivation_paths):
            if verified_derivation_paths == []:
                # The seed does not own this input
                continue

            if not PSBTParser._descriptor_owns(descriptor, self.psbt.inputs[i]):
                raise PSBTInputDescriptorMismatchError(f"Descriptor does not derive the address of input {i}")

            num_inputs_checked += 1

        if num_inputs_checked == 0:
            # We shouldn't be able to get here: the parse would have already rejected a
            # psbt that the seed can't sign. But the assurances provided by the change
            # verification step below depend on the descriptor matching against an input.
            # So this sanity check is important.
            raise RuntimeError("Should not have been able to reach here: the seed doesn't own any of the inputs in the PSBT")

        # Now verify that the same descriptor derives the change outputs
        for change_num in range(self.num_change_outputs):
            if not self.verify_multisig_output(descriptor, change_num):
                raise PSBTChangeDescriptorMismatchError(change_num=change_num)

        self.verified_multisig_descriptor = descriptor


    @staticmethod
    def _descriptor_owns(descriptor: Descriptor, scope: InputScope | OutputScope) -> bool:
        """
        Returns True if the descriptor derives the address of the input or output.

        embit's Descriptor.owns() raises ArgumentError when a derivation path entry
        matches one of the descriptor's keys but ends in a hardened address index. A
        ranged key only derives non-hardened children, so we count that as not owned.
        """
        try:
            return descriptor.owns(scope)
        except ArgumentError:
            return False


    def _fill_missing_fingerprints(self, child_key_derivation_cache: dict):
        """
        Fix for when fingerprint is missing (defaults to all zeros). Happens when the user
        creates a new wallet in an external coordinator but only provides the xpub
        (fingerprint and derivation path are omitted).

        Filling the missing fingerprints allows SeedSigner to correctly identify inputs /
        outputs that belong to the signing seed.

        see: https://github.com/SeedSigner/seedsigner/issues/359
        """
        if not self.root:
            return 0

        def _fill_scope(scope: InputScope | OutputScope):
            """Helper function to fill missing fingerprints in a scope (input/output)"""

            # Helper function to check and fix fingerprint
            def _get_updated_fingerprint(public_key: PublicKey, derivation_path_obj: DerivationPath, is_taproot: bool) -> DerivationPath | None:
                if derivation_path_obj.fingerprint != b"\x00\x00\x00\x00":
                    return None

                # If the signing seed really derives the psbt-provided public key at the
                # claimed derivation path, this input/output is owned by the signing seed.
                # In that case we populate the missing (zero) fingerprint with the signing
                # seed's master fingerprint so downstream parsing/signing can treat it as
                # owned by this seed.
                if PSBTParser.seed_owns_pubkey(self.root, derivation_path_obj.derivation, public_key, child_key_derivation_cache, is_taproot=is_taproot):
                    return DerivationPath(self.root.my_fingerprint, derivation_path_obj.derivation)
                return None

            # Handle regular BIP32 derivations
            for public_key, derivation_path_obj in list(scope.bip32_derivations.items()):
                new_derivation = _get_updated_fingerprint(public_key, derivation_path_obj, is_taproot=False)
                if new_derivation:
                    scope.bip32_derivations[public_key] = new_derivation
                    logger.debug(f"Filled missing fingerprint for pubkey {public_key.sec().hex()} derivation {bip32.path_to_str(derivation_path_obj.derivation)}")

            # Handle Taproot derivations
            for public_key, (leaf_hashes, derivation_path_obj) in list(scope.taproot_bip32_derivations.items()):
                new_derivation = _get_updated_fingerprint(public_key, derivation_path_obj, is_taproot=True)
                if new_derivation:
                    scope.taproot_bip32_derivations[public_key] = (leaf_hashes, new_derivation)
                    logger.debug(f"Filled missing fingerprint for pubkey {public_key.sec().hex()} derivation {bip32.path_to_str(derivation_path_obj.derivation)}")

        for inp in self.psbt.inputs:
            _fill_scope(inp)

        for out in self.psbt.outputs:
            _fill_scope(out)


    def get_total_output_value(self, include_change: bool = False):
        """
            Returns the sum of all outputs (fee not included).

            `change_data` holds every output that comes back to this seed, which is two
            different things: change, and self-transfers to one of our own receive
            addresses. With `include_change=False` only the change is subtracted;
            self-transfers stay in the total, since the user chose to send funds there
            just as they did for any external recipient. The two are told apart the way
            the views do it, by `is_change_branch` on the derivation path the parse
            proved this seed owns.

            Used to decide whether the fee is high relative to what is actually being
            sent, and whether to warn.
        """
        total = sum(out.value for out in self.psbt.tx.vout)

        if include_change:
            return total

        # Subtract the change; keep self-transfers, they count as recipients.
        true_change = sum(
            entry["amount"]
            for entry in self.change_data
            if PSBTParser.is_change_branch(entry["verified_derivation_path"])
        )
        return total - true_change


    def has_high_fee(self):
        """
            Returns True if the fee is high.
            i.e. fee amount > <HIGH_FEES_WARNING_THRESHOLD>% of total outputs excluding change
        """
        total_output_value_excluding_change = self.get_total_output_value()

        # If there are no outputs other than change, then it can't be a high fee
        if total_output_value_excluding_change <= 0:
            return False

        else:
            return self.fee_amount > ((self.HIGH_FEES_WARNING_THRESHOLD / 100) * total_output_value_excluding_change)

