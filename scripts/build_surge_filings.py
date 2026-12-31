#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""급등포착기(surge/index.html)용 SEC 공시 스냅샷(surge/filings.json)을 만든다.

무엇을 하나:
  - 저가주 유니버스(트레이딩뷰 스캐너 $0.30~$10)의 티커→CIK 표(surge/ciks.json)를 이용해
    data.sec.gov/submissions/CIK##########.json 에서 최근 150일 공시 목록을 받는다.
  - 그중 나스닥·뉴욕·아멕스 상장사가 자주 내는 공시(8-K, 10-Q, 10-K, 6-K, S-1, S-3, 424B, 25-NSE 등)의
    원문 문서를 받아(앞 350KB 까지만) 키워드(ATM·ELOC·역분할·상장폐지·계속기업 등)를 찾고
    '호재 +2 ~ 악재 -2' 점수와 규칙 기반 한국어 2~3줄 자동 요약, 원문 핵심 문장 발췌를 만든다.
  - 외부 LLM 크레딧 없이 만드는 '자동 요약(규칙 기반)'이다. 없는 내용은 지어내지 않는다.

사용: python3 scripts/build_surge_filings.py [--limit N] [--refresh]
캐시: $WORKSPACE/web-app/.surge-meta/sec_progress.json
"""
import json, os, re, sys, time, threading, subprocess, datetime, urllib.request
import concurrent.futures as cf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE_DIR = os.path.join(os.path.dirname(ROOT), ".surge-meta")
os.makedirs(CACHE_DIR, exist_ok=True)
PROG = os.path.join(CACHE_DIR, "sec_progress.json")
OUT = os.path.join(ROOT, "surge", "filings.json")
CIKS = os.path.join(ROOT, "surge", "ciks.json")
SEC_UA = "SurgeMetaSnapshot/1.0 (personal research; contact: moonsongmi4@gmail.com)"
KST = datetime.timezone(datetime.timedelta(hours=9))
REFRESH = "--refresh" in sys.argv
LIMIT = 0
for i, a in enumerate(sys.argv):
    if a == "--limit" and i + 1 < len(sys.argv):
        LIMIT = int(sys.argv[i + 1])

DAYS = 150          # 이 기간 안의 공시만 싣는다
MAX_FILINGS = 4     # 종목당 최대 공시 수
MAX_DOC_BYTES = 350000
MAX_AGE_H = 20

# 형식별 기본 점수/설명 (호재 +2 ~ 악재 -2). 8-K 는 items 로 더 자세히 나눈다.
FORM_RULES = {
    "424B5": (-2.0, "증권 발행 예비설명서(424B5)", "증권 발행 예비설명서가 나왔어요. 신주 발행·ATM 판매로 물량 부담(희석)이 생길 수 있어요."),
    "424B4": (-2.0, "증권 발행 예비설명서(424B4)", "증권 발행 예비설명서가 나왔어요. 신주 발행으로 물량 부담(희석)이 생길 수 있어요."),
    "424B3": (-2.0, "증권 발행 예비설명서(424B3)", "증권 발행 예비설명서(424B3)가 제출됐어요. 신주 발행·ATM 판매로 희석 부담이 생길 수 있어요."),
    "424B1": (-1.5, "증권 발행 예비설명서(424B1)", "증권 발행 예비설명서가 제출됐어요. 자금 조달·희석 가능성을 확인하세요."),
    "S-1": (-1.5, "신규 증권 등록(S-1)", "신규 증권 등록신고서(S-1)가 제출됐어요. 증자·희석 가능성을 열어 두는 공시예요."),
    "S-1/A": (-1.5, "신규 증권 등록 정정(S-1/A)", "S-1 정정 신고서가 제출됐어요. 발행 규모·가격 조건을 원문에서 확인하세요."),
    "S-3": (-1.0, "증권 등록(셸프, S-3)", "셸프 등록(S-3)이 제출돼 필요할 때 신주를 팔 수 있는 상태가 됐어요(희석 여지)."),
    "S-3/A": (-1.0, "증권 등록 정정(셸프, S-3/A)", "S-3 정정 신고서가 제출됐어요."),
    "F-1": (-1.5, "외국기업 증권 등록(F-1)", "외국기업 신규 증권 등록(F-1)이 제출됐어요. 증자·희석 가능성이 있어요."),
    "F-3": (-1.0, "외국기업 셸프 등록(F-3)", "외국기업 셸프 등록(F-3)이 제출돼 신주 발행 여지가 생겼어요."),
    "S-8": (-0.5, "임직원 주식보상 등록(S-8)", "임직원·이사에게 주식보상(스톡옵션 등)을 주기 위한 등록이에요. 소폭의 희석 요인이에요."),
    "25-NSE": (-2.0, "상장폐지 통보(25-NSE)", "거래소가 상장 폐지를 통보(25-NSE)했어요. 매우 위험한 신호예요."),
    "NT 10-Q": (-1.0, "분기보고서 제출 지연(NT 10-Q)", "분기보고서(10-Q) 제출이 늦어진다고 알렸어요. 회계·내부통제 문제일 수 있어요."),
    "NT 10-K": (-1.0, "사업보고서 제출 지연(NT 10-K)", "사업보고서(10-K) 제출이 늦어진다고 알렸어요."),
    "10-Q": (0.0, "분기 보고서(10-Q)", "분기 실적 보고서예요. 매출·영업손익·현금 사정이 어땠는지 원문에서 확인하세요."),
    "10-K": (0.0, "연간 보고서(10-K)", "연간 실적·사업 보고서예요. 매출·손익·위험 요인을 원문에서 확인하세요."),
    "6-K": (0.0, "외국기업 수시 공시(6-K)", "외국 기업의 수시 공시예요. 내용에 따라 호재·악재가 갈려요."),
    "DEF 14A": (0.0, "주주총회 안내서(DEF 14A)", "주주총회 안건 안내서예요. 병합·증자·임원 선임 안건이 있는지 확인하세요."),
    "PRE 14A": (0.0, "주주총회 안내서(PRE 14A)", "주주총회 안건 예고 문서예요."),
    "SC 13G": (0.0, "대량보유 신고(SC 13G)", "기관·큰손이 5% 이상 지분을 신고했어요(수동 투자 성격)."),
    "SC 13G/A": (0.0, "대량보유 변동(SC 13G/A)", "5% 이상 지분 보유 변동 신고예요."),
    "SC 13D": (0.5, "대량보유 신고(SC 13D)", "5% 이상 지분을 적극적 목적으로 신고했어요(경영 참여 가능)."),
    "4": (0.0, "임원 지분 변동(Form 4)", "임원·이사의 주식 보유 변동 신고예요."),
    "3": (0.0, "임원 지분 신고(Form 3)", "새 임원·이사의 초기 지분 신고예요."),
    "8-K": (0.0, "수시 공시(8-K)", "중요한 회사 소식을 수시로 알리는 8-K 공시예요."),
    "8-K/A": (0.0, "수시 공시 정정(8-K/A)", "앞서 낸 8-K 공시의 정정본이에요."),
}
# 8-K 항목별 점수/설명
ITEM_RULES = {
    "1.01": (1.0, "중요 계약 체결", "회사가 중요한 계약·협약을 체결했다고 공시했어요. 계약 상대·금액·조건을 원문에서 확인하세요."),
    "1.02": (-1.0, "중요 계약 종료", "중요 계약이 끝났다고 공시했어요. 매출에 영향이 있을 수 있어요."),
    "2.02": (0.5, "실적 발표", "실적(매출·손익)을 발표했어요. 숫자가 좋은지 원문·보도로 확인하세요."),
    "2.03": (-1.0, "직접 채무 부담", "새 부채·의무를 지는 계약을 체결했다고 공시했어요."),
    "2.05": (-1.5, "구조조정 비용", "구조조정·감원 관련 비용을 공시했어요."),
    "2.06": (-1.5, "자산 손상", "자산 손상(가치 하락)을 공시했어요."),
    "3.01": (-2.0, "상장 통지·기준 미달", "거래소에서 상장 기준 미달·상장폐지 관련 통지를 받았다고 공시했어요. 대표적인 위험 신호예요."),
    "3.02": (-2.0, "주식 발행(유상증자·사모)", "등록되지 않은 새 주식을 발행(사모·전환 등)했다고 공시했어요. 주식 수가 늘어 기존 주주 지분이 희석돼요."),
    "3.03": (-1.0, "주주 권리 변경", "주주 권리(액면·의결권 등)가 바뀌는 조치를 공시했어요. 병합(역분할)과 함께 나오기도 해요."),
    "4.01": (-0.5, "감사인 변경", "회계 감사인이 바뀌었다고 공시했어요."),
    "5.02": (0.0, "임원·이사 변경", "임원·이사가 바뀌었다고 공시했어요."),
    "5.03": (-0.5, "정관 변경", "정관(회사 규칙)이 바뀌었다고 공시했어요. 주식 병합·발행 권한 변경이 포함될 수 있어요."),
    "7.01": (0.5, "회사 소식 공시(Reg FD)", "회사가 투자자에게 소식을 알리는 공시예요. 보도자료·발표 내용을 확인하세요."),
    "8.01": (0.5, "기타 중요 사건", "기타 중요 사건을 공시했어요. 내용을 원문에서 확인하세요."),
}
# 원문 키워드 → (플래그, 점수 상한/하한, 라벨, 이유)
KEY_RULES = [
    ("eloc", re.compile(r"equity\s+line\s+of\s+credit|equity\s+purchase\s+agreement", re.I), -2.0, "ELOC(지분매입약정)", "ELOC(지분매입약정) 문구가 원문에 있어요 — 필요할 때마다 신주를 팔 수 있는 희석 장치예요."),
    ("atm", re.compile(r"at[- ]the[- ]market(?:\s+offering|\s+program|\s+sales|\s+issuance)?", re.I), -2.0, "ATM(시장가 발행)", "ATM(at-the-market) 문구가 원문에 있어요 — 시장에서 수시로 신주를 팔 수 있어요."),
    ("rso", re.compile(r"registered\s+direct\s+offering|private\s+placement|securities\s+purchase\s+agreement|note\s+purchase\s+agreement|convertible\s+(?:promissory\s+)?note|equity\s+distribution\s+agreement", re.I), -2.0, "사모·전환증권", "사모·직접발행·전환증권(증자) 관련 문구가 원문에 있어요 — 희석 부담이 있어요."),
    ("rs", re.compile(r"reverse\s+(?:stock\s+)?split|share\s+consolidation", re.I), -1.0, "역분할(병합)", "역분할(주식 병합) 문구가 원문에 있어요 — 주식을 합쳐 가격을 올리는 조치예요."),
    ("delist", re.compile(r"non[- ]?compliance|minimum\s+bid\s+price|delist(?:ing|ed)?|notice\s+of\s+delisting|listing\s+rule", re.I), -2.0, "상장 기준 미달", "상장 기준 미달·상장폐지 관련 문구가 원문에 있어요."),
    ("going", re.compile(r"going\s+concern", re.I), -1.0, "계속기업 의문", "계속기업(going concern) 의문 문구가 원문에 있어요 — 자금 사정이 빠듯하다는 신호예요."),
    ("warrant", re.compile(r"warrant(s)?\s+(?:exercise|agreement|inducement)|pre-?funded\s+warrant", re.I), -0.5, "워런트", "워런트(추가 매수 권리) 관련 문구가 원문에 있어요 — 행사되면 주식 수가 늘어요."),
]
# 핵심 문장 발췌에 쓰는 단어
EX_KEYS = re.compile(r"(offering|proceeds|shares of common stock|reverse stock split|delist|compliance|going concern|purchase agreement|equity line|at the market|revenue|net loss|net income|agreement|contract|award|FDA|clinical|warrant|dividend|acquisition|merger|credit facility|loan)", re.I)


def http_json(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": SEC_UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def curl_doc(url, limit=MAX_DOC_BYTES):
    r = subprocess.run(["curl", "-s", "-m", "30", "-L", "-A", SEC_UA, url], capture_output=True)
    return r.stdout[:limit]


def strip_html(html):
    s = html.decode("utf-8", "replace")
    s = re.sub(r"<script.*?</script>|<style.*?</style>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    for a, b in (("&nbsp;", " "), ("&#160;", " "), ("&amp;", "&"), ("&#8217;", "'"), ("&rsquo;", "'"),
                 ("&#8220;", '"'), ("&#8221;", '"'), ("&#8211;", "-"), ("&#8212;", "-"), ("&quot;", '"'),
                 ("&ldquo;", '"'), ("&rdquo;", '"'), ("&lsquo;", "'"), ("&mdash;", "-"), ("&ndash;", "-"), ("&rsquo;", "'")):
        s = s.replace(a, b)
    s = re.sub(r"&#\d+;", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def find_excerpt(txt):
    """XBRL 숫자 잡음을 건너뛰고 키워드가 든 첫 문장을 짧게 발췌."""
    # 첫 'Item' 또는 'FORM 8-K' 이후부터
    m = re.search(r"(FORM\s+(?:8-K|10-Q|10-K|S-1|S-3|424B\d?|6-K)|Item\s+\d\.\d\d)", txt, re.I)
    body = txt[m.start():] if m else txt
    # 문장 후보: 마침표/세미콜론 뒤 대문자. 너무 짧은 조각(숫자·태그 잔해) 제외
    parts = re.split(r"(?<=[.;])\s+(?=[A-Z(])", body[:120000])
    for p in parts:
        p = p.strip()
        if len(p) < 50 or len(p) > 400:
            continue
        if not re.search(r"[A-Za-z]{4,}\s+[A-Za-z]{3,}", p):
            continue
        if re.search(r"^(true|false)\b", p) or re.search(r"\b\d{10}\b", p[:80]):
            continue
        if re.match(r"^(If this Form|Form 6-K|Form 20-F|As indicated|Check the appropriate|Indicate by check|If an emerging|Title of each class|Securities registered|If the registrant)", p):
            continue
        if re.search(r"post-effective amendment|Rule 462|check mark|emerging growth company", p, re.I):
            continue
        if EX_KEYS.search(p):
            q = re.sub(r"\s+", " ", p)
            return q[:190] + ("…" if len(q) > 190 else "")
    return ""


KEY_FORMS = ("8-K", "8-K/A", "6-K", "6-K/A", "25-NSE")          # 수시 공시: 모든 키워드 검사
KEY_OFFER_FORMS = ("424B5", "424B4", "424B3", "424B1", "S-1", "S-1/A", "S-3", "S-3/A", "F-1", "F-3")  # 증권신고서: ATM·ELOC·사모만
OFFER_KEYS = ("atm", "eloc", "rso")
ANNUAL_FORMS = ("10-K", "10-K/A", "10-Q", "10-Q/A")             # 정기보고서: going concern 만
NO_EXCERPT = ("10-Q", "10-K", "10-Q/A", "10-K/A", "DEF 14A", "PRE 14A", "S-8", "SC 13G", "SC 13G/A", "4", "3", "5")


def analyze_filing(form, items, date, txt):
    """→ (score, kind, reason, summary, excerpt, flags)"""
    flags = []
    if form == "8-K" or form == "8-K/A":
        it = [x.strip() for x in (items or "").split(",") if x.strip()]
        cand = [ITEM_RULES[x] for x in it if x in ITEM_RULES]
        if cand:
            # 가장 강한(절댓값이 큰) 항목이 대표. 나머지는 요약에 포함.
            rep = max(cand, key=lambda c: abs(c[0]))
            score, kind, reason = rep[0], rep[1], rep[2]
            others = [c[1] for c in cand if c is not rep]
            if others:
                kind = kind + " 외 " + (", ".join(others[:3]))
        else:
            score, kind, reason = FORM_RULES["8-K"]
    elif form in FORM_RULES:
        score, kind, reason = FORM_RULES[form]
    else:
        score, kind, reason = 0.0, form, "공시가 제출됐어요. 원문에서 내용을 확인하세요."

    # 원문 키워드 보정 — 8-K·증권신고서·6-K 같은 수시 공시에만 적용한다.
    # (10-K/10-Q·주총안내서는 위험요인 문구가 늘 들어 있어 오탐이 많다. 'going concern' 만 예외로 플래그.)
    hit_notes = []
    if txt:
        if form in KEY_FORMS or form in KEY_OFFER_FORMS:
            # 증권신고서(424B·S-1·S-3)는 위험요인 보일러플레이트가 많아 ATM·ELOC·사모 문구만 본다.
            allow = None if form in KEY_FORMS else OFFER_KEYS
            for key, rx, sc, lb, why in KEY_RULES:
                if allow is not None and key not in allow:
                    continue
                if rx.search(txt):
                    flags.append(key)
                    if sc < score:  # 점수는 더 나쁜 쪽으로만 보정
                        score = sc
                        kind = lb
                        reason = why
                    hit_notes.append(lb)
        elif form in ANNUAL_FORMS and re.search(r"going\s+concern", txt, re.I):
            flags.append("going")

    score = max(-2.0, min(2.0, round(score * 2) / 2.0))
    ex = find_excerpt(txt) if (txt and form not in NO_EXCERPT) else ""
    summ = reason
    if hit_notes and hit_notes[0] not in (kind or ""):
        summ += " 원문에서 " + "·".join(hit_notes[:2]) + " 문구가 발견됐어요."
    return score, kind, reason, summ, ex, flags


def run_one(sym, cik):
    rec = {"f": [], "_ts": time.time()}
    try:
        d = http_json("https://data.sec.gov/submissions/CIK%010d.json" % cik, timeout=30)
    except Exception:
        rec["_err"] = "submissions"
        return rec
    recent = ((d.get("filings") or {}).get("recent")) or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    items = recent.get("items") or []
    accs = recent.get("accessionNumber") or []
    docs = recent.get("primaryDocument") or []
    cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=DAYS)).strftime("%Y-%m-%d")
    flags = {}
    n_doc = 0
    for i in range(min(len(forms), 400)):
        form = str(forms[i] or "")
        dt = str(dates[i] or "")
        if dt < cutoff:
            continue
        base = form.split("/")[0] if form else ""
        if form not in FORM_RULES and base not in FORM_RULES:
            continue
        # 관심 없는 소형 공시는 건너뛴다
        if form in ("4", "3", "5", "S-8") and len(rec["f"]) >= 2:
            continue
        acc = str(accs[i] or "")
        doc = str(docs[i] or "")
        txt = ""
        if doc and n_doc < 3:  # 문서 본문은 종목당 최대 3개만 받는다
            accn = acc.replace("-", "")
            url = "https://www.sec.gov/Archives/edgar/data/%d/%s/%s" % (cik, accn, doc)
            try:
                raw = curl_doc(url)
                txt = strip_html(raw)
            except Exception:
                txt = ""
            n_doc += 1
            time.sleep(0.08)
        score, kind, reason, summ, ex, fl = analyze_filing(form, str(items[i] or ""), dt, txt)
        for f in fl:
            if f not in flags:
                flags[f] = dt
        entry = {"d": dt, "form": form, "items": str(items[i] or ""), "acc": acc, "doc": doc,
                 "sc": score, "k": kind, "why": summ}
        if ex:
            entry["ex"] = ex
        if fl:
            entry["fl"] = fl
        rec["f"].append(entry)
        if len(rec["f"]) >= MAX_FILINGS:
            break
    rec["flags"] = flags
    return rec


def main():
    cikmap = json.load(open(CIKS, encoding="utf-8"))
    meta = json.load(open(os.path.join(ROOT, "surge", "meta.json"), encoding="utf-8"))
    syms = list((meta.get("t") or {}).keys())
    if LIMIT:
        syms = syms[:LIMIT]
    prog = {"ts": 0, "done": {}}
    if os.path.exists(PROG) and not REFRESH:
        try:
            prog = json.load(open(PROG, encoding="utf-8"))
        except Exception:
            pass
    done = prog.get("done") or {}
    todo = [s for s in syms if (s not in done) or (time.time() - (done[s].get("_ts") or 0) > MAX_AGE_H * 3600)]
    print("SEC 공시: 전체", len(syms), "새로 받을", len(todo))
    t0 = time.time()
    lock = threading.Lock()
    cnt = {"n": 0}

    def work(s):
        cik = cikmap.get(s)
        if not cik:
            rec = {"f": [], "flags": {}, "_ts": time.time()}
        else:
            try:
                rec = run_one(s, cik)
            except Exception as e:
                rec = {"f": [], "flags": {}, "_ts": time.time(), "_err": str(e)[:60]}
        with lock:
            done[s] = rec
            cnt["n"] += 1
            if cnt["n"] % 50 == 0:
                prog["ts"] = time.time()
                prog["done"] = done
                json.dump(prog, open(PROG, "w", encoding="utf-8"), ensure_ascii=False)
                print("   … %d/%d (%.0fs)" % (cnt["n"], len(todo), time.time() - t0), flush=True)

    with cf.ThreadPoolExecutor(max_workers=5) as ex:
        list(ex.map(work, todo))

    prog["ts"] = time.time()
    prog["done"] = done
    json.dump(prog, open(PROG, "w", encoding="utf-8"), ensure_ascii=False)

    out = {}
    for s in syms:
        r = done.get(s) or {}
        fs = []
        for e in r.get("f") or []:
            fs.append({k: v for k, v in e.items() if k in ("d", "form", "items", "acc", "doc", "sc", "k", "why", "ex", "fl")})
        fl = r.get("flags") or {}
        if fs or fl:
            out[s] = {"f": fs, "flags": fl}
    now = time.time()
    obj = {"generatedAt": int(now * 1000),
           "generatedAtKst": datetime.datetime.fromtimestamp(now, KST).strftime("%Y-%m-%d %H:%M KST"),
           "days": DAYS,
           "source": "SEC EDGAR data.sec.gov/submissions + 원문 문서 키워드 분석(규칙 기반 자동 요약)",
           "t": out}
    json.dump(obj, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("filings.json:", os.path.getsize(OUT), "bytes, 종목", len(out), "/", len(syms))


if __name__ == "__main__":
    main()
