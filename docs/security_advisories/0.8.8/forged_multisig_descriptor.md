# A forged multisig descriptor can mark an attacker's change as verified

- **Affected versions:** 0.5.0 (Apr 2022) through 0.8.7 (Jul 2026)
- **Fixed in:** [0.8.8](https://github.com/SeedSigner/seedsigner/releases/tag/0.8.8) ([#1087](https://github.com/SeedSigner/seedsigner/pull/1087))
- **Severity:** Medium (our rating). CVSS v4.0 base score [5.6, Medium](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N).
- **Weakness:** [CWE-345](https://cwe.mitre.org/data/definitions/345.html) (Insufficient Verification of Data Authenticity), [CWE-451](https://cwe.mitre.org/data/definitions/451.html) (User Interface Misrepresentation of Critical Information)

## Impact

A malicious or compromised coordinator (the wallet software that builds the transaction) can send a multisig transaction's change to a script that holds the user's key plus keys the attacker controls. It then presents a forged descriptor for the user to verify the change with. SeedSigner before v0.8.8 accepts any descriptor the user scans, so the forged one marks the attacker's output "Address verified!". The attacker's keys can then spend the output without the user.

The forged descriptor lists the user's real xpub, with the attacker's xpubs under the real cosigners' fingerprints. So it shows the same fingerprints and m-of-n as the wallet's own descriptor.

The project has long advised verifying change with the known-good descriptor, not the copy the coordinator displays. The known-good descriptor is the one made when the wallet was set up and kept with each of its keys. It flags this output as suspicious.

Every case needs a malicious coordinator and the user's approval on SeedSigner. The theft also needs the wallet's other signatures. If the other signers are SeedSigners before v0.8.8, they also show the attacker's output as change. When the coordinator holds one of the wallet's keys itself, such as a phone key, it can supply the other signature. SeedSigner is then the only device that shows the transaction.

## Affected versions

| Versions | Release dates | What SeedSigner does | Severity |
|---|---|---|---|
| 0.5.0 to 0.8.7 | Apr 2022 to Jul 2026 | Shows the output as change. The known-good descriptor flags it as suspicious, but the forged descriptor marks it "Address verified!" | Medium |

Legacy (p2sh) multisig wallets are affected from 0.8.0 (Aug 2024) only. Releases 0.5.0 through 0.7.0 show every output of a legacy multisig transaction as a payment, the wallet's own change included.

## Severity

The CVSS v4.0 base score is 5.6 (Medium). We rate it Medium as well, since the project's long-standing advice to verify change with the known-good descriptor catches it.

The impact is scored as theft: High integrity impact. The other metrics are the same for every v0.8.8 advisory: see [how these were scored](README.md#how-these-were-scored).

## Patches

Fixed in v0.8.8 ([#1087](https://github.com/SeedSigner/seedsigner/pull/1087)). SeedSigner now checks a descriptor against the transaction's inputs as soon as it is scanned. The descriptor must derive every input this seed signs, or it is refused as "Wrong Descriptor" before it can verify any change. A descriptor that matches the inputs describes the wallet, wherever it came from, so it can be trusted to check the change.

Verifying change with a descriptor is still how a multisig user confirms the other keys in the change. When a psbt leaves out the cosigners' xpubs, v0.8.8 shows such an output as "Unverified Change", and a warning asks the user to confirm before skipping verification ([#1088](https://github.com/SeedSigner/seedsigner/pull/1088)).

## Workarounds

Upgrading to v0.8.8 before the next signing session protects every transaction signed afterward. Until then, verify change only with the known-good descriptor, never the copy the coordinator displays.

## References

- Fix: [#1087](https://github.com/SeedSigner/seedsigner/pull/1087)
- [testqrs.com](https://testqrs.com): test transactions that show how v0.8.7 and v0.8.8 handle this attack

## Credits

Found by the project's internal security scans and reported by the Red Team. @Schilling1198 suggested the fix: checking the descriptor against the transaction's inputs. Fixed by @kdmukai, with review from @Chaitanya-Keyal and @newtonick.
