# -*- coding: utf-8 -*-
"""探测创业板50（399673）成分股可用数据源（urllib 版）。"""
import gzip
import io
import sys
import urllib.request
import zlib

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

UA = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                     "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
      "Referer": "https://finance.sina.com.cn/",
      "Accept-Encoding": "gzip, deflate"}

CAND = [
    ("sina_cyb50",
     "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
     "Market_Center.getHQNodeData?page=1&num=60&sort=symbol&asc=1&node=cyb50"),
    ("sina_zhishu_399673",
     "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
     "Market_Center.getHQNodeData?page=1&num=60&sort=symbol&asc=1&node=zhishu_399673"),
    ("em_clist_i1399673",
     "https://push2.eastmoney.com/api/qt/clist/get?pn=1&pz=60&po=1&np=1&fltt=2&invt=2"
     "&fid=f3&fs=i:1.399673&fields=f12,f14,f2,f3,f20"),
    ("cnindex_api",
     "https://www.cnindex.com.cn/api/index/sampleStocks?indexCode=399673"),
    ("cnindex_dl",
     "https://www.cnindex.com.cn/sample-detail/download?indexcode=399673"),
    ("em_fund_159949",
     "https://fundf10.eastmoney.com/FundArchivesDatas.aspx?type=jjcc&code=159949"
     "&topline=60&year=2026&month=9"),
]


def get(url, timeout=12):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
        if enc == "gzip":
            raw = gzip.decompress(raw)
        elif enc == "deflate":
            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
        return r.status, raw


for name, url in CAND:
    try:
        st, raw = get(url)
        if raw[:2] == b"PK":
            body = "<XLSX %d bytes>" % len(raw)
        else:
            try:
                body = raw.decode("utf-8", "replace")
            except Exception:                    # noqa: BLE001
                body = raw.decode("gbk", "replace")
        print("[%-20s] %s len=%d  %s" % (name, st, len(raw),
                                         body[:180].replace("\n", " ")))
    except Exception as e:                       # noqa: BLE001
        print("[%-20s] ERR %s" % (name, repr(e)[:140]))
