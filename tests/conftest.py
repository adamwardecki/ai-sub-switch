from pathlib import Path

import pytest

FIXTURE = Path(__file__).parent / "fixtures/model-catalog-cache.json"


@pytest.fixture(autouse=True)
def codex_catalog_fixture(monkeypatch):
    """Never read the developer's real Conductor catalog in tests."""
    from ai_sub_switch import catalog

    monkeypatch.setattr(catalog, "CATALOG", FIXTURE)
