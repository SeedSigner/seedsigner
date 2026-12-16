from seedsigner.models.seed_storage import SeedStorage


def test_pending_passphrase_mnemonic_lifecycle():
    storage = SeedStorage()

    assert storage.pending_passphrase_mnemonic_length == 0

    storage.init_pending_passphrase_mnemonic(num_words=12)
    assert storage.pending_passphrase_mnemonic_length == 12
    assert storage.get_pending_passphrase_mnemonic_word(0) is None

    storage.update_pending_passphrase_mnemonic("word", index=0)
    assert storage.get_pending_passphrase_mnemonic_word(0) == "word"

    # The property must return a copy so callers can't mutate internal state
    words = storage.pending_passphrase_mnemonic
    words[0] = "mutated"
    assert storage.get_pending_passphrase_mnemonic_word(0) == "word"

    # Negative index support (parity with update_pending_mnemonic)
    storage.update_pending_passphrase_mnemonic("last", index=-1)
    assert storage.get_pending_passphrase_mnemonic_word(11) == "last"

    storage.discard_pending_passphrase_mnemonic()
    assert storage.pending_passphrase_mnemonic_length == 0


def test_pending_passphrase_mnemonic_is_independent_of_pending_mnemonic():
    storage = SeedStorage()
    storage.init_pending_mnemonic(num_words=12)
    storage.init_pending_passphrase_mnemonic(num_words=24)
    assert storage.pending_mnemonic_length == 12
    assert storage.pending_passphrase_mnemonic_length == 24

    storage.update_pending_mnemonic("seedword", index=0)
    assert storage.get_pending_passphrase_mnemonic_word(0) is None

    storage.discard_pending_passphrase_mnemonic()
    assert storage.pending_mnemonic_length == 12
