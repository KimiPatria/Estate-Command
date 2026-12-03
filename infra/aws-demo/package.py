"""Collect what the server needs into one folder: the app as it is on disk, the
server files and the non-secret settings.

    python infra/aws-demo/package.py <output-folder>

Left out: .env (keys and local database passwords), git history, build tools,
logs. The SQLite files are copied through SQLite's backup, so a running app does
not matter; signed-in sessions are dropped from the copy of access.db.
"""
import shutil
import sqlite3
import sys
import tarfile
import tempfile
from pathlib import Path

from dotenv import dotenv_values

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]

SKIP_DIRS = {".git", ".claude", ".github", ".pytest_cache", "__pycache__", "node_modules",
             "mlruns", "mlartifacts", "infra"}
SKIP_FILES = {"mlflow.db", "llm_calls.jsonl", "rag_calls.jsonl"}
SKIP_SUFFIXES = (".db-wal", ".db-shm", ".pyc", ".bak", ".dump", ".log")
# settings copied from .env; everything else (keys, passwords) stays behind
SETTINGS = ["LLM_PROVIDER", "BEDROCK_MODEL_ID", "BEDROCK_REASONING_MODEL_ID", "BEDROCK_ROUTING_MODEL_ID",
            "BEDROCK_KB_ID", "AWS_REGION", "DEFAULT_PROVIDER", "ROUTING_MODEL", "MAX_RESULT_ROWS",
            "STATEMENT_TIMEOUT_MS", "DB_SCHEMA", "CATALOG_TTL_SECONDS", "MAX_ROUTED_TABLES",
            "GLOSSARY_PATH", "FIRMS_MAP_KEY"]
SECRETS = ["AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_BEARER_TOKEN_BEDROCK", "GROQ_API_KEY"]


def skipped(rel: Path) -> bool:
    return (any(p in SKIP_DIRS for p in rel.parts[:-1]) or rel.name in SKIP_FILES
            or rel.name.startswith(".env") or rel.name.endswith(SKIP_SUFFIXES))


def is_sqlite(path: Path) -> bool:
    if path.suffix not in (".db", ".sqlite3"):
        return False
    with path.open("rb") as fh:
        return fh.read(16) == b"SQLite format 3\x00"


def sqlite_copy(src: Path, dst: Path) -> None:
    a, b = sqlite3.connect(src), sqlite3.connect(dst)
    try:
        a.backup(b)
        if src.name == "access.db":
            b.execute("DELETE FROM sessions")
        b.commit()
        b.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        a.close()
        b.close()


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    env = dotenv_values(PROJECT / ".env")
    secrets = [env[k] for k in SECRETS if env.get(k)]
    # whole connection strings, not bare passwords: a plain-word password matches ordinary text
    secrets += [v for k, v in env.items() if k.startswith("DATABASE_URL") and v]

    count, leaks = 0, []
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(out / "app.tar.gz", "w:gz") as tar:
        for path in sorted(PROJECT.rglob("*")):
            rel = path.relative_to(PROJECT)
            if any(p in SKIP_DIRS for p in rel.parts) or not path.is_file() or skipped(rel):
                continue
            source = path
            if is_sqlite(path):
                source = Path(tmp) / f"{count}.db"
                sqlite_copy(path, source)
            data = source.read_bytes()
            if any(s.encode() in data for s in secrets):
                leaks.append(str(rel))
                continue
            tar.add(source, arcname=rel.as_posix())
            count += 1

    lines = [f"{k}={env[k]}" for k in SETTINGS if env.get(k)]
    lines += ["ACCESS_COOKIE_SECURE=1", "TZ=Asia/Jakarta"]
    (out / "settings.env").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    for name in ("docker-compose.yml", "nginx.conf.template", "Dockerfile", "requirements.txt",
                 "setup-server.sh", "wait_for_db.py"):
        # the server is Linux: no Windows line endings
        (out / name).write_bytes((HERE / name).read_bytes().replace(b"\r\n", b"\n"))
    print(f"{count} files, app.tar.gz {(out / 'app.tar.gz').stat().st_size / 1e6:.0f} MB")
    if leaks:
        print("LEFT OUT because they contain a key or password from .env:", *leaks, sep="\n  ")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
