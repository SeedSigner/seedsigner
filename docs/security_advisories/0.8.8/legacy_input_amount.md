# A legacy input can understate its amount and hide the real fee

- **Affected versions:** 0.5.0 (Apr 2022) through 0.8.7 (Jul 2026)
- **Fixed in:** [0.8.8](https://github.com/SeedSigner/seedsigner/releases/tag/0.8.8) ([#995](https://github.com/SeedSigner/seedsigner/pull/995))
- **Severity:** Medium (our rating). CVSS v4.0 base score [5.6, Medium](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N).
- **Weakness:** [CWE-345](https://cwe.mitre.org/data/definitions/345.html) (Insufficient Verification of Data Authenticity), [CWE-451](https://cwe.mitre.org/data/definitions/451.html) (User Interface Misrepresentation of Critical Information)

## Impact

A malicious or compromised coordinator (the wallet software that builds the transaction) can understate the amount of a legacy (non-segwit) input. SeedSigner before v0.8.8 then shows a small fee for a transaction that actually pays a much larger one. The user loses the difference to miners.

The fee is the total of the inputs minus the total of the outputs. Before v0.8.8, SeedSigner took each input's amount from the psbt without checking it. For a legacy input, the psbt carries the whole previous transaction. SeedSigner did not check that transaction against the transaction ID the input refers to. A legacy signature does not commit to the input's amount, so the signed transaction is valid whatever amount the psbt stated. One signing session is enough.

Every case needs a malicious coordinator and the user's approval on SeedSigner.

## Affected versions

| Versions | Release dates | What SeedSigner does | Severity |
|---|---|---|---|
| 0.5.0 to 0.7.0 | Apr 2022 to Sep 2023 | Takes a legacy input's amount from the psbt without checking it, shows the fee that amount implies, and signs. When every input is legacy, an "Unsupported Script Type!" warning appears along the way, but it asks the user to verify their change addresses, not the fee | Medium |
| 0.8.0 to 0.8.7 | Aug 2024 to Jul 2026 | Takes a legacy input's amount from the psbt without checking it, shows the fee that amount implies, and signs | Medium |

## Severity

The CVSS v4.0 base score is 5.6 (Medium). We rate it Medium as well.

The impact is scored as fees lost to miners: High integrity impact. The other metrics are the same for every v0.8.8 advisory: see [how these were scored](README.md#how-these-were-scored).

## Patches

Fixed in v0.8.8 ([#995](https://github.com/SeedSigner/seedsigner/pull/995)). SeedSigner now checks each input's amount against the previous transaction whenever the psbt supplies one. It hashes that transaction and compares the result with the transaction ID the input refers to. A legacy input must supply its previous transaction. A psbt whose amounts fail this check is refused before the user is asked to approve the transaction.

Segwit inputs that supply only their own amount are still accepted, since each signature commits to the amount of the input it signs. One known attack remains on segwit v0 inputs. A coordinator that gets the same transaction signed in two separate sessions can combine signatures from each to hide a larger fee ([CVE-2020-14199](https://nvd.nist.gov/vuln/detail/CVE-2020-14199)). Taproot inputs are not exposed, since each taproot signature commits to the amounts of all the inputs.

## Workarounds

Upgrading to v0.8.8 before the next signing session protects every transaction signed afterward. There is no workaround on the device.

## References

- Fix: [#995](https://github.com/SeedSigner/seedsigner/pull/995)
- Earlier proposed fix: [#977](https://github.com/SeedSigner/seedsigner/pull/977)
- [testqrs.com](https://testqrs.com): test transactions that show how v0.8.7 and v0.8.8 handle this attack

## Credits

Found by the project's internal security scans. @0kPN1 proposed the first fix in #977. Also reported by the Red Team and others. Fixed by @newtonick, with review from @Chaitanya-Keyal, @jdlcdl, and @kdmukai.
