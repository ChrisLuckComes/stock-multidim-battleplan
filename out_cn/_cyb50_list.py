# -*- coding: utf-8 -*-
"""从国证样本股 xls 提取创业板50 成分代码，并用腾讯行情交叉校验名称。"""
import io
import json
import re
import sys
import urllib.request

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

raw = open("out_cn/_cyb50_sample.xls", "rb").read()
codes = [c.decode() for c in re.findall(rb"3\d{5}", raw)]
codes = sorted(set(codes))
print("提取代码数:", len(codes))

# xls 里 UTF-16LE 中文字符串（用于交叉校验名称集合）
txt = raw.decode("utf-16-le", "ignore")
names = re.findall(r"[\u4e00-\u9fa5A-Za-z0-9]{2,8}", txt)
print("xls 内中超样本:", [n for n in names if len(n) <= 6][:60])

UA = {"User-Agent": "Mozilla/5.0"}
q = ",".join("sz" + c for c in codes)
url = "https://qt.gtimg.cn/q=" + q
req = urllib.request.Request(url, headers=UA)
body = urllib.request.urlopen(req, timeout=15).read().decode("gbk", "replace")
live = {}
for seg in body.split(";"):
    seg = seg.strip()
    if not seg or "=" not in seg:
        continue
    key, val = seg.split("=", 1)
    f = val.strip().strip('"').split("~")
    if len(f) > 4 and f[1]:
        live[f[2]] = {"name": f[1], "px": float(f[3] or 0),
                      "pct": float(f[32] or 0) if len(f) > 32 else None,
                      "mktcap": float(f[45] or 0) if len(f) > 45 else 0}
print("行情返回:", len(live), "/", len(codes))
miss = [c for c in codes if c not in live]
print("缺行情:", miss)

out = [{"code": c, "name": (live.get(c) or {}).get("name"),
        "px": (live.get(c) or {}).get("px"),
        "pct": (live.get(c) or {}).get("pct"),
        "mktcap": (live.get(c) or {}).get("mktcap")} for c in codes]
# 求交集校验：行情名称是否都能在 xls 文本里找到
found = sum(1 for o in out if o["name"] and o["name"][:2] in txt)
print("名称能在 xls 文本中对上的:", found, "/", len(out))
json.dump(out, open("out_cn/_cyb50_list.json", "w", encoding="utf-8"),
          ensure_ascii=False, indent=1)
for o in out:
    print(o["code"], o["name"], o["px"], o["pct"])
