"""느린 실적 전략 A·B — DART CSV(영업이익 + 매출) → 종목별 분기 실적 표

입력: records/research/slow_earn/dart_*.csv (tools/research/dart_op.py --with-sales 결과, 여러 개 합침)
출력: records/research/slow_earn/cache/fund.pkl
  {종목코드: DataFrame[year, q, rcept(공시 접수일), fs, op(분기 단독 영업이익), sales(분기 단독 매출)]}
  + fund.json (커버리지 진단)

규칙 (사전등록 3장)
  - 분기 단독: Q1·Q2·Q3 = 그 보고서 당기 3개월 값, Q4 = 사업보고서 연간 − 3분기 누적 (같은 기준끼리만)
  - 종목마다 연결(CFS)/별도(OFS) 한 기준 고정 (값이 더 많은 쪽, 같으면 CFS) — earnings.py 와 같다
  - 같은 분기 정정공시가 여러 건이면 접수일이 가장 늦은 것 (그 날짜부터 쓴다 → 미래 정보 없음)
  - 접수일 = rcept_no 앞 8자리. 전략은 '접수일 다음 거래일'부터 쓴다
사용: python tools/slow_earn/fundamentals.py [csv ...]
"""
import os, sys, json, glob, pickle, collections
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
D = os.path.join(ROOT, "records", "research", "slow_earn")
OUT = os.path.join(D, "cache", "fund.pkl")
QMAP = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
OP = {"영업이익", "영업이익(손실)", "영업손실"}
SALES = {"매출액", "수익(매출액)", "매출", "영업수익"}


def _num(x):
    s = str(x if x is not None else "").replace(",", "").strip()
    if not s or s in ("-", "－", "nan"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def load(paths):
    df = pd.concat([pd.read_csv(p, dtype=str) for p in paths], ignore_index=True)
    df["acct"] = df.account_nm.fillna("").str.replace(" ", "")
    df["kind"] = df.acct.map(lambda a: "op" if a in OP else ("sales" if a in SALES else None))
    df = df[df.kind.notna() & df.reprt_code.isin(QMAP) & df.stock_code.fillna("").str.match(r"^\d{6}$")]
    df["q"] = df.reprt_code.map(QMAP)
    df["year"] = df.bsns_year.astype(int)
    df["rcept"] = df.rcept_no.fillna("").str[:8]
    df["cur"] = df.thstrm_amount.map(_num)
    df["cum"] = df.thstrm_add_amount.map(_num)
    # 매출 계정이 여러 개(매출액·영업수익)면 '매출액' 우선
    pri = {"매출액": 0, "수익(매출액)": 1, "매출": 2, "영업수익": 3}
    df["pri"] = df.acct.map(lambda a: pri.get(a, 0))
    df = df.sort_values(["stock_code", "year", "q", "fs_div", "kind", "rcept", "pri"],
                        ascending=[True, True, True, True, True, False, True])
    df = df.drop_duplicates(["stock_code", "year", "q", "fs_div", "kind"], keep="first")  # 늦은 공시 · 우선 계정
    return df


def build(df):
    have = df[df.kind == "op"].dropna(subset=["cur"]).groupby(["stock_code", "fs_div"]).size().unstack(fill_value=0)
    pick = {}
    for code, r in have.iterrows():
        c, o = r.get("CFS", 0), r.get("OFS", 0)
        pick[code] = "CFS" if c >= o and c > 0 else ("OFS" if o > 0 else None)
    out, diag = {}, collections.Counter()
    for code, g in df.groupby("stock_code"):
        fs = pick.get(code)
        if not fs:
            continue
        g = g[g.fs_div == fs]
        rows = {}
        for (y, q), h in g.groupby(["year", "q"]):
            rec = {"year": y, "q": q, "rcept": h.rcept.max(), "fs": fs}
            for kind in ("op", "sales"):
                r = h[h.kind == kind]
                rec[kind] = None if r.empty else r.cur.iloc[0]
                rec[kind + "_cum3"] = None
            rows[(y, q)] = rec
            rows[(y, q)]["_cum"] = {k: (h[h.kind == k].cum.iloc[0] if not h[h.kind == k].empty else None)
                                    for k in ("op", "sales")}
        cums = {k: v.pop("_cum") for k, v in rows.items()}
        recs = []
        for (y, q), rec in sorted(rows.items()):
            if q == 4:                                   # 연간 − 3분기 누적
                p = cums.get((y, 3))
                for kind in ("op", "sales"):
                    cum3 = p[kind] if p else None
                    if rec[kind] is None or cum3 is None:
                        diag[f"Q4 {kind} 계산 불가"] += 1
                        rec[kind] = None
                    else:
                        rec[kind] = rec[kind] - cum3
            rec.pop("op_cum3", None); rec.pop("sales_cum3", None)
            recs.append(rec)
        t = pd.DataFrame(recs)
        if len(t):
            out[code] = t
            diag["분기 행"] += len(t)
    return out, pick, diag


def main(paths):
    paths = paths or sorted(glob.glob(os.path.join(D, "dart_*.csv")))
    df = load(paths)
    fund, pick, diag = build(df)
    delist = set(x.strip() for x in open(os.path.join(ROOT, "records", "research", "swing_earn", "delist_codes.txt")) if x.strip())
    cov = collections.defaultdict(lambda: [0, 0])
    for code, t in fund.items():
        for y in t.dropna(subset=["op"]).year.unique():
            cov[int(y)][1 if code in delist else 0] += 1
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    pickle.dump(fund, open(OUT, "wb"))
    info = dict(csv=[os.path.relpath(p, ROOT) for p in paths], rows=int(len(df)), codes=len(fund),
                delisted_codes_with_data=sum(1 for c in fund if c in delist), delisted_total=len(delist),
                fs=dict(collections.Counter(v for v in pick.values() if v)), diag=dict(diag),
                coverage_by_year={y: dict(listed=v[0], delisted=v[1]) for y, v in sorted(cov.items())})
    json.dump(info, open(os.path.splitext(OUT)[0] + ".json", "w"), ensure_ascii=False, indent=1)
    print(json.dumps(info, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
