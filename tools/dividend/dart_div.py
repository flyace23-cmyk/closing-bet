"""배당 늘린 흑자 기업 시험용 자료 받기 (GitHub Actions 전용, DART_KEY 비밀값 사용. 키는 파일·로그에 남기지 않는다)

1) 다중회사 주요계정(사업보고서): 영업이익·부채총계·자본총계 — 당기·전기·전전기, 현재 상장 + 상장폐지 회사
2) 배당에 관한 사항(alotMatter): 최근 3년 영업이익 흑자 + 부채비율 200% 이하인 회사만 — 현금배당금총액·주당 현금배당금
저장: records/research/dividend/annual_{연도}.csv, div_{연도}.csv, log.txt   사용: python tools/dividend/dart_div.py 2015-2025
"""
import io, json, os, re, sys, time, zipfile
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import market_data as md
import info
D = os.path.join(ROOT, "records", "research", "dividend"); SW = os.path.join(ROOT, "records", "research", "swing_earn")
API = "https://opendart.fss.or.kr/api/"; stop = [False]; log = []
y0, y1 = (int(x) for x in sys.argv[1].split("-"))


def call(path, **p):
    for t in range(4):
        if stop[0]: return None
        try:
            j = md.S.get(API + path, params=dict(crtfc_key=info.KEY, **p), timeout=180).json(); st = j.get("status")
            if st == "000": return j.get("list") or []
            if st == "013": return []
            if st == "020": stop[0] = True; return None       # 하루 한도
        except Exception: pass
        time.sleep(3 * (t + 1))
    return None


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
        with ThreadPoolExecutor(6) as ex: rs = list(ex.map(lambda b: call("fnlttMultiAcnt.json", corp_code=",".join(corps[b:b + 100]), bsns_year=str(y), reprt_code="11011"), range(0, len(corps), 100)))
        bad = sum(r is None for r in rs); rows = []
        for r in (x for q in rs if q for x in q):
            a = r.get("account_nm", "").replace(" ", "")
            if a in OP or a in KEEP: rows.append([of.get(r["corp_code"]), r["corp_code"], y, r["rcept_no"], r.get("fs_div"), "영업이익" if a in OP else a, num(r.get("thstrm_amount")), num(r.get("frmtrm_amount")), num(r.get("bfefrmtrm_amount"))])
        log.append(f"{y} 연간 줄 {len(rows)} 실패 묶음 {bad}"); print(log[-1], flush=True)
        if bad: break
        pd.DataFrame(rows, columns="code corp year rcept_no fs acc y0 y1 y2".split()).drop_duplicates(["corp", "fs", "acc"]).to_csv(fa, index=False)
    if os.path.exists(fd): continue
    a = pd.read_csv(fa, dtype={"code": str, "corp": str, "rcept_no": str}); a["cfs"] = a.fs == "CFS"
    a = a[a.fs == a.groupby("corp").cfs.transform("any").map({True: "CFS", False: "OFS"})]       # 연결 우선
    w = a.pivot(index="corp", columns="acc", values="y0"); o = a[a.acc == "영업이익"].set_index("corp")
    good = [c for c in o.index if min(o.y0[c], o.y1[c], o.y2[c]) > 0 and w["자본총계"].get(c, 0) > 0 and w["부채총계"].get(c, 9e99) <= 2 * w["자본총계"][c]]
    with ThreadPoolExecutor(8) as ex: rs = list(ex.map(lambda c: call("alotMatter.json", corp_code=c, bsns_year=str(y), reprt_code="11011"), good))
    bad = sum(r is None for r in rs); rows = [[of.get(c), c, y, r.get("rcept_no"), r.get("se"), r.get("stock_knd"), r.get("thstrm"), r.get("frmtrm"), r.get("lwfr")] for c, q in zip(good, rs) if q for r in q if "배당금" in str(r.get("se"))]
    log.append(f"{y} 배당 대상 {len(good)} 줄 {len(rows)} 실패 {bad} 한도 {stop[0]}"); print(log[-1], flush=True)
    if stop[0] or bad > len(good) * .02: break
    pd.DataFrame(rows, columns="code corp year rcept_no se knd y0 y1 y2".split()).to_csv(fd, index=False)
open(f"{D}/log.txt", "a").write(time.strftime("[%Y-%m-%d %H:%M]\n") + "\n".join(log) + "\n")
