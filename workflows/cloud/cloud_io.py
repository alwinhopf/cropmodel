"""Checksummed, atomic transfers used by the controller and cloud worker (stdlib only)."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
from pathlib import Path, PurePosixPath


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, indent=2, allow_nan=False), encoding="utf-8")
    os.replace(temp, path)


def workload_mode(directory):
    """Generic/smoke payloads predate scenario metadata; malformed metadata fails."""
    path = Path(directory) / "scenario_meta.json"
    if not path.exists():
        return "model"
    mode = json.loads(path.read_text(encoding="utf-8")).get("run_mode", "sequence")
    if mode not in {"sequence", "experiment", "tasks", "analysis"}:
        raise ValueError(f"Unsupported workload mode: {mode}")
    return mode


def export_results(source, destination, prefixes=None):
    """Snapshot only completed files; each open descriptor survives atomic replacement."""
    source, destination = Path(source), Path(destination)
    temp = destination.with_name(destination.name + ".tmp")
    inventory = {}
    with tarfile.open(temp, "w:gz", compresslevel=1) as archive:
        for path in sorted(source.rglob("*")):
            if not path.is_file() or path.is_symlink() or path.name.endswith(".tmp"):
                continue
            name = path.relative_to(source).as_posix()
            if prefixes is not None and not name.startswith(tuple(prefixes)):
                continue
            with path.open("rb") as stream:
                digest = hashlib.sha256()
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
                size = stream.tell()
                stream.seek(0)
                info = tarfile.TarInfo(name)
                info.size = size
                info.mode = 0o644
                archive.addfile(info, stream)
            inventory[name] = digest.hexdigest()
        data = json.dumps(inventory, sort_keys=True).encode()
        info = tarfile.TarInfo("transfer_manifest.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    os.replace(temp, destination)
    return len(inventory)


def import_results(archive_path, destination):
    """Verify the whole transfer before publishing files; reject links and path traversal."""
    import tempfile
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination) as scratch, tarfile.open(archive_path) as archive:
        inventory = json.load(archive.extractfile("transfer_manifest.json"))
        members = [m for m in archive.getmembers() if m.name != "transfer_manifest.json"]
        if len(members) != len(inventory) or {m.name for m in members} != set(inventory):
            raise ValueError("Transfer inventory mismatch")
        for member in members:
            parts = PurePosixPath(member.name)
            if (not member.isfile() or parts.is_absolute() or ".." in parts.parts
                    or "\\" in member.name or ":" in member.name):
                raise ValueError("Unsafe transfer member")
            target = Path(scratch).joinpath(*parts.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(member) as src, target.open("wb") as dst:
                import shutil
                shutil.copyfileobj(src, dst)
            if sha256_file(target) != inventory[member.name]:
                raise ValueError(f"Checksum mismatch: {member.name}")
        for name in inventory:
            source = Path(scratch).joinpath(*PurePosixPath(name).parts)
            target = destination.joinpath(*PurePosixPath(name).parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, target)
    return inventory


if __name__ == "__main__":
    import sys
    if sys.argv[1] == "export":
        export_results(sys.argv[2], sys.argv[3])
    elif sys.argv[1] == "import":
        import_results(sys.argv[2], sys.argv[3])
    else:
        raise SystemExit("Expected export or import")
