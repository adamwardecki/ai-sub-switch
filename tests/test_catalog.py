import json
from pathlib import Path

import pytest

from ai_sub_switch.catalog import CatalogError, load_codex_catalog

FIXTURE = Path(__file__).parent / "fixtures/model-catalog-cache.json"


def test_codex_models_come_from_the_catalog():
    catalog = load_codex_catalog(FIXTURE)
    assert [m.id for m in catalog.selectable()] == ["gpt-6.2-sol", "gpt-5.5"]
    assert catalog.default_model == "gpt-6.2-sol"
    sol = catalog.model("gpt-6.2-sol")
    assert sol.default_effort == "high"
    assert catalog.picker_label(sol) == "GPT-6.2 Sol Codex"
    assert catalog.composer_label(sol) == "Change agent (GPT-6.2 Sol · High)"


def test_unknown_or_gated_models_are_refused():
    catalog = load_codex_catalog(FIXTURE)
    with pytest.raises(CatalogError):
        catalog.model("gpt-6-astra")
    with pytest.raises(CatalogError):
        catalog.model("missing")


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        json.dumps({"catalog": 7}),
        json.dumps({"catalog": json.dumps({"catalog": {}})}),
    ],
)
def test_malformed_catalog_is_refused(tmp_path, content):
    path = tmp_path / "catalog.json"
    path.write_text(content)
    with pytest.raises(CatalogError):
        load_codex_catalog(path)


def test_missing_catalog_is_refused(tmp_path):
    with pytest.raises(CatalogError):
        load_codex_catalog(tmp_path / "missing.json")
