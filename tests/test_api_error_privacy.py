from pathlib import Path


def test_global_error_response_does_not_return_exception_text() -> None:
    source = Path("backend/main.py").read_text()

    assert 'f"{type(exc).__name__}: {exc}"' not in source
    assert '"An internal error occurred."' in source


def test_capture_routes_do_not_return_raw_exceptions() -> None:
    source = Path(
        "backend/api/routes_capture.py"
    ).read_text()

    assert "detail=str(exc)" not in source
    assert "capture tick failed: {exc}" not in source


def test_streaming_route_does_not_send_raw_exception() -> None:
    source = Path(
        "backend/api/routes_chat.py"
    ).read_text()

    assert '{"message": str(exc)}' not in source
    assert "The local answer engine failed." in source
