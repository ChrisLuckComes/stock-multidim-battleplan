# -*- coding: utf-8 -*-
"""资料库 skill 5.13.x (v2) 脚本适配回归测试（v1 兼容不破）。"""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import library_pos as LP


def test_loads_parses_tagged_json_and_fail_closed():
    assert LP._loads('KS_DB_QUERY_OK\t{"status":"done","results":[{"标的":"X"}]}') == {
        "status": "done", "results": [{"标的": "X"}]}
    assert LP._loads('{"results":[]}') == {"results": []}
    with pytest.raises(SystemExit, match="资料库报错"):
        LP._loads('KS_DB_EDIT_ERR\t{"error":"bad field"}')
    with pytest.raises(SystemExit, match="写入未核验"):
        LP._loads('KS_DB_EDIT_UNVERIFIED\t{"status":"unverified","failed_update_indices":[0]}')
    with pytest.raises(SystemExit, match="不是 JSON"):
        LP._loads("not json")


def test_v2_query_schema_write_delete(monkeypatch):
    calls = []

    def fake_run(script, args, token, stdin_content=None):
        calls.append((script, args, token, stdin_content))
        if script == "db_query.py" and "--ask" in args:
            ask = args[args.index("--ask") + 1]
            if ask == "records":
                return 'KS_DB_QUERY_OK\t{"results":[{"record_id":"r1","标的":"588710 X"}],"truncated":false}'
            return 'KS_DB_QUERY_OK\t{"properties":[{"name":"状态","type":"select"}]}'
        if script == "db_edit.py":
            return 'KS_DB_EDIT_OK\t{"status":"done","verified_count":1}'
        if script == "db_delete.py":
            return 'KS_DB_DELETE_OK\t{"status":"done"}'
        raise AssertionError(script)

    monkeypatch.setattr(LP, "LIB_API", "v2")
    monkeypatch.setattr(LP, "_run", fake_run)
    monkeypatch.setattr(LP, "LIBRARY_SKILL_DIR", "/fake/v2")

    recs = LP.query_all("unused-token", LP.CN_DB_ID)
    assert recs == [{"record_id": "r1", "标的": "588710 X"}]
    assert calls[-1][1] == ["--target", LP.CN_DB_ID, "--target-kind", "id",
                            "--ask", "records", "--limit", "2000"]
    assert calls[-1][2] == "unused-token"      # token 不进 stdin

    assert LP.fetch_schema(None, LP.CN_DB_ID) == {"状态": "select"}
    assert calls[-1][1] == ["--target", LP.CN_DB_ID, "--target-kind", "id", "--ask", "schema"]

    LP.do_write("ignored", None, LP.CN_DB_ID,
                [{"record_id": "r1", "properties": {"状态": {"select": "持仓"}}}], False)
    s, a, tok, body = calls[-1]
    assert s == "db_edit.py" and a[:3] == ["--database-id", LP.CN_DB_ID, "--op"]
    assert json.loads(body) == {"records": [
        {"record_id": "r1", "properties": {"状态": {"select": "持仓"}}}]}

    LP.do_delete(None, LP.CN_DB_ID, ["r1"], False)
    s, a, tok, body = calls[-1]
    assert s == "db_delete.py" and "--user-confirmed" in a
    assert json.loads(a[a.index("--record-ids") + 1]) == ["r1"]


def test_v2_truncated_is_fail_closed(monkeypatch):
    monkeypatch.setattr(LP, "LIB_API", "v2")
    monkeypatch.setattr(LP, "_run", lambda *a, **k:
                        'KS_DB_QUERY_OK\t{"results":[],"truncated":true}')
    with pytest.raises(SystemExit, match="拒绝静默截断"):
        LP.query_all(None, LP.CN_DB_ID)


def test_v1_legacy_paths_preserved(monkeypatch):
    calls = []

    def fake_run(script, args, token, stdin_content=None):
        calls.append((script, args, token, stdin_content))
        if script == "query_database_record.py":
            return '{"results":[{"record_id":"r1"}],"has_more":false}'
        if script == "get_database_schema.py":
            return '{"properties":[{"name":"状态","type":"select"}]}'
        if script == "batch_update_database_records.py":
            return '{"success":true}'
        return '{"ok":true}'

    monkeypatch.setattr(LP, "LIB_API", "v1")
    monkeypatch.setattr(LP, "_run", fake_run)
    assert LP.query_all("tk", LP.CN_DB_ID) == [{"record_id": "r1"}]
    assert "--token-stdin" in calls[-1][1]
    assert calls[-1][2] == "tk"
    assert LP.fetch_schema("tk", LP.CN_DB_ID) == {"状态": "select"}
    LP.do_write("batch_update_database_records.py", "tk", LP.CN_DB_ID,
                [{"record_id": "r1", "properties": {}}], False)
    assert calls[-1][0] == "batch_update_database_records.py"
    assert "--records" in calls[-1][1]


def test_find_dir_scans_version_subdirs(tmp_path, monkeypatch):
    v2 = tmp_path / "5.13.2-wb.abc"
    (v2 / "database").mkdir(parents=True)
    (v2 / "database" / "db_query.py").write_text("", encoding="utf-8")
    v1 = tmp_path / "5.12.3-wb.old"
    (v1 / "database").mkdir(parents=True)
    (v1 / "database" / "query_database_record.py").write_text("", encoding="utf-8")
    assert LP._api_of(str(v2)) == "v2"
    assert LP._api_of(str(v1)) == "v1"
    monkeypatch.setenv("LIBRARY_SKILL_DIR", str(v2))
    assert LP._find_library_skill_dir() == str(v2)
