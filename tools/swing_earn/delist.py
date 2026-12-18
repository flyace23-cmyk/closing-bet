"""상장폐지 종목 목록·시세 받기 (생존 편향 보정)

KRX는 2026년부터 로그인 없이 API를 주지 않아 `data.krx.co.kr` 직접 호출이 막힌다.
그래서 FinanceDataReader 가 쓰는 공개 캐시(GitHub `FinanceData/fdr_krx_data_cache`)의
상장폐지 목록 CSV를 그대로 받아 쓴다. 그 CSV의 출처는 KRX 상장폐지 현황이다.

  목록: https://api.github.com/repos/FinanceData/fdr_krx_data_cache/contents/data/listing/delisting
        → 가장 최근 날짜의 CSV (예: 2026-12-18.csv, 4,240행)
  시세: 네이버 일봉(fchart.stock.naver.com)은 **상장폐지 종목의 과거 봉도 그대로** 준다.
        (확인: 한진해운 117930 → 2017-03-06까지, 알에프세미 096610 → 2026-09-02까지)

고르는 기준
  - SecuGroup == '주권', Market 이 KOSPI/KOSDAQ (코넥스·수익증권 제외)
  - DelistingDate >= --since (기본 2015-07-01 — 고르는 기간 시작)
  - 이름에 스팩/리츠 가 들어간 종목 제외 (fetch_data.py 의 현재 상장 목록과 같은 기준)
  - 같은 코드가 두 번 나오면 상장폐지일이 늦은 행을 쓴다

저장: records/research/swing_earn/cache/delist.pkl (기본값, .gitignore 대상)
  dict(list=[{code,name,mkt,shares,delist_date,arrant_end,reason}, ...],
       px={코드: 일봉}, source={csv, fetched_at})

사용
  python tools/swing_earn/delist.py                 # 2015-07 이후 상장폐지 종목 전부 (스팩·리츠·코넥스 제외 약 320종목)
  python tools/swing_earn/delist.py --max 2         # 받을 수 있는지만 확인 (2종목만, 저장 안 함)
  python tools/swing_earn/delist.py --since 2020-01-01
  python tools/swing_earn/delist.py --csv 어딘가.csv  # 이미 받아 둔 목록 CSV 로 대체
"""
import os, sys, json, time, pickle, argparse, re
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import requests  # noqa: E402
import market_data as md  # noqa: E402

CACHE = os.path.join(ROOT, "records", "research", "swing_earn", "cache")
API = "https://api.github.com/repos/FinanceData/fdr_krx_data_cache/contents/data/listing/delisting"
RAW = "https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/master/data/listing/delisting/{name}"
PINNED = "2026-12-18.csv"          # API 가 막힐 때 쓰는 마지막으로 확인한 파일
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0"
SKIP_NAME = re.compile("스팩|리츠|인프라")


def latest_name(timeout=20):
    """캐시 저장소에서 가장 최근 상장폐지 목록 파일 이름. 실패하면 PINNED."""
    try:
        r = S.get(API, timeout=timeout, params={"ref": "master"})
        if r.status_code == 200:
            names = [x["name"] for x in r.json() if str(x.get("name", "")).endswith(".csv")]
            if names:
                return max(names), "api"
    except Exception:
        pass
    return PINNED, "pinned"


def download(path=None, timeout=40):
    """상장폐지 목록 CSV 내려받기 → 저장 경로, 파일 이름, 출처"""
    os.makedirs(CACHE, exist_ok=True)
    name, how = latest_name()
    path = path or os.path.join(CACHE, "delist.csv")
    r = S.get(RAW.format(name=name), timeout=timeout)
    r.raise_for_status()
    open(path, "wb").write(r.content)
    return path, name, how


