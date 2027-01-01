"""Deterministic runtime-only release packager for AutoSage.

Uses an explicit allowlist of runtime code, configuration, Apache-2.0 replay demo,
launcher/start scripts, and required notices. Fails closed if any forbidden artifact
(SQLite DBs, raw datasets, GPS traces, research metadata, model weights, secrets,
or legacy sklearn/shap modules) would enter an archive.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
import time
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

COMMON_ALLOWLIST: tuple[str, ...] = (
    "src/__init__.py",
    "src/main.py",
    "src/ai/__init__.py",
    "src/ai/agent.py",
    "src/ai/belief_state.py",
    "src/ai/model_manager.py",
    "src/ai/tools.py",
    "src/ai/voice.py",
    "src/diagnostics/__init__.py",
    "src/diagnostics/rolling_detector.py",
    "src/diagnostics/rule_engine.py",
    "src/diagnostics/triage.py",
    "src/ingestion/__init__.py",
    "src/ingestion/adapter.py",
    "src/ingestion/can_source.py",
    "src/ingestion/obd_source.py",
    "src/ingestion/replay_source.py",
    "src/storage/__init__.py",
    "src/storage/db.py",
    "src/storage/rag_indexer.py",
    "src/storage/report.py",
    "src/ui/index.html",
    "src/ui/app.js",
    "src/ui/styles.css",
    "config/pid_thresholds.yaml",
    "config/profiles.yaml",
    "data/kb/dtc_starter.json",
    "data/kb/service_notes.txt",
    "data/runtime/replay_ved_apache2.csv",
    "requirements.txt",
    "LICENSE",
    "README.md",
    "KNOWN_LIMITATIONS.md",
    "UI_USER_GUIDE.md",
    "docs/DATASET_ATTRIBUTIONS.md",
    "docs/THIRD_PARTY_NOTICES.md",
    "docs/RELEASE_NOTES.md",
    "docs/V2_RELEASE_AUDIT.md",
)

WINDOWS_EXTRAS: tuple[str, ...] = (
    "Setup-AutoSage.cmd",
    "install.ps1",
    "launcher/AutoSageLauncher.cs",
)

LINUX_EXTRAS: tuple[str, ...] = (
    "install.sh",
    "start.sh",
)

EXECUTABLE_SCRIPTS: frozenset[str] = frozenset({"install.sh", "start.sh"})

FORBIDDEN_SUFFIXES: tuple[str, ...] = (
    ".db", ".db-wal", ".db-shm", ".gguf", ".onnx", ".bin", ".whl",
    ".joblib", ".log", ".pem", ".key", ".pyc", ".pyo",
)
FORBIDDEN_PREFIXES: tuple[str, ...] = (
    "data/raw/", "data/extracted/", "data/metadata/", "data/opel_peugeot/",
    "data/unverified/", "reports/", "benchmarks/", "database/", "models/",
    "tools/", "tests/", "scripts/", "autosage/", "vehicle gpt dataset/",
    "logs/", "backups/", ".git/", ".venv/",
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def assert_safe_relpath(rel: str) -> None:
    norm = rel.replace("\\", "/").lstrip("/")
    if ".." in norm.split("/"):
        raise ValueError(f"Path traversal rejected in package allowlist: {rel}")
    low = norm.lower()
    if any(low.startswith(p) for p in FORBIDDEN_PREFIXES):
        raise ValueError(f"Forbidden directory in package allowlist: {rel}")
    if any(low.endswith(s) for s in FORBIDDEN_SUFFIXES):
        raise ValueError(f"Forbidden file suffix in package allowlist: {rel}")
    if Path(norm).name.lower() in {".env", "real_replay_sample.csv", "sample_replay.csv"}:
        raise ValueError(f"Forbidden file in package allowlist: {rel}")


def collect_entries(platform: str, windows_exe: Path | None) -> list[tuple[str, bytes, int]]:
    rels = list(COMMON_ALLOWLIST)
    if platform == "windows":
        rels.extend(WINDOWS_EXTRAS)
    elif platform == "linux":
        rels.extend(LINUX_EXTRAS)
    else:
        raise ValueError(f"Unsupported platform '{platform}'. Expected 'windows' or 'linux'.")

    entries: list[tuple[str, bytes, int]] = []
    for rel in rels:
        assert_safe_relpath(rel)
        src = ROOT_DIR / rel
        if not src.is_file():
            raise FileNotFoundError(f"Required allowlisted file missing: {src}")
        mode = 0o755 if rel in EXECUTABLE_SCRIPTS else 0o644
        entries.append((rel, src.read_bytes(), mode))

    if platform == "windows":
        exe_path = windows_exe or (ROOT_DIR / "AutoSage.exe")
        if not exe_path.is_file():
            raise FileNotFoundError(f"Windows launcher binary missing: {exe_path}")
        entries.append(("AutoSage.exe", exe_path.read_bytes(), 0o755))

    return entries


def build_archive(version: str, platform: str, out_dir: Path, windows_exe: Path | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"AutoSage-{version}"
    entries = collect_entries(platform=platform, windows_exe=windows_exe)

    manifest = {
        "product": "AutoSage",
        "version": version,
        "platform": platform,
        "launcher_signing": "unsigned" if platform == "windows" else "not_applicable",
        "allowlist_packaging": True,
        "files": [
            {"path": rel, "bytes": len(data), "sha256": sha256_bytes(data)}
            for rel, data, _mode in entries
        ],
    }
    manifest_bytes = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
    entries.append(("PACKAGE_MANIFEST.json", manifest_bytes, 0o644))

    # Fixed timestamp for reproducibility
    fixed_mtime = 1798761600  # 2027-01-01T00:00:00Z
    if platform == "windows":
        archive_path = out_dir / f"{prefix}-Windows.zip"
        with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, data, _mode in sorted(entries, key=lambda e: e[0]):
                zi = zipfile.ZipInfo(f"{prefix}/{rel}", date_time=time.gmtime(fixed_mtime)[:6])
                zi.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zi, data)
    else:
        archive_path = out_dir / f"{prefix}-Linux.tar.gz"
        with tarfile.open(archive_path, "w:gz") as tf:
            for rel, data, mode in sorted(entries, key=lambda e: e[0]):
                ti = tarfile.TarInfo(name=f"{prefix}/{rel}")
                ti.size = len(data)
                ti.mode = mode
                ti.mtime = fixed_mtime
                tf.addfile(ti, fileobj=_bytes_io(data))

    verify_archive(archive_path)
    return archive_path


def _bytes_io(data: bytes):
    import io
    return io.BytesIO(data)


def verify_archive(archive_path: Path) -> None:
    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            names = zf.namelist()
    elif archive_path.name.endswith(".tar.gz"):
        with tarfile.open(archive_path, "r:gz") as tf:
            names = [m.name for m in tf.getmembers() if m.isfile()]
    else:
        raise ValueError(f"Unsupported archive format: {archive_path}")

    if not names:
        raise ValueError(f"Archive is empty: {archive_path}")
    for full_name in names:
        rel = full_name.split("/", 1)[1] if "/" in full_name else full_name
        assert_safe_relpath(rel)

    # Confirm Apache-2.0 replay demo contains zero GPS columns
    if archive_path.suffix == ".zip":
        with zipfile.ZipFile(archive_path, "r") as zf:
            replay_member = next(n for n in names if n.endswith("data/runtime/replay_ved_apache2.csv"))
            header = zf.read(replay_member).decode("utf-8").splitlines()[0].lower()
    else:
        with tarfile.open(archive_path, "r:gz") as tf:
            replay_member = next(n for n in names if n.endswith("data/runtime/replay_ved_apache2.csv"))
            extracted = tf.extractfile(replay_member)
            assert extracted is not None
            header = extracted.read().decode("utf-8").splitlines()[0].lower()
    for gps_tok in ("lat", "lon", "gps"):
        if gps_tok in header.split(","):
            raise ValueError(f"GPS column detected in packaged replay CSV header: {header}")


def write_checksums(out_dir: Path) -> Path:
    archives = sorted(
        p for p in out_dir.iterdir()
        if p.is_file() and (p.name.endswith(".zip") or p.name.endswith(".tar.gz"))
    )
    if not archives:
        raise FileNotFoundError(f"No release archives found in {out_dir}")
    sums_path = out_dir / "SHA256SUMS.txt"
    lines = [f"{sha256_file(p)}  {p.name}" for p in archives]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return sums_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build allowlisted AutoSage runtime release archives.")
    parser.add_argument("--version", required=True, help="Release tag/version, e.g. v2.0.0-rc.1")
    parser.add_argument("--platform", choices=["windows", "linux", "both"], default="both")
    parser.add_argument("--out-dir", default="dist")
    parser.add_argument("--windows-exe", default=None)
    parser.add_argument("--write-checksums", action="store_true")
    args = parser.parse_args()

    out_dir = Path(args.out_dir)
    win_exe = Path(args.windows_exe) if args.windows_exe else None
    built: list[Path] = []
    if args.platform in ("windows", "both"):
        built.append(build_archive(args.version, "windows", out_dir, windows_exe=win_exe))
    if args.platform in ("linux", "both"):
        built.append(build_archive(args.version, "linux", out_dir))
    for p in built:
        print(f"BUILT {p} ({p.stat().st_size} B) sha256={sha256_file(p)}")
    if args.write_checksums:
        sums = write_checksums(out_dir)
        print(f"CHECKSUMS {sums}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
