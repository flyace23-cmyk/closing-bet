"""새로 상장폐지된 종목을 delist_codes.txt·delist_names.json 에 덧붙인다(기존 줄은 지우지 않음).

DART 실적을 다시 받을 때 폐지 종목이 빠지면, 이미 산 모의 매매가 기록에서 사라지기 때문.
사용: python tools/slow_earn/delist_refresh.py <delist.py --codes-out 파일>
"""
import json, os, pickle, sys

D = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                 "records", "research", "swing_earn")


def main(path, d=D):
    pc, pn = os.path.join(d, "delist_codes.txt"), os.path.join(d, "delist_names.json")
    codes = [x.strip() for x in open(pc) if x.strip()]
    names = json.load(open(pn, encoding="utf-8"))
    got = {r["code"]: r["name"] for r in pickle.load(open(os.path.join(d, "cache", "delist.pkl"), "rb"))["list"]}
    add = [c for c in (x.strip() for x in open(path)) if c and c not in set(codes)]
    if add:
        open(pc, "w").write("\n".join(codes + add) + "\n")
        names.update({c: got[c] for c in add if c in got})
        json.dump(names, open(pn, "w", encoding="utf-8"), ensure_ascii=False, indent=0)
    print("새 상장폐지 종목", len(add), add[:20])


if __name__ == "__main__":
    main(sys.argv[1])
