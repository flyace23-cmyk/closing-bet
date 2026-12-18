"""result_v2.json → 사전등록 v2 6장 양식의 결과 표 (마크다운)

사용: python tools/swing_earn/report_v2.py records/research/swing_earn/result_v2.json > 결과.md
"""
import json
import sys


def f(x, nd=2, pct=False):
    if x is None:
        return "–"
    if isinstance(x, (int,)) and not pct:
        return f"{x:,}"
    return f"{x:+.{nd}f}" if pct else f"{x:.{nd}f}"


def run(p, cost):
    for r in p.get("runs", []):
        if abs(r["cost"] - cost) < 1e-9:
            return r
    return {}


def main(path):
    o = json.load(open(path, encoding="utf-8"))
    J = o.get("judgment", {})
    P = o["periods"]
    c = o["costs"]
    out = []
    w = out.append
    w(f"> {o['first_line']} · 체결: 종가 신호 → 다음날 시가 · 배당: 가격만(배당 미포함) · 현금 이자 0%")
    w("")
    w(f"## 최종 판정: **{J.get('label', '–')}**")
    for r in J.get("reasons", []):
        w(f"- {r}")
    w("- ⚠️ 이전 탐색 13개가 2020~2026 데이터로 돌아 확인 기간 결과를 일부 봤다 (사전등록 10장). "
      "'통과'·'조건부 통과'여도 2026-09-12 이후 새 데이터로 다시 확인하기 전에는 실전 금액을 키우지 않는다.")
    w(f"- 시험 수: {J.get('trials')}개 (이전 탐색 13 + 이번 기록)")
    w("")
    ck = J.get("checks", {})
    names = [("sel_B1B2", "고르는 기간 B1·B2"), ("val_B1B2", "확인 기간 B1·B2"), ("B3", "B3 대조군 t"),
             ("B4", "B4 계좌(연 수익·칼마)"), ("B5", "B5 MDD −25% 이내"), ("G4", "G4 4구간 3개↑"),
             ("G6", "G6 이웃 값 고원"), ("G7", "G7 최소 표본")]
    w("| 기준 | 결과 |")
    w("|---|---|")
    for k, n in names:
        v = ck.get(k)
        w(f"| {n} | {'✅' if v else ('❌' if v is False else '–')} |")
    w("")
    for lab in ("확인 기간", "고르는 기간"):
        p = P.get(lab, {})
        if "runs" not in p:
            continue
        a, b, x = run(p, c["base"]), run(p, c["judge"]), run(p, c["report"]) if c.get("report") else {}
        k, q = b.get("kospi", {}), b.get("kosdaq", {})
        w(f"### {lab} ({p['start']}~{p['end']})")
        w("")
        w("| 지표 | 0.35% | **0.50% (판정)** | 0.70% (보고) | 코스피 | 코스닥 |")
        w("|---|---|---|---|---|---|")
        rows = [("거래 건수", "trades", 0, False), ("승률 %", "win_rate", 1, False), ("1회 평균 %", "avg", 2, True),
                ("상위 5% 뺀 평균 %", "avg_trim5", 2, True), ("중앙값 %", "median", 2, True),
                ("손익비", "profit_factor", 2, False), ("총수익 %", "total_return", 1, True),
                ("연 수익(CAGR) %", "cagr", 1, True), ("MDD %", "mdd", 1, True), ("칼마", "calmar", 2, False),
                ("노출도 %", "exposure", 1, False), ("평균 보유일", "avg_days", 1, False)]
        bk = {"total_return": "ret", "cagr": "cagr", "mdd": "mdd", "calmar": "calmar"}
        for n, key, nd, sg in rows:
            kv = f(k.get(bk[key]), nd, sg) if key in bk else "–"
            qv = f(q.get(bk[key]), nd, sg) if key in bk else "–"
            w(f"| {n} | {f(a.get(key), nd, sg)} | **{f(b.get(key), nd, sg)}** | {f(x.get(key), nd, sg)} | {kv} | {qv} |")
        la = b.get("liquidated_all", {})
        w(f"| 기말 보유 정리 포함 거래·1회 평균 | – | {la.get('trades', '–')}건 · {f(la.get('avg'), 2, True)}% | – | – | – |")
        w("")
        if b.get("by_why"):
            w("청산 이유(0.50%): " + ", ".join(f"{k2} {v2}" for k2, v2 in b["by_why"].items()))
            w("")
    w("### 4구간 (G4) — 0.50% 1회 평균 · 0.35% 상위 5% 뺀 평균")
    w("")
    w("| 구간 | 거래 | 1회 평균 (0.50%) | 상위5% 뺀 (0.35%) | 총수익 (0.50%) | MDD | 코스피 총수익 | 성립 |")
    w("|---|---|---|---|---|---|---|---|")
    for k2, v in (J.get("subperiods") or {}).items():
        p = P.get(f"하위 {k2}", {})
        b = run(p, c["judge"])
        w(f"| {k2} | {b.get('trades', '–')} | {f(v.get('avg_050'), 2, True)} | {f(v.get('trim5_035'), 2, True)} | "
          f"{f(b.get('total_return'), 1, True)} | {f(b.get('mdd'), 1, True)} | {f((b.get('kospi') or {}).get('ret'), 1, True)} | "
          f"{'✅' if v.get('ok') else '❌'} |")
    w(f"\n성립 {J.get('detail', {}).get('subperiods_passed', '–')}/4 (3 이상이면 G4 성립)\n")
    ct = J.get("control") or {}
    if ct:
        w("### 대조군 (B3) — 같은 날·같은 조건(실적·시총·거래대금·브레이크 통과)의 무작위 종목, 같은 진입·청산, 0.50%")
        w("")
        w("| 기간 | 신호 매매 수 | 규칙 1회 평균 | 무작위 1회 평균 | 날짜 묶음 차이 | t | 기준 |")
        w("|---|---|---|---|---|---|---|")
        w(f"| 확인 기간 ({ct.get('seeds')}회) | {ct.get('events')} | {f(ct.get('rule_avg'), 2, True)} | "
          f"{f(ct.get('control_avg'), 2, True)} | {f(ct.get('diff_by_day'), 2, True)} | {f(ct.get('t'))} | "
          f"t ≥ {J.get('detail', {}).get('t_need')} |")
        s = ct.get("select") or {}
        if s:
            w(f"| 고르는 기간 ({s.get('seeds')}회, 보고) | {s.get('events')} | {f(s.get('rule_avg'), 2, True)} | "
              f"{f(s.get('control_avg'), 2, True)} | {f(s.get('diff_by_day'), 2, True)} | {f(s.get('t'))} | – |")
        w("")
    nb = o.get("neighbors") or {}
    if nb:
        sm = nb.get("summary", {})
        w(f"### 이웃 값 격자 (G6) — 확인 기간, 성립 비율 {f((sm.get('share') or 0) * 100, 0)}% (70% 이상), "
          f"봉우리 끝 숫자: {', '.join(sm.get('edge') or []) or '없음'}")
        w("")
        w("| 숫자 | −25% | 기본 | +25% |")
        w("|---|---|---|---|")
        by = {}
        for r in nb["rows"]:
            by.setdefault((r["param"], r["desc"]), {})[r["step"]] = r
        for (pname, desc), d in by.items():
            cell = lambda r: (f"{'✅' if r['ok'] else '❌'} {r['value']} · {r['trades']}건 · "
                              f"{f(r['avg_050'], 2, True)} / {f(r['trim5_035'], 2, True)}") if r else "–"
            w(f"| {desc} | {cell(d.get(-1))} | {cell(d.get(0))} | {cell(d.get(1))} |")
        w("\n(칸: 값 · 거래 수 · 1회 평균 0.50% / 상위 5% 뺀 평균 0.35%)\n")
    g = J.get("gap") or {}
    if g:
        w(f"### 갭 위험 (B6, 보고) — 다음날 시가 갭 −5% 이하로 판 거래 {g.get('gap_trades', 0)}건"
          f" ({f(g.get('share'), 1)}%), 평균 손익 {f(g.get('avg_ret'), 2, True)}%, 가장 큰 갭 {f(g.get('worst_gap'), 1, True)}%")
        w("")
    sm = J.get("detail", {}).get("sample", {})
    if sm:
        w(f"### 표본 (G7) — {sm.get('rule')}: 전체 {sm.get('total')}건 · 확인 기간 {sm.get('validate')}건 · "
          f"{sm.get('stocks')}종목 · 연 {sm.get('per_year')}건 → {'✅' if sm.get('G7') else '❌'}")
    print("\n".join(out))


if __name__ == "__main__":
    main(sys.argv[1])
