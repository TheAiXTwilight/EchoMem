"""The cross-platform launcher must unlock the vault securely."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (
    ROOT
    / "scripts"
    / "run_all.py"
).read_text(
    encoding="utf-8",
    errors="strict",
)


def test_launcher_prompts_with_getpass() -> None:
    assert "import getpass" in SOURCE
    assert "getpass.getpass(" in SOURCE


def test_launcher_unlocks_before_frontend() -> None:
    backend = SOURCE.index(
        "    start_backend_if_needed(python)"
    )
    unlock = SOURCE.index(
        "    unlock_vault_if_needed()"
    )
    frontend = SOURCE.index(
        "    start_frontend_if_needed(npm)"
    )

    assert backend < unlock < frontend


def test_launcher_does_not_put_password_in_environment() -> None:
    function_start = SOURCE.index(
        "def unlock_vault_if_needed()"
    )
    function_end = SOURCE.index(
        "\ndef start_frontend_if_needed(",
        function_start,
    )
    function = SOURCE[
        function_start:function_end
    ]

    assert 'os.environ["' not in function
    assert "subprocess" not in function
    assert "print(password" not in function
    assert "password=" not in function


def test_launcher_clears_local_password_references() -> None:
    assert 'password = ""' in SOURCE
    assert 'body = b""' in SOURCE
