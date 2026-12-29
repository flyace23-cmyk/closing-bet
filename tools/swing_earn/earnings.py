"""DART 영업이익 CSV → 종목별 '분기 영업이익 YoY' 시계열 (공시일 기준, 미래 정보 안 씀)

records/research/dart_op.csv 는 closing-bet 이 DART '다중회사 주요계정'으로 받아 둔 것.
- thstrm_amount      = 당기 3개월 (분기보고서) / 당기 연간 (사업보고서)
- thstrm_add_amount  = 당기 누적 (반기·3분기 보고서에만 있음)
- rcept_no 앞 8자리  = 공시 접수일 → 이 날부터 시장이 알 수 있었던 값

분기 단독 영업이익
  Q1 = 11013 thstrm
  Q2 = 11012 thstrm
  Q3 = 11014 thstrm
  Q4 = 11011 thstrm(연간) - 11014 thstrm_add(3분기 누적)   ← 같은 재무제표 기준끼리만 뺀다

재무제표 기준(연결 CFS / 별도 OFS)
  DART 는 같은 회사·같은 분기에 연결과 별도를 모두 준다. 두 기준을 섞으면 YoY 가
  '연결 대 별도' 비교가 되고, Q4 는 서로 다른 기준을 빼서 값이 망가진다.
  그래서 **종목마다 기준을 하나로 고정**한다 (기본: 그 종목에서 값이 더 많은 쪽, 같으면 CFS).
  --fs cfs / --fs ofs 로 강제할 수 있다. 고정한 기준에 값이 없는 분기는 비운다(다른 기준으로 대체하지 않음).

YoY (분모가 양수일 때만)
  yoy = op / 전년같은분기 - 1     (둘 다 흑자일 때만)
  둘 중 하나라도 0 이하(적자)면 yoy 는 None 이고, 부호가 뒤집히는 계산을 하지 않는다.
  적자→흑자(op>0, 전년<=0)는 swing_earn 의 실적 필터가 따로 통과시킨다.
  적자 축소(op<=0, 전년<0)는 참고값 loss_yoy = (op - 전년) / |전년| 로만 남기고,
  규칙(YoY +15% 이상)에는 넣지 않는다.

저장: records/research/swing_earn/cache/earnings.pkl (기본값, --out 으로 변경)
  {종목코드: [(공시일, 연도, 분기, 영업이익, yoy, 전년값, loss_yoy, fs), ...]}

사용
  python tools/swing_earn/earnings.py
  python tools/swing_earn/earnings.py --fs ofs --csv records/research/dart_op.csv
"""
import os, csv, json, pickle, collections, argparse

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CSV = os.path.join(ROOT, "records", "research", "dart_op.csv")
OUT = os.path.join(ROOT, "records", "research", "swing_earn", "cache", "earnings.pkl")

QMAP = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
QNAME = {1: "1분기", 2: "반기", 3: "3분기", 4: "사업보고서"}


