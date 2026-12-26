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
    with pytest.raises(CatalogError, match="missing is not in Conductor's picker"):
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


def test_effortless_non_picker_rows_do_not_break_loading():
    # Live shapes: hidden and deprecated Haiku rows without effort levels.
    catalog = load_catalog("claude", "2.1.332")
    assert [m.id for m in catalog.selectable()] == ["opus-5-5-1m", "sonnet-5-5-1m"]
    for gone in ("haiku", "haiku-4-5"):
        with pytest.raises(CatalogError):
            catalog.model(gone)


def _write(tmp_path, harness):
    inner = {"catalog": {"harnesses": {"claude": harness}}}
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"catalog": json.dumps(inner)}))
    return path


def _config(**extra):
    return {"minHarnessVersion": "0.0.0", "defaultModel": "m", "models": [], **extra}


@pytest.mark.parametrize(
    "harness",
    [
        [],
        {"label": "C", "configs": [[]]},
        {"label": "C", "configs": [_config(), 7]},
        {"label": "C", "configs": [_config(), {"defaultModel": "m", "models": []}]},
        {"label": "C", "configs": [_config(), _config(minHarnessVersion="x.y")]},
    ],
)
def test_malformed_harness_or_config_is_a_catalog_error(tmp_path, harness):
    with pytest.raises(CatalogError):
        load_catalog("claude", "2.1.332", catalog=_write(tmp_path, harness))


def test_unparseable_installed_version_is_reported_as_such():
    for bad in ("2.1.332-beta", ""):
        with pytest.raises(CatalogError, match="is not understood"):
            load_catalog("claude", bad)


def test_bad_minimum_version_is_a_catalog_message(tmp_path):
    harness = {"label": "C", "configs": [_config(), _config(minHarnessVersion="x")]}
    with pytest.raises(CatalogError, match="invalid version"):
        load_catalog("claude", "2.1.332", catalog=_write(tmp_path, harness))


def test_version_below_every_config_is_refused(tmp_path):
    harness = {
        "label": "C",
        "configs": [
            _config(minHarnessVersion="2.0.0"),
            _config(minHarnessVersion="3.0.0"),
        ],
    }
    with pytest.raises(CatalogError, match="No model catalog config applies"):
        load_catalog("claude", "1.0.0", catalog=_write(tmp_path, harness))


def test_picker_row_with_effort_but_no_default_is_rejected(tmp_path):
    row = {"id": "m", "label": "M", "status": "picker", "effortLevels": ["high"]}
    harness = {"label": "C", "configs": [_config(models=[row])]}
    with pytest.raises(CatalogError):
        load_catalog("claude", catalog=_write(tmp_path, harness))
    row["effortLevels"] = None
    with pytest.raises(CatalogError):
        load_catalog("claude", catalog=_write(tmp_path, harness))
