import json
from pathlib import Path

import pytest

from ai_sub_switch.catalog import CatalogError, load_catalog

FIXTURE = Path(__file__).parent / "fixtures/model-catalog-cache.json"


def test_codex_models_come_from_the_catalog():
    catalog = load_catalog("codex", catalog=FIXTURE)
    assert [m.id for m in catalog.selectable()] == ["gpt-6.2-sol", "gpt-5.5"]
    assert catalog.default_model == "gpt-6.2-sol"
    sol = catalog.model("gpt-6.2-sol")
    assert sol.default_effort == "high"
    assert catalog.picker_label(sol) == "GPT-6.2 Sol Codex"
    assert catalog.composer_label(sol) == "Change agent (GPT-6.2 Sol · High)"


def test_unknown_or_gated_models_are_refused():
    catalog = load_catalog("codex", catalog=FIXTURE)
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
        load_catalog("codex", catalog=path)


def test_missing_catalog_is_refused(tmp_path):
    with pytest.raises(CatalogError):
        load_catalog("codex", catalog=tmp_path / "missing.json")


def test_claude_config_is_chosen_by_numeric_harness_version():
    catalog = load_catalog("claude", "2.1.332")
    assert catalog.default_model == "opus-5-5-1m"
    assert [m.id for m in catalog.selectable()] == ["opus-5-5-1m", "sonnet-5-5-1m"]
    assert catalog.picker_label(catalog.model("opus-5-5-1m")) == "Opus 5.5 Claude Code"
    assert load_catalog("claude", "2.1.100").default_model == "opus-old"
    assert load_catalog("claude", "2.1.1000").default_model == "future"


def test_claude_needs_a_harness_version_and_refuses_deprecated_models():
    with pytest.raises(CatalogError):
        load_catalog("claude")
    with pytest.raises(CatalogError):
        load_catalog("claude", "2.1.332").model("opus-4-8")


def test_codex_keeps_its_single_config():
    assert load_catalog("codex").default_model == "gpt-6.2-sol"
