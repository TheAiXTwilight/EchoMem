from __future__ import annotations

import re
from pathlib import Path

import pytest

from backend.storage.crypto import (
    Vault,
    VaultLockedError,
    normalize_search_value,
)


def _vault(tmp_path: Path, name: str = "vault.json") -> Vault:
    vault = Vault(
        path=tmp_path / name,
        iterations=10_000,
    )
    vault.initialise("correct horse battery staple")
    return vault


def test_search_normalization_is_stable() -> None:
    assert normalize_search_value("  Alice   Smith  ") == "alice smith"
    assert normalize_search_value("ALICE SMITH") == "alice smith"
    assert normalize_search_value("Ａｌｉｃｅ") == "alice"
    assert normalize_search_value("Café") == "café"


def test_blind_token_is_deterministic_and_opaque(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)

    first = vault.blind_token("person", " Alice Smith ")
    second = vault.blind_token("person", "ALICE   SMITH")

    assert first == second
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert "alice" not in first
    assert "smith" not in first


def test_blind_token_is_domain_separated(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    person = vault.blind_token("person", "Alice")
    organisation = vault.blind_token("organisation", "Alice")

    assert person != organisation


def test_different_vaults_produce_different_tokens(
    tmp_path: Path,
) -> None:
    first = _vault(tmp_path, "first.json")
    second = _vault(tmp_path, "second.json")

    assert (
        first.blind_token("person", "Alice")
        != second.blind_token("person", "Alice")
    )


def test_entity_value_round_trip_uses_domain_aad(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)

    encrypted = vault.encrypt_entity_value(
        "Alice Smith",
        entity_type="person",
    )

    assert "Alice" not in encrypted
    assert (
        vault.decrypt_entity_value(
            encrypted,
            entity_type="person",
        )
        == "Alice Smith"
    )

    with pytest.raises(Exception):
        vault.decrypt_entity_value(
            encrypted,
            entity_type="organisation",
        )


def test_lock_clears_search_capability(tmp_path: Path) -> None:
    vault = _vault(tmp_path)

    token_before = vault.blind_token("person", "Alice")
    vault.lock()

    with pytest.raises(VaultLockedError):
        vault.blind_token("person", "Alice")

    with pytest.raises(VaultLockedError):
        vault.encrypt_entity_value(
            "Alice",
            entity_type="person",
        )

    vault.unlock("correct horse battery staple")
    token_after = vault.blind_token("person", "Alice")

    assert token_after == token_before


@pytest.mark.parametrize(
    ("entity_type", "value"),
    [
        ("", "Alice"),
        ("person", ""),
        ("person", "   "),
    ],
)
def test_empty_blind_index_inputs_are_rejected(
    tmp_path: Path,
    entity_type: str,
    value: str,
) -> None:
    vault = _vault(tmp_path)

    with pytest.raises(ValueError):
        vault.blind_token(entity_type, value)


def test_password_rotation_is_disabled_without_data_reencryption(
    tmp_path: Path,
) -> None:
    vault = _vault(tmp_path)

    encrypted = vault.encrypt_text("retained encrypted memory")
    token_before = vault.blind_token("person", "Alice")

    with pytest.raises(NotImplementedError, match="transactional"):
        vault.change_password(
            "correct horse battery staple",
            "a completely different secure password",
        )

    # The failed operation must not lock, re-key, or mutate the vault.
    assert vault.is_unlocked
    assert vault.decrypt_text(encrypted) == "retained encrypted memory"
    assert vault.blind_token("person", "Alice") == token_before

    vault.lock()
    vault.unlock("correct horse battery staple")
    assert vault.decrypt_text(encrypted) == "retained encrypted memory"
