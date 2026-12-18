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


SALES_X = 300   # 보고서 매출이 그 회사 다른 보고서 매출 중앙값의 300배 이상
OP_X = 300      # 영업이익 절댓값이 그 회사 다른 보고서 영업이익 절댓값 중앙값의 300배 이상
ABS_MAX = 1e15  # 1,000조 원
OP_OVER_SALES = 3  # 그리고 같은 보고서 매출 절댓값의 3배 이상 (또는 매출 없음)


def flag_unit_errors(df):
    """실적 오류 처리 규칙 (2026-12-18, 사전등록 변경 기록 참고)

    DART 응답에 원·천원·백만원 단위가 섞여 값이 1,000배·1,000,000배로 들어온 보고서가 있다.
    한 보고서(종목·연도·분기·연결/별도)를 '명백한 오류'로 보는 조건:
      (가) 매출(당기 3개월 또는 누적)이 그 회사 다른 보고서 매출(당기) 중앙값의 300배 이상
      (나) 영업이익(당기 또는 누적) 절댓값이 그 회사 다른 보고서 영업이익 절댓값 중앙값의 300배 이상이고,
           같은 보고서 매출 절댓값의 3배 이상(매출 없으면 이 조건만으로)
    오류 보고서는 매출·영업이익(당기·누적) 모두 '없음' 처리 → 그 분기가 들어가는 YoY·TTM·Q4 계산도 없음.
    비교 중앙값은 그 보고서보다 '먼저 접수된' 같은 회사 보고서만 쓴다(미래 정보 없음), 4개 이상일 때.
    4개 미만이면 절댓값 1,000조 원 이상만 오류로 본다(실제로 나올 수 없는 값).
    """
    flags = []
    df = df.copy()
    for (code, fs), g in df.groupby(["stock_code", "fs_div"]):
        rep = {}
        for (y, q), h in g.groupby(["year", "q"]):
            s = h[h.kind == "sales"]; o = h[h.kind == "op"]
            rep[(y, q)] = dict(s=s.cur.iloc[0] if len(s) else None, sc=s.cum.iloc[0] if len(s) else None,
                               o=o.cur.iloc[0] if len(o) else None, oc=o.cum.iloc[0] if len(o) else None,
                               rc=h.rcept.max())
        keys = list(rep)
        for k in keys:
            others = [rep[j] for j in keys if j != k and rep[j]["rc"] < rep[k]["rc"]]
            if len(others) < 4:
                r = rep[k]
                big = [v for v in (r["s"], r["sc"], r["o"], r["oc"]) if v is not None and abs(v) >= ABS_MAX]
                if big:
                    flags.append(dict(code=code, fs=fs, year=int(k[0]), q=int(k[1]), why=f"절댓값 {big[0]:,.0f} ≥ 1,000조"))
                continue
            sv = [abs(r["s"]) for r in others if r["s"] not in (None, 0)]
            ov = [abs(r["o"]) for r in others if r["o"] not in (None, 0)]
            r = rep[k]; why = None
            if len(sv) >= 4:
                ms = float(pd.Series(sv).median())
                for v in (r["s"], r["sc"]):
                    if v is not None and ms > 0 and abs(v) >= SALES_X * ms:
                        why = f"매출 {v:,.0f} ≥ {SALES_X}×중앙값 {ms:,.0f}"; break
            if why is None and len(ov) >= 4:
                mo = float(pd.Series(ov).median())
                sref = abs(r["s"]) if r["s"] not in (None, 0) else None
                for v in (r["o"], r["oc"]):
                    if v is not None and mo > 0 and abs(v) >= OP_X * mo and (sref is None or abs(v) >= OP_OVER_SALES * sref):
                        why = f"영업이익 {v:,.0f} ≥ {OP_X}×중앙값 {mo:,.0f}"; break
            if why:
                flags.append(dict(code=code, fs=fs, year=int(k[0]), q=int(k[1]), why=why))
    if flags:
        bad = {(f["code"], f["fs"], f["year"], f["q"]) for f in flags}
        m = df.apply(lambda r: (r.stock_code, r.fs_div, r.year, r.q) in bad, axis=1)
        df.loc[m, ["cur", "cum"]] = None
    return df, flags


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
    df, flags = flag_unit_errors(df)
    json.dump(flags, open(os.path.join(os.path.dirname(OUT), "unit_error_flags.json"), "w"), ensure_ascii=False, indent=1)
    print(f"실적 오류 처리: 보고서 {len(flags)}건 '없음' 처리")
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
