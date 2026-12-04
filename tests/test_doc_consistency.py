# -*- coding: utf-8 -*-
"""AGENTS.md / SKILL.md 数据源口径一致性 lint（2026-12-04）。

失败模式：同一个标识符在一处被写成「已停用 / 整节作废」，在另一处（或另一份文档）
又被写成「优先使用 / 设 1 启用」。agent 只读其中一份就得出相反行为。

2026-12-04 实证：SKILL.md:13 写「优先使用 tdx_lookup / ASH_TDX_FALLBACK=1 启用」，
AGENTS.md §1g 写「整节作废、永远不要设 1」——两份优先级未定义，直接导致误操作。
本测试把该失败模式固化：检测器必须能抓到旧文本，且当前两份文档必须零冲突。

纯静态、零联网、不依赖仓库其它模块。
"""
import io
import os
import re

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DOCS = ("AGENTS.md", "SKILL.md")

_DISABLE = re.compile(
    r"已停用|整节作废|整段作废|已作废|作废|停止使用|不再免费|不再可用"
    r"|不要再调用|禁止使用|已收费"
)
_ENABLE = re.compile(r"优先使用|优先选用|作为首选|启用|默认开|设成\s*1|设为\s*1")
_NEGATION = re.compile(r"不要|禁止|勿|永远不|绝不|不再|不能")
_TOKEN = re.compile(r"`([^`]+)`")


def _norm(tok):
    """`ASH_TDX_FALLBACK=1` 与 `ASH_TDX_FALLBACK` 视为同一标识符。"""
    return re.sub(r"=.*$", "", tok).strip()


def _enabled(line):
    """只把**紧邻**启用词的否定算否定；行长里的远处「不要」不得吞掉另一句的「启用」。

    2026-12-04 实证假阴性：旧 SKILL.md 同一行既有「ASH_TDX_FALLBACK=1 启用」
    又有「不要作为取数首选」，整行否定判定会让检测器漏报真实冲突。
    """
    for m in _ENABLE.finditer(line):
        if not _NEGATION.search(line[max(0, m.start() - 12):m.start()]):
            return True
    return False


def _disabled(line):
    return bool(_DISABLE.search(line))


def _collect(texts):
    """返回 {token: {'stop': [来源], 'go': [来源]}}，按行归类。"""
    states = {}
    for name, text in texts.items():
        for line in text.splitlines():
            toks = [_norm(t) for t in _TOKEN.findall(line)]
            if not toks:
                continue
            stop, go = _disabled(line), _enabled(line)
            if not (stop or go):
                continue
            for tok in toks:
                slot = states.setdefault(tok, {"stop": [], "go": []})
                if stop:
                    slot["stop"].append(name)
                if go:
                    slot["go"].append(name)
    return states


def conflicts(texts):
    """同一标识符既被停用又被启用 ⇒ 冲突。"""
    return {t: v for t, v in _collect(texts).items() if v["stop"] and v["go"]}


def _load_docs():
    return {
        name: io.open(os.path.join(ROOT, name), encoding="utf-8").read()
        for name in DOCS
    }


# --- 检测器自身的反例（防止 lint 被改松） ---

def test_negated_enable_is_not_counted():
    assert not _enabled("> `ASH_TDX_FALLBACK` 永远不要设 1")
    assert not _enabled("> 不要启用 `tdx_lookup`")
    assert _enabled(">（`ASH_TDX_FALLBACK=1` 启用）")


def test_real_legacy_line_with_distant_negation():
    """真实旧行：同一行既「启用」又在远处有「不要作为取数首选」——必须抓到。"""
    old_line = (
        "⚠ **TDX 是备选数据源**：免费公开源（东财/新浪/腾讯）优先；"
        "TDX 仅在免费源失败或需 F10 财务深度时回退，不要作为取数首选。"
        "另：`bars_source.ash_bars` 网络层新增**通达信协议兜底**"
        "——sina 返回空才触发、**默认关**（`ASH_TDX_FALLBACK=1` 启用）、"
        "钉死实证可用服务器按序故障转移（最多 2 站）"
    )
    assert _enabled(old_line)
    bad = conflicts({
        "AGENTS.md": "> 本节整节作废，`ASH_TDX_FALLBACK` 永远不要设成 1。",
        "SKILL.md": old_line,
    })
    assert "ASH_TDX_FALLBACK" in bad


def test_detector_catches_legacy_tdx_conflict():
    """2026-12-04 实证样本：旧 SKILL.md + AGENTS.md §1g 必须被抓到。"""
    legacy = {
        "AGENTS.md": "> 通达信行情源不再免费可用 ⇒ 本节整节作废，"
                     "`ASH_TDX_FALLBACK` 永远不要设成 1，",
        "SKILL.md": "> `bars_source.ash_bars` 新增通达信协议兜底"
                    "（`ASH_TDX_FALLBACK=1` 启用）、钉死服务器按序故障转移",
    }
    bad = conflicts(legacy)
    assert "ASH_TDX_FALLBACK" in bad
    assert set(bad["ASH_TDX_FALLBACK"]["stop"]) == {"AGENTS.md"}
    assert set(bad["ASH_TDX_FALLBACK"]["go"]) == {"SKILL.md"}


def test_normalized_token_matches_with_suffix():
    """`X=1` 与 `X` 必须归一到同一 key，否则检测器形同虚设。"""
    assert _norm("ASH_TDX_FALLBACK=1") == _norm("ASH_TDX_FALLBACK") == "ASH_TDX_FALLBACK"


def test_default_off_line_alone_is_not_a_conflict():
    """单独的「默认关（X=1）」不含正向启用词，不应误报。"""
    texts = {
        "AGENTS.md": "> `ASH_BAO_FALLBACK=1` 才启用，默认关。",
        "SKILL.md": "> 默认关（`ASH_BAO_FALLBACK=1`），sina 空时触发。",
    }
    assert not conflicts(texts)


# --- 真实文档必须零冲突 ---

def test_no_conflicting_source_status_in_docs():
    bad = conflicts(_load_docs())
    assert not bad, "同一标识符被同时写成停用与启用（跨文档打架）: %r" % bad


if __name__ == "__main__":
    bad = conflicts(_load_docs())
    if bad:
        for tok, where in sorted(bad.items()):
            print("CONFLICT %s stop=%s go=%s" % (tok, where["stop"], where["go"]))
        raise SystemExit(1)
    print("OK: AGENTS.md / SKILL.md 无口径冲突")
