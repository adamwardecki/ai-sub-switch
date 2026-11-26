"""Import real account references while preserving editable user configuration."""

import os
import tempfile
from pathlib import Path

import tomlkit

from .config import ConfigError, load_config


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
