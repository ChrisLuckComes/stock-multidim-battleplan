#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""资料库「股池配置」读写 —— 让 AI 直接改资料库（持仓真相源）。

方向与 sync_pos_from_library.py 相反：
  - sync_pos_from_library.py ：资料库 → 本地池（只读）
  - library_pos.py           ：命令行 → 资料库（写；本文件）

底层调资料库 skill 的现成脚本（不重复造轮子）：
  v2（5.13.x 起，自动探测优先）：
    database/db_query.py                     # --ask schema / records（读记录拿 record_id）
    database/db_edit.py                      # --op set-records（增量改 + 新增，回读核验）
    database/db_delete.py                    # --op delete-records（二段式删除）
  v1（旧版兼容，脚本仍在时）:
    database/query_database_record.py          # 读记录（拿 record_id）
    database/get_database_schema.py            # 读表结构
    database/batch_update_database_records.py  # 增量改记录字段
    database/batch_add_database_records.py     # 新增记录
    database/batch_delete_database_records.py  # 删除记录

## 用法

    # 1) 列出全部（record_id / 标的 / 状态 / 持仓数量 / 成本 / 止损价）
    python library_pos.py list --market cn

    # 2) 定位某票（拿到 record_id）
    python library_pos.py find --market cn --code 688758

    # 3) 改字段（可多个 --set；键=字段名，值按列类型自动包 oneof）
    python library_pos.py set --market cn --code 688758 --set 状态=空仓观察 --set 持仓数量=0

    # 4) 追加「操作记录」列（自动接在原文之后；两表同名）
    python library_pos.py note --market cn --code 688758 --text "2026-09-23 32.23 回补 400 股"
    python library_pos.py note --market us --code MRVL   --text "2026-09-22 买入 6股@261.18"

    # 5) 新增一行
    python library_pos.py add --market cn --code 002001 --name 新和成 \\
        --set 状态=持仓 --set 持仓数量=100 --set 成本=20 --set 止损价=19.5

## 公共开关

    --market cn|us   # 目标表（cn=eLKj7AvdWJyFmHYP6bCmku / us=5ezNsvqYiC8iFY89HaFzHc）
    --token-stdin    # client 模式必带：从 stdin 首行读资料库 token（不落盘）
    --dry-run        # 只打印将提交的 payload，不落库

## 鉴权（client 模式）
先经 ToolSearch + DeferExecuteTool 调 connect_open_platform(skill_id="library") 换票，再：
    printf '%s' "<token>" | python library_pos.py list --market cn --token-stdin
sandbox 模式免 token，去掉 --token-stdin 即可。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# 资料库 database 节点 ID（「A股股池」/「美股股池」下的「股池配置」）
CN_DB_ID = "eLKj7AvdWJyFmHYP6bCmku"
US_DB_ID = "5ezNsvqYiC8iFY89HaFzHc"

# 资料库 skill 的脚本目录；可用环境变量覆盖。
# 2026-11-06 修：原默认值写死 `D:\workbuddy\resources\...`（该目录已不存在），
# 导致每次读持仓都 SystemExit ⇒ 自动化持仓档被迫退回手填兜底值。
# 改为**自动探测**：环境变量 > WorkBuddy 安装目录 > 用户 cache 目录，逐个校验真实脚本存在。
# 2026-12-28 修：skill 升级 5.13.x，四个场景脚本改名 db_query/db_edit/db_delete/db_create，
#   鉴权改为 proxy 注入、不再收 --token-stdin，输出带 `KS_DB_*\t{JSON}` 标签。
#   探测两代脚本，v2 优先、v1 保留兼容，不再因升级而真源读取断链。
_LIB_PROBE_V2 = os.path.join("database", "db_query.py")
_LIB_PROBE_V1 = os.path.join("database", "query_database_record.py")


def _api_of(d: str) -> str:
    if d:
        if os.path.exists(os.path.join(d, _LIB_PROBE_V2)):
            return "v2"
        if os.path.exists(os.path.join(d, _LIB_PROBE_V1)):
            return "v1"
    return ""


