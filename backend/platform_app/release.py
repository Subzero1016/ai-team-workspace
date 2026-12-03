"""Content identifier computed once at process startup; independent of Git and runtime data."""

import hashlib
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def source_id(web=None):
    web = Path(web or ROOT / "web")
    entries = [
        (p.relative_to(ROOT).as_posix(), p)
        for pattern in (
            "backend/**/*.py",
            "backend/alembic.ini",
            "scripts/*.py",
            "scripts/*.sh",
            "scripts/*.mjs",
            "pyproject.toml",
            "uv.lock",
        )
        for p in ROOT.glob(pattern)
    ]
    if not entries or not (web / "package.json").is_file():
        return "unidentified"
    for folder in ("app", "components", "lib"):
        entries.extend(
            ("web/" + p.relative_to(web).as_posix(), p) for p in (web / folder).rglob("*") if p.is_file()
        )
    entries.extend(
        ("web/" + p.name, p)
        for p in web.iterdir()
        if p.is_file() and p.suffix in {".json", ".ts", ".mjs", ".cjs"} and p.name != "next-env.d.ts"
    )
    digest = hashlib.sha256()
    for name, path in sorted(entries):
        digest.update(name.encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:20]


if __name__ == "__main__":
    import sys

    print(source_id(sys.argv[1] if len(sys.argv) > 1 else None))
else:
    BUILD_ID = (
        source_id()
        if (ROOT / "web/package.json").exists()
        else os.getenv("PLATFORM_BUILD_ID", "unidentified")
    )
