"""[점검용] 가격 파일의 2026-09-14 이후 봉이 KRX 정규장 값(야후)으로 바뀌었는지 세기

참고: fetch_data.py 는 market_data.daily 를 쓰므로 받을 때 이미 같은 교체를 한다. 이 도구는 다시 교체해 보고
바꾸지 못한 봉(야후 없음·시가 불일치) 수를 meta 로 남긴다.

원래 설명: 네이버 일봉의 2026-09-14 이후 고가·저가·종가를 KRX 정규장 값(야후)으로 바꾼 가격 파일 만들기

네이버 일봉은 2026-09-14부터 고가·저가·종가에 애프터장(~20:00) 거래가 섞인다.
market_data._to_krx 와 같은 규칙: 종목마다 야후 정규장 값을 받아, 시가가 0.5% 안으로 같은 날만 고가·저가·종가를 바꾼다
(수정주가 차이로 어긋난 날은 바꾸지 않고 '못 바꾼 봉'으로 센다). 시가는 네이버 그대로.

사용: python tools/slow_earn/krx_patch.py [--src px.pkl] [--out px_krx.pkl] [--workers 8]
출력: px_krx.pkl (같은 형식) + px_krx_meta.json (바꾼 봉·못 바꾼 봉·종목 수)
"""
import argparse, json, os, pickle, sys, time
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
import market_data as md  # noqa: E402

CACHE = os.path.join(ROOT, "records", "research", "swing_earn", "cache")


def patch_one(code, df):
    late = df.date.astype(str) >= md.NXT_START
    n_late = int(late.sum())
    if n_late == 0:
        return code, df, 0, 0, "no_late"
    for i in range(3):
        try:
            y = md._yahoo(code, md.NXT_START)
            break
        except Exception:
            time.sleep(1 + i)
            y = None
    if y is None or y.empty:
        return code, df, 0, n_late, "no_yahoo"
    m = df.merge(y, on="date", how="left")
    ok = late.values & m.yc.notna().values & ((m.o / m.yo - 1).abs() < 0.005).values
    for k in "hlc":
        m.loc[ok, k] = m.loc[ok, "y" + k].round(0)
    m["h"] = m[["h", "o", "c"]].max(axis=1)
    m["l"] = m[["l", "o", "c"]].min(axis=1)
    out = m[list(df.columns)]
    return code, out, int(ok.sum()), n_late - int(ok.sum()), "ok"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(CACHE, "px.pkl"))
    ap.add_argument("--out", default=os.path.join(CACHE, "px_krx.pkl"))
    ap.add_argument("--workers", type=int, default=8)
    a = ap.parse_args()
    p = pickle.load(open(a.src, "rb"))
    dl = set(p.get("delisted") or {})
    codes = [c for c in p["px"] if c not in dl]
    t0 = time.time()
    with ThreadPoolExecutor(a.workers) as ex:
        res = list(ex.map(lambda c: patch_one(c, p["px"][c]), codes))
    stat = dict(stocks=len(res), replaced=0, not_replaced=0, no_yahoo=[], partial=[])
    for code, df, rep, miss, how in res:
        p["px"][code] = df
        stat["replaced"] += rep
        stat["not_replaced"] += miss
        if how == "no_yahoo":
            stat["no_yahoo"].append(code)
        elif miss:
            stat["partial"].append([code, miss])
    stat.update(built_at=time.strftime("%Y-%m-%d %H:%M:%S"), seconds=round(time.time() - t0),
                nxt_start=md.NXT_START, src=os.path.basename(a.src))
    p["krx_patch"] = dict(stat, no_yahoo=len(stat["no_yahoo"]), partial=len(stat["partial"]))
    pickle.dump(p, open(a.out, "wb"))
    json.dump(stat, open(os.path.splitext(a.out)[0] + "_meta.json", "w"), ensure_ascii=False, indent=1)
    print({k: (v if not isinstance(v, list) else len(v)) for k, v in stat.items()})


if __name__ == "__main__":
    main()
