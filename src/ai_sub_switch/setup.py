"""Import real account references while preserving editable user configuration."""

import os
import tempfile
from pathlib import Path

import tomlkit

from .adapters.managed import managed_version
from .catalog import CatalogError, load_catalog
from .config import ConfigError, load_config
from .domain import Config


def codex_target(config: Config) -> str | None:
    """The Codex model Claude chats continue in; None while handoff is off."""
    return _mapped_codex_target(config) if config.handoff else None


def _mapped_codex_target(config: Config) -> str | None:
    """The one mapped Codex model, whether or not handoff is on."""
    targets = {
        rule.target.model
        for rule in config.mappings
        if rule.source_provider == "claude" and rule.destination_provider == "codex"
    }
    return targets.pop() if len(targets) == 1 else None


def claude_targets(config: Config) -> set[str]:
    """Claude models that Codex chats continue in."""
    if not config.handoff:
        return set()
    return {
        rule.target.model
        for rule in config.mappings
        if rule.source_provider == "codex" and rule.destination_provider == "claude"
    }


def codex_account_ready(config: Config) -> bool:
    """Exactly one personal enabled Codex account and one Codex profile."""
    accounts = [a for a in config.accounts if a.provider == "codex" and a.enabled]
    profiles = {
        a.codex_profile for a in config.adapters if a.enabled and a.codex_profile
    }
    return len(accounts) == 1 and not accounts[0].organization_id and len(profiles) == 1


def handoff_status(config: Config) -> dict:
    accounts = [
        account
        for account in config.accounts
        if account.provider == "codex" and account.enabled
    ]
    configured = (
        codex_account_ready(config)
        and "@" in accounts[0].backend_ref
        and any(
            rule.source_provider == "claude"
            and rule.destination_provider == "codex"
            and rule.destination_account in (None, accounts[0].id)
            and rule.target.effort is not None
            for rule in config.mappings
        )
        and _mapped_codex_target(config) is not None
    )
    return {
        "enabled": config.handoff,
        "configured": configured,
        # The mapped Codex model even while handoff is off, so the setting
        # shows the user's choice when they turn handoff back on.
        "model": _mapped_codex_target(config),
        "to_claude": [
            {"source": rule.source_model, "target": rule.target.model}
            for rule in config.mappings
            if rule.source_provider == "codex" and rule.destination_provider == "claude"
        ],
    }


def set_handoff(
    path: Path,
    enabled: bool,
    *,
    email: str = "",
    profile: str = "",
    models: str = "",
    model: str = "",
    source: str = "",
    target: str = "",
) -> dict:
    original = path.read_bytes()
    document = tomlkit.parse(original.decode())
    config = load_config(path)
    codex_model = None
    if enabled and (model or not handoff_status(config)["configured"]):
        try:
            catalog = load_catalog("codex")
            codex_model = catalog.model(model.strip() or catalog.default_model)
        except CatalogError as exc:
            raise ConfigError("Choose a Codex model from Conductor") from exc
    if enabled and not handoff_status(config)["configured"]:
        email = email.strip()
        profile_path = Path(profile.strip()).expanduser()
        model_ids = tuple(dict.fromkeys(model.strip() for model in models.split(",")))
        if "adapters" not in document:
            document["adapters"] = tomlkit.aot()
            default = tomlkit.table()
            default.update(id="conductor", kind="conductor")
            document["adapters"].append(default)
        adapters = [row for row in document["adapters"] if row.get("enabled", True)]
        if (
            email.count("@") != 1
            or not all(email.split("@"))
            or any(letter.isspace() for letter in email)
            or not profile_path.is_absolute()
            or not profile_path.is_dir()
            or any(
                not model or any(letter.isspace() for letter in model)
                for model in model_ids
            )
            or len(adapters) != 1
        ):
            raise ConfigError(
                "Enter a subscription email, Codex profile and Claude models"
            )
        accounts = document["accounts"]
        existing = [row for row in accounts if row["provider"] == "codex"]
        if len(existing) > 1 or (existing and existing[0].get("organization_id")):
            raise ConfigError("Only one Codex subscription account is supported")
        if existing:
            row = existing[0]
            row["backend_ref"] = email
            row["enabled"] = True
        else:
            row = tomlkit.table()
            account_id = "codex"
            while any(account["id"] == account_id for account in accounts):
                account_id += "-fallback"
            row.update(
                id=account_id,
                label="Codex",
                provider="codex",
                backend_ref=email,
                enabled=True,
            )
            accounts.append(row)
        account_id = row["id"]
        if account_id not in document["order"]:
            document["order"].append(account_id)
        adapters[0]["codex_profile"] = str(profile_path)
        if "mappings" not in document:
            document["mappings"] = tomlkit.aot()
        for source_model in model_ids:
            mappings = document["mappings"]
            match = next(
                (
                    rule
                    for rule in mappings
                    if rule["source_provider"] == "claude"
                    and rule["source_model"] == source_model
                    and rule["destination_provider"] == "codex"
                    and rule.get("destination_account") == account_id
                ),
                None,
            )
            if match is None:
                match = tomlkit.table()
                match.update(
                    source_provider="claude",
                    source_model=source_model,
                    destination_provider="codex",
                    destination_account=account_id,
                )
                mappings.append(match)
            match.update(target_model=codex_model.id, effort=codex_model.default_effort)
    if codex_model is not None:
        for rule in document.get("mappings", []):
            if (
                rule["source_provider"] == "claude"
                and rule["destination_provider"] == "codex"
            ):
                rule.update(
                    target_model=codex_model.id, effort=codex_model.default_effort
                )
    if enabled:
        _route_codex_to_claude(document, source.strip(), target.strip())
    document["handoff"] = enabled
    return handoff_status(_save_config(path, document, original))


