# Multisig change with its keys out of sorted order is shown as change

- **Affected versions:** 0.5.0 (Apr 2022) through 0.8.7 (Jul 2026)
- **Fixed in:** [0.8.8](https://github.com/SeedSigner/seedsigner/releases/tag/0.8.8) ([#1087](https://github.com/SeedSigner/seedsigner/pull/1087))
- **Severity:** Medium (our rating). CVSS v4.0 base score [5.6, Medium](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:L/VA:H/SC:N/SI:N/SA:N).
- **Weakness:** [CWE-807](https://cwe.mitre.org/data/definitions/807.html) (Reliance on Untrusted Inputs in a Security Decision), [CWE-451](https://cwe.mitre.org/data/definitions/451.html) (User Interface Misrepresentation of Critical Information)

## Impact

A malicious or compromised coordinator (the wallet software that builds the transaction) can send a multisig transaction's change to a script built from the wallet's own keys, but with the keys in an order the wallet never uses. SeedSigner before v0.8.8 shows it as the user's change.

Nearly every multisig wallet sorts its keys at every address, following BIP-67. Its descriptor says so with `sortedmulti()`. The same keys in a different order give a different address, which the wallet never derives.

The funds are not stolen, since only the wallet's keys can spend them. But the user's wallet never shows them. Getting them back means learning the key order from whoever chose it.

Every case needs a malicious coordinator and the user's approval on SeedSigner.

## Affected versions

| Versions | Release dates | What SeedSigner does | Severity |
|---|---|---|---|
| 0.5.0 to 0.8.7 | Apr 2022 to Jul 2026 | Shows the output as change. The known-good descriptor flags it as suspicious, but a forged `multi()` descriptor that lists the wallet's real xpubs in the attacker's order marks it "Address verified!" | Medium |

The known-good descriptor is the one made when the wallet was set up and kept with each of its keys.

Legacy (p2sh) multisig wallets are affected from 0.8.0 (Aug 2024) only. Releases 0.5.0 through 0.7.0 show every output of a legacy multisig transaction as a payment, the wallet's own change included.

## Severity

The CVSS v4.0 base score is 5.6 (Medium). We rate it Medium as well, since the project's long-standing advice to verify change with the known-good descriptor catches it.

The impact is scored as ransom: Low integrity impact and High availability impact. The other metrics are the same for every v0.8.8 advisory: see [how these were scored](README.md#how-these-were-scored).

## Patches

Fixed in v0.8.8 ([#1087](https://github.com/SeedSigner/seedsigner/pull/1087)). The keys in multisig change must be in BIP-67 sorted order, or the psbt is refused before the user is asked to approve the transaction.

v0.8.8 also supports only sorted-key multisig wallets. It refuses a `multi()` descriptor, which keeps its keys in one fixed order at every address. An attacker can write a `multi()` descriptor with the wallet's real xpubs in the order that matches the input being spent, so the descriptor passes v0.8.8's check against the inputs. At most other addresses, that fixed order differs from the sorted order, so the real wallet never finds change built in the forgery's order. Every coordinator we surveyed creates sorted-key wallets. Owners of a `multi()` wallet can no longer verify addresses with its descriptor. Their psbts are also refused whenever the change keys are out of sorted order, which for a 2-of-3 wallet is about 5 in 6 change addresses.

A related issue, change at a derivation path the wallet doesn't use, has [its own advisory](change_derivation_path.md).

## Workarounds

Upgrading to v0.8.8 before the next signing session protects every transaction signed afterward. Until then, verify multisig change with the known-good descriptor, which flags this attack.

## References

- Fix: [#1087](https://github.com/SeedSigner/seedsigner/pull/1087)
- [testqrs.com](https://testqrs.com): test transactions that show how v0.8.7 and v0.8.8 handle this attack

## Credits

Found by the project's internal security scans and reported by the Red Team. Fixed by @kdmukai, with review from @Chaitanya-Keyal and @newtonick.
