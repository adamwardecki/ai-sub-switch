"""Conductor's cached model catalog: which models the picker offers, per harness."""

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
class HarnessCatalog:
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
        raise CatalogError(f"{model_id} is not in Conductor's picker")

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


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def _minimum(config: dict) -> tuple[int, ...]:
    try:
        return _version(_text(config, "minHarnessVersion"))
    except ValueError as exc:
        raise CatalogError("Conductor's model catalog has an invalid version") from exc


def _config(name: str, harness: object, version: str | None) -> dict:
    if not isinstance(harness, dict):
        raise CatalogError(f"Conductor's model catalog has no {name} models")
    configs = harness.get("configs")
    if not isinstance(configs, list) or not configs:
        raise CatalogError("Conductor's model catalog has no configs")
    if not all(isinstance(config, dict) for config in configs):
        raise CatalogError("Conductor's model catalog has an invalid config")
    if len(configs) == 1:
        return configs[0]  # A single config is used whatever the version.
    if version is None:
        raise CatalogError(f"The installed {name} version is unknown")
    try:
        current = _version(version)
    except ValueError as exc:
        raise CatalogError(
            f"The installed {name} version {version!r} is not understood"
        ) from exc
    usable = [config for config in configs if _minimum(config) <= current]
    if not usable:
        raise CatalogError("No model catalog config applies to the installed harness")
    return max(usable, key=_minimum)


def load_catalog(
    harness: str, version: str | None = None, *, catalog: Path | None = None
) -> HarnessCatalog:
    path = CATALOG if catalog is None else catalog
    try:
        outer = _decode(path.read_text())
    except OSError as exc:
        raise CatalogError("Conductor's model catalog was not found") from exc
    try:
        entry = _decode(outer.get("catalog"))["catalog"]["harnesses"][harness]
        config = _config(harness, entry, version)
        rows = config["models"]
        labels = entry.get("effortLevelLabels") or {}
    except (KeyError, IndexError, TypeError) as exc:
        raise CatalogError(
            f"Conductor's model catalog has no {harness} models"
        ) from exc
    if not isinstance(rows, list) or not isinstance(labels, dict):
        raise CatalogError(f"Conductor's model catalog has no {harness} models")
    models = []
    for row in rows:
        if not isinstance(row, dict):
            raise CatalogError("Conductor's model catalog has an invalid model")
        if row.get("status") != "picker":
            continue  # Only picker rows are ever offered.
        if row.get("effortLevels") == [] and "defaultEffortLevel" not in row:
            continue  # No effort to verify in Conductor; never a handoff target.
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
    return HarnessCatalog(
        _text(entry, "label"),
        dict(labels),
        _text(config, "defaultModel"),
        tuple(models),
    )