def _find_library_skill_dir() -> str:
    env = os.environ.get("LIBRARY_SKILL_DIR")
    if env and _api_of(env):
        return env
    homes = [p for p in (
        os.environ.get("LOCALAPPDATA"),
        os.environ.get("APPDATA"),
        os.path.expanduser("~"),
        os.environ.get("ProgramFiles"),
        os.environ.get("ProgramFiles(x86)"),
    ) if p]
    cands: list[str] = []
    for h in homes:
        for app in ("Programs/WorkBuddy", "WorkBuddy"):
            base = os.path.join(h, app, "resources", "app.asar.unpacked",
                                "resources", "plugins", "workbuddy-builtin")
            cands.append(os.path.join(base, "skills", "library"))
            cands.append(os.path.join(base, "skill-library"))
    for h in homes:
        cache = os.path.join(h, ".workbuddy", "plugins", "cache", "workbuddy-builtin")
        cands.append(os.path.join(cache, "skills", "library"))
        cands.append(os.path.join(cache, "skill-library"))
    # cache 下是带版本号的目录（skill-library/5.13.2-wb.../database/...），
    # 展开一层并按名称倒序取最新；高版本优先。
    expanded: list[str] = []
    for c in cands:
        expanded.append(c)
        if os.path.isdir(c):
            try:
                subs = sorted((os.path.join(c, s) for s in os.listdir(c)
                               if os.path.isdir(os.path.join(c, s))), reverse=True)
                expanded.extend(subs)
            except OSError:
                pass
    for c in expanded:
        if _api_of(c) == "v2":
            return c
    for c in expanded:
        if _api_of(c) == "v1":
            return c
    # 探测失败时返回环境变量或首个候选，由 _run 报出完整路径便于人工定位
    return env or (cands[0] if cands else "")


LIBRARY_SKILL_DIR = _find_library_skill_dir()
LIB_API = _api_of(LIBRARY_SKILL_DIR)

# 两表字段类型（用于把 --set 的裸值包成 PropertyValue oneof）
FIELD_TYPE = {
    "标的": "text",
    "类别": "select",
    "持仓数量": "number",
    "成本": "currency",
    "止损价": "currency",
    "止损执行": "select",
    "状态": "select",
    "已知雷/备注": "text",
    "快照日": "text",
    "快照收盘": "text",
    "板块主题": "text",
    "报告": "url",
    "操作记录": "text",
    # 2026-09-24 新增列（A股表 field_id=J9Pi1P6n）：存 battle_analyze 出的可执行作战计划
    # （买点/止损/仓位/目标/雷/纪律）。美股表暂无此列，写前会被 check_fields 拦。
    "作战计划": "text",
}

DB_OF = {"cn": CN_DB_ID, "us": US_DB_ID}

# 备注/留痕列：两表统一叫「操作记录」。
# 历史坑：美股表原本**缺这一列**（建表时还没操作过美股），
# 于是 note 打到美股表被资料库拒 `invalid fields (not found in schema): [操作记录]`。
# 2026-09-22 已给美股表补上该列（field_id=aypwfr6W）⇒ 两表同名，无需按市场分叉。
# ★ 真正的防线是写路径的 schema 校验（见 check_fields），别再靠硬编码列名猜。
NOTE_FIELD = "操作记录"


def _lib_script(name: str) -> str:
    return os.path.join(LIBRARY_SKILL_DIR, "database", name)


