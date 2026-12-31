#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""급등포착기(surge/index.html)가 쓰는 종목 메타 스냅샷(surge/meta.json)과 티커→CIK 표(surge/ciks.json)를 만든다.

왜 스크립트로 미리 만들어 두나:
  - 페이지는 GitHub Pages(정적)에서 브라우저로 바로 돈다. Yahoo Finance quoteSummary(공매도 잔고·재무)와
    일봉/분할 이력(chart)은 쿠키+crumb 가 필요하고 CORS 헤더가 없어 브라우저에서 직접 못 부른다.
  - 그래서 이 스크립트가 저가주 유니버스(트레이딩뷰 스캐너: $0.30~$10, 나스닥·뉴욕·아멕스)를 돌며
    Yahoo에서 공매도·분할·일봉을 받아 한 파일로 떠 둔다. 페이지는 같은 출처의 JSON을 읽기만 한다.
  - 값이 없으면 지어내지 않고 None(=화면 '데이터 없음')으로 둔다.

사용:  python3 scripts/build_surge_meta.py [--limit N] [--refresh]
  --limit N   앞의 N종목만 처리(시험용)
  --refresh   진행 캐시를 무시하고 새로 받는다

캐시: $WORKSPACE/web-app/.surge-meta/progress.json (저장소 밖), Yahoo 쿠키 jar 도 같은 폴더.
"""
import json, os, sys, subprocess, time, threading, datetime, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(os.path.dirname(ROOT), ".surge-meta")  # 저장소 밖
os.makedirs(CACHE_DIR, exist_ok=True)
PROGRESS = os.path.join(CACHE_DIR, "progress.json")
JAR = os.path.join(CACHE_DIR, "yahoo_cookies.txt")
OUT_META = os.path.join(ROOT, "surge", "meta.json")
OUT_CIKS = os.path.join(ROOT, "surge", "ciks.json")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")
# SEC 는 연락처가 들어간 User-Agent 를 요구한다(브라우저 UA 로는 company_tickers.json 이 403).
SEC_UA = "SurgeMetaSnapshot/1.0 (personal research; contact: moonsongmi4@gmail.com)"
KST = datetime.timezone(datetime.timedelta(hours=9))
REFRESH = "--refresh" in sys.argv
LIMIT = 0
for i, a in enumerate(sys.argv):
    if a == "--limit" and i + 1 < len(sys.argv):
        LIMIT = int(sys.argv[i + 1])

TV_URL = "https://scanner.tradingview.com/america/scan"
TV_COLS = ["name", "description", "close", "volume", "average_volume_10d_calc", "market_cap_basic",
           "float_shares_outstanding", "shares_outstanding", "country", "exchange", "type"]
MAX_AGE_H = 20  # 이 시간 안에 받은 종목은 캐시 재사용

_lock = threading.Lock()
_state = {"crumb": None}


# ── HTTP ────────────────────────────────────────────────────────────────
def http_json(url, headers=None, data=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers=headers or {"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def yh_init():
    subprocess.run(["curl", "-s", "-m", "20", "-c", JAR, "-A", UA, "https://fc.yahoo.com", "-o", "/dev/null"])
    r = subprocess.run(["curl", "-s", "-m", "20", "-b", JAR, "-c", JAR, "-A", UA,
                        "https://query1.finance.yahoo.com/v1/test/getcrumb"], capture_output=True, text=True)
    cr = r.stdout.strip()
    if cr and "{" not in cr:
        _state["crumb"] = cr
    return _state["crumb"]


def yh_get(path):
    """Yahoo GET(curl 쿠키 jar 사용). 401/429 면 쿠키를 새로 받아 재시도. 실패 시 None."""
    for attempt in range(4):
        with _lock:
            cr = _state["crumb"] or yh_init()
        url = "https://query1.finance.yahoo.com" + path
        if cr:
            url += ("&" if "?" in url else "?") + "crumb=" + cr
        with _lock:
            r = subprocess.run(["curl", "-s", "-m", "25", "-b", JAR, "-c", JAR, "-A", UA,
                                "-w", "\n%{http_code}", url], capture_output=True, text=True)
        body, _, code = r.stdout.rpartition("\n")
        code = code.strip()
        if code == "200":
            try:
                return json.loads(body)
            except Exception:
                return None
        if code in ("401", "429"):
            with _lock:
                _state["crumb"] = None
                yh_init()
            time.sleep(1.0 + 1.2 * attempt)
        elif code == "404":
            return None
        else:
            time.sleep(0.5 + 0.5 * attempt)
    return None


# ── 유니버스 ─────────────────────────────────────────────────────────────
def fetch_universe():
    body = {
        "filter": [
            {"left": "close", "operation": "in_range", "right": [0.3, 10]},
            {"left": "exchange", "operation": "in_range", "right": ["NASDAQ", "NYSE", "AMEX"]},
            {"left": "type", "operation": "in_range", "right": ["stock", "dr"]},
        ],
        "options": {"lang": "en"}, "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": TV_COLS, "sort": {"sortBy": "volume", "sortOrder": "desc"}, "range": [0, 2500],
    }
    d = http_json(TV_URL, headers={"User-Agent": UA, "Content-Type": "text/plain"}, data=json.dumps(body).encode())
    rows = []
    for r in d.get("data") or []:
        sp = r["s"].split(":") if ":" in r["s"] else ["", r["s"]]
        o = {TV_COLS[j]: r["d"][j] for j in range(len(TV_COLS))}
        o["sym"] = sp[1]
        o["ex"] = sp[0]
        rows.append(o)
    return rows


def fetch_sec_map():
    req = urllib.request.Request("https://www.sec.gov/files/company_tickers.json",
                                 headers={"User-Agent": SEC_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        d = json.loads(r.read().decode("utf-8", "replace"))
    m = {}
    for v in d.values():
        t = str(v.get("ticker") or "").upper()
        c = v.get("cik_str")
        if t and c:
            m[t] = int(c)
    return m


# ── 종목별 추출 ──────────────────────────────────────────────────────────
def raw(x):
    if isinstance(x, dict):
        v = x.get("raw")
        return v if isinstance(v, (int, float)) else None
    return x if isinstance(x, (int, float)) else None


def iso_day(v):
    """epoch 초/밀리초 어느 쪽이 와도 YYYY-MM-DD(UTC)."""
    v = float(v)
    if v > 1e11:
        v = v / 1000.0
    return datetime.datetime.fromtimestamp(v, datetime.timezone.utc).strftime("%Y-%m-%d")


def extract(sym):
    ys = sym.replace("/", "-").upper()
    rec = {}
    qs = yh_get("/v10/finance/quoteSummary/%s?modules=defaultKeyStatistics,financialData" % ys)
    try:
        res = qs["quoteSummary"]["result"][0]
    except Exception:
        res = None
    if res:
        ks = res.get("defaultKeyStatistics") or {}
        fd = res.get("financialData") or {}
        fl = raw(ks.get("floatShares"))
        ss = raw(ks.get("sharesShort"))
        spf = raw(ks.get("shortPercentOfFloat"))
        if spf is None and ss is not None and fl:
            spf = ss / fl
        if spf is not None:
            rec["spf"] = round(spf * 100, 2)
        if ss is not None:
            rec["ss"] = int(ss)
        if raw(ks.get("shortRatio")) is not None:
            rec["dtc"] = round(raw(ks.get("shortRatio")), 2)
        if fl is not None:
            rec["fl"] = int(fl)
        dsi = raw(ks.get("dateShortInterest"))
        if dsi:
            rec["siDate"] = iso_day(dsi)
        ssp = raw(ks.get("sharesShortPriorMonth"))
        if ssp is not None:
            rec["ssPrior"] = int(ssp)
        fin = {}
        for k, yk in (("cash", "totalCash"), ("debt", "totalDebt"), ("ocf", "operatingCashflow"),
                      ("fcf", "freeCashflow"), ("ebitda", "ebitda"), ("rev", "totalRevenue"),
                      ("de", "debtToEquity"), ("cr", "currentRatio")):
            v = raw(fd.get(yk))
            if v is not None:
                fin[k] = v
        if fin:
            rec["fin"] = fin

    ch = yh_get("/v8/finance/chart/%s?interval=1d&range=5y&events=split" % ys)
    try:
        cr = ch["chart"]["result"][0]
    except Exception:
        cr = None
    if cr:
        # 분할 이력: 역분할(1주→더 적은 주)만 최근 3년치 기록. 비율 문자열 예 '1:20'
        now = time.time()
        rev, fwd = [], []
        sp = (cr.get("events") or {}).get("splits") or {}
        for v in sp.values():
            try:
                ts = float(v.get("date") or 0)
                num = float(v.get("numerator") or 0)
                den = float(v.get("denominator") or 0)
                if not ts or not num or not den:
                    continue
                ratio = "%g:%g" % (num, den)
                if num < den:  # 역분할(병합)
                    if ts >= now - 3 * 365 * 86400:
                        rev.append([iso_day(ts), ratio])
                else:
                    if ts >= now - 1 * 365 * 86400:
                        fwd.append([iso_day(ts), ratio])
            except Exception:
                pass
        rev.sort()
        fwd.sort()
        if rev:
            rec["rs"] = rev
        if fwd:
            rec["fs"] = fwd
        # 일봉(최근 60거래일)에서 '설거지' 횟수: 장중 고가가 전일 종가보다 +20% 이상 올랐다가
        # 종가가 그 고가보다 -30% 이상 빠진 날.
        ts = cr.get("timestamp") or []
        q = ((cr.get("indicators") or {}).get("quote") or [{}])[0]
        H = q.get("high") or []
        C = q.get("close") or []
        dumps = []
        n = len(ts)
        start = max(1, n - 60)
        for i in range(start, n):
            if i >= len(H) or i >= len(C) or H[i] is None or C[i] is None or C[i - 1] is None or C[i - 1] <= 0:
                continue
            if H[i] / C[i - 1] - 1 >= 0.20 and C[i] / H[i] - 1 <= -0.30:
                dumps.append([iso_day(ts[i]), round((C[i] / H[i] - 1) * 100)])
        rec["dump60"] = len(dumps)
        rec["dump30"] = sum(1 for d in dumps if d[0] >= (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=45)).strftime("%Y-%m-%d"))
        if dumps:
            rec["dumps"] = dumps[-6:]
        rec["lastBar"] = iso_day(ts[-1]) if ts else None
    return rec


def main():
    progress = {"ts": 0, "done": {}}
    if os.path.exists(PROGRESS) and not REFRESH:
        try:
            progress = json.load(open(PROGRESS, encoding="utf-8"))
        except Exception:
            pass
    done = progress.get("done") or {}

    print("1) 트레이딩뷰 유니버스…")
    uni = fetch_universe()
    print("   종목 수:", len(uni))
    syms = [u["sym"] for u in uni]
    if LIMIT:
        syms = syms[:LIMIT]

    print("2) SEC 티커→CIK 표…")
    try:
        secmap = fetch_sec_map()
        print("   ", len(secmap), "개")
    except Exception as e:
        secmap = None
        print("   실패:", e)

    print("3) Yahoo 공매도·분할·일봉…")
    yh_init()
    todo = [s for s in syms if (s not in done) or (time.time() - (done[s].get("_ts") or 0) > MAX_AGE_H * 3600)]
    print("   새로 받을 종목:", len(todo), "/", len(syms))
    t0 = time.time()
    lock2 = threading.Lock()
    idx = {"i": 0, "ok": 0}
    cnt = {"n": 0}

    def work(s):
        rec = extract(s)
        rec["_ts"] = time.time()
        with lock2:
            done[s] = rec
            cnt["n"] += 1
            if cnt["n"] % 40 == 0:
                progress["ts"] = time.time()
                progress["done"] = done
                json.dump(progress, open(PROGRESS, "w", encoding="utf-8"), ensure_ascii=False)
                print("   … %d/%d (%.1fs)" % (cnt["n"], len(todo), time.time() - t0), flush=True)

    # 종목 수가 많으면 스레드 3개로. Yahoo 쿠키 jar 갱신은 lock 으로 보호.
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=3) as ex:
        list(ex.map(work, todo))

    progress["ts"] = time.time()
    progress["done"] = done
    json.dump(progress, open(PROGRESS, "w", encoding="utf-8"), ensure_ascii=False)

    # ── 출력 ──
    now = time.time()
    out_t = {}
    have = 0
    for s in syms:
        r = done.get(s)
        if not r:
            continue
        o = {k: v for k, v in r.items() if not k.startswith("_")}
        # 이상치 정리: 공매도 비율이 150% 를 넘으면 플로트 산정이 깨진 값으로 보고 버린다(지어내지 않음).
        if o.get("spf") is not None and (o["spf"] > 150 or o["spf"] < 0):
            o.pop("spf", None)
        if o.get("dtc") is not None and (o["dtc"] < 0 or o["dtc"] > 99):
            o.pop("dtc", None)
        if o:
            out_t[s] = o
            have += 1
    kst = datetime.datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d %H:%M KST")
    meta = {
        "generatedAt": int(now * 1000), "generatedAtKst": kst, "universe": len(syms),
        "source": "Yahoo Finance quoteSummary(defaultKeyStatistics,financialData) · chart(1d,5y,events=split) · 거래대금·회전율은 트레이딩뷰 스캐너 실시간",
        "t": out_t,
    }
    os.makedirs(os.path.dirname(OUT_META), exist_ok=True)
    json.dump(meta, open(OUT_META, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("meta.json:", os.path.getsize(OUT_META), "bytes, 종목", have, "/", len(syms))

    if secmap is not None:
        # 2267종목 유니버스 밖 종목도 검색해서 열 수 있으니 전체 표를 쓴다(압축).
        json.dump(secmap, open(OUT_CIKS, "w", encoding="utf-8"), separators=(",", ":"))
        print("ciks.json:", os.path.getsize(OUT_CIKS), "bytes,", len(secmap), "tickers")


if __name__ == "__main__":
    main()
