# Sats burned by an OP_RETURN output appear on no screen

- **Affected versions:** 0.8.0 (Aug 2024) through 0.8.7 (Jul 2026)
- **Fixed in:** [0.8.8](https://github.com/SeedSigner/seedsigner/releases/tag/0.8.8) ([#1043](https://github.com/SeedSigner/seedsigner/pull/1043))
- **Severity:** Medium (our rating). CVSS v4.0 base score [5.6, Medium](https://www.first.org/cvss/calculator/4-0#CVSS:4.0/AV:L/AC:L/AT:P/PR:N/UI:A/VC:N/VI:H/VA:N/SC:N/SI:N/SA:N).
- **Weakness:** [CWE-451](https://cwe.mitre.org/data/definitions/451.html) (User Interface Misrepresentation of Critical Information)

## Impact

A malicious or compromised coordinator (the wallet software that builds the transaction) can add an OP_RETURN output that carries sats. Sats sent to an OP_RETURN output are burned: nobody can ever spend them. SeedSigner before v0.8.8 shows the OP_RETURN's data but not its amount. The amount is counted as neither a payment nor change.

The fee shown is still correct. But the math screen no longer adds up. The burned amount appears on no screen.

Every case needs a malicious coordinator and the user's approval on SeedSigner.

## Affected versions

| Versions | Release dates | What SeedSigner does | Severity |
|---|---|---|---|
| 0.5.0 to 0.7.0 | Apr 2022 to Sep 2023 | Not affected: a psbt with an OP_RETURN output fails to parse, so it can't be signed | n/a |
| 0.8.0 to 0.8.7 | Aug 2024 to Jul 2026 | Shows only the last OP_RETURN output's data and no amount for any OP_RETURN output. The math screen's numbers fall short of the inputs by the burned amount | Medium |

## Severity

The CVSS v4.0 base score is 5.6 (Medium). We rate it Medium as well.

The impact is scored as burned sats: High integrity impact. The other metrics are the same for every v0.8.8 advisory: see [how these were scored](README.md#how-these-were-scored).

## Patches

Fixed in v0.8.8 ([#1043](https://github.com/SeedSigner/seedsigner/pull/1043)). Sats burned by OP_RETURN outputs now get a Caution screen that shows the total burned. They also get their own "burned" line on the math screen. Each OP_RETURN output's own screen says how many sats it burns. v0.8.8 also shows every OP_RETURN output, where v0.8.7 showed only the last one's data.

## Workarounds

Upgrading to v0.8.8 before the next signing session protects every transaction signed afterward. Until then, check that the math screen adds up: the inputs should equal the amounts sent, plus the change, plus the fee. If the inputs come to more, the difference was burned.

## References

- Fix: [#1043](https://github.com/SeedSigner/seedsigner/pull/1043)
- [testqrs.com](https://testqrs.com): test transactions that show how v0.8.7 and v0.8.8 handle this attack

## Credits

Found by the project's internal security scans and reported by the Red Team. Fixed by @Chaitanya-Keyal, with review from @easyuxd, @jdlcdl, @kdmukai, @knorrium, and @newtonick.