def _route_codex_to_claude(document, source: str, target: str) -> None:
    """Add Codex to Claude rules, or point one Codex model at another Claude model.

    Without a source, every Codex picker model plus "*" (models Conductor adds
    later) gets a rule; existing rules keep their target. New rules follow the
    "*" rule when there is one, otherwise the default Claude model, so the
    Claude catalog is read only when a rule must be created. With a source,
    that one rule is created or retargeted.
    """
    try:
        codex = load_catalog("codex")
    except CatalogError as exc:
        raise ConfigError("Choose a Codex model from Conductor") from exc

    def find(source_model):
        return next(
            (
                rule
                for rule in document.get("mappings", [])
                if (
                    rule["source_provider"],
                    rule["source_model"],
                    rule["destination_provider"],
                )
                == ("codex", source_model, "claude")
            ),
            None,
        )

    def add(source_model, target_model, effort):
        if "mappings" not in document:
            document["mappings"] = tomlkit.aot()
        rule = tomlkit.table()
        rule.update(
            source_provider="codex",
            source_model=source_model,
            destination_provider="claude",
            target_model=target_model,
        )
        if effort is not None:
            rule["effort"] = effort
        document["mappings"].append(rule)

    if source:
        if source != "*":
            try:
                codex.model(source)  # Refuse models Conductor's picker lacks.
            except CatalogError as exc:
                raise ConfigError("Choose a Codex model from Conductor") from exc
        chosen = _claude_model(target)
        rule = find(source)
        if rule is None:
            add(source, chosen.id, chosen.default_effort)
        else:
            rule.update(target_model=chosen.id, effort=chosen.default_effort)
        return
    missing = [
        source_model
        for source_model in [m.id for m in codex.selectable()] + ["*"]
        if find(source_model) is None
    ]
    if not missing:
        return
    other = find("*")
    if other is not None:
        target_model = str(other["target_model"])
        effort = str(other["effort"]) if "effort" in other else None
    else:
        chosen = _claude_model("")
        target_model, effort = chosen.id, chosen.default_effort
    for source_model in missing:
        add(source_model, target_model, effort)


def _claude_model(target: str):
    """A Claude picker model for the installed Claude Code; the default if blank."""
    try:
        claude = load_catalog("claude", managed_version("claude"))
        return claude.model(target or claude.default_model)
    except (OSError, ValueError, RuntimeError) as exc:
        # CatalogError is a ValueError. managed_version raises OSError or
        # ValueError, and RuntimeError for a symlink loop on Python 3.12.
        raise ConfigError("Choose a Claude model from Conductor") from exc


def import_accounts(path, accounts):
    original = path.read_bytes() if path.exists() else None
    if original is not None:
        load_config(
            path
        )  # Refuse incompatible or invalid configuration before editing.
        document = tomlkit.parse(original.decode())
    else:
        document = tomlkit.document()
        document["schema_version"] = 1
        document["order"] = []
        document["accounts"] = tomlkit.aot()
    rows = document["accounts"]
    order = document["order"]
    for account in accounts:
        matches = [
            row
            for row in rows
            if row.get("provider") == "claude"
            and row.get("backend_ref") in (account.backend_ref, account.label)
            and row.get("organization_id") in (None, account.organization_id)
        ]
        if len(matches) > 1:
            raise ConfigError(f"Ambiguous account references for {account.label}")
        if matches:
            if (
                "organization_id" not in matches[0]
                and sum(
                    candidate.backend_ref == matches[0]["backend_ref"]
                    or candidate.label == matches[0]["backend_ref"]
                    for candidate in accounts
                )
                > 1
            ):
                raise ConfigError(
                    f"Ambiguous organization for {account.label}; set organization_id in configuration"
                )
            matches[0]["backend_ref"] = account.backend_ref
            if account.organization_id is not None:
                matches[0]["organization_id"] = account.organization_id
            continue
        if any(row["id"] == account.id for row in rows):
            raise ConfigError(
                f"Account ID already refers to another identity: {account.id}"
            )
        row = tomlkit.table()
        for key, value in {
            "id": account.id,
            "label": account.label,
            "provider": account.provider,
            "backend_ref": account.backend_ref,
            "enabled": account.enabled,
        }.items():
            row[key] = value
        if account.organization_id is not None:
            row["organization_id"] = account.organization_id
        rows.append(row)
        order.append(account.id)
    return _save_config(path, document, original)


def rename_account(path: Path, account_id: str, label: str) -> None:
    original = path.read_bytes()
    document = tomlkit.parse(original.decode())
    row = next(
        (item for item in document["accounts"] if item["id"] == account_id), None
    )
    if row is None:
        raise ConfigError("Unknown account")
    row["label"] = label
    _save_config(path, document, original)


def _save_config(path, document, original):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".aisub-")
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(tomlkit.dumps(document))
        load_config(Path(temporary))
        current = path.read_bytes() if path.exists() else None
        if current != original:
            raise ConfigError("Configuration changed during setup; run setup again")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return load_config(path)
