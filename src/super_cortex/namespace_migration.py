"""One-time namespace normalization for the engine and provenance stores.

The same agent has been written under several spellings - `xibalba`,
`agent-xibalba` and the scope registry's `agent:xibalba` - so a UI that reads one
scope shows almost none of the agent's memories even though they exist. This
rewrites the `namespace` column in every table that has one, in a single
transaction per database, after a SQLite backup. Dry run by default.

Tables whose primary key *is* the namespace (`namespace_policies`,
`cortex_namespaces`) cannot be a plain UPDATE when both spellings already have a
row; they are merged explicitly: the target row is kept and the source row is
dropped, refusing if the source is an `audit` retention lock.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Iterable, Mapping

DEFAULT_DB_PATHS = {
    "engine": Path.home() / ".super-cortex" / "engine.db",
    "provenance": Path.home() / ".super-cortex" / "provenance.db",
}

# Tables keyed by namespace alone: merged, not updated blind.
NAMESPACE_KEYED = ("namespace_policies", "cortex_namespaces")


class NamespaceMigrationError(RuntimeError):
    """The migration cannot proceed safely."""


def parse_mapping(values: Iterable[str]) -> dict[str, str]:
    """`["old=new", ...]` -> ordered dict, rejecting empty sides and duplicates."""
    mapping: dict[str, str] = {}
    for value in values:
        old, sep, new = value.partition("=")
        old, new = old.strip(), new.strip()
        if not sep or not old or not new:
            raise NamespaceMigrationError(f"--map needs OLD=NEW, got {value!r}")
        if old == new:
            raise NamespaceMigrationError(f"--map {value!r} maps a namespace to itself")
        if old in mapping:
            raise NamespaceMigrationError(f"--map repeats the source {old!r}")
        mapping[old] = new
    if not mapping:
        raise NamespaceMigrationError("at least one --map OLD=NEW is required")
    return mapping


def _tables_with_metadata(conn: sqlite3.Connection) -> list[str]:
    tables = [
        row[0]
        for row in conn.execute("select name from sqlite_master where type='table' order by name")
    ]
    return [
        table
        for table in tables
        if "metadata_json" in [row[1] for row in conn.execute(f'pragma table_info("{table}")')]
    ]


def _tables_with_namespace(conn: sqlite3.Connection) -> list[str]:
    tables = [
        row[0]
        for row in conn.execute("select name from sqlite_master where type='table' order by name")
    ]
    found = []
    for table in tables:
        columns = [row[1] for row in conn.execute(f'pragma table_info("{table}")')]
        if "namespace" in columns:
            found.append(table)
    return found


def _counts(conn: sqlite3.Connection, mapping: Mapping[str, str]) -> dict[str, dict[str, int]]:
    report: dict[str, dict[str, int]] = {}
    for table in _tables_with_namespace(conn):
        per_table = {}
        for old in mapping:
            n = conn.execute(f'select count(*) from "{table}" where namespace = ?', (old,)).fetchone()[0]
            if n:
                per_table[old] = n
        if per_table:
            report[table] = per_table
    return report


def _metadata_scope_counts(conn: sqlite3.Connection, mapping: Mapping[str, str]) -> dict[str, int]:
    """Rows whose metadata scope is exactly a mapped spelling.

    Only exact spellings are counted: `shared` is a deliberate visibility
    choice, not a misspelling of an agent scope, and is never rewritten.
    """
    counts: dict[str, int] = {}
    for table in _tables_with_metadata(conn):
        for old in mapping:
            n = conn.execute(
                f'select count(*) from "{table}" where json_valid(metadata_json) '
                'and json_extract(metadata_json, "$.scope") = ?',
                (old,),
            ).fetchone()[0]
            if n:
                counts[old] = counts.get(old, 0) + n
    return counts


def _backup(conn: sqlite3.Connection, db_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    destination = backup_dir / f"{db_path.name}.{stamp}.bak"
    target = sqlite3.connect(destination)
    try:
        conn.backup(target)
    finally:
        target.close()
    destination.chmod(0o600)
    return destination


def migrate(
    db_path: str | Path,
    mapping: Mapping[str, str],
    *,
    apply: bool = False,
    backup_dir: str | Path | None = None,
) -> dict:
    """Count (dry run) or rewrite (apply) `mapping` in one database.

    Returns a report shaped ``{"db": str, "applied": bool, "backup": str|None,
    "tables": {table: {old: rows}}, "merged": [...]}``.
    """
    db_path = Path(db_path).expanduser()
    if not db_path.exists():
        raise NamespaceMigrationError(f"database not found: {db_path}")
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("pragma foreign_keys = on")
        report = {
            "db": str(db_path),
            "applied": bool(apply),
            "backup": None,
            "tables": _counts(conn, mapping),
            "metadata_scope": _metadata_scope_counts(conn, mapping),
            "merged": [],
        }
        if not apply:
            return report

        backup = _backup(conn, db_path, Path(backup_dir) if backup_dir else db_path.parent / "backups")
        report["backup"] = str(backup)

        tables = _tables_with_namespace(conn)
        # Deferred checks: children and parents are rewritten inside one
        # transaction, so an immediate FK check would fail halfway through.
        conn.execute("pragma defer_foreign_keys = on")
        with conn:
            for old, new in mapping.items():
                for table in tables:
                    if table in NAMESPACE_KEYED:
                        continue
                    conn.execute(
                        f'update "{table}" set namespace = ? where namespace = ?', (new, old)
                    )
                for table in _tables_with_metadata(conn):
                    conn.execute(
                        f'update "{table}" set metadata_json = json_set(metadata_json, "$.scope", ?) '
                        'where json_valid(metadata_json) and json_extract(metadata_json, "$.scope") = ?',
                        (new, old),
                    )
                for table in NAMESPACE_KEYED:
                    if table not in tables:
                        continue
                    source = conn.execute(
                        f'select * from "{table}" where namespace = ?', (old,)
                    ).fetchone()
                    if source is None:
                        continue
                    target = conn.execute(
                        f'select * from "{table}" where namespace = ?', (new,)
                    ).fetchone()
                    if target is None:
                        conn.execute(
                            f'update "{table}" set namespace = ? where namespace = ?', (new, old)
                        )
                        continue
                    # Both spellings exist. A namespace locked to audit retention
                    # must not be silently dropped.
                    if table == "namespace_policies" and source[1] == "audit" and target[1] != "audit":
                        raise NamespaceMigrationError(
                            f"{old!r} is an audit-locked retention policy; refusing to merge it away"
                        )
                    conn.execute(f'delete from "{table}" where namespace = ?', (old,))
                    report["merged"].append(f"{table}:{old}->{new} (kept target row)")
        return report
    finally:
        conn.close()
