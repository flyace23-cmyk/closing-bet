"""백테스트용 가격 데이터 모으기 (한 번만 실행)

- 종목 목록: 네이버 시가총액 목록(코스피·코스닥 보통주) + 상장주식수(시총/현재가로 역산)
- 일봉: closing-bet 이 쓰는 네이버 일봉(수정주가). 봉 수를 3000으로 받으면 2014-09 부터 온다.
  2026-09-14 이후는 market_data.daily 가 야후(KRX 정규장) 값으로 바꿔 준다.
- 지수: KOSPI / KOSDAQ 일봉

저장: records/research/swing_earn/cache/{px.pkl, meta.json}  (기본값, --out 으로 변경)
  * 캐시는 저장소에 커밋하지 않는다 (.gitignore). 2,500종목 × 3,000봉이면 300MB 안팎.

상장폐지 종목 (검증 표준 v2 — 생존 편향)
  기본으로 `delist.py` 의 목록·시세를 함께 넣는다 (없으면 먼저 받는다).
  px.pkl 의 `delisted` = {코드: 상장폐지일} 이 되고, 백테스트가 마지막 거래일 종가로 강제 청산한다.
  `--no-delist` 로 빼면 종전과 같고, 그 실행은 '생존 편향 있음' 으로 표시된다.

사용
  python tools/swing_earn/fetch_data.py                 # 현재 상장 전 종목 + 상장폐지 종목, 3,000봉(2014-09~)
  python tools/swing_earn/fetch_data.py --bars 1700     # 예전 방식(2020-01~)
  python tools/swing_earn/fetch_data.py --no-delist     # 현재 상장 종목만 (비교용)
  python tools/swing_earn/fetch_data.py --codes tools/research/codes.txt
"""
import os, sys, json, pickle, time, argparse
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools", "swing_earn"))
import market_data as md
import requests

CACHE = os.path.join(ROOT, "records", "research", "swing_earn", "cache")
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0"


def _num(x):
    try:
        return float(str(x).replace(",", ""))
    except ValueError:
        return 0.0


def listing():
    """시가총액 목록: 코드·이름·시장·현재가·시가총액(억)·상장주식수"""
    import re
    out = []
    for mkt in ["KOSPI", "KOSDAQ"]:
        page = 1
        while True:
            r = S.get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}?page={page}&pageSize=100", timeout=15).json()
            st = r.get("stocks", [])
            if not st:
                break
            for s in st:
                if s.get("stockEndType") != "stock" or not re.match(r"^\d{5}0$", s["itemCode"]):
                    continue
                if re.search("스팩|리츠", s["stockName"]):
                    continue
                px = _num(s["closePrice"])
                cap = _num(s.get("marketValue", 0))          # 억원
                if px <= 0 or cap <= 0:
                    continue
                out.append(dict(code=s["itemCode"], name=s["stockName"], mkt=mkt, price=px,
                                cap=cap, shares=cap * 1e8 / px))
            page += 1
    return out


def bars(code, n=3000):
    d = md.daily(code, n)
    for k in "ohl":
        d.loc[d[k] <= 0, k] = d.loc[d[k] <= 0, "c"]
    return d[d.c > 0].reset_index(drop=True)


def one(code, n):
    for i in range(3):
        try:
            return code, bars(code, n)
        except Exception:
            time.sleep(1 + i)
    return code, None


