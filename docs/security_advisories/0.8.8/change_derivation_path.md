# Change at a derivation path the wallet doesn't use is shown as change

- **Affected versions:** 0.5.0 (Apr 2022) through 0.8.7 (Jul 2026)
- **Fixed in:** [0.8.8](https://github.com/SeedSigner/seedsigner/releases/tag/0.8.8) ([#1073](https://github.com/SeedSigner/seedsigner/pull/1073))
- **Severity:** High for single sig, Medium for multisig (our rating). CVSS v4.0 base score [5.6, Medium](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:L/VA:H/SC:N/SI:N/SA:N).
- **Weakness:** [CWE-807](https://cwe.mitre.org/data/definitions/807.html) (Reliance on Untrusted Inputs in a Security Decision), [CWE-451](https://cwe.mitre.org/data/definitions/451.html) (User Interface Misrepresentation of Critical Information)

## Impact

A malicious or compromised coordinator (the wallet software that builds the transaction) can send a transaction's change to an address the user's wallet doesn't watch. SeedSigner before v0.8.8 shows it as the user's change.

Before v0.8.8, SeedSigner accepted whatever derivation path the psbt named for a change output. Anyone holding the wallet's xpub can derive the user's addresses at paths the wallet never scans, such as `m/84h/0h/0h/7/1/0` instead of an address on the change branch `m/84h/0h/0h/1/*`.

The funds are not stolen, since only the user's keys can spend them. But the user's wallet never shows them. Getting them back means learning the path from whoever chose it.

Every case needs a malicious coordinator and the user's approval on SeedSigner.

## Affected versions

| Versions | Release dates | Single sig | Multisig | Severity |
|---|---|---|---|---|
| 0.5.0 to 0.8.7 | Apr 2022 to Jul 2026 | Shown as change and marked "Address verified!", so the user has nothing further to check | Shown as change. Verifying change with the wallet's known-good descriptor flags it | High for single sig, Medium for multisig |

The known-good descriptor is the one made when the wallet was set up and kept with each of its keys. It only derives addresses on the receive and change branches.

Legacy (p2sh) multisig wallets are affected from 0.8.0 (Aug 2024) only. Releases 0.5.0 through 0.7.0 show every output of a legacy multisig transaction as a payment, the wallet's own change included.

## Severity

The CVSS v4.0 base score is 5.6 (Medium) for both cases. We rate the single sig case High, since SeedSigner marked the change "Address verified!" and the user had nothing further to check. CVSS has no metric for that kind of false assurance. The multisig case stays Medium, since the project's long-standing advice to verify change with the known-good descriptor catches it.

Both cases score their impact as ransom: Low integrity impact and High availability impact. The other metrics are the same for every v0.8.8 advisory: see [how these were scored](README.md#how-these-were-scored).

## Patches

Fixed in v0.8.8 ([#1073](https://github.com/SeedSigner/seedsigner/pull/1073)). Change must now return to the base path of an input this seed signs, on the receive or change branch. The base path is every level of the derivation path before the branch and address index. SeedSigner refuses anything else as an attack before the user is asked to approve the transaction. Change more than 10,000 addresses past the inputs' own addresses gets a warning instead, since only the wallet knows how many addresses it has handed out.

A related issue, multisig change with its keys out of the wallet's sorted order, is fixed separately and has [its own advisory](multisig_change_key_order.md).

## Workarounds

Upgrading to v0.8.8 before the next signing session protects every transaction signed afterward. Until then, multisig users can verify change with their known-good descriptor, which flags this attack. Single sig has no workaround on the device.

## References

- Fix: [#1073](https://github.com/SeedSigner/seedsigner/pull/1073)
- [testqrs.com](https://testqrs.com): test transactions that show how v0.8.7 and v0.8.8 handle this attack

## Credits

Reported by the Red Team. Fixed by @kdmukai, with review from @Chaitanya-Keyal, @jdlcdl, and @newtonick.
