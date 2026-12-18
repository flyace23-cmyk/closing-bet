"""연구용 (일회성): 전 종목 분기·연간 영업이익을 DART '다중회사 주요계정'으로 받아 CSV로 저장.
GitHub Actions에서만 실행 (DART_KEY 비밀값 사용). 결과: records/research/dart_op.csv
키 값은 파일·로그에 남기지 않는다.

기본 동작은 지금까지와 같다 (codes.txt 가 있으면 그 종목만, 이미 받은 연도는 건너뜀).
과거 구간을 전 종목으로 다시 받을 때 (예: 2016~2022 선택기간):
  python tools/research/dart_op.py --all --years 2015-2022 --force --batch 100 \\
      --out records/research/swing_earn/dart_op_2015_2022.csv
  * --all    codes.txt 를 무시하고 현재 상장 전 종목
  * --codes-file  이 파일의 종목코드 ( --all 과 같이 주면 합집합 — 상장폐지 종목 추가 )
  * --years  받을 사업연도 범위 (2016년 YoY 를 보려면 2015 도 필요)
  * --force  이미 받은 연도도 다시 받는다 (새 --out 을 주면 자동으로 처음부터)
  * --batch  한 번에 넣을 회사 수 (DART 다중회사 API 최대 100)
"""
import os, sys, time, json, argparse
import pandas as pd
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import market_data as md
import info

ap = argparse.ArgumentParser()
ap.add_argument("--all", action="store_true", help="codes.txt 무시하고 현재 상장 전 종목")
ap.add_argument("--codes-file", default=None,
                help="이 파일의 종목코드만 받는다 (--all 보다 우선). 상장폐지 종목까지 넣을 때 쓴다")
ap.add_argument("--years", default=None, help="사업연도 범위 (예: 2015-2022). 기본 2015~2026")
ap.add_argument("--force", action="store_true", help="이미 받은 연도도 다시 받는다")
ap.add_argument("--batch", type=int, default=25, help="한 번에 넣을 회사 수 (최대 100)")
ap.add_argument("--out", default=None, help="저장할 CSV (기본 records/research/dart_op.csv)")
ap.add_argument("--workers", type=int, default=8)
ap.add_argument("--with-sales", action="store_true", help="영업이익과 함께 매출액 행도 저장 (느린 전략 A·B 매출 조건용)")
ap.add_argument("--names-file", default=None,
                help="{코드: 회사명} JSON. corpCode.xml 에 종목코드가 없는 상장폐지 회사를 이름으로 찾는다")
a = ap.parse_args()

OUT = os.path.join(ROOT, "records", "research"); os.makedirs(OUT, exist_ok=True)
L = md.all_stocks()
cm = info._corpmap()
codes = list(L.code)
cf = os.path.join(os.path.dirname(os.path.abspath(__file__)), "codes.txt")
if a.codes_file:                      # 상장폐지 종목까지 지정해서 받을 때
    extra = [x.strip() for x in open(a.codes_file) if x.strip()]
    # --all 과 함께 주면 '현재 상장 전 종목 + 이 파일' 합집합
    codes = list(dict.fromkeys(codes + extra)) if a.all else extra
elif os.path.exists(cf) and not a.all:   # 신호가 나온 종목만 (속도)
    codes = [x.strip() for x in open(cf) if x.strip()]
code_of = {cm[c]: c for c in codes if c in cm}      # corp_code → 우리가 요청한 종목코드
miss = [c for c in codes if c not in cm]
if miss and a.names_file:
    # 상장폐지 회사는 corpCode.xml 에서 stock_code 가 빠진 경우가 있다 → 회사명으로 찾는다 (이름이 하나만 맞을 때만)
    import io, re, zipfile
    names = json.load(open(a.names_file, encoding="utf-8"))
    z = zipfile.ZipFile(io.BytesIO(md.S.get("https://opendart.fss.or.kr/api/corpCode.xml",
                                            params=dict(crtfc_key=info.KEY), timeout=120).content))
    xml = z.read(z.namelist()[0]).decode("utf-8")
    by_name = {}
    for cc, nm in re.findall(r"<corp_code>(\d+)</corp_code>\s*<corp_name>([^<]*)</corp_name>", xml):
        by_name.setdefault(nm.strip(), []).append(cc)
    found = 0
    for c in miss:
        cands = by_name.get(str(names.get(c, "")).strip(), [])
        if len(cands) == 1 and cands[0] not in code_of:
            code_of[cands[0]] = c; found += 1
    print("이름으로 찾은 상장폐지 회사", found, "/", len(miss), flush=True)
