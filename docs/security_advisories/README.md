# Security advisories

Each advisory here describes one security issue fixed in a SeedSigner release: what was affected, what an attacker could do, how it was fixed, and what to do until you upgrade. The advisories are grouped in folders named after the release that contains the fix. Each release's folder lists its advisories.

- Advisories cover issues rated Medium or higher. Low severity fixes are described in the release notes only.
- Each advisory gives our own severity rating and the [CVSS v4.0](https://www.first.org/cvss/v4.0/) base score. The score links to its vector, so anyone can check how it was reached.
- We don't request CVE IDs for these issues. We see CVE IDs as mainly serving organizations that track software they run at scale. SeedSigner is a personal device, and each advisory already carries the details a CVE record would, including its CVSS score.

To report a vulnerability, see [SECURITY.md](../../SECURITY.md).

### A note about versions

v0.5.0 (April 2022) was a significant departure point from SeedSigner's beginning; the code was vastly restructured and the user experience was completely revised. We consider releases prior to v0.5.0 to be retired.

Therefore each advisory covers only v0.5.0 and later, including its severity rating and its workarounds. Assume any issue may also affect retired releases, possibly more severely, since they lack later safeguards such as the multisig descriptor check.
