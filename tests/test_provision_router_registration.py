"""Provisioning endpoints must be registered in the FastAPI application."""

from __future__ import annotations

from backend.main import create_app


def test_provision_routes_are_in_openapi_schema() -> None:
    app = create_app()
    paths = set(
        app.openapi().get(
            "paths",
            {},
        )
    )

    assert "/api/provision/status" in paths
    assert "/api/provision/plan" in paths


def test_core_routes_remain_registered() -> None:
    app = create_app()
    paths = set(
        app.openapi().get(
            "paths",
            {},
        )
    )

    required = {
        "/api/health",
        "/api/settings",
        "/api/chat",
        "/api/chat/stream",
        "/api/assistant/status",
        "/api/assistant/wake",
        "/api/capture/status",
        "/api/memory/search",
    }

    assert required <= paths