def merge_delisted(px, L, pkl_path, bars, workers, min_bars, since):
    """상장폐지 종목 목록·시세를 px/L 에 합치고 {코드: 상장폐지일} 을 돌려준다.

    pkl_path 가 없으면 delist.py 로 먼저 받는다 (약 320종목, 몇 분).
    """
    import delist as dl
    if not os.path.exists(pkl_path):
        print("상장폐지 목록·시세를 먼저 받는다 (delist.py)", flush=True)
        path, name, how = dl.download()
        Ld = dl.read_list(path, since)
        pxd = dl.fetch([r["code"] for r in Ld], bars, workers)
        Ld = [r for r in Ld if r["code"] in pxd and len(pxd[r["code"]]) >= min_bars]
        for r in Ld:
            r["last_bar"] = str(pxd[r["code"]].date.iloc[-1])
        pickle.dump(dict(list=Ld, px=pxd, source=dict(csv=name, how=how, since=since,
                                                     fetched_at=time.strftime("%Y-%m-%d %H:%M:%S"))),
                    open(pkl_path, "wb"))
    dd = pickle.load(open(pkl_path, "rb"))
    delisted, added = {}, 0
    for r in dd["list"]:
        if r["code"] in px:
            continue                      # 이미 현재 상장 목록에 있으면 그대로 둔다
        px[r["code"]] = dd["px"][r["code"]]
        L.append(dict(code=r["code"], name=r["name"], mkt=r["mkt"], price=0.0,
                      cap=0.0, shares=r.get("shares") or 0))
        delisted[r["code"]] = r["delist_date"]
        added += 1
    print(f"상장폐지 종목 {added}개 추가 (목록 {len(dd['list'])})", flush=True)
    return delisted


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bars", type=int, default=3000, help="종목당 일봉 수 (3000이면 2014-09부터)")
    ap.add_argument("--min-bars", type=int, default=250, help="이보다 짧은 종목은 버린다")
    ap.add_argument("--out", default=CACHE)
    ap.add_argument("--codes", default=None, help="이 파일의 종목코드만 받는다 (기본: 현재 상장 전 종목)")
    ap.add_argument("--delist", dest="delist", action="store_true", default=True,
                    help="상장폐지 종목도 넣는다 (기본 켜짐)")
    ap.add_argument("--no-delist", dest="delist", action="store_false", help="상장폐지 종목 빼기")
    ap.add_argument("--delist-pkl", default=os.path.join(CACHE, "delist.pkl"))
    ap.add_argument("--delist-since", default="2015-07-01")
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    L = listing()
    print("종목", len(L), flush=True)
    if a.codes:                      # 신호가 나온 종목만 (속도)
        want = [x.strip() for x in open(a.codes) if x.strip()]
        L = [r for r in L if r["code"] in set(want)]
        print("codes.txt 적용 →", len(L), flush=True)
    idx = {k: bars(k, a.bars) for k in ["KOSPI", "KOSDAQ"]}
    codes = [r["code"] for r in L]
    t0 = time.time()
    with ThreadPoolExecutor(a.workers) as ex:
        px = dict(ex.map(lambda c: one(c, a.bars), codes))
    bad = [c for c, d in px.items() if d is None or len(d) < a.min_bars]
    px = {c: d for c, d in px.items() if d is not None and len(d) >= a.min_bars}
    print(f"일봉 수집 {len(px)}종목, 부족 {len(bad)}종목, {time.time() - t0:.0f}s", flush=True)

    # ---- 상장폐지 종목 (생존 편향 보정) ----
    delisted = {}
    if a.delist:
        try:
            delisted = merge_delisted(px, L, a.delist_pkl, a.bars, a.workers, a.min_bars, a.delist_since)
        except Exception as e:
            print(f"[경고] 상장폐지 종목을 넣지 못했다: {type(e).__name__} {e} — 생존 편향 있음", flush=True)

    starts = sorted(str(d.date.iloc[0]) for d in px.values())
    if starts:
        cover = sum(1 for s in starts if s <= "20160105") / len(starts)
        print(f"시작일 중앙값 {starts[len(starts) // 2]}, 2016-01 이전부터 있는 종목 {cover:.0%}", flush=True)
    pickle.dump(dict(list=L, idx=idx, px=px, bars=a.bars, delisted=delisted),
                open(os.path.join(a.out, "px.pkl"), "wb"))
    meta = dict(bars=a.bars, stocks=len(px), skipped=len(bad), delisted=len(delisted),
                built_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                first_day=min((str(d.date.iloc[0]) for d in px.values()), default=None),
                last_day=max((str(d.date.iloc[-1]) for d in px.values()), default=None),
                index={k: [str(v.date.iloc[0]), str(v.date.iloc[-1])] for k, v in idx.items()})
    json.dump(meta, open(os.path.join(a.out, "meta.json"), "w"), ensure_ascii=False, indent=1)
    print("저장 완료", a.out, meta, flush=True)


if __name__ == "__main__":
    main()
