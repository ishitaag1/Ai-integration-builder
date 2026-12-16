"""Local release registry: the prototype's production target.

An approved deployment publishes an immutable bundle - the exact files that passed
validation and sandbox tests, plus ``release.json`` with their SHA-256 hashes - and moves
the integration's ``ACTIVE`` pointer to it. The backend never runs these files. Rollback
re-verifies the hashes of an earlier bundle before republishing it.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

from app.config import get_settings
from app.validation.workspace import UnsafePath, check_relative_path

MANIFEST = "release.json"


class ReleaseError(RuntimeError):
    pass


def release_root() -> Path:
    return Path(get_settings().release_dir).resolve()


def _integration_dir(integration_id: uuid.UUID) -> Path:
    return release_root() / str(integration_id)


def release_dir(integration_id: uuid.UUID, deployment_id: uuid.UUID) -> Path:
    return _integration_dir(integration_id) / str(deployment_id)


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_release(
    integration_id: uuid.UUID,
    deployment_id: uuid.UUID,
    files: list[tuple[str, str]],
    manifest: dict,
) -> Path:
    """Write the bundle and make it active. ``files`` is (relative path, content)."""
    dest = release_dir(integration_id, deployment_id)
    try:
        dest.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise ReleaseError(f"Release {deployment_id} already exists.") from exc
    entries = []
    for path, content in sorted(files):
        try:
            check_relative_path(path)
        except UnsafePath as exc:
            raise ReleaseError(f"Unsafe path in release: {exc}") from exc
        target = (dest / path).resolve()
        if not target.is_relative_to(dest):
            raise ReleaseError(f"Unsafe path in release: {path}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
        entries.append({"path": path, "sha256": sha256(content), "bytes": len(content.encode())})
    body = {**manifest, "deployment_id": str(deployment_id), "files": entries}
    (dest / MANIFEST).write_text(json.dumps(body, indent=2, sort_keys=True), encoding="utf-8")
    set_active(integration_id, deployment_id)
    return dest


def verify_release(integration_id: uuid.UUID, deployment_id: uuid.UUID) -> list[tuple[str, str]]:
    """Return the bundle's files after checking every hash against its manifest."""
    src = release_dir(integration_id, deployment_id)
    manifest_path = src / MANIFEST
    if not manifest_path.is_file():
        raise ReleaseError(f"Release {deployment_id} is missing from the registry.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = []
    for entry in manifest["files"]:
        check_relative_path(entry["path"])
        target = src / entry["path"]
        if not target.is_file():
            raise ReleaseError(f"Release {deployment_id} is missing {entry['path']}.")
        content = target.read_bytes().decode("utf-8")
        if sha256(content) != entry["sha256"]:
            raise ReleaseError(
                f"Release {deployment_id} was modified after publishing: {entry['path']} "
                "does not match its recorded hash."
            )
        files.append((entry["path"], content))
    listed = {e["path"] for e in manifest["files"]} | {MANIFEST}
    extra = [
        p.relative_to(src).as_posix()
        for p in src.rglob("*")
        if p.is_file() and p.relative_to(src).as_posix() not in listed
    ]
    if extra:
        raise ReleaseError(f"Release {deployment_id} contains unlisted files: {sorted(extra)[:5]}")
    return files


def set_active(integration_id: uuid.UUID, deployment_id: uuid.UUID) -> None:
    folder = _integration_dir(integration_id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / "ACTIVE.tmp"
    tmp.write_text(str(deployment_id), encoding="utf-8")
    os.replace(tmp, folder / "ACTIVE")


def active_release(integration_id: uuid.UUID) -> str | None:
    pointer = _integration_dir(integration_id) / "ACTIVE"
    return pointer.read_text(encoding="utf-8").strip() if pointer.is_file() else None