def _run(script_name: str, args: list[str], token: str | None,
         stdin_content: str | None = None) -> str:
    script = _lib_script(script_name)
    if not os.path.exists(script):
        raise SystemExit(
            "找不到资料库脚本：%s\n"
            "（用 LIBRARY_SKILL_DIR 环境变量指到 library skill 根目录）" % script
        )
    env = dict(os.environ)
    env.setdefault("CODEBUDDY_SKILL_DIR", LIBRARY_SKILL_DIR)
    # stdin 内容优先级：显式传入的 body > token（v1 的 query/set 吃 --token-stdin；
    # v2 鉴权由 proxy 注入，脚本不接受 --token-stdin，故 token 不进 stdin）
    inp = stdin_content if stdin_content is not None else (
        token if (token is not None and LIB_API == "v1") else None)
    p = subprocess.run(
        [sys.executable, script, *args],
        input=inp,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    out = (p.stdout or "").strip()
    if not out:
        raise SystemExit("资料库返回为空：%s" % ((p.stderr or "")[:400]))
    return out


def _loads(out: str) -> dict:
    # v2 输出形如 `KS_DB_QUERY_OK\t{...}`；v1 输出纯 JSON。
    line = next((ln for ln in out.splitlines()
                 if "\t" in ln and ln.split("\t", 1)[1].lstrip().startswith("{")), out)
    if "\t" in line:
        line = line.split("\t", 1)[1]
    try:
        payload = json.loads(line)
    except json.JSONDecodeError:
        raise SystemExit("资料库返回不是 JSON：%s" % out[:400])
    if isinstance(payload, dict):
        if payload.get("error"):
            raise SystemExit("资料库报错：%s" % payload["error"])
        # v2 的写入回读核验失败不得当作成功
        if payload.get("status") in ("unverified", "needs_choice", "person_not_found"):
            raise SystemExit("资料库写入未核验：%s" % json.dumps(payload, ensure_ascii=False)[:400])
    return payload


def query_all(token: str | None, db_id: str) -> list[dict]:
    """拉全表记录（v2 自动翻页；v1 游标翻页）。"""
    if LIB_API == "v2":
        payload = _loads(_run("db_query.py",
                              ["--target", db_id, "--target-kind", "id",
                               "--ask", "records", "--limit", "2000"], token))
        if payload.get("truncated"):
            raise SystemExit("资料库记录超过 2000 条，拒绝静默截断；请分页拉取")
        return payload.get("results") or []
    results: list[dict] = []
    cursor = None
    while True:
        args = ["--token-stdin", "--database-id", db_id, "--page-size", "200"]
        # 注：v1 脚本要求 --token-stdin 开关；sandbox 模式该开关无害。
        if cursor:
            args += ["--start-cursor", cursor]
        payload = _loads(_run("query_database_record.py", args, token))
        results.extend(payload.get("results") or [])
        if payload.get("has_more") and payload.get("next_cursor"):
            cursor = payload["next_cursor"]
        else:
            break
    return results


def fetch_schema(token: str | None, db_id: str) -> dict:
    """拉表 schema → {列名: 列类型}，用于★校验字段名在该表真实存在。

    ⚠️ 为什么不能只靠 FIELD_TYPE：那张表是**两表字段的并集**，
    所以「操作记录」会被判为"已知字段"却在落库时被资料库拒
    （实测 2026-09-22：`invalid fields (not found in schema): [操作记录]`）。
    ⇒ 写路径必须先过 schema 校验，**--dry-run 也要拦**（预览通过 ≠ 能写）。
    """
    if LIB_API == "v2":
        payload = _loads(_run("db_query.py",
                              ["--target", db_id, "--target-kind", "id",
                               "--ask", "schema"], token))
    else:
        payload = _loads(_run("get_database_schema.py",
                              ["--token-stdin", "--database-id", db_id], token))
    return {p.get("name"): p.get("type") for p in (payload.get("properties") or [])}


def check_fields(cols: dict, names) -> None:
    bad = [n for n in names if n not in cols]
    if bad:
        raise SystemExit(
            "字段不存在于该表：%s\n  该表可用列：%s"
            % ("、".join(bad), "、".join(cols))
        )


def _num(v):
    f = float(v)
    return int(f) if f == int(f) else f


def wrap(field: str, raw: str):
    t = FIELD_TYPE.get(field)
    if t is None:
        raise SystemExit("未知字段：%s（可用：%s）" % (field, "、".join(FIELD_TYPE)))
    if t == "number":
        return {"number": _num(raw)}
    if t == "currency":
        return {"currency": _num(raw)}
    if t == "select":
        return {"select": raw}
    if t == "url":
        if "|" in raw:
            txt, link = raw.split("|", 1)
        else:
            txt = link = raw
        return {"url": {"text": txt.strip(), "link": link.strip()}}
    return {"text": raw}


def parse_sets(pairs: list[str] | None) -> dict:
    props = {}
    for item in pairs or []:
        if "=" not in item:
            raise SystemExit("--set 需为 字段=值，收到：%s" % item)
        k, v = item.split("=", 1)
        props[k.strip()] = wrap(k.strip(), v.strip())
    return props


def resolve(records: list[dict], code: str | None, name: str | None) -> dict:
    cand = records
    if code:
        code = code.strip()
        cand = [r for r in cand if code in (r.get("标的") or "")]
    if not cand and name:
        cand = [r for r in records if name in (r.get("标的") or "")]
    if not cand:
        raise SystemExit("没找到匹配记录（code=%s name=%s）" % (code, name))
    if len(cand) > 1:
        lines = ["  匹配到多条，请用更精确的代码消歧："]
        for r in cand:
            lines.append("    %s  [%s]" % (r.get("标的"), r.get("record_id")))
        raise SystemExit("\n".join(lines))
    return cand[0]


def fmt_table(records: list[dict]) -> str:
    rows = ["  %-22s %-8s %6s %9s %9s  %s" % ("标的", "状态", "持仓数量", "成本", "止损价", "record_id")]
    for r in records:
        rows.append("  %-22s %-8s %6s %9s %9s  %s" % (
            (r.get("标的") or "")[:22],
            r.get("状态") or "",
            r.get("持仓数量") if r.get("持仓数量") is not None else "",
            r.get("成本") if r.get("成本") is not None else "",
            r.get("止损价") if r.get("止损价") is not None else "",
            r.get("record_id") or "",
        ))
    return "\n".join(rows)


def do_write(script: str, token, db_id, records: list[dict], dry_run: bool) -> None:
    body = json.dumps(records, ensure_ascii=False)
    if dry_run:
        print("（--dry-run 未落库）将提交到 %s：" % db_id)
        print(json.dumps(records, ensure_ascii=False, indent=2))
        return
    if LIB_API == "v2":
        # db_edit.py set-records 支持增量更新（带 record_id）与新增（无 record_id），
        # 写后逐条回读核验；unverified 由 _loads 拦截。
        payload = json.dumps({"records": records}, ensure_ascii=False)
        out = _run("db_edit.py", ["--database-id", db_id, "--op", "set-records", "--stdin"],
                   token, stdin_content=payload)
        _loads(out)
        print(out.splitlines()[0])
        return
    out = _run(script, ["--token-stdin", "--database-id", db_id, "--records", body], token)
    print(out)


def do_delete(token, db_id, record_ids: list[str], dry_run: bool) -> None:
    body = json.dumps({"database_id": db_id, "record_ids": record_ids}, ensure_ascii=False)
    if dry_run:
        print("（--dry-run 未落库）将删除 record_ids：", record_ids)
        return
    if LIB_API == "v2":
        # db_delete.py 二段式；--user-confirmed 由用户显式 delete 命令给出
        out = _run("db_delete.py", ["--database-id", db_id, "--op", "delete-records",
                                    "--record-ids", json.dumps(record_ids, ensure_ascii=False),
                                    "--user-confirmed"], token)
        _loads(out)
        print(out.splitlines()[0])
        return
    # v1: batch_delete_database_records.py 走 --stdin 读 JSON body；鉴权由 proxy 注入
    out = _run("batch_delete_database_records.py", ["--stdin"], token, stdin_content=body)
    print(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="资料库「股池配置」读写")
    ap.add_argument("cmd", choices=["list", "find", "set", "note", "add", "delete"])
    ap.add_argument("--market", choices=["cn", "us"], default="cn")
    ap.add_argument("--code")
    ap.add_argument("--name")
    ap.add_argument("--record-id", dest="record_id",
                    help="delete 专用：按 record_id 精确删除（代码消歧失败时用）")
    ap.add_argument("--set", dest="sets", action="append", help="字段=值，可重复")
    ap.add_argument("--text", help="note 用的文本")
    ap.add_argument("--token-stdin", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    db_id = DB_OF[args.market]
    token = None
    if args.token_stdin:
        token = (sys.stdin.readline() or "").strip()
        if not token:
            raise SystemExit("--token-stdin 需要 stdin 首行给 token")

    if args.cmd == "list":
        recs = query_all(token, db_id)
        print("=== 股池配置（%s）共 %d 条 ===" % ("A股" if args.market == "cn" else "美股", len(recs)))
        print(fmt_table(recs))
        return 0

    if args.cmd == "find":
        rec = resolve(query_all(token, db_id), args.code, args.name)
        print(json.dumps(rec, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "set":
        rec = resolve(query_all(token, db_id), args.code, args.name)
        props = parse_sets(args.sets)
        if not props:
            raise SystemExit("set 需要至少一个 --set 字段=值")
        check_fields(fetch_schema(token, db_id), props)   # ★ 先校验列名再预览/落库
        print("目标：%s  [%s]" % (rec.get("标的"), rec.get("record_id")))
        for k, v in props.items():
            print("  %s: %s -> %s" % (k, rec.get(k), list(v.values())[0]))
        do_write("batch_update_database_records.py", token, db_id,
                 [{"record_id": rec["record_id"], "properties": props}], args.dry_run)
        return 0

    if args.cmd == "note":
        rec = resolve(query_all(token, db_id), args.code, args.name)
        if not args.text:
            raise SystemExit("note 需要 --text")
        col = NOTE_FIELD                                  # 两表统一「操作记录」
        check_fields(fetch_schema(token, db_id), [col])
        old = rec.get(col) or ""
        new = (old + "\n" + args.text) if old else args.text
        print("目标：%s  [%s]" % (rec.get("标的"), rec.get("record_id")))
        print("  %s 追加：%s" % (col, args.text))
        do_write("batch_update_database_records.py", token, db_id,
                 [{"record_id": rec["record_id"], "properties": {col: {"text": new}}}],
                 args.dry_run)
        return 0

    if args.cmd == "add":
        if not args.code:
            raise SystemExit("add 需要 --code")
        # ★ 查重（2026-10-09 老罗纠正后新增）：同一 code 已存在时直接拒绝，
        #   否则重复 add 会造出两条同代码记录，之后 find/set/delete 全部因「匹配到多条」失败。
        #   口径：**绝不静默新增第二份**；要更新已有记录请显式用 set。
        dup = [r for r in query_all(token, db_id) if args.code in (r.get("标的") or "")]
        if dup:
            lines = ["该 code 已存在，add 拒绝（避免重复记录）："]
            for r in dup:
                lines.append("    %s  [%s]" % (r.get("标的"), r.get("record_id")))
            lines.append("  要更新它请用： set --code %s --set 字段=值" % args.code)
            raise SystemExit("\n".join(lines))
        props = parse_sets(args.sets)
        title = ("%s %s" % (args.code, args.name)).strip()
        props["标的"] = {"text": title}
        check_fields(fetch_schema(token, db_id), props)     # ★ 先校验列名
        print("新增：%s" % title)
        do_write("batch_add_database_records.py", token, db_id, [props], args.dry_run)
        return 0

    if args.cmd == "delete":
        # ★ --record-id 精确删除（2026-10-09 新增）：代码消歧失败时（重复记录）用它。
        if args.record_id:
            print("按 record_id 删除：%s" % args.record_id)
            do_delete(token, db_id, [args.record_id], args.dry_run)
            return 0
        rec = resolve(query_all(token, db_id), args.code, args.name)
        rid = rec.get("record_id")
        if not rid:
            raise SystemExit("记录缺少 record_id，无法删除")
        print("目标：%s  [%s]" % (rec.get("标的"), rid))
        do_delete(token, db_id, [rid], args.dry_run)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
