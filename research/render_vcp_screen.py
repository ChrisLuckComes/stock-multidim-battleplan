#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把 scratch/vcp_screen.json 渲染成 HTML 研报（一次性交付脚本）。"""
import argparse
import json
import os

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def esc(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default="scratch/vcp_screen.json")
    ap.add_argument("--out", default="reports/vcp_buyzone_screen_20261218.html")
    a = ap.parse_args()
    d = json.load(open(os.path.join(ROOT, a.inp), encoding="utf-8"))

    H = []
    H.append("""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>VCP 买区战法选股 2026-12-18</title>
<style>
body{margin:0;background:#f6f7f9;color:#1f2733;font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1080px;margin:auto;padding:28px 22px 60px}
h1{font-size:26px;margin:0 0 6px}h2{font-size:19px;margin:28px 0 12px;border-left:4px solid #2b6cb0;padding-left:10px}
.mut{color:#64748b;font-size:13px}
.card{background:#fff;border:1px solid #e2e8f0;border-radius:10px;padding:18px 20px;margin:12px 0;box-shadow:0 1px 3px rgba(0,0,0,.04)}
table{border-collapse:collapse;width:100%;background:#fff;font-size:13px}
th,td{border:1px solid #e2e8f0;padding:8px 10px;text-align:left}th{background:#f1f5f9;color:#334155}
.num{text-align:right;font-variant-numeric:tabular-nums}
.up{color:#c62828}.down{color:#2e7d32}.warn{color:#b26a00}
.tag{display:inline-block;background:#edf2f7;color:#475569;border-radius:4px;padding:2px 7px;font-size:12px;margin-right:6px}
.hit{background:#fff8e1;border-left:4px solid #f59e0b}
.note{background:#fef2f2;border-left:4px solid #dc2626;padding:12px 16px;border-radius:6px;margin:12px 0}
.ok{background:#f0fdf4;border-left:4px solid #16a34a;padding:12px 16px;border-radius:6px;margin:12px 0}
code{background:#f1f5f9;padding:1px 5px;border-radius:3px}
</style></head><body><div class="wrap">""")
    H.append("<h1>VCP 低切买区战法 · 四池选股</h1>")
    H.append('<div class="mut">数据截至 <b>%s</b>（个股日线；指数 RS 基准截至 %s）｜ 战法判据见 AGENTS.md §1d-3｜生成于本地仓库</div>'
             % (d["asof"], d.get("index_asof", "")))

    H.append('<div class="note"><b>结论修正（老罗 2026-12-20 指出）：形态已走出、等待回踩的票不能 pass 掉。</b><br>'
             '原筛选器只输出「已经回踩到买区」的既成买点，把「VCP 收缩 → 突破新高 → 均线多头，但现价仍在买区上方、尚未回踩」的中间状态当 miss 丢弃——'
             '这正是低切战法最该盯的观察池。本次新增<b>待回踩观察层</b>：%d 只，给出回踩挂单价与止损，<b>不是买点，是盯盘清单</b>。'
             '严格既成买点 %d 只（且已跌破买区下沿、止损上方）。</div>'
             % (d.get("n_pending", 0), d.get("n_hits", 0)))

    H.append("<h2>一、股票池与命中概览</h2>")
    H.append("<table><tr><th>股票池</th><th class='num'>成分数</th><th>来源</th><th class='num'>严格命中</th></tr>")
    src = {"网络安全": "新浪信息安全 + 同花顺网络安全（合并去重）",
           "机器人": "新浪机器人概念/智能机器 + 本地自建机器人 5 类",
           "创新药": "新浪创新药 + 本地自建 CXO与创新药",
           "588710成分": "科创半导体材料设备指数(950125) 实时成分"}
    hit_by = {}
    for h in d["hits"]:
        hit_by.setdefault(h["pool"], []).append(h)
    for p, n in d["pool_sizes"].items():
        H.append("<tr><td><b>%s</b></td><td class='num'>%d</td><td class='mut'>%s</td><td class='num'>%d</td></tr>"
                 % (esc(p), n, esc(src.get(p, "")), len(hit_by.get(p, []))))
    H.append("</table>")
    H.append('<div class="mut" style="margin-top:8px">去重后合计 332 只。个股日线由 baostock 主源 + 腾讯 qfq 兜底刷新至 12-18（覆盖 5021 只）。</div>')

    H.append("<h2>二、严格命中（可执行）</h2>")
    if d["hits"]:
        for h in d["hits"]:
            H.append('<div class="card hit">')
            H.append('<div style="font-size:17px;font-weight:600">%s <span class="mut">%s</span> <span class="tag">%s</span></div>'
                     % (esc(h.get("name", "")), esc(h["code"]), esc(h["pool"])))
            H.append("<table style='margin-top:10px'>")
            rows = [
                ("买点日", h.get("pullback_d", "")),
                ("买点距今", "%d 交易日" % h.get("age_days", 0)),
                ("买区（MA10–MA5×1.01）", "%.2f – %.2f" % (h["buy_zone_lo"], h["buy_zone_hi"])),
                ("推荐挂单价（中值）", "%.2f" % h["entry"]),
                ("止损（≥1.0×ATR）", "%.2f" % h["stop"]),
                ("风险", "%.2f%%" % h["risk_pct"]),
                ("现价", "%.2f" % h["last_close"]),
                ("现价状态", h.get("status", "")),
                ("VCP 三段振幅", ", ".join(str(x) for x in h.get("vcp_segments", [])) + "%"),
                ("RS 超额", ("%+.2f%%" % h["rs_excess_pct"]) if h.get("rs_excess_pct") is not None else "无基准"),
            ]
            for k, v in rows:
                H.append("<tr><th>%s</th><td>%s</td></tr>" % (esc(k), esc(v)))
            H.append("</table>")
            H.append('<div class="warn" style="margin-top:10px"><b>操作提示</b>：现价 %.2f 已在买区下沿 %.2f 之下、止损 %.2f 之上——'
                     '属于「回踩中、尚未破位」。按战法应等价格重新站回买区（≥%.2f）再挂单，或跌破止损 %.2f 则信号作废，不接飞刀。</div>'
                     % (h["last_close"], h["buy_zone_lo"], h["stop"], h["buy_zone_lo"], h["stop"]))
            H.append("</div>")
    else:
        H.append('<div class="card mut">无严格命中。</div>')

    H.append("<h2>三、★ 待回踩观察层：形态已走出，等回踩买区（非买点）</h2>")
    H.append('<div class="ok"><b>判据（纯价格关系，无时间闸门）</b>：MA5&gt;MA10&gt;MA20 多头 + 近 10 日 VCP 三段收缩 + '
             '现价 ≥ 近 20 日高点×97%（刚突破、没跌回去）+ <b>乖离率：现价距挂单价 &gt;0 且 ≤8%（没涨很多）</b> + 未破止损。'
             '<br>⚑ 老罗 2026-12-20 纠偏：<b>与时间无关，只看乖离率</b>——已删除原「VCP→突破间隔≤3日」「突破距今≤4日」等时间限制。'
             '<br><b>操作</b>：现价均高于买区，<b>现在不买</b>；等回踩到买区（挂单价）再评估，跌破止损作废。'
             '按乖离率从小到大排序，越靠近挂单价越优先盯。</div>')
    H.append("<table><tr><th>池</th><th>代码</th><th>名称</th><th class='num'>现价</th>"
             "<th class='num'>乖离率</th><th class='num'>买区</th><th class='num'>挂单价</th>"
             "<th class='num'>止损</th><th class='num'>风险</th><th>VCP收缩日</th></tr>")
    for p in d.get("pending", []):
        H.append("<tr><td>%s</td><td><b>%s</b></td><td>%s</td><td class='num'>%.2f</td>"
                 "<td class='num up'>+%.1f%%</td><td class='num'>%.2f–%.2f</td>"
                 "<td class='num'><b>%.2f</b></td><td class='num'>%.2f</td><td class='num'>%.1f%%</td>"
                 "<td class='mut'>%s</td></tr>"
                 % (esc(p["pool"]), esc(p["code"]), esc(p["name"]), p["last_close"],
                    p["above_entry_pct"], p["buy_zone_lo"], p["buy_zone_hi"],
                    p["entry"], p["stop"], p["risk_pct"], p["vcp_d"]))
    H.append("</table>")
    H.append('<div class="mut" style="margin-top:8px">用户点名的<b>康龙化成 300759</b>（乖离 +5.1%）与'
             '<b>深信服 300454</b>（+2.7%）均在本层，现价都在 MA5–MA10 买区上方、尚未回踩，'
             '属于「形态已走出、等回踩」的目标，不是 pass 掉的 miss。'
             '深信服此前不在网络安全池（新浪信息安全+同花顺首页未覆盖），本次已手工补入。</div>')

    H.append("<h2>四、未命中原因分布</h2>")
    from collections import Counter
    cnt = Counter()
    for ms in d["misses"].values():
        for m in ms:
            cnt[m["note"].split("（")[0].split("(")[0]] += 1
    H.append("<table><tr><th>卡点</th><th class='num'>数量</th><th>含义</th></tr>")
    expl = {
        "无 pocket pivot": "近 10 根无放量阳线吸筹证据",
        "pivot 日远离 MA10": "放量阳线离均线太远，不属低吸区",
        "突破后无回踩窗口（未破窄区上沿）": "形态成立但未突破，等突破后再看回踩",
        "RS 弱于宽基": "20 日跑输上证，无相对强度",
        "样本不足": "上市/数据不足 95 根",
        "突破后 10 根内未回踩 MA5–MA10 买区": "已突破但未回踩到位（见观察池）",
        "量能未收缩": "整理期量能未萎缩到 0.85×以下",
        "均线未粘合": "MA5/10/20 极差 >8%",
    }
    for k, v in cnt.most_common():
        H.append("<tr><td>%s</td><td class='num'>%d</td><td class='mut'>%s</td></tr>"
                 % (esc(k), v, esc(expl.get(k, ""))))
    H.append("</table>")

    H.append("<h2>五、数据与口径局限（必须读）</h2>")
    H.append("""<div class="card">
<ul>
<li><b>池覆盖非官方全量</b>：网络安全用新浪「信息安全」15 只 + 同花顺「网络安全」首页 10 只（翻页被 401 拦截）+ <b>用户手工补入深信服 300454</b>，合并 25 只——<b>不是完整网络安全成分</b>；机器人/创新药为概念板块合并口径；588710 用指数 950125 实时 30 只成分（权威）。</li>
<li><b>待回踩层非回测结论</b>：本层判据（VCP→突破间隔≤3日等）为形态识别规则，<b>未单独回测其期望值</b>；既有 PF/unit_r 证据针对「已回踩到买区」的既成买点，不能直接外推到本层。本层定位是盯盘清单，不是买入建议。</li>
<li><b>指数缓存滞后</b>：RS 基准 sh000001 日线止于 12-16，个股止于 12-18，RS 有 2 日时滞，方向性影响有限。</li>
<li><b>数据修正</b>：刷新时「补齐当日 bar」把 12-18 数据错标为 12-20（周日），已删除该 3099 行污染并备份 <code>data/screener.db.bak_20261220</code>，最终库以 12-18 为最新交易日。</li>
<li><b>战法证据强度</b>：全样本 A 股买区中值 PF 1.350 / unit_r 0.266 优于经典突破位 1.258 / 0.208，但 <b>2026 弱势年各买区档转负</b>（中值 −0.232）——本结果是「当前无信号」而非「战法失效」，也非「买入建议」。</li>
<li><b>无前视</b>：形态判据只用 pivot 日 t 及之前数据；买点/止损按 t 之后真实突破回踩触发；破位票（现价≤止损）已剔除。</li>
</ul></div>""")

    H.append('<div class="mut" style="margin-top:26px;border-top:1px solid #e2e8f0;padding-top:14px">'
             '免责声明：以上基于公开数据与量化规则，仅供参考，不构成投资建议。市场有风险，投资需谨慎；过往表现不预示未来收益。</div>')
    H.append("</div></body></html>")

    out = os.path.join(ROOT, a.out)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(H))
    print("->", out)


if __name__ == "__main__":
    main()
