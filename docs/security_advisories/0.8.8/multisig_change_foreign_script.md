# Multisig change that pays someone else's script is shown as change

- **Affected versions:** 0.5.0 (Apr 2022) through 0.8.7 (Jul 2026)
- **Fixed in:** [0.8.8](https://github.com/SeedSigner/seedsigner/releases/tag/0.8.8) ([#1032](https://github.com/SeedSigner/seedsigner/pull/1032), [#1044](https://github.com/SeedSigner/seedsigner/pull/1044))
- **Severity:** Medium (our rating). CVSS v4.0 base score [5.6, Medium](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N).
- **Weakness:** [CWE-345](https://cwe.mitre.org/data/definitions/345.html) (Insufficient Verification of Data Authenticity), [CWE-451](https://cwe.mitre.org/data/definitions/451.html) (User Interface Misrepresentation of Critical Information)

## Impact

A malicious or compromised coordinator (the wallet software that builds the transaction) can send a multisig transaction's change to a script the attacker controls. SeedSigner before v0.8.8 shows it as the user's change. The user sees the amount coming back to their wallet while it leaves for the attacker.

For each output, a psbt can list derivation path entries that say which of the wallet's keys the output pays. These entries are only the coordinator's claims. Before v0.8.8, SeedSigner checked two things about a change output: that the script the psbt supplied for it matched the output and that the script had the inputs' script type and m-of-n. It did not check that the user's key was in that script. So the coordinator could supply the attacker's own multisig script and keep the entries that claim the user's keys. It also had to keep SeedSigner from matching the input's keys to the cosigners' xpubs, for example by leaving the xpubs out, since a psbt doesn't have to include them.

Every case needs a malicious coordinator and the user's approval on SeedSigner. The theft also needs the wallet's other signatures. If the other signers are SeedSigners before v0.8.8, they also show the output as change.

## Affected versions

| Versions | Release dates | What SeedSigner does | Severity |
|---|---|---|---|
| 0.5.0 to 0.8.7 | Apr 2022 to Jul 2026 | Shows the output as change. Verifying change with the wallet's known-good descriptor flags it as suspicious | Medium |

The known-good descriptor is the one made when the wallet was set up and kept with each of its keys.

Legacy (p2sh) multisig wallets are affected from 0.8.0 (Aug 2024) only. Releases 0.5.0 through 0.7.0 show every output of a legacy multisig transaction as a payment, the wallet's own change included.

A single sig version of this attack is rated Low and covered in the v0.8.8 release notes only. v0.8.7 already showed such an output as a payment and warned that no change was coming back.

## Severity

The CVSS v4.0 base score is 5.6 (Medium). We rate it Medium as well, since the project's long-standing advice to verify change with the known-good descriptor catches it.

The impact is scored as theft: High integrity impact. The other metrics are the same for every v0.8.8 advisory: see [how these were scored](README.md#how-these-were-scored).

## Patches

Fixed in v0.8.8 ([#1032](https://github.com/SeedSigner/seedsigner/pull/1032)). SeedSigner now checks that the user's key is in the script the output actually pays. A psbt whose claims about an output contradict that script is refused before the user is asked to approve the transaction. [#1044](https://github.com/SeedSigner/seedsigner/pull/1044) extends the check to every key the psbt claims for the user's seed on that output.

## Workarounds

Upgrading to v0.8.8 before the next signing session protects every transaction signed afterward. Until then, verify multisig change with the known-good descriptor, which flags this attack.

## References

- Fixes: [#1032](https://github.com/SeedSigner/seedsigner/pull/1032), [#1044](https://github.com/SeedSigner/seedsigner/pull/1044)
- [testqrs.com](https://testqrs.com): test transactions that show how v0.8.7 and v0.8.8 handle this attack

## Credits

Found by the project's internal security scans and reported by the Red Team. Fixed by @kdmukai, with review from @alvroble, @Chaitanya-Keyal, @jdlcdl, @knorrium, @newtonick, and @oren-z0.
