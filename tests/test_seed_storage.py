import pytest

from seedsigner.models.seed import InvalidSeedException, Seed
from seedsigner.models.seed_storage import SeedStorage
from seedsigner.models.settings_definition import SettingsConstants


VALID_MNEMONIC_12 = [
    "abandon", "abandon", "abandon", "abandon", "abandon", "abandon",
    "abandon", "abandon", "abandon", "abandon", "abandon", "about",
]

VALID_MNEMONIC_12_ALT = [
    "zoo", "zoo", "zoo", "zoo", "zoo", "zoo",
    "zoo", "zoo", "zoo", "zoo", "zoo", "wrong",
]


class TestSeedStorage:
    def test_initial_state(self):
        storage = SeedStorage()
        assert storage.seeds == []
        assert storage.num_seeds() == 0
        assert storage.get_pending_seed() is None
        assert storage.pending_mnemonic == []
        assert storage.pending_mnemonic_length == 0

    def test_set_get_clear_pending_seed(self):
        storage = SeedStorage()
        seed = Seed(mnemonic=VALID_MNEMONIC_12)

        storage.set_pending_seed(seed)
        assert storage.get_pending_seed() == seed
        assert storage.num_seeds() == 0

        storage.clear_pending_seed()
        assert storage.get_pending_seed() is None

    def test_finalize_pending_seed_and_deduplication(self):
        storage = SeedStorage()
        seed = Seed(mnemonic=VALID_MNEMONIC_12)

        storage.set_pending_seed(seed)
        finalized = storage.finalize_pending_seed()
        assert finalized == seed
        assert storage.get_pending_seed() is None
        assert storage.num_seeds() == 1
        assert storage.seeds == [seed]

        # Finalizing the same seed again should not duplicate it
        storage.set_pending_seed(seed)
        storage.finalize_pending_seed()
        assert storage.num_seeds() == 1

        # A different seed should be appended
        seed2 = Seed(mnemonic=VALID_MNEMONIC_12_ALT)
        storage.set_pending_seed(seed2)
        storage.finalize_pending_seed()
        assert storage.num_seeds() == 2

    def test_validate_mnemonic(self):
        storage = SeedStorage()
        assert storage.validate_mnemonic(VALID_MNEMONIC_12) is True

        invalid = list(VALID_MNEMONIC_12)
        invalid[-1] = "abandon"                                          # invalid checksum
        assert storage.validate_mnemonic(invalid) is False

    def test_pending_mnemonic_returns_copy(self):
        storage = SeedStorage()
        storage.init_pending_mnemonic(num_words=12)

        mnemonic_copy = storage.pending_mnemonic
        mnemonic_copy[0] = "abandon"
        assert storage.get_pending_mnemonic_word(0) is None

    def test_init_update_get_discard_pending_mnemonic(self):
        storage = SeedStorage()
        storage.init_pending_mnemonic(num_words=12)
        assert storage.pending_mnemonic_length == 12
        assert all(w is None for w in storage.pending_mnemonic)

        storage.update_pending_mnemonic("abandon", 0)
        storage.update_pending_mnemonic("about", -1)
        assert storage.get_pending_mnemonic_word(0) == "abandon"
        assert storage.get_pending_mnemonic_word(11) == "about"
        assert storage.get_pending_mnemonic_word(-1) == "about"
        assert storage.get_pending_mnemonic_word(12) is None

        with pytest.raises(Exception):
            storage.update_pending_mnemonic("abandon", 12)

        storage.discard_pending_mnemonic()
        assert storage.pending_mnemonic == []
        assert storage.pending_mnemonic_length == 0

    def test_get_pending_mnemonic_fingerprint(self):
        storage = SeedStorage()
        storage.init_pending_mnemonic(num_words=12)

        # Invalid checksum (all strings) returns None
        for i in range(12):
            storage.update_pending_mnemonic("abandon", i)
        assert storage.get_pending_mnemonic_fingerprint() is None

        # Valid mnemonic returns matching fingerprint
        for i, word in enumerate(VALID_MNEMONIC_12):
            storage.update_pending_mnemonic(word, i)

        expected = Seed(VALID_MNEMONIC_12).get_fingerprint(SettingsConstants.MAINNET)
        assert storage.get_pending_mnemonic_fingerprint(SettingsConstants.MAINNET) == expected

    def test_convert_pending_mnemonic_to_pending_seed(self):
        storage = SeedStorage()
        storage.init_pending_mnemonic(num_words=12)
        for i, word in enumerate(VALID_MNEMONIC_12):
            storage.update_pending_mnemonic(word, i)

        storage.convert_pending_mnemonic_to_pending_seed()
        assert storage.get_pending_seed() == Seed(VALID_MNEMONIC_12)
        assert storage.pending_mnemonic_length == 0

    def test_convert_invalid_pending_mnemonic_raises(self):
        storage = SeedStorage()
        storage.init_pending_mnemonic(num_words=12)
        for i in range(12):
            storage.update_pending_mnemonic("abandon", i)

        with pytest.raises(InvalidSeedException):
            storage.convert_pending_mnemonic_to_pending_seed()
