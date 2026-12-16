# Inspect a PSBT

Scan a supported PSBT QR from the main menu and choose **Review transaction**.
When seeds are loaded, choose a seed by fingerprint to check outputs or choose
**Review without seed**. The summary shows the input and output counts and the
fee when the PSBT supplies usable values for every input.

Choose **View inputs** to see each previous transaction ID, output index and
available amount, or **View outputs** to start with the destinations. Each
output shows its amount and address. Scripts without an address representation
are shown in hexadecimal and paged as needed. Addresses use the device's
configured Bitcoin network.

- **Matches seed** means the device used a PSBT derivation path to derive a
  key that reconstructs the output's locking script. This can apply to an output
  even when the seed controls none of the inputs.
- **Is a cosigner** means a key derived from the seed appears in the committed
  multisig script. Full multisig wallet verification requires a trusted wallet
  descriptor in the signing flow.
- **Ownership unverified** covers cases such as reviewing without a seed,
  missing derivation paths, a script that does not match the selected seed, and
  unsupported policies such as Taproot script-path spends.

The amounts and fee depend on the data supplied in the PSBT. The review runs
offline and does not check whether the coins exist or remain unspent. To sign
the scanned transaction, use the back button to return to signer selection and
choose the appropriate signer.
