"""Conductor's cached model catalog: which Codex models the picker offers."""

import json
from dataclasses import dataclass
from pathlib import Path

from .adapters.managed import DATA

CATALOG = DATA / "local-storage.subsystem.model-catalog-cache-v1.json"


class CatalogError(ValueError):
    pass


@dataclass(frozen=True)
class CatalogModel:
    id: str
    label: str
    effort_levels: tuple[str, ...]
    default_effort: str
    status: str


@dataclass(frozen=True)
class CodexCatalog:
    harness_label: str
    effort_labels: dict[str, str]
    default_model: str
    models: tuple[CatalogModel, ...]

    def selectable(self) -> tuple[CatalogModel, ...]:
        return tuple(m for m in self.models if m.status == "picker")

    def model(self, model_id: str) -> CatalogModel:
        for model in self.selectable():
            if model.id == model_id:
                return model
        raise CatalogError(f"Codex model {model_id} is not in Conductor's picker")

    def picker_label(self, model: CatalogModel) -> str:
        # Observed in Conductor 0.100.0: "<model label> <harness label>".
        return f"{model.label} {self.harness_label}"

    def composer_label(self, model: CatalogModel) -> str:
        # Observed in Conductor 0.100.0: "Change agent (<model> · <effort>)".
        effort = self.effort_labels.get(model.default_effort, model.default_effort)
        return f"Change agent ({model.label} · {effort})"


def _decode(value: object) -> dict:
    for _ in range(3):
        if isinstance(value, dict):
            return value
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except ValueError as exc:
            raise CatalogError("Conductor's model catalog is not JSON") from exc
    if isinstance(value, dict):
        return value
    raise CatalogError("Conductor's model catalog has an unexpected shape")


def _text(row: dict, key: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value:
        raise CatalogError(f"Conductor's model catalog has no {key}")
    return value


def load_codex_catalog(path: Path | None = None) -> CodexCatalog:
    path = CATALOG if path is None else path
    try:
        outer = _decode(path.read_text())
    except OSError as exc:
        raise CatalogError("Conductor's model catalog was not found") from exc
    try:
        codex = _decode(outer.get("catalog"))["catalog"]["harnesses"]["codex"]
        config = codex["configs"][0]
        rows = config["models"]
        labels = codex.get("effortLevelLabels") or {}
    except (KeyError, IndexError, TypeError) as exc:
        raise CatalogError("Conductor's model catalog has no Codex models") from exc
    if not isinstance(rows, list) or not isinstance(labels, dict):
        raise CatalogError("Conductor's model catalog has no Codex models")
    models = []
    for row in rows:
        if not isinstance(row, dict):
            raise CatalogError("Conductor's model catalog has an invalid model")
        levels = row.get("effortLevels")
        if not isinstance(levels, list) or not all(isinstance(x, str) for x in levels):
            raise CatalogError("Conductor's model catalog has invalid effort levels")
        default = _text(row, "defaultEffortLevel")
        if default not in levels:
            raise CatalogError(
                "Conductor's model catalog has an invalid default effort"
            )
        models.append(
            CatalogModel(
                _text(row, "id"),
                _text(row, "label"),
                tuple(levels),
                default,
                _text(row, "status"),
            )
        )
    return CodexCatalog(
        _text(codex, "label"),
        dict(labels),
        _text(config, "defaultModel"),
        tuple(models),
    )
