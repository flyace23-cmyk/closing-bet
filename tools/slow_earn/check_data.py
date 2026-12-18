"""느린 실적 전략 A·B — 데이터 준비 상태 점검 (백테스트 아님)

캐시 파일만 읽어서 종목·기간·실적 커버리지를 센다.
  python tools/slow_earn/check_data.py
"""
import os, sys, json, pickle, glob

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SLOW = os.path.join(ROOT, "records", "research", "slow_earn")
PX = os.path.join(ROOT, "records", "research", "swing_earn", "cache", "px.pkl")
FUND = os.path.join(SLOW, "cache", "fund.pkl")
FUND_JSON = os.path.join(SLOW, "cache", "fund.json")
IND = os.path.join(SLOW, "industry.json")


def main():
    out = {}
    px = pickle.load(open(PX, "rb"))
    L = px["list"]
    names = {r["code"]: r.get("name", "") for r in L}
    dl = set(px.get("delisted", {}))
    pref = [c for c in names if (not c.endswith("0")) or names[c].endswith(("우B", "우C"))
            or (c in dl and len(names[c]) >= 3 and names[c].endswith("우"))]
    end = "20260911"
    bars_after = sum(1 for d in px["px"].values() if str(d["date"].iloc[-1]) > end)
    out["px"] = dict(stocks=len(px["px"]), listed_in_list=len(L), delisted=len(dl),
                     preferred_excluded=len(pref), bars=px.get("bars"),
                     first=min(str(d["date"].iloc[0]) for d in px["px"].values()),
                     last_raw=max(str(d["date"].iloc[-1]) for d in px["px"].values()),
                     stocks_with_bars_after_20260911=bars_after)
    fj = json.load(open(FUND_JSON)) if os.path.exists(FUND_JSON) else {}
    out["fund"] = dict(codes=fj.get("codes"), delisted_with_data=fj.get("delisted_codes_with_data"),
                       delisted_total=fj.get("delisted_total"), csv=[os.path.basename(x) for x in fj.get("csv", [])],
                       diag=fj.get("diag"), coverage_by_year=fj.get("coverage_by_year"))
    years = sorted(int(os.path.basename(p).split("_")[-1].split(".")[0]) for p in glob.glob(os.path.join(SLOW, "dart_all_*.csv")))
    out["dart_files"] = years
    if os.path.exists(IND):
        ind = json.load(open(IND))
        listed_now = [c for c in names if c not in dl]
        out["industry"] = dict(fetched_at=ind.get("fetched_at"), groups=len(ind.get("groups", {})),
                               listed_mapped=sum(1 for c in listed_now if c in ind.get("by_code", {})),
                               listed_total=len(listed_now))
    print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
