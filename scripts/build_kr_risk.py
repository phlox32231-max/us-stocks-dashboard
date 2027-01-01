#!/usr/bin/env python3
"""국장 급등포착기(kr/index.html)가 읽는 KRX 공개 스냅샷을 만든다.

- kr/universe.json : 상장 종목 기본정보 (코드 → 종목명, 시장(KOSPI/KOSDAQ/KONEX), 주식 종류)
- kr/risk.json     : KRX 정보데이터시스템(data.krx.co.kr)의 시장조치 공개 목록
                     (관리종목 · 투자주의 · 투자경고 · 투자위험 · 단기과열 ·
                      거래정지 · 투자주의환기 · 정리매매 · 최근 거래일 VI 발동)

브라우저에서 data.krx.co.kr 를 직접 부를 수 없어(CORS 차단) GitHub Actions 가
이 스크립트를 주기적으로 돌려 스냅샷 파일만 커밋한다.

표준 라이브러리만 사용한다.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.normpath(os.path.join(HERE, "..", "kr"))

KRX_URL = "https://data.krx.co.kr/comm/bldAttendant/getJsonData.cmd"
REFERER = "http://data.krx.co.kr/contents/MDC/MDI/mdiLoader/index.cmd?menuId=MDC0202"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36")

# KRX 휴장일 (2026 연말 ~ 2027). 나중에 해가 바뀌면 여기에 덧붙인다.
KR_HOLIDAYS = {
    "2026-12-31": "연말 휴장",
    "2027-01-01": "신정",
    "2027-02-08": "설 연휴",
    "2027-02-09": "설 연휴 대체공휴일",
    "2027-03-01": "삼일절",
    "2027-05-03": "노동절 대체공휴일",
    "2027-05-05": "어린이날",
    "2027-05-13": "부처님오신날",
    "2027-07-19": "제헌절 대체공휴일",
    "2027-08-16": "광복절 대체공휴일",
    "2027-09-14": "추석 연휴",
    "2027-09-15": "추석",
    "2027-09-16": "추석 연휴",
    "2027-10-04": "개천절 대체공휴일",
    "2027-10-11": "한글날 대체공휴일",
    "2027-12-27": "성탄절 대체공휴일",
    "2027-12-31": "연말 휴장",
}

WD = ["월", "화", "수", "목", "금", "토", "일"]


def kst_now():
    return datetime.now(KST)


def is_trading_day(d):
    ds = d.strftime("%Y-%m-%d")
    return d.weekday() < 5 and ds not in KR_HOLIDAYS


def last_trading_day(now):
    d = now.date()
    for _ in range(30):
        if is_trading_day(d):
            return d
        d = d - timedelta(days=1)
    return now.date()


def post(params):
    data = urllib.parse.urlencode(params).encode("utf-8")
    req = urllib.request.Request(
        KRX_URL,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Referer": REFERER,
            "User-Agent": UA,
            "Accept": "application/json, text/javascript, */*; q=0.01",
        },
    )
    with urllib.request.urlopen(req, timeout=45) as res:
        raw = res.read().decode("utf-8", errors="replace")
    return json.loads(raw)


def rows_of(d):
    return d.get("output") or d.get("OutBlock_1") or []


def num(v):
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-", "0"):
        return 0 if s == "0" else None
    try:
        return int(float(s))
    except ValueError:
        return None


def pct(v):
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return round(float(s), 2)
    except ValueError:
        return None


def market_norm(m):
    m = (m or "").upper()
    if m in ("KOSPI", "STK"):
        return "KOSPI"
    if m in ("KOSDAQ", "KOSDAQ GLOBAL", "KSQ"):
        return "KOSDAQ"
    if m in ("KONEX", "KNX"):
        return "KONEX"
    return m or ""


def date_dot(s):
    """'2026/12/30' → '2026-12-30' (표시용). 없으면 ''."""
    s = (s or "").strip()
    if not s or s == "-":
        return ""
    return s.replace("/", ".")


def compact(code, name, market, d="", reason="", price=None, chg=None, mcap=None, val=None, d2="", d3=""):
    o = {"c": code, "n": name, "m": market}
    if d:
        o["d"] = d
    if d2:
        o["d2"] = d2
    if d3:
        o["d3"] = d3
    if reason:
        o["r"] = reason
    if price is not None:
        o["p"] = price
    if chg is not None:
        o["chg"] = chg
    if mcap is not None:
        o["mv"] = mcap
    if val is not None:
        o["v"] = val
    return o


def fetch_universe():
    d = post({
        "bld": "dbms/MDC/STAT/standard/MDCSTAT01901",
        "locale": "ko_KR", "mktId": "ALL", "share": "1", "csvxls_isNo": "false",
    })
    out = []
    for x in rows_of(d):
        code = str(x.get("ISU_SRT_CD") or "").strip()
        name = str(x.get("ISU_ABBRV") or x.get("ISU_NM") or "").strip()
        if not code or not name:
            continue
        mkt = market_norm(x.get("MKT_TP_NM") or x.get("MKT_NM"))
        cert = str(x.get("KIND_STKCERT_TP_NM") or "")
        kind = "P" if ("우선주" in cert or "종류주권" in cert) else ""
        out.append([code, name, mkt, kind])
    return out


def fetch_risk(trade_date):
    """risk.json 본문(dict)을 돌려준다. 실패한 목록은 빈 배열로 둔다."""
    def base(bld, extra=None):
        p = {"bld": bld, "locale": "ko_KR", "mktId": "ALL", "money": "1",
             "otherUnit": "1", "share": "1", "prcDetailView": "1", "csvxls_isNo": "false"}
        if extra:
            p.update(extra)
        return rows_of(post(p))

    lists = {}

    # 관리종목
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT21401"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("FST_DESIGN_DD")), x.get("LIST_BZ_RSN_NM", ""),
            num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")), num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")),
        ))
    lists["supervised"] = lst

    # 투자주의 (주식만: inqTp=1)
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT22801",
                  {"inqTp": "1", "inqTpCd1": "01"}):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("DESIGN_DD")), x.get("SPOT_WTC_DTEC_DTL_TP_NM", ""),
            num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")), num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")),
        ))
    lists["attention"] = lst

    # 투자경고
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT23101"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("DESIGN_DD")), "", num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")),
            num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")), d2=date_dot(x.get("RELEASE_DD")),
        ))
    lists["warning"] = lst

    # 투자위험
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT23401"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("DESIGN_DD")), "", num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")),
            num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")), d2=date_dot(x.get("RELEAS_DD")),
        ))
    lists["danger"] = lst

    # 단기과열
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT22501"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("DESIGN_DD")), "", num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")),
            num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")), d2=date_dot(x.get("RELEAS_DD")),
        ))
    lists["overheat"] = lst

    # 매매거래정지 (현재 정지 중)
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT21201"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("HALT_DESNRELS_DDTM")), x.get("HALT_RSN_NM", ""),
            num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")), num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")),
            d2=date_dot(x.get("LST_TRD_DD")),
        ))
    lists["halt"] = lst

    # 투자주의환기종목 (코스닥)
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT21701"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM") or x.get("MKT_ID")),
            date_dot(x.get("MKTACT_ENFORCE_DD")), x.get("LIST_BZ_RSN_NM", ""),
            num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")), num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")),
        ))
    lists["caution"] = lst

    # 정리매매
    lst = []
    for x in base("dbms/MDC/STAT/issue/MDCSTAT23701"):
        lst.append(compact(
            str(x.get("ISU_CD", "")).strip(), x.get("ISU_NM", ""), market_norm(x.get("MKT_NM")),
            date_dot(x.get("STRT_DD")), x.get("DELIST_RSN_DSC", ""),
            num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")), num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL")),
            d2=date_dot(x.get("END_DD")), d3=date_dot(x.get("DELIST_SCHDL_DD")),
        ))
    lists["delisting"] = lst

    # 변동성완화장치(VI) 발동 — 최근 거래일 하루치를 종목별로 묶는다
    td = trade_date.strftime("%Y%m%d")
    vi_rows = base("dbms/MDC/STAT/issue/MDCSTAT22401", {
        "inqTpCd1": "01", "viKindCd": "ALL", "isuCd": "ALL", "isuCd2": "ALL",
        "param1isuCd_finder_stkisu1_0": "ALL", "strtDd": td, "endDd": td,
    })
    agg = {}
    for x in vi_rows:
        code = str(x.get("ISU_CD", "")).strip()
        if not code:
            continue
        o = agg.get(code)
        if not o:
            o = agg[code] = {
                "c": code, "n": x.get("ISU_NM", ""), "m": market_norm(x.get("MKT_NM")),
                "cnt": 0, "last": "", "kinds": [], "p": num(x.get("TDD_CLSPRC")),
                "chg": pct(x.get("FLUC_RT")), "mv": num(x.get("MKTCAP")), "v": num(x.get("ACC_TRDVAL")),
            }
        o["cnt"] += 1
        tm = str(x.get("VI_TG_TM") or "")
        if tm > o["last"]:
            o["last"] = tm
        k = str(x.get("VI_KIND_NM") or "")
        if k and k not in o["kinds"]:
            o["kinds"].append(k)
    vi = sorted(agg.values(), key=lambda z: (z["last"], z["cnt"]), reverse=True)
    lists["vi"] = vi

    return lists


def fetch_short(trade, uni_map):
    """공매도 거래 비중(최근 거래일)과 공매도 잔고 비중(최근 공시일)을 모은다."""
    td = trade.strftime("%Y%m%d")
    trade_rows = {}
    for mkt in ("STK", "KSQ"):
        try:
            d = post({
                "bld": "dbms/MDC/STAT/srt/MDCSTAT30101", "locale": "ko_KR",
                "searchType": "1", "mktId": mkt,
                "secugrpId": ["STMFRTSCIFDRFS", "SRSW", "BC"],
                "inqCond": "STMFRTSCIFDRFSSRSWBC", "trdDd": td,
                "share": "1", "money": "1", "csvxls_isNo": "false",
            })
        except Exception as e:  # noqa: BLE001
            print(f"[kr] short trade {mkt} 실패: {e}", file=sys.stderr)
            continue
        for x in rows_of(d):
            code = str(x.get("ISU_CD", "")).strip()
            if len(code) != 6:
                continue
            trade_rows[code] = {
                "wt": pct(x.get("TRDVOL_WT")),
                "sv": num(x.get("CVSRTSELL_TRDVOL")),
                "sa": num(x.get("CVSRTSELL_TRDVAL")),
            }
    # 공매도 잔고는 보고의무발생일 기준이라 최근 2~3거래일이 비어 있다 → 최근 값이 있는 날까지 거슬러 올라간다
    bal_rows, bal_date = {}, ""
    probe = trade
    for _ in range(8):
        got = {}
        for mkt in ("1", "2"):
            try:
                d = post({
                    "bld": "dbms/MDC/STAT/srt/MDCSTAT30501", "locale": "ko_KR",
                    "searchType": "1", "mktTpCd": mkt, "trdDd": probe.strftime("%Y%m%d"),
                    "share": "1", "money": "1", "csvxls_isNo": "false",
                })
            except Exception:  # noqa: BLE001
                continue
            for x in rows_of(d):
                code = str(x.get("ISU_CD", "")).strip()
                if len(code) != 6:
                    continue
                got[code] = {
                    "wt": pct(x.get("BAL_RTO")),
                    "qty": num(x.get("BAL_QTY")),
                    "amt": num(x.get("BAL_AMT")),
                }
        if got:
            bal_rows, bal_date = got, probe.strftime("%Y-%m-%d")
            break
        probe = probe - timedelta(days=1)
        while not is_trading_day(probe):
            probe = probe - timedelta(days=1)

    # 같은 거래일 전종목 시세(현재가·등락률·시가총액·거래대금)를 같이 넣어 화면에서 바로 쓸 수 있게 한다
    px_map = {}
    try:
        d = post({
            "bld": "dbms/MDC/STAT/standard/MDCSTAT01501", "locale": "ko_KR", "mktId": "ALL",
            "trdDd": td, "share": "1", "money": "1", "csvxls_isNo": "false",
        })
        for x in rows_of(d):
            code = str(x.get("ISU_SRT_CD", "")).strip()
            if len(code) == 6:
                px_map[code] = [num(x.get("TDD_CLSPRC")), pct(x.get("FLUC_RT")),
                                num(x.get("MKTCAP")), num(x.get("ACC_TRDVAL"))]
    except Exception as e:  # noqa: BLE001
        print(f"[kr] short 시세 실패: {e}", file=sys.stderr)

    codes = sorted(set(trade_rows) | set(bal_rows))
    out = []
    for c in codes:
        t = trade_rows.get(c, {})
        b = bal_rows.get(c, {})
        name = uni_map.get(c, (c,))[0]
        px = px_map.get(c, [None, None, None, None])
        out.append([c, name, t.get("wt"), t.get("sv"), t.get("sa"), b.get("wt"), b.get("qty"),
                    px[0], px[1], px[2], px[3]])
    return {"tradeDate": trade.strftime("%Y-%m-%d"), "balanceDate": bal_date, "rows": out}


def write_json(path, obj, pretty=False):
    d = os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        if pretty:
            json.dump(obj, fh, ensure_ascii=False, indent=1)
        else:
            json.dump(obj, fh, ensure_ascii=False, separators=(",", ":"))
        fh.write("\n")
    try:
        os.chmod(tmp, 0o644)
    except OSError:
        pass
    os.replace(tmp, path)


def main():
    now = kst_now()
    trade = last_trading_day(now)
    at_kst = now.strftime("%Y-%m-%d %H:%M KST")
    td_label = f"{trade.strftime('%Y-%m-%d')}({WD[trade.weekday()]})"

    print(f"[kr] now={at_kst} last_trading_day={td_label}")

    # 1) 종목 기본정보
    uni = fetch_universe()
    if len(uni) < 2000:
        print(f"[kr] universe too small ({len(uni)}) — 이전 파일 유지", file=sys.stderr)
        return 2
    write_json(os.path.join(OUT_DIR, "universe.json"), {
        "at": at_kst, "n": len(uni), "rows": uni,
    })
    print(f"[kr] universe.json rows={len(uni)}")

    # 2) 시장조치 목록
    lists = fetch_risk(trade)
    total = sum(len(v) for v in lists.values())
    print("[kr] lists: " + ", ".join(f"{k}={len(v)}" for k, v in lists.items()))
    if len(lists.get("supervised", [])) == 0 and len(lists.get("halt", [])) == 0:
        print("[kr] KRX 목록이 비어 있어 이전 risk.json 유지", file=sys.stderr)
        return 3
    write_json(os.path.join(OUT_DIR, "risk.json"), {
        "at": at_kst,
        "tradeDate": trade.strftime("%Y-%m-%d"),
        "tradeDateLabel": td_label,
        "source": "KRX 정보데이터시스템(data.krx.co.kr) 공개 목록",
        "lists": lists,
    })
    print(f"[kr] risk.json total={total}")

    # 3) 공매도 거래·잔고 비중
    uni_map = {r[0]: (r[1], r[2]) for r in uni}
    sh = fetch_short(trade, uni_map)
    write_json(os.path.join(OUT_DIR, "short.json"), {
        "at": at_kst, "tradeDate": sh["tradeDate"], "balanceDate": sh["balanceDate"], "rows": sh["rows"],
    })
    print(f"[kr] short.json rows={len(sh['rows'])} tradeDate={sh['tradeDate']} balanceDate={sh['balanceDate']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
