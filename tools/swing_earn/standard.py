"""검증 표준 v2 — 판정표와 라벨 (B 수익형)

사전등록 v2(`preregistration-v2.md`) 5장의 판정을 코드로 옮긴 것이다.
판정은 **확인 기간(2023-01-01~2026-09-11) · 비용 0.50%** 성적 하나만 본다.
0.35%(기본)에서 같은 결론이 나야 하고, 0.70%는 보고만 한다.

라벨 (표준 v2 2장)
  통과        — 핵심 4개 + 표본·코스닥·대조군 + 4구간 3개 이상을 모두 넘김
  조건부 통과 — 핵심 4개는 넘지만 4구간/코스닥/대조군/이웃값 중 하나가 미달
                (실전은 모의 기록으로만 붙인다)
  관찰        — 핵심 4개 중 1~2개 미달. 진입 우위(상위 5% 제외 평균 > 0)는 있음
  참고        — 표본이 너무 적어(30건 미만) 판단하지 않음
  버림        — 상위 5% 제외 평균이 0 이하이거나, 비용에서 무너지거나, 대조군과 다를 바 없음

핵심 4개 (0.50% 기준)
  1) 상위 5% 제외 평균 거래수익(avg_trim5) > 0
  2) 총수익 > 0 이고 코스피 총수익보다 높음
  3) 칼마비율 > 코스피 칼마비율
  4) MDD > 코스피 MDD (덜 빠짐) 이고 -25% 이내
보조
  5) 거래 100건 이상
  6) 코스닥 대비도 이김 (총수익 또는 칼마)
  7) 같은 종목군 '아무 날 산 것'(무작위 진입) 1회 평균보다 +0.10%p 이상
     * 생존 편향이 남아 있으면 기준을 +0.20%p 로 엄하게 본다
  8) 이웃값(손절·거래량·눌림 구간 앞뒤)에서도 방향이 유지됨 — 보고용, 조건부 판단에만 씀
  9) 하위 4구간 중 3개 이상에서 핵심 4개를 넘김
"""
LABELS = ("통과", "조건부 통과", "관찰", "참고", "버림")

TRADES_MIN = 100          # 판정에 필요한 거래 건수
TRADES_WEAK = 30          # 이보다 적으면 '참고'
MDD_FLOOR = -25.0         # MDD 절대선 (%)
CONTROL_MIN_DIFF = 0.10   # 대조군(무작위 진입) 1회 평균 대비 최소 우위 (%p)
CONTROL_EXTRA_SURVIVOR = 0.10   # 생존 편향이 남아 있을 때 추가로 엄하게
SUBPASS_MIN = 3           # 4구간 중 넘어야 하는 수


def _g(d, *keys, default=None):
    """중첩 dict 안전 접근"""
    cur = d
    for k in keys:
        if not isinstance(cur, dict) or k not in cur or cur[k] is None:
            return default
        cur = cur[k]
    return cur


def bench_refs(run):
    """비교 기준 지수: 코스피·코스닥 (기간이 짧으면 없을 수 있음)"""
    return _g(run, "kospi", default={}) or {}, _g(run, "kosdaq", default={}) or {}


def checks(run, cost_judge=0.50, sensitive=None, stricter_control=False):
    """핵심 4개 + 보조 지표를 True/False 와 값으로 돌려준다.

    run  : backtest_swing_earn.stats() 결과 하나
    sensitive : 0.35% 로 돌린 run (같은 결론 유지 확인용). 없으면 검사 생략
    """
    k, q = bench_refs(run)
    out = {}
    trim = run.get("avg_trim5")
    tot = run.get("total_return")
    calmar, mdd = run.get("calmar"), run.get("mdd")
    out["1_trim5"] = bool(trim is not None and trim > 0)
    out["2_total"] = bool(tot is not None and tot > 0 and (k.get("ret") is None or tot > k["ret"]))
    out["3_calmar"] = bool(calmar is not None and (k.get("calmar") is None or calmar > k["calmar"]))
    out["4_mdd"] = bool(mdd is not None and mdd > (k.get("mdd") if k.get("mdd") is not None else -100)
                        and mdd >= MDD_FLOOR)
    out["5_trades"] = bool((run.get("trades") or 0) >= TRADES_MIN)
    out["6_kosdaq"] = bool(
        q and ((tot is not None and q.get("ret") is not None and tot > q["ret"])
               or (calmar is not None and q.get("calmar") is not None and calmar > q["calmar"])))
    if sensitive is not None:
        sc = checks(sensitive)                      # 0.35% 로 돈 것 자체의 핵심 4개
        out["0_sensible_trim5"] = bool(sc["1_trim5"])
        out["0_sensible_core"] = bool(sc["core"])
    out["core"] = all(out[x] for x in ("1_trim5", "2_total", "3_calmar", "4_mdd"))
    out["core_n"] = sum(1 for x in ("1_trim5", "2_total", "3_calmar", "4_mdd") if out[x])
    out["values"] = dict(avg_trim5=trim, total_return=tot, calmar=calmar, mdd=mdd,
                         kospi=k, kosdaq=q, trades=run.get("trades"))
    out["cost"] = cost_judge
    out["stricter_control"] = stricter_control
    return out


