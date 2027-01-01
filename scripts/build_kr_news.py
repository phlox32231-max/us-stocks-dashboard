#!/usr/bin/env python3
"""국장 급등포착기(kr/index.html) '뉴스·공시' 용 스냅샷(kr/news.json).

브라우저에서는 네이버 금융 API 를 CORS 때문에 직접 부를 수 없어서, GitHub Actions 가
최근 거래일의 주요 후보 종목(급등 상위·거래대금 상위·위험 태그 종목)의
네이버 금융 '종목 뉴스'와 '공시' 목록을 받아 스냅샷으로 커밋한다.

- 뉴스: https://m.stock.naver.com/api/news/stock/{code}?pageSize=3&page=1
- 공시: https://m.stock.naver.com/api/stock/{code}/disclosure?pageSize=3&page=1
- 후보: KRX 정보데이터시스템 전종목시세(MDCSTAT01501) + kr/risk.json

표준 라이브러리만 사용한다.
"""
from __future__ import annotations

import html
import json
import os
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_kr_risk as risk  # noqa: E402

OUT_DIR = risk.OUT_DIR
KRX_URL = risk.KRX_URL
UA_M = ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1")


def http_json(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA_M, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as res:
        return json.loads(res.read().decode("utf-8", errors="replace"))


def krx_prices(trade):
    d = risk.post({
        "bld": "dbms/MDC/STAT/standard/MDCSTAT01501", "locale": "ko_KR", "mktId": "ALL",
        "trdDd": trade.strftime("%Y%m%d"), "share": "1", "money": "1", "csvxls_isNo": "false",
    })
    out = []
    for x in risk.rows_of(d):
        code = str(x.get("ISU_SRT_CD") or "").strip()
        if len(code) != 6:
            continue
        out.append({
            "code": code, "name": x.get("ISU_ABBRV", ""),
            "px": risk.num(x.get("TDD_CLSPRC")),
            "chg": risk.pct(x.get("FLUC_RT")), "val": risk.num(x.get("ACC_TRDVAL")) or 0,
            "mcap": risk.num(x.get("MKTCAP")) or 0,
        })
    return out


def fmt_news_dt(s):
    s = str(s or "").strip()
    if len(s) == 12 and s.isdigit():
        return f"{s[0:4]}-{s[4:6]}-{s[6:8]} {s[8:10]}:{s[10:12]}"
    if "T" in s:
        return s[:16].replace("T", " ")
    return s[:16]


def fetch_one(code, now):
    out = {}
    try:
        groups = http_json(f"https://m.stock.naver.com/api/news/stock/{code}?pageSize=3&page=1")
        items = []
        seen = set()
        for g in (groups or []):
            for it in (g.get("items") or []):
                key = it.get("id") or (it.get("title"), it.get("datetime"))
                if key in seen:
                    continue
                seen.add(key)
                dt = fmt_news_dt(it.get("datetime"))
                try:
                    t = datetime.strptime(dt, "%Y-%m-%d %H:%M")
                    if (now - t) > timedelta(days=14):
                        continue
                except ValueError:
                    pass
                url = ""
                if it.get("officeId") and it.get("articleId"):
                    url = f"https://n.news.naver.com/mnews/article/{it.get('officeId')}/{it.get('articleId')}"
                items.append([dt, html.unescape(str(it.get("title") or "")).strip(),
                              str(it.get("officeName") or ""), url])
        items.sort(key=lambda z: z[0], reverse=True)
        if items:
            out["n"] = items[:3]
    except Exception:  # noqa: BLE001
        pass
    try:
        discs = http_json(f"https://m.stock.naver.com/api/stock/{code}/disclosure?pageSize=3&page=1")
        ds = []
        for it in (discs or []):
            if not isinstance(it, dict):
                continue
            dt = fmt_news_dt(it.get("datetime"))
            try:
                t = datetime.strptime(dt, "%Y-%m-%d %H:%M")
                if (now - t) > timedelta(days=60):
                    continue
            except ValueError:
                pass
            ds.append([dt, html.unescape(str(it.get("title") or "")).strip(), str(it.get("author") or "")])
        ds.sort(key=lambda z: z[0], reverse=True)
        if ds:
            out["d"] = ds[:3]
    except Exception:  # noqa: BLE001
        pass
    return code, out


def main():
    now = risk.kst_now()
    trade = risk.last_trading_day(now)
    at_kst = now.strftime("%Y-%m-%d %H:%M KST")
    print(f"[kr-news] now={at_kst} trade={trade}")

    prices = krx_prices(trade)
    if len(prices) < 2000:
        print(f"[kr-news] KRX 시세 행이 너무 적음({len(prices)}) — 중단", file=sys.stderr)
        return 2

    pool = {}
    for p in sorted([x for x in prices if (x["chg"] or 0) > 0], key=lambda z: z["chg"] or 0, reverse=True)[:45]:
        pool[p["code"]] = p
    for p in sorted(prices, key=lambda z: z["val"], reverse=True)[:70]:
        pool[p["code"]] = p

    try:
        with open(os.path.join(OUT_DIR, "risk.json"), encoding="utf-8") as fh:
            rk = json.load(fh)
        risk_codes = {}
        for k in ("supervised", "warning", "danger", "overheat", "attention", "caution", "delisting"):
            for x in (rk.get("lists", {}).get(k) or []):
                if x.get("c") and x["c"] not in risk_codes:
                    risk_codes[x["c"]] = x.get("v") or 0
        for c in sorted(risk_codes, key=lambda z: risk_codes[z], reverse=True)[:60]:
            if c not in pool:
                pool[c] = {"code": c, "name": "", "chg": None, "val": risk_codes[c], "mcap": 0}
    except Exception as e:  # noqa: BLE001
        print(f"[kr-news] risk.json 읽기 실패(계속): {e}", file=sys.stderr)

    pmap = {p["code"]: p for p in prices}
    codes = sorted(pool)
    print(f"[kr-news] pool={len(codes)}")
    items = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = [ex.submit(fetch_one, c, now.replace(tzinfo=None)) for c in codes]
        for i, f in enumerate(as_completed(futs), 1):
            try:
                code, o = f.result()
            except Exception:  # noqa: BLE001
                continue
            if o:
                pp = pmap.get(code)
                if pp:
                    o["px"] = [pp.get("px"), pp.get("chg"), pp.get("mcap"), pp.get("val")]
                items[code] = o
            if i % 40 == 0:
                print(f"[kr-news] {i}/{len(codes)} …")

    if len(items) < 40:
        print(f"[kr-news] 결과가 너무 적음({len(items)}) — 이전 파일 유지", file=sys.stderr)
        return 3

    risk.write_json(os.path.join(OUT_DIR, "news.json"), {
        "at": at_kst, "tradeDate": trade.strftime("%Y-%m-%d"), "pool": len(codes), "items": items,
    })
    n_news = sum(1 for v in items.values() if v.get("n"))
    n_disc = sum(1 for v in items.values() if v.get("d"))
    print(f"[kr-news] news.json codes={len(items)} news={n_news} disc={n_disc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