def _num(x):
    if x is None:
        return None
    s = str(x).replace(",", "").strip()
    if not s or s in ("-", "－"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def read_raw(path):
    """(코드, 연도, 분기) → {fs_div: (당기, 누적, 접수일)}

    같은 기간에 정정공시가 여러 건이면 접수일이 가장 늦은 것을 쓴다.
    """
    rows = list(csv.DictReader(open(path, encoding="utf-8")))
    raw = collections.defaultdict(dict)
    for r in rows:
        code, rc = r.get("stock_code"), r.get("reprt_code")
        q = QMAP.get(rc)
        if not code or not q:
            continue
        key = (code, int(r["bsns_year"]), q)
        rec = (r.get("rcept_no") or "")[:8]
        old = raw[key].get(r["fs_div"])
        if old is not None and old[2] >= rec:
            continue                                  # 이미 더 늦은(또는 같은) 공시가 있다
        raw[key][r["fs_div"]] = (_num(r.get("thstrm_amount")), _num(r.get("thstrm_add_amount")), rec)
    return raw, len(rows)


def choose_fs(raw, force=None):
    """종목별로 쓸 재무제표 기준을 하나 고정한다."""
    have = collections.defaultdict(collections.Counter)
    for (code, y, q), d in raw.items():
        for fs, v in d.items():
            if v[0] is not None:
                have[code][fs] += 1
    pick = {}
    for code, cnt in have.items():
        if force:
            pick[code] = force.upper() if force.upper() in cnt else None
        elif cnt.get("CFS", 0) >= cnt.get("OFS", 0) and cnt.get("CFS", 0) > 0:
            pick[code] = "CFS"
        elif cnt.get("OFS", 0) > 0:
            pick[code] = "OFS"
        else:
            pick[code] = None
    return {c: fs for c, fs in pick.items() if fs}


def build(raw, pick):
    """분기 단독 값 + 공시일 → 종목별 시계열"""
    single, fs_used, q4_drop = {}, collections.Counter(), collections.Counter()
    for (code, y, q), d in raw.items():
        fs = pick.get(code)
        if not fs:
            continue
        v = d.get(fs)
        if not v or v[0] is None:
            continue
        op, add, rec = v
        qv = op
        if q == 4:
            p = raw.get((code, y, 3), {}).get(fs)
            if not p or p[1] is None:
                q4_drop["3분기 누적 없음"] += 1
                continue
            qv = op - p[1]
        single[(code, y, q)] = (qv, rec)
        fs_used[fs] += 1

    by_code = collections.defaultdict(list)
    for (code, y, q), (op, rec) in single.items():
        by_code[code].append((rec, y, q, op))
    for c in by_code:
        by_code[c].sort()

    series, cats = {}, collections.Counter()
    for c, lst in by_code.items():
        out = []
        for rec, y, q, op in lst:
            prev = single.get((c, y - 1, q))
            prev_op = prev[0] if prev else None
            yoy = loss = None
            if prev_op is None:
                cats["전년값 없음"] += 1
            elif op > 0 and prev_op > 0:
                yoy = op / prev_op - 1
                cats["둘 다 흑자 (YoY 계산)"] += 1
            elif op > 0 and prev_op <= 0:
                cats["적자→흑자 (필터 통과)"] += 1
            elif op <= 0 and prev_op > 0:
                cats["흑자→적자 (탈락)"] += 1
            else:
                loss = (op - prev_op) / abs(prev_op)     # 적자 축소/확대 (참고값)
                cats["적자 지속 (탈락, 적자증가율 참고)"] += 1
            out.append((rec, y, q, op, yoy, prev_op, loss, pick[c]))
        series[c] = out
    return series, fs_used, q4_drop, cats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=CSV)
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--fs", default="auto", choices=["auto", "cfs", "ofs"], help="재무제표 기준 (기본: 종목마다 고정)")
    a = ap.parse_args()

    raw, n_rows = read_raw(a.csv)
    pick = choose_fs(raw, None if a.fs == "auto" else a.fs)
    series, fs_used, q4_drop, cats = build(raw, pick)

    # 연도별 커버리지 (2016 YoY 를 보려면 2015 도 있어야 한다)
    by_year = collections.defaultdict(set)
    for c, lst in series.items():
        for rec, y, q, op, yoy, prev, loss, fs in lst:
            if yoy is not None or (op > 0 and prev is not None and prev <= 0):
                by_year[y].add(c)

    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    pickle.dump(series, open(a.out, "wb"))
    diag = dict(csv_rows=n_rows, codes=len(series), fs=dict(fs_used), q4_dropped=dict(q4_drop),
                yoy_categories=dict(cats),
                usable_by_year={int(y): len(s) for y, s in sorted(by_year.items())})
    json.dump(diag, open(os.path.splitext(a.out)[0] + ".json", "w"), ensure_ascii=False, indent=1)

    print(f"CSV {n_rows:,}행 → 종목 {len(series)}개")
    print(f"기준 고정: 연결 {fs_used.get('CFS', 0)}건 / 별도 {fs_used.get('OFS', 0)}건 "
          f"(종목별 CFS {sum(1 for v in pick.values() if v == 'CFS')}, OFS {sum(1 for v in pick.values() if v == 'OFS')})")
    print(f"4분기 계산 불가로 버린 행: {dict(q4_drop)}")
    print(f"YoY 분류: {dict(cats)}")
    print("연도별 쓸 수 있는 종목 수(YoY 또는 적자→흑자):",
          {y: len(s) for y, s in sorted(by_year.items())})
    print("저장", a.out)
    for code, name in [("005930", "삼성전자"), ("000660", "SK하이닉스")]:
        print(f"\n{name} ({code})")
        for rec, y, q, op, yoy, prev, loss, fs in series.get(code, [])[-6:]:
            print(f"  {rec} {y}Q{q} 영업이익 {op/1e8:,.0f}억 YoY {'%+.1f%%' % (yoy*100) if yoy is not None else 'n/a'} ({fs})")


if __name__ == "__main__":
    main()