def period_pass(run):
    """하위 구간 하나가 '기준을 넘었는지' — 핵심 4개 중 1~4 를 모두 (MDD 절대선 포함)."""
    c = checks(run)
    return bool(c["core"])


def subperiod_verdict(runs_by_period):
    """{구간이름: run} → (넘은 수, 넘은 구간 목록)"""
    ok = [k for k, r in runs_by_period.items() if r and period_pass(r)]
    return len(ok), ok


def neighbor_stable(rows, core_row=None):
    """이웃값에서도 방향이 유지되는지 (보고용).

    rows: [{'param':..., 'value':..., 'avg':..., 'avg_trim5':..., 'trades':...}, ...]
    - 이웃의 상위 5% 제외 평균이 모두 0보다 커야 하고,
    - 핵심 값이 이웃 중앙값의 2배를 넘지 않아야 한다 (한 점에만 몰려 좋은 경우 걸러내기)
    """
    if not rows:
        return None
    trims = [r["avg_trim5"] for r in rows if r.get("avg_trim5") is not None]
    if not trims:
        return None
    all_pos = all(t > 0 for t in trims)
    if core_row is None:
        return all_pos
    core = core_row.get("avg_trim5")
    others = [r["avg_trim5"] for r in rows if r is not core_row and r.get("avg_trim5") is not None]
    if not others or core is None:
        return all_pos
    others.sort()
    med = others[len(others) // 2]
    not_spike = (core <= med * 2) if med > 0 else False
    return bool(all_pos and not_spike)


def judge(run, sensitive=None, control=None, subpass=None, neighbors=None, stricter_control=False):
    """run 하나에 라벨을 붙인다.

    control  : {'diff_avg': %p, 'runs': n}  — 무작위 진입 대조군 대비 1회 평균 차이
    subpass  : (넘은 수, 넘은 구간 목록)
    neighbors: neighbor_stable() 결과 (True/False/None)
    """
    c = checks(run, sensitive=sensitive, stricter_control=stricter_control)
    reasons = []
    trades = run.get("trades") or 0
    need = CONTROL_MIN_DIFF + (CONTROL_EXTRA_SURVIVOR if stricter_control else 0.0)

    if trades < TRADES_WEAK:
        return dict(label="참고", checks=c,
                    reasons=[f"거래 {trades}건 — {TRADES_WEAK}건 미만이라 판단하지 않음(참고)"])

    if not c["1_trim5"]:
        return dict(label="버림", checks=c,
                    reasons=[f"상위 5% 제외 평균 {run.get('avg_trim5')}% ≤ 0 — 대박 몇 건을 빼면 우위가 없음"])
    if sensitive is not None and not c.get("0_sensible_trim5", True):
        return dict(label="버림", checks=c,
                    reasons=[f"비용 0.35%에서 상위 5% 제외 평균 {sensitive.get('avg_trim5')}% ≤ 0 — 비용에 무너짐"])
    if (run.get("total_return") or 0) <= 0:
        return dict(label="버림", checks=c,
                    reasons=[f"총수익 {run.get('total_return')}% ≤ 0 — 지수보다 못함"])
    if control is not None and control.get("diff_avg") is not None and control["diff_avg"] < need:
        return dict(label="버림", checks=c,
                    reasons=[f"대조군(무작위 진입) 대비 1회 평균 {control['diff_avg']:+.2f}%p — "
                             f"기준 +{need:.2f}%p 미달. 아무 날 산 것과 다를 바 없음"])

    if c["core"] and c["5_trades"]:
        soft = []
        if sensitive is not None and not c.get("0_sensible_core", True):
            soft.append("비용 0.35%에서 핵심 4개가 유지되지 않음")
        if not c["6_kosdaq"]:
            soft.append("코스닥 대비 우위 없음")
        if subpass and subpass[0] < SUBPASS_MIN:
            soft.append(f"하위 4구간 중 {subpass[0]}개만 통과({', '.join(subpass[1])})")
        if neighbors is False:
            soft.append("이웃값에서 방향이 유지되지 않음(한 점에만 몰림)")
        if soft:
            return dict(label="조건부 통과", checks=c, reasons=soft)
        return dict(label="통과", checks=c, reasons=["핵심 4개 · 표본 · 코스닥 · 대조군 · 4구간 모두 통과"])

    if c["core_n"] >= 2:
        reasons.append(f"핵심 4개 중 {c['core_n']}개만 통과")
        for k in ("1_trim5", "2_total", "3_calmar", "4_mdd"):
            if not c[k]:
                reasons.append(f"{k} 미달")
        return dict(label="관찰", checks=c, reasons=reasons)

    return dict(label="관찰", checks=c,
                reasons=[f"핵심 4개 중 {c['core_n']}개 통과 — 근거가 약함"])
