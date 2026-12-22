from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from super_cortex.namespace_migration import (
    NamespaceMigrationError,
    migrate,
    parse_mapping,
)


def _engine_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        create table documents(namespace text not null, id text not null, primary key(namespace, id));
        create table chunks(
            id text primary key, namespace text not null, doc_id text not null,
            foreign key(namespace, doc_id) references documents(namespace, id) on delete cascade
        );
        create virtual table chunks_fts using fts5(content, chunk_id unindexed, namespace unindexed);
        create table namespace_policies(namespace text primary key, preset text not null);
        insert into documents values ('xibalba','d1'), ('agent:xibalba','d2');
        insert into chunks values ('c1','xibalba','d1'), ('c2','agent:xibalba','d2');
        insert into chunks_fts values ('alpha','c1','xibalba'), ('beta','c2','agent:xibalba');
        insert into namespace_policies values ('xibalba','standard'), ('agent:xibalba','standard');
        """
    )
    conn.commit()
    conn.close()


def _provenance_db(path):
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        create table memories(id text primary key, namespace text not null);
        create table cortex_namespaces(namespace text primary key, seq integer not null default 0);
        insert into memories values ('m1','xibalba'), ('m2','xibalba'), ('m3','agent:xibalba');
        insert into cortex_namespaces values ('xibalba', 1), ('agent:xibalba', 2);
        """
    )
    conn.commit()
    conn.close()


def test_parse_mapping_rejects_bad_input():
    assert parse_mapping(["a=b", "c=d"]) == {"a": "b", "c": "d"}
    for bad in (["ab"], ["a="], ["=b"], ["a=a"], ["a=b", "a=c"]):
        with pytest.raises(NamespaceMigrationError):
            parse_mapping(bad)


def test_dry_run_counts_without_writing(tmp_path):
    db = tmp_path / "engine.db"
    _engine_db(db)

    report = migrate(db, {"xibalba": "agent:xibalba"})

    assert report["applied"] is False
    assert report["tables"]["documents"] == {"xibalba": 1}
    assert report["tables"]["chunks_fts"] == {"xibalba": 1}
    conn = sqlite3.connect(db)
    assert conn.execute("select count(*) from documents where namespace='xibalba'").fetchone()[0] == 1
    conn.close()


def test_apply_rewrites_every_table_and_keeps_foreign_keys(tmp_path):
    db = tmp_path / "engine.db"
    _engine_db(db)

    report = migrate(db, {"xibalba": "agent:xibalba"}, apply=True)

    assert report["applied"] is True
    assert report["backup"] and Path(report["backup"]).exists()
    conn = sqlite3.connect(db)
    assert conn.execute("select count(*) from documents where namespace='xibalba'").fetchone()[0] == 0
    assert conn.execute("select count(*) from chunks where namespace='agent:xibalba'").fetchone()[0] == 2
    fts = conn.execute("select namespace from chunks_fts order by content").fetchall()
    assert fts == [("agent:xibalba",), ("agent:xibalba",)]
    assert conn.execute("pragma foreign_key_check").fetchall() == []
    conn.close()


def test_namespace_keyed_tables_merge_and_keep_the_target_row(tmp_path):
    db = tmp_path / "engine.db"
    _engine_db(db)

    report = migrate(db, {"xibalba": "agent:xibalba"}, apply=True)

    conn = sqlite3.connect(db)
    rows = conn.execute("select namespace, preset from namespace_policies").fetchall()
    assert rows == [("agent:xibalba", "standard")]
    conn.close()
    assert any("namespace_policies:xibalba->agent:xibalba" in item for item in report["merged"])


def test_audit_locked_source_policy_is_never_merged_away(tmp_path):
    db = tmp_path / "engine.db"
    _engine_db(db)
    conn = sqlite3.connect(db)
    conn.execute("update namespace_policies set preset='audit' where namespace='xibalba'")
    conn.commit()
    conn.close()

    with pytest.raises(NamespaceMigrationError):
        migrate(db, {"xibalba": "agent:xibalba"}, apply=True)

    conn = sqlite3.connect(db)
    # The whole transaction rolled back: the source policy is still there.
    assert conn.execute("select count(*) from namespace_policies where namespace='xibalba'").fetchone()[0] == 1
    conn.close()


def test_metadata_scope_is_normalized_only_for_exact_spellings(tmp_path):
    db = tmp_path / "provenance.db"
    conn = sqlite3.connect(db)
    conn.executescript(
        """
        create table memories(id text primary key, namespace text not null, metadata_json text not null);
        insert into memories values
            ('m1','xibalba','{"scope":"xibalba"}'),
            ('m2','xibalba','{"scope":"shared"}'),
            ('m3','xibalba','{"scope":"agent-xibalba"}');
        """
    )
    conn.commit()
    conn.close()

    report = migrate(db, {"xibalba": "agent:xibalba", "agent-xibalba": "agent:xibalba"}, apply=True)

    conn = sqlite3.connect(db)
    scopes = sorted(row[0] for row in conn.execute("select json_extract(metadata_json, '$.scope') from memories"))
    conn.close()
    assert scopes == ["agent:xibalba", "agent:xibalba", "shared"]
    assert report["metadata_scope"] == {"xibalba": 1, "agent-xibalba": 1}


def test_provenance_memories_and_namespace_registry(tmp_path):
    db = tmp_path / "provenance.db"
    _provenance_db(db)

    report = migrate(db, {"xibalba": "agent:xibalba"}, apply=True)

    conn = sqlite3.connect(db)
    assert conn.execute("select namespace, count(*) from memories group by namespace").fetchall() == [("agent:xibalba", 3)]
    assert conn.execute("select namespace from cortex_namespaces").fetchall() == [("agent:xibalba",)]
    conn.close()
    assert report["merged"]
