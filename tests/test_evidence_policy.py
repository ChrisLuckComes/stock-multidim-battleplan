# -*- coding: utf-8 -*-
"""gates/evidence_policy.py 回归：证据等级 + 时效（DS-17 代码化）。

纯离线，不触网。
"""
import datetime
import json
import os
import subprocess
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)

from gates import evidence_policy as E  # noqa: E402


# ---- 等级 ---------------------------------------------------------------------
def test_grade_of_canonical_keys():
    assert E.grade_of("irm") == 1
    assert E.grade_of("e_interaction") == 1
    assert E.grade_of("annual_report") == 1
    assert E.grade_of("survey") == 2
    assert E.grade_of("research") == 3
    assert E.grade_of("blog") == 4


def test_grade_of_chinese_keywords():
    assert E.grade_of("互动易 2026-12-01") == 1
    assert E.grade_of("e互动 2026-12-01") == 1
    assert E.grade_of("2024 年报") == 1
    assert E.grade_of("机构调研 2025-03") == 2
    assert E.grade_of("券商研报 2026-12-10") == 3
    assert E.grade_of("东财财富号梳理") == 4


def test_grade_of_unknown_fail_closed():
    # 未识别来源 ⇒ 4（保守），绝不静默当实锤
    assert E.grade_of("") == 4
    assert E.grade_of("某个没见过的来源") == 4
    assert E.grade_of(None) == 4


def test_tier_max_by_grade():
    assert E.TIER_MAX[1] == "S/A"
    assert E.TIER_MAX[4] == "D"


# ---- 时效 ---------------------------------------------------------------------
def test_age_days():
    assert E.age_days("2026-12-01", "2026-12-21") == 20
    assert E.age_days("2026-12-21", "2026-12-21") == 0
    assert E.age_days("", "2026-12-21") is None
    assert E.age_days("2026/12/01", "2026-12-21") is None
    assert E.age_days("2026-12-21", datetime.date(2026, 12, 21)) == 0


def test_max_age_constant_is_locked():
    # 口径写死 90 天；改这里必须同时改 AGENTS.md §1d-4
    assert E.MAX_AGE_DAYS == 90


def test_check_one_fresh_official_ok():
    r = E.check_one({"sym": "688103 国力电子", "claim": "批量导入新凯来",
                     "source": "e互动 2026-12-01", "source_type": "e互动",
                     "date": "2026-12-01"}, today="2026-12-21")
    assert r["grade"] == 1 and r["stale"] is False and r["age_days"] == 20
    assert r["max_tier"] == "S/A"


def test_check_one_old_is_stale():
    # 2025-04-01 的证据在 2026-12-21 已 629 天 ⇒ 必须标待复核
    r = E.check_one({"sym": "603690 至纯科技", "source": "互动易 2025-04-01",
                     "source_type": "互动易", "date": "2025-04-01"}, today="2026-12-21")
    assert r["stale"] is True and r["need_recheck"] is True
    assert any("待复核" in x for x in r["reasons"])


def test_check_one_missing_date_fail_closed():
    r = E.check_one({"sym": "X", "source_type": "irm"}, today="2026-12-21")
    assert r["stale"] is True and r["age_days"] is None
    assert any("fail-closed" in x for x in r["reasons"])


def test_check_one_future_date_suspicious():
    r = E.check_one({"sym": "X", "source_type": "irm", "date": "2026-12-25"},
                    today="2026-12-21")
    assert r["stale"] is True
    assert any("晚于今天" in x for x in r["reasons"])


def test_weak_source_cannot_be_s_tier():
    r = E.check_one({"sym": "605588 冠石科技", "source_type": "blog",
                     "date": "2026-12-18"}, today="2026-12-21")
    assert r["grade"] == 4 and r["max_tier"] == "D" and r["stale"] is False
    assert any("不得当 S/A 实锤" in x for x in r["reasons"])


# ---- 批量 / CLI ---------------------------------------------------------------
def test_check_table_counts():
    rows = [
        {"sym": "A", "source_type": "e互动", "date": "2026-12-01"},
        {"sym": "B", "source_type": "e互动", "date": "2025-04-01"},
        {"sym": "C", "source_type": "blog", "date": "2026-12-18"},
    ]
    res = E.check_table(rows, today="2026-12-21")
    assert res["n"] == 3 and res["stale"] == 1 and res["weak"] == 1
    assert res["ok"] is False


def test_self_test_cli_exit_code():
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "gates", "evidence_policy.py"),
                        "--self-test", "--today", "2026-12-21"],
                       capture_output=True, text=True, env=env, timeout=60)
    # 内置样例含过期一条（2025-04-01）⇒ 退出码 2
    assert p.returncode == 2
    assert "STALE" in p.stdout and "待复核" in p.stdout


def test_cli_file_mode(tmp_path):
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    f = tmp_path / "evidence.json"
    f.write_text(json.dumps([
        {"sym": "688103", "claim": "批量导入", "source": "e互动", "source_type": "e互动",
         "date": "2026-12-01"}], ensure_ascii=False), encoding="utf-8")
    p = subprocess.run([sys.executable, os.path.join(ROOT, "gates", "evidence_policy.py"),
                        "--file", str(f), "--today", "2026-12-21"],
                       capture_output=True, text=True, env=env, timeout=60)
    assert p.returncode == 0
    assert "OK" in p.stdout
