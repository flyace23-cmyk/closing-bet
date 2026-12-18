"""검증 표준 v2 — 판정표와 라벨 (B 수익형)

원문: 정훈의 전략 검증 표준 v2 (2026-11-28 확정) — 2장 판정 단계, 3장 공통 관문 G1~G7, 4장 B 수익형.
사전등록 v2 (`preregistration-v2.md`) 6장이 이 코드와 같은 내용이다.

B 수익형 합격선 (표준 v2 4장)  — 판정 비용은 스트레스 0.50% (G3)
  B1  1회 평균 (비용 0.50%)                > 0
      * 생존 편향이 남거나(G5) 시험 수가 20개를 넘으면(G6) +0.10%p 엄하게
  B2  상위 5% 뺀 1회 평균 (비용 0.35%)      > 0
  B3  대조군 우위 — 1회 평균 차이를 날짜로 묶어 t ≥ 2  (시험 수 20개 초과면 t ≥ 2.5)
  B4  계좌 결과 (확인 기간) — 연 수익 > 0, 칼마가 지수 보유(코스피)보다 높음
  B5  전략 단독 최대 낙폭 -25% 이내
  B6  밤사이·갭 위험 — 다음날 시가 갭으로 -5% 이하 손실이 난 거래의 빈도·평균 손실 (보고만)

공통 관문 (표준 v2 3장)
  G3  비용: 기본 0.35% / 판정 0.50% / 극단 0.70%(보고만)
  G4  네 구간(2015~19, 2020~22, 2023~24, 2025~26) 중 3개 이상에서 핵심 지표(B1·B2) 성립
  G6  이웃 값 격자: 각 숫자 ±25%, 3단계. 격자 칸의 70% 이상이 B1·B2 를 넘고,
      고른 값의 양옆 칸도 넘을 것(봉우리 끝이 아니라 평평한 언덕)
  G7  최소 표본: 자주 매매(연 20건 이상) 300건↑·확인 기간 100건↑·50종목↑ /
      드물게 매매(연 20건 미만) 100건↑·확인 기간 30건↑. 미달이면 '관찰'

라벨 (표준 v2 2장)
  버림        — 고르는 기간과 확인 기간 모두 B1 또는 B2 미달 (진입 우위 없음)
  참고        — 두 기간 중 한 기간에서만 B1·B2 성립 (일부 조건에서만 좋음),
                또는 나머지 기준(B3·B4·B5·G4·G6) 중 3개 이상 미달
  관찰        — 두 기간 B1·B2 성립, 나머지 기준 1~2개 미달 / 또는 G7 표본 미달
  조건부 통과 — 두 기간 B1·B2 성립 + 칼마가 지수보다 높음(B4) + 나머지 중 1개만 미달 + 표본 충족
  통과        — 모두 넘음
"""
LABELS = ("통과", "조건부 통과", "관찰", "참고", "버림")

MDD_FLOOR = -25.0          # B5
STRICT_ADD = 0.10          # 생존 편향 남음 / 시험 수 20 초과 → B1 기준 +0.10%p
T_MIN, T_MIN_STRICT = 2.0, 2.5   # B3
TRIALS_STRICT = 20         # G6 시험 수
SUBPASS_MIN = 3            # G4
GRID_SHARE = 0.70          # G6
FREQ_PER_YEAR = 20         # G7 자주/드물게 경계


def _v(d, k):
    return None if d is None else d.get(k)


def b_core(run_judge, run_base, extra=0.0):
    """B1·B2 — 한 기간의 핵심 지표. run_judge=0.50% 성적, run_base=0.35% 성적"""
    avg, trim = _v(run_judge, "avg"), _v(run_base, "avg_trim5")
    b1 = avg is not None and avg > extra
    b2 = trim is not None and trim > 0
    return dict(B1=bool(b1), B2=bool(b2), ok=bool(b1 and b2), avg_050=avg, trim5_035=trim, need_b1=extra)


def b_account(run_judge):
    """B4·B5 — 계좌 결과"""
    k = _v(run_judge, "kospi") or {}
    cagr, calmar, mdd = _v(run_judge, "cagr"), _v(run_judge, "calmar"), _v(run_judge, "mdd")
    b4 = (cagr is not None and cagr > 0 and calmar is not None
          and (k.get("calmar") is None or calmar > k["calmar"]))
    b5 = mdd is not None and mdd >= MDD_FLOOR
    return dict(B4=bool(b4), B5=bool(b5), cagr=cagr, calmar=calmar, kospi_calmar=k.get("calmar"), mdd=mdd)