corps = sorted(code_of)
print("종목", len(L), "요청", len(codes), "corp 매핑", len(corps), "batch", a.batch, flush=True)
if a.years:
    y0, y1 = (int(x) for x in a.years.split("-"))
else:
    y0, y1 = 2015, 2026
years = list(range(y0, y1 + 1))
rows, log = [], []
done_years = set()
f_all = a.out or os.path.join(OUT, "dart_op.csv")
if not os.path.isabs(f_all):
    f_all = os.path.join(ROOT, f_all)
os.makedirs(os.path.dirname(f_all), exist_ok=True)
if os.path.exists(f_all) and not a.force:      # 이어받기: 이미 받은 연도는 건너뜀
    old = pd.read_csv(f_all, dtype=str); rows = old.to_dict("records")
    done_years = {int(y) for y in old.bsns_year.unique()} - {2026}
    print("이미 받은 연도", sorted(done_years))
from concurrent.futures import ThreadPoolExecutor, as_completed
ACCTS = {"영업이익", "영업이익(손실)", "영업손실"}
if a.with_sales:                     # 매출액 (금융업은 '영업수익')
    ACCTS |= {"매출액", "수익(매출액)", "매출", "영업수익"}
B = max(1, min(int(a.batch), 100))
jobs = [(y, rc, b) for y in years if y not in done_years
        for rc in ["11013", "11012", "11014", "11011"] for b in range(0, len(corps), B)]
print("호출 수", len(jobs), flush=True)
def one(job):
    year, rc, b = job; t0 = time.time()
    for t in range(3):
        try:
            j = md.S.get("https://opendart.fss.or.kr/api/fnlttMultiAcnt.json",
                         params=dict(crtfc_key=info.KEY, corp_code=",".join(corps[b:b + B]), bsns_year=str(year), reprt_code=rc),
                         timeout=180).json()
            if j.get("status") in ("000", "013") or t == 2:
                return job, j, time.time() - t0
            time.sleep(20)            # 020(요청 제한) 등 → 잠깐 쉬고 다시
            continue
        except Exception:
            time.sleep(3)
    return job, None, time.time() - t0
got = {}   # (year, rc, b) -> rows
n = 0
with ThreadPoolExecutor(max(1, a.workers)) as ex:
    for f in as_completed([ex.submit(one, jb) for jb in jobs]):
        job, j, sec = f.result(); n += 1
        st = (j or {}).get("status")
        log.append(f"{job} {st}")
        print(n, job, st, f"{sec:.0f}s", flush=True)
        if j is None or st not in ("000", "013"):
            continue
        got[job] = [{k: r.get(k) for k in ["stock_code", "corp_code", "bsns_year", "reprt_code", "rcept_no", "fs_div",
                                           "sj_div", "account_nm", "thstrm_amount", "thstrm_add_amount",
                                           "frmtrm_amount", "frmtrm_add_amount"]}
                    for r in (j.get("list") or []) if r.get("account_nm", "").replace(" ", "") in ACCTS]
        for r in got[job]:            # 상장폐지 회사는 stock_code 가 비어 올 수 있다 → 요청한 코드로 채운다
            if not str(r.get("stock_code") or "").strip() and r.get("corp_code") in code_of:
                r["stock_code"] = code_of[r["corp_code"]]
        # 연도 단위로 다 받았으면 저장 (중간에 끊겨도 이어받기 가능)
        y = job[0]
        if all((y, rc, b) in got for rc in ["11013", "11012", "11014", "11011"] for b in range(0, len(corps), B)):
            rows += [r for (yy, _, _), rs in got.items() if yy == y for r in rs]
            for k in [k for k in got if k[0] == y]: del got[k]
            pd.DataFrame(rows).to_csv(f_all, index=False); print("저장", y, len(rows), flush=True)
pd.DataFrame(rows).to_csv(f_all, index=False)
open(os.path.join(OUT, "dart_op_log.txt"), "w").write("\n".join(log))
bad = [x for x in log if not x.endswith((" 000", " 013"))]
print("완료", len(rows), "실패 호출", len(bad), bad[:10])
