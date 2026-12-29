"""배당 늘린 흑자 기업 시험용 자료 받기 (GitHub Actions 전용, DART_KEY 비밀값 사용. 키는 파일·로그에 남기지 않는다)

1) 다중회사 주요계정(사업보고서): 영업이익·부채총계·자본총계 — 당기·전기·전전기, 현재 상장 + 상장폐지 회사
2) 배당에 관한 사항(alotMatter): 최근 3년 영업이익 흑자 + 부채비율 200% 이하인 회사만 — 현금배당금총액·주당 현금배당금
저장: records/research/dividend/annual_{연도}.csv, div_{연도}.csv, log.txt   사용: python tools/dividend/dart_div.py 2015-2025
"""
import io, json, os, re, sys, time, zipfile
from concurrent.futures import ThreadPoolExecutor
import pandas as pd, requests
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import market_data as md
import info
D = os.path.join(ROOT, "records", "research", "dividend"); SW = os.path.join(ROOT, "records", "research", "swing_earn")
API = "https://opendart.fss.or.kr/api/"; stop = [False]; log = []; why = {}
y0, y1 = (int(x) for x in sys.argv[1].split("-"))


def call(path, **p):
    for t in range(4):
        if stop[0]: return None
        try:
            j = requests.get(API + path, params=dict(crtfc_key=info.KEY, **p), timeout=(8, 90 if "Multi" in path else 15)).json(); st = j.get("status")
            if st == "000": return j.get("list") or []
            if st == "013": return []
            if st == "020": stop[0] = True; return None       # 하루 한도
            why[f"상태 {st}"] = why.get(f"상태 {st}", 0) + 1
        except Exception as e: why[type(e).__name__] = why.get(type(e).__name__, 0) + 1
        time.sleep(1 + 2 * t)
    return None


def multi(cs, y):
    """회사 묶음 한 번. 실패하면 반으로 쪼개 다시 (한 회사까지). 끝까지 실패한 회사는 lost 에 적는다."""
    r = call("fnlttMultiAcnt.json", corp_code=",".join(cs), bsns_year=str(y), reprt_code="11011")
    if r is not None or stop[0]: return r
    if len(cs) == 1: lost.append(cs[0]); return []
    h = len(cs) // 2; a, b = multi(cs[:h], y), multi(cs[h:], y)
    return None if a is None or b is None else a + b


lost = []
cm = info._corpmap(); codes = list(md.all_stocks().code)
delist = [x.strip() for x in open(f"{SW}/delist_codes.txt") if x.strip()]; names = json.load(open(f"{SW}/delist_names.json", encoding="utf-8"))
codes = list(dict.fromkeys(codes + delist)); of = {cm[c]: c for c in codes if c in cm}
z = zipfile.ZipFile(io.BytesIO(md.S.get(API + "corpCode.xml", params=dict(crtfc_key=info.KEY), timeout=120).content)); by = {}
for cc, nm in re.findall(r"<corp_code>(\d+)</corp_code>\s*<corp_name>([^<]*)</corp_name>", z.read(z.namelist()[0]).decode("utf-8")): by.setdefault(nm.strip(), []).append(cc)
for c in codes:
    if c not in cm:
        k = by.get(str(names.get(c, "")).strip(), [])
        if len(k) == 1 and k[0] not in of: of[k[0]] = c
corps = sorted(of); print("회사", len(codes), "DART 연결", len(corps), flush=True)
num = lambda x: pd.to_numeric(str(x).replace(",", ""), errors="coerce")
OP, KEEP = {"영업이익", "영업이익(손실)", "영업손실"}, {"부채총계", "자본총계"}
for y in range(y0, y1 + 1):
    fa, fd = f"{D}/annual_{y}.csv", f"{D}/div_{y}.csv"
    if not os.path.exists(fa):
        with ThreadPoolExecutor(6) as ex: rs = list(ex.map(lambda b: multi(corps[b:b + 100], y), range(0, len(corps), 100)))
        bad = sum(r is None for r in rs); rows = []
        for r in (x for q in rs if q for x in q):
            a = r.get("account_nm", "").replace(" ", "")
            if a in OP or a in KEEP: rows.append([of.get(r["corp_code"]), r["corp_code"], y, r["rcept_no"], r.get("fs_div"), "영업이익" if a in OP else a, num(r.get("thstrm_amount")), num(r.get("frmtrm_amount")), num(r.get("bfefrmtrm_amount"))])
        log.append(f"{y} 연간 줄 {len(rows)} 실패 묶음 {bad} 못 받은 회사 {len(lost)} 이유 {why}"); lost.clear(); why.clear(); print(log[-1], flush=True)
        if bad or stop[0]: break
        pd.DataFrame(rows, columns="code corp year rcept_no fs acc y0 y1 y2".split()).drop_duplicates(["corp", "fs", "acc"]).to_csv(fa, index=False)
    if os.path.exists(fd): continue
    a = pd.read_csv(fa, dtype={"code": str, "corp": str, "rcept_no": str}); a["cfs"] = a.fs == "CFS"
    a = a[a.fs == a.groupby("corp").cfs.transform("any").map({True: "CFS", False: "OFS"})]       # 연결 우선
    w = a.pivot(index="corp", columns="acc", values="y0"); o = a[a.acc == "영업이익"].set_index("corp")
    good = [c for c in o.index if min(o.y0[c], o.y1[c], o.y2[c]) > 0 and w["자본총계"].get(c, 0) > 0 and w["부채총계"].get(c, 9e99) <= 2 * w["자본총계"][c]]
    fp = f"{D}/part_{y}.json"; got = json.load(open(fp)) if os.path.exists(fp) else {}      # 받은 회사는 남겨 두고 이어 받기
    t0, left = time.time(), [c for c in good if c not in got]
    for w_ in (5, 4, 4, 3, 3, 2):                       # 끊긴 회사만 접속 수를 줄여 다시
        with ThreadPoolExecutor(w_) as ex: r_ = list(ex.map(lambda c: call("alotMatter.json", corp_code=c, bsns_year=str(y), reprt_code="11011"), left))
        got.update({c: r for c, r in zip(left, r_) if r is not None}); left = [c for c in left if c not in got]
        if not left or stop[0]: break
        print(y, "남은 회사", len(left), round(time.time() - t0), "초", flush=True); time.sleep(15)
    json.dump(got, open(fp, "w"))
    rs = [got.get(c) for c in good]
    bad = sum(r is None for r in rs); rows = [[of.get(c), c, y, r.get("rcept_no"), r.get("se"), r.get("stock_knd"), r.get("thstrm"), r.get("frmtrm"), r.get("lwfr")] for c, q in zip(good, rs) if q for r in q if "배당금" in str(r.get("se"))]
    log.append(f"{y} 배당 대상 {len(good)} 줄 {len(rows)} 실패 {bad} 한도 {stop[0]} {time.time() - t0:.0f}초 이유 {why} 실패 회사 {[of.get(c) for c in left][:40]}"); why.clear(); print(log[-1], flush=True)
    if stop[0]: break
    if bad > len(good) * .01: continue
    pd.DataFrame(rows, columns="code corp year rcept_no se knd y0 y1 y2".split()).to_csv(fd, index=False); os.remove(fp)
open(f"{D}/log.txt", "a").write(time.strftime("[%Y-%m-%d %H:%M]\n") + "\n".join(log) + "\n")