def sample_ok(total_trades, val_trades, n_stocks, per_year):
    """G7"""
    freq = (per_year or 0) >= FREQ_PER_YEAR
    if freq:
        ok = total_trades >= 300 and val_trades >= 100 and n_stocks >= 50
        rule = "자주 매매: 전체 300건↑ · 확인 기간 100건↑ · 50종목↑"
    else:
        ok = total_trades >= 100 and val_trades >= 30
        rule = "드물게 매매: 전체 100건↑ · 확인 기간 30건↑"
    return dict(G7=bool(ok), rule=rule, total=total_trades, validate=val_trades, stocks=n_stocks,
                per_year=per_year)


def grid_ok(cells, base_key="base"):
    """G6 — cells: [{param, step(-1/0/+1), ok}] ; 70% 이상 통과 + 고른 값 양옆도 통과"""
    if not cells:
        return dict(G6=None, share=None, edge=[])
    share = sum(1 for c in cells if c["ok"]) / len(cells)
    edge = sorted({c["param"] for c in cells if c["step"] != 0 and not c["ok"]})
    return dict(G6=bool(share >= GRID_SHARE and not edge), share=round(share, 3), edge=edge)


def judge(sel_j, sel_b, val_j, val_b, sub_core, control_t, grid, sample, survivor_bias, trials):
    """라벨 하나와 근거.

    sel_j/sel_b : 고르는 기간 0.50%/0.35% 성적,  val_j/val_b : 확인 기간 0.50%/0.35% 성적
    sub_core    : {구간: b_core 결과}
    control_t   : 확인 기간 대조군 t 값 (날짜로 묶은 1회 평균 차이)
    grid        : grid_ok() 결과,  sample : sample_ok() 결과
    """
    strict = survivor_bias or (trials or 0) > TRIALS_STRICT
    extra = STRICT_ADD if strict else 0.0
    t_need = T_MIN_STRICT if (trials or 0) > TRIALS_STRICT else T_MIN
    s_core, v_core = b_core(sel_j, sel_b, extra), b_core(val_j, val_b, extra)
    acc = b_account(val_j)
    sub_n = sum(1 for r in sub_core.values() if r["ok"])
    checks = dict(
        sel_B1B2=s_core["ok"], val_B1B2=v_core["ok"],
        B3=bool(control_t is not None and control_t >= t_need),
        B4=acc["B4"], B5=acc["B5"],
        G4=sub_n >= SUBPASS_MIN,
        G6=grid.get("G6"),
        G7=sample["G7"],
    )
    detail = dict(select=s_core, validate=v_core, account=acc, control_t=control_t, t_need=t_need,
                  subperiods_passed=sub_n, grid=grid, sample=sample, strict=strict, b1_need=extra)
    reasons = []
    if not s_core["ok"] and not v_core["ok"]:
        reasons.append(f"고르는 기간·확인 기간 모두 B1(1회 평균 0.50% > {extra:.2f}) 또는 "
                       f"B2(상위5% 뺀 평균 0.35% > 0) 미달 — 진입 우위 없음")
        return dict(label="버림", checks=checks, detail=detail, reasons=reasons)
    if s_core["ok"] != v_core["ok"]:
        good = "고르는 기간" if s_core["ok"] else "확인 기간"
        reasons.append(f"B1·B2가 {good}에서만 성립 — 일부 조건에서만 좋음")
        return dict(label="참고", checks=checks, detail=detail, reasons=reasons)

    names = {"B3": f"대조군 우위 t ≥ {t_need}", "B4": "계좌 연 수익 > 0·칼마 > 코스피",
             "B5": f"MDD {MDD_FLOOR:.0f}% 이내", "G4": f"4구간 중 {SUBPASS_MIN}개 이상",
             "G6": "이웃 값 고원"}
    miss = [k for k in ("B3", "B4", "B5", "G4", "G6") if checks[k] is False]
    for k in miss:
        reasons.append(f"{names[k]} 미달")
    if not checks["G7"]:
        reasons.append(f"표본 부족 ({sample['rule']})")
    if len(miss) >= 3:
        return dict(label="참고", checks=checks, detail=detail, reasons=reasons)
    if not checks["G7"]:
        return dict(label="관찰", checks=checks, detail=detail, reasons=reasons)
    if not miss:
        return dict(label="통과", checks=checks, detail=detail, reasons=["B1~B5 · G4 · G6 · G7 모두 넘음"])
    if len(miss) == 1 and checks["B4"]:
        return dict(label="조건부 통과", checks=checks, detail=detail, reasons=reasons)
    return dict(label="관찰", checks=checks, detail=detail, reasons=reasons)
