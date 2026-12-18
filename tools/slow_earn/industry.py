"""느린 실적 전략 A — 업종 분류 받기 (네이버 증권 '업종별' 목록)

A 규칙: 한 업종 최대 5종목. 업종 분류는 네이버 증권 업종 목록에서 받는다.
  목록: https://m.stock.naver.com/api/stocks/industry?type=upjong (20개씩 페이지)
  종목: https://m.stock.naver.com/api/stocks/industry/{no}?page=... (20개씩)
  목록 API 에 빠진 업종(예: 282 전자장비와기기, 267 IT서비스)은 px.pkl 종목들의
  종목 정보(/api/stock/{code}/integration → industryCode)로 찾아 같은 방법으로 채운다.

⚠ 지금(받은 날) 기준 분류다. 과거 시점의 업종이 바뀐 종목이 있을 수 있고,
  상장폐지 종목은 업종이 없다. 그래서 사전등록대로 '업종 제한 없음' 판을 같이 본다.

저장: records/research/slow_earn/industry.json
  {"fetched_at": "...", "source": "...", "groups": {no: name}, "by_code": {코드: {"no":..,"name":..}}}
사용: python tools/slow_earn/industry.py
"""
import os, sys, json, time, pickle
from concurrent.futures import ThreadPoolExecutor
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "records", "research", "slow_earn", "industry.json")
PX = os.path.join(ROOT, "records", "research", "swing_earn", "cache", "px.pkl")
BASE = "https://m.stock.naver.com/api/stocks/industry"
S = requests.Session()
S.headers["User-Agent"] = "Mozilla/5.0"


def _get(url, tries=3):
    for i in range(tries):
        try:
            r = S.get(url, timeout=15)
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == tries - 1:
                raise
            time.sleep(1 + i)


def groups():
    out, page = [], 1
    while True:
        d = _get(f"{BASE}?type=upjong&page={page}")
        g = d.get("groups", [])
        if not g:
            break
        out.extend(dict(no=int(x["no"]), name=str(x["name"]), totalCount=int(x.get("totalCount", 0))) for x in g)
        if len(out) >= int(d.get("totalCount", 0)):
            break
        page += 1
    return out


def group_stocks(no):
    out, page = [], 1
    while True:
        d = _get(f"{BASE}/{no}?page={page}")
        st = d.get("stocks", [])
        if not st:
            break
        out.extend(st)
        if len(out) >= int(d.get("totalCount", 0)):
            break
        page += 1
    return out


def _industry_code(code):
    try:
        d = _get(f"https://m.stock.naver.com/api/stock/{code}/integration")
        return code, d.get("industryCode")
    except Exception:
        return code, None


def main():
    gs = groups()
    gmap = {str(g["no"]): g["name"] for g in gs}
    by_code, dup = {}, 0

    def add_group(no):
        nonlocal dup
        d = _get(f"{BASE}/{no}?page=1")
        gi = d.get("groupInfo") or {}
        name = str(gi.get("name") or gmap.get(str(no)) or "")
        if name:
            gmap[str(no)] = name
        total = int(d.get("totalCount", 0))
        st = list(d.get("stocks", []))
        page = 2
        while len(st) < total and page < 200:
            d2 = _get(f"{BASE}/{no}?page={page}")
            if not d2.get("stocks"):
                break
            st.extend(d2["stocks"])
            page += 1
        for s in st:
            code = str(s.get("itemCode", ""))
            if not code:
                continue
            if code in by_code and by_code[code]["no"] != str(no):
                dup += 1        # 한 종목이 두 업종에 있으면 먼저 나온 업종을 쓴다
                continue
            by_code[code] = dict(no=str(no), name=name, stockName=s.get("stockName"))

    for g in gs:
        add_group(g["no"])

    # 목록 API 에 빠진 업종 보충: px.pkl 종목 중 아직 업종이 없는 종목의 industryCode 로 찾는다
    missing_nos = set()
    if os.path.exists(PX):
        px = pickle.load(open(PX, "rb"))
        codes = [r["code"] for r in px.get("list", []) if r["code"] not in by_code
                 and r["code"] not in px.get("delisted", {})]
        if codes:
            with ThreadPoolExecutor(8) as ex:
                res = dict(ex.map(_industry_code, codes))
            missing_nos = {str(v) for v in res.values() if v}
            for no in sorted(missing_nos):
                add_group(int(no))
    info = dict(fetched_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                source="https://m.stock.naver.com/api/stocks/industry?type=upjong (네이버 증권 업종 분류, 현재 기준)",
                groups=gmap, by_code=by_code,
                codes=len(by_code), groups_n=len(gmap), dup=dup,
                patched_groups=sorted(missing_nos),
                note="현재 시점 분류. 상장폐지 종목은 업종 없음. 업종 제한 판은 이 분류를 새로 살 때만 쓴다.")
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(info, open(OUT, "w"), ensure_ascii=False, indent=1)
    print(json.dumps({k: info[k] for k in ("fetched_at", "codes", "groups_n", "dup", "patched_groups")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
