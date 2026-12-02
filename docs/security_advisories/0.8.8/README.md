# Advisories fixed in v0.8.8

Each of these issues let a malicious or compromised coordinator (the wallet software that builds the transaction) make SeedSigner misreport where part of a transaction's funds were going.

We have received no reports of any of these being used against a SeedSigner user.

| Advisory | Severity | CVSS v4.0 |
|---|---|---|
| [Change at a derivation path the wallet doesn't use was shown as change](change_derivation_path.md) | High (single sig), Medium (multisig) | [5.6/10](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:L/VA:H/SC:N/SI:N/SA:N) |
| [Multisig change paying someone else's script was shown as change](multisig_change_foreign_script.md) | Medium | [5.6/10](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N) |
| [A forged multisig descriptor could mark an attacker's change as verified](forged_multisig_descriptor.md) | Medium | [5.6/10](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N) |
| [Multisig change with its keys out of sorted order was shown as change](multisig_change_key_order.md) | Medium | [5.6/10](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:L/VA:H/SC:N/SI:N/SA:N) |
| [A legacy input could understate its amount and hide the real fee](legacy_input_amount.md) | Medium | [5.6/10](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N) |
| [Sats burned by an OP_RETURN output appeared on no screen](op_return_burn.md) | Medium | [5.6/10](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N) |

Severity is our own rating, explained in each advisory. Each CVSS v4.0 score links to the CVSS calculator with its metrics filled in. The section below explains how we chose the metrics.

## How these were scored

These six advisories share every CVSS metric except their impact on the user's funds.

- **Attack Vector: Local.** The psbt reaches SeedSigner from a separate system, as a QR code or on a microSD card. Third parties often score signing devices as Network instead, which gives these advisories 5.9.
- **Attack Complexity: Low.** The attack didn't have to defeat any security measure on the device.
- **Attack Requirements: Present.** Every case needed a malicious or compromised coordinator.
- **Privileges Required: None.** The attacker needed no access to SeedSigner itself.
- **User Interaction: Active.** The user had to approve the transaction on SeedSigner.
- **Confidentiality: None.** No secret left the device.
- **Subsequent System impact: None.** We score the harm to the user's funds as SeedSigner's own integrity and availability impact.

The impact depends on what happens to the funds:

- **Theft, burned sats, or fees lost to miners:** High integrity impact. The funds are gone.
- **Ransom:** Low integrity impact and High availability impact. The funds still belong to the user's keys, but the user's wallet can't find them.