def read_list(path, since="2015-07-01"):
    """CSV → 상장폐지 종목 목록 (사전 필터 적용)"""
    import pandas as pd
    d = pd.read_csv(path, dtype={"Symbol": str})
    need = ["Symbol", "Name", "Market", "SecuGroup", "DelistingDate", "ListingShares"]
    miss = [c for c in need if c not in d.columns]
    if miss:
        raise ValueError(f"상장폐지 CSV 형식이 바뀌었다 — 없는 컬럼 {miss}")
    d = d[(d.SecuGroup == "주권") & (d.Market.isin(["KOSPI", "KOSDAQ"]))]
    d = d[d.DelistingDate.notna() & (d.DelistingDate >= since)]
    d = d[d.Symbol.astype(str).str.fullmatch(r"\d{6}")]
    d = d[~d.Name.fillna("").str.contains(SKIP_NAME)]
    d = d.sort_values("DelistingDate").drop_duplicates("Symbol", keep="last")
    out = []
    for r in d.itertuples():
        sh = r.ListingShares
        try:
            sh = float(sh)
        except (TypeError, ValueError):
            sh = None
        out.append(dict(code=str(r.Symbol), name=str(r.Name), mkt=str(r.Market),
                        shares=sh if sh and sh > 0 else None,
                        delist_date=str(r.DelistingDate).replace("-", ""),
                        arrant_end=(str(r.ArrantEndDate).replace("-", "")
                                    if isinstance(r.ArrantEndDate, str) else None),
                        reason=(str(r.Reason) if isinstance(r.Reason, str) else None)))
    return out


def _one(code, n):
    for i in range(3):
        try:
            d = md.daily(code, n)
            for k in "ohl":
                d.loc[d[k] <= 0, k] = d.loc[d[k] <= 0, "c"]
            d = d[d.c > 0].reset_index(drop=True)
            return code, (d if len(d) else None)
        except Exception:
            time.sleep(1 + i)
    return code, None


def fetch(codes, bars=3000, workers=8):
    """상장폐지 종목 일봉 (네이버)"""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        got = dict(ex.map(lambda c: _one(c, bars), codes))
    return {c: d for c, d in got.items() if d is not None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(CACHE, "delist.pkl"))
    ap.add_argument("--csv", default=None, help="이미 받아 둔 상장폐지 목록 CSV")
    ap.add_argument("--since", default="2015-07-01")
    ap.add_argument("--bars", type=int, default=3000)
    ap.add_argument("--min-bars", type=int, default=60, help="이보다 짧은 종목은 버린다")
    ap.add_argument("--max", type=int, default=0, help="확인용: 앞에서 N종목만 받는다")
    ap.add_argument("--codes-out", default=None,
                    help="상장폐지 종목코드를 한 줄씩 적어 둔다 (DART --codes-file 용)")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()

    src = {}
    if a.csv:
        path, name, how = a.csv, os.path.basename(a.csv), "local"
    else:
        path, name, how = download()
    L = read_list(path, a.since)
    print(f"상장폐지 목록 {name} ({how}) → 조건에 맞는 종목 {len(L)}", flush=True)
    if a.codes_out:
        os.makedirs(os.path.dirname(a.codes_out) or ".", exist_ok=True)
        open(a.codes_out, "w").write("\n".join(r["code"] for r in L) + "\n")
        print(f"종목코드 {len(L)}개 → {a.codes_out}")
    if a.max:
        L = L[:a.max]
    t0 = time.time()
    px = fetch([r["code"] for r in L], a.bars, a.workers)
    short = [r["code"] for r in L if r["code"] in px and len(px[r["code"]]) < a.min_bars]
    miss = [r["code"] for r in L if r["code"] not in px]
    px = {c: v for c, v in px.items() if len(v) >= a.min_bars}
    L = [r for r in L if r["code"] in px]
    for r in L:                       # 마지막 봉 날짜를 같이 남긴다 (강제 청산 기준)
        r["last_bar"] = str(px[r["code"]].date.iloc[-1])
    print(f"일봉 {len(px)}종목, 부족 {len(short)}종목, 실패 {len(miss)}종목, {time.time() - t0:.0f}s", flush=True)
    if a.max:                         # 확인용 — 부분 목록을 캐시로 남기지 않는다
        print("--max 로 돌려서 저장하지 않음 (확인용)")
        return 0
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    pickle.dump(dict(list=L, px=px, source=dict(csv=name, how=how, since=a.since,
                                                fetched_at=time.strftime("%Y-%m-%d %H:%M:%S"))),
                open(a.out, "wb"))
    print("저장", a.out, f"({len(L)}종목)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
