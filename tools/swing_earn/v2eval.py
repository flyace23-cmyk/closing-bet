"""검증 표준 v2 (B 수익형) — 대조군 t · 이웃 값 격자 · 갭 위험 · 표본 · 최종 판정

backtest_swing_earn.main() 이 기간별 성적을 다 만든 뒤에 부른다.

대조군 (B3) — '같은 날·같은 조건의 아무 종목'
  신호 하나하나를 한 건의 매매로 따로 돌린다(칸 수 제한 없이). 같은 날, 실적·시총·거래대금·시장 브레이크를
  통과한 종목 중에서 신호 수만큼 무작위로 골라 **같은 진입(다음날 시가)·같은 청산**으로 돌린다.
  차트 조건(주도 → 눌림 → 거래량 감소)만 뺀 매매다. 씨드 1000~1019 로 20번.
  날짜마다 (규칙 1회 평균 − 무작위 1회 평균) 을 구하고, 그 날짜별 차이로 t 를 낸다.

이웃 값 격자 (G6) — 규칙 안의 숫자를 하나씩 ±25% 로 바꿔 확인 기간을 다시 돌린다 (나머지는 그대로).
  칸이 B1(1회 평균 0.50%) · B2(상위 5% 뺀 평균 0.35%) 를 넘는지 본다.
  포트폴리오 숫자(최대 10종목·종목당 10%)는 규칙 숫자가 아니라 계좌 설정이라 뺀다.
"""
import numpy as np
import pandas as pd

import swing_earn as se
import standard as std


# ---------- 신호 하나 = 매매 한 건 ----------
def event_returns(events, C, O, H, L, IX, cfg, end, delist, last_bar):
    """events: [(신호일 행번호 t, 열번호 j)] → 같은 순서의 수익률(%) 배열.
    진입 = t+1 시가 (fill next_open), 청산 = backtest 의 exit_actions 와 같다."""
    import backtest_swing_earn as bt
    Ci, Oi, Hi, Li = C.values, O.values, H.values, L.values
    m10, m20 = IX["ma10"].values, IX["ma20"].values
    idx = C.index
    codes = list(C.columns)
    hc = cfg["cost"] / 200.0
    t_end = int(np.searchsorted(idx.values, end, side="right")) - 1
    out = np.full(len(events), np.nan)
    for k, (t, j) in enumerate(events):
        e = t + 1
        if e > t_end or not np.isfinite(Oi[e, j]) or Oi[e, j] <= 0:
            continue
        code = codes[j]
        stop_day = min(delist.get(code, "99999999"), last_bar.get(code, "99999999"))
        st = bt.new_state(Oi[e, j], idx[e], cfg)
        got = 0.0
        last_c = Oi[e, j]
        for d in range(e, t_end + 1):
            o, h, l, c = Oi[d, j], Hi[d, j], Li[d, j], Ci[d, j]
            if np.isfinite(c):
                last_c = c
            if idx[d] >= stop_day:
                got += st["rest"] * (c if np.isfinite(c) else last_c) * (1 - hc)
                st["rest"] = 0.0
                break
            if not (np.isfinite(o) and np.isfinite(c)):
                continue
            for share, px, why in bt.exit_actions(st, o, h, l, c, m10[d, j], m20[d, j], cfg):
                got += share * px * (1 - hc)
            if st["rest"] <= 1e-9:
                break
        if st["rest"] > 1e-9:                      # 기간 끝 — 종가로 정리
            got += st["rest"] * last_c * (1 - hc)
        out[k] = (got / (Oi[e, j] * (1 + hc)) - 1) * 100
    return out


def universe_mask(IX, cap, earn, brake, mkt, C, cfg):
    """대조군 후보: 차트 조건만 뺀 같은 조건 (실적·시총·거래대금·시장 브레이크)"""
    ok = (IX["value20"] >= cfg.get("value_min", se.VALUE_MIN)) & C.notna()
    if cfg.get("cap_min", se.CAP_MIN) > 0:
        ok = ok & (cap.reindex_like(ok) >= cfg.get("cap_min", se.CAP_MIN))
    if cfg.get("earn", True):
        ok = ok & earn.reindex(index=ok.index, columns=ok.columns).eq(True)
    if cfg.get("brake", True):
        idx_of = se.check_market_index(mkt, brake, ok.columns)
        up = {k: s.reindex(ok.index).eq(True).to_numpy(dtype=bool) for k, s in brake.items()}
        no = np.zeros(len(ok), dtype=bool)
        ok = ok & pd.DataFrame(np.column_stack([up.get(idx_of[c], no) for c in ok.columns]),
                               index=ok.index, columns=ok.columns)
    return ok.fillna(False).astype(bool)


def control_test(sig, pool, C, O, H, L, IX, cfg, start, end, delist, last_bar, n=20):
    """B3 — 날짜로 묶은 (규칙 − 무작위) 1회 평균 차이의 t"""
    idx = C.index
    rows = np.where((idx >= start) & (idx <= end))[0]
    S, P = sig.reindex(columns=C.columns).fillna(False).values, pool.reindex(columns=C.columns).fillna(False).values
    ev = [(t, j) for t in rows for j in np.where(S[t])[0]]
    r_rule = event_returns(ev, C, O, H, L, IX, cfg, end, delist, last_bar)
    by_day_rule = pd.Series(r_rule, index=[t for t, _ in ev]).dropna().groupby(level=0).mean()
    ctrl = {}
    for s in range(n):
        rng = np.random.default_rng(1000 + s)
        cev = []
        for t in by_day_rule.index:
            pool_j = np.where(P[t])[0]
            k = int(S[t].sum())
            if len(pool_j) == 0 or k == 0:
                continue
            for j in rng.choice(pool_j, size=min(k, len(pool_j)), replace=False):
                cev.append((t, j))
        rc = event_returns(cev, C, O, H, L, IX, cfg, end, delist, last_bar)
        for (t, _), r in zip(cev, rc):
            if np.isfinite(r):
                ctrl.setdefault(t, []).append(r)
    by_day_ctrl = pd.Series({t: np.mean(v) for t, v in ctrl.items()})
    both = by_day_rule.index.intersection(by_day_ctrl.index)
    diff = (by_day_rule[both] - by_day_ctrl[both]).astype(float)
    nd = len(diff)
    t = float(diff.mean() / (diff.std(ddof=1) / np.sqrt(nd))) if nd > 2 and diff.std(ddof=1) > 0 else None
    allc = np.concatenate([np.array(v) for v in ctrl.values()]) if ctrl else np.array([])
    return dict(seeds=n, events=int(np.isfinite(r_rule).sum()), days=nd,
                rule_avg=round(float(np.nanmean(r_rule)), 2) if len(r_rule) else None,
                control_avg=round(float(allc.mean()), 2) if len(allc) else None,
                diff_by_day=round(float(diff.mean()), 2) if nd else None,
                t=round(t, 2) if t is not None else None)


# ---------- 갭 위험 (B6, 보고만) ----------
def gap_report(tr):
    if tr is None or not len(tr) or "gap" not in tr:
        return dict(n=0)
    g = tr[tr.gap <= -5.0]
    return dict(trades=int(len(tr)), gap_trades=int(len(g)), share=round(len(g) / len(tr) * 100, 1),
                avg_ret=round(float(g.ret.mean()), 2) if len(g) else None,
                worst_gap=round(float(g.gap.min()), 1) if len(g) else None)


# ---------- 이웃 값 격자 (G6) ----------
GRID = [  # (이름, 설명, 기본, 아래, 위)
    ("stop", "손절 폭", 0.05, 0.0375, 0.0625),
    ("target", "절반 익절", 0.10, 0.075, 0.125),
    ("trail", "남은 절반 고점 대비", 0.05, 0.0375, 0.0625),
    ("dry", "거래량 감소 배수", 0.8, 0.6, 1.0),
    ("surge", "1달 상승률", 0.15, 0.1125, 0.1875),
    ("earn_min", "영업이익 YoY", 0.15, 0.1125, 0.1875),
    ("pull_band", "눌림 구간 폭", 0.02, 0.015, 0.025),
    ("pull_gap", "10일 고점 아래 폭", 0.02, 0.015, 0.025),
    ("cap_min", "시가총액 하한(억)", 3000, 2250, 3750),
    ("value_min", "거래대금 하한(억)", 100, 75, 125),
    ("ma10", "10일선 일수", 10, 8, 12),
    ("ma20", "20일선 일수", 20, 15, 25),
    ("hi_recent", "최근 고점 일수", 10, 8, 12),
    ("hi_window", "고점 기준 일수", 20, 15, 25),
    ("surge_window", "상승률 일수", 20, 15, 25),
    ("v_short", "짧은 거래량 평균", 5, 4, 6),
    ("v_long", "긴 거래량 평균", 20, 15, 25),
    ("brake_ma", "지수 이평 일수", 20, 15, 25),
]


def grid_cell(name, value, base, ctx):
    """숫자 하나를 바꾼 (cfg, IX, earn, brake) 를 만든다. ctx = 원래 재료"""
    C, H, V, IX, earn, brake, cfg, earn_series, idx_raw = (ctx[k] for k in
                                                            ("C", "H", "V", "IX", "earn", "brake", "cfg",
                                                             "earn_series", "idx_raw"))
    c, ix, er, br = dict(cfg), dict(IX), earn, brake
    if name in ("stop", "target", "trail", "dry", "surge", "cap_min", "value_min"):
        c[name] = value
    elif name == "earn_min":
        old = se.EARN_MIN
        se.EARN_MIN = value
        try:
            er = se.earnings_pass(earn_series, C.index)
        finally:
            se.EARN_MIN = old
    elif name == "pull_band":
        c["pull_hi"], c["pull_lo"] = 1 + value, 1 - value
    elif name == "pull_gap":
        c["_pull_gap"] = 1 - value
    elif name == "ma10":
        ix["ma10"] = C.rolling(value).mean()
    elif name == "ma20":
        ix["ma20"] = C.rolling(value).mean()
    elif name == "hi_recent":
        ix["hi10"] = H.rolling(value).max()
        c["_hi_recent"] = value
    elif name == "hi_window":
        ix["hi20"] = H.rolling(value).max()
    elif name == "surge_window":
        ix["r20"] = C / C.shift(value) - 1
    elif name == "v_short":
        ix["v5"] = V.rolling(value).mean()
    elif name == "v_long":
        ix["v20"] = V.rolling(value).mean()
    elif name == "brake_ma":
        old = se.BRAKE_MA
        se.BRAKE_MA = value
        try:
            br = se.market_brake(idx_raw)
        finally:
            se.BRAKE_MA = old
    return c, ix, er, br


def signals_with(ix, cap, er, br, mkt, C, c):
    """PULL_HI_GAP·HI_RECENT 처럼 모듈 상수로 들어간 숫자는 잠깐 바꿔서 신호를 만든다"""
    old_gap, old_hr = se.PULL_HI_GAP, se.HI_RECENT
    if "_pull_gap" in c:
        se.PULL_HI_GAP = c["_pull_gap"]
    if "_hi_recent" in c:
        se.HI_RECENT = c["_hi_recent"]
    try:
        return se.signals(ix, cap, er, br, mkt, C, c)
    finally:
        se.PULL_HI_GAP, se.HI_RECENT = old_gap, old_hr


def run_grid(ctx, run_period, extra):
    """run_period(cfg, IX, sig) → (0.50% stats, 0.35% stats).  extra = B1 기준(%p)"""
    rows = []
    for name, desc, base, lo, hi in GRID:
        for step, v in ((-1, lo), (0, base), (1, hi)):
            if step == 0 and rows and any(r["step"] == 0 for r in rows):
                # 기본값 칸은 한 번만 계산하고 다른 숫자에도 같은 값을 쓴다
                b = next(r for r in rows if r["step"] == 0)
                rows.append(dict(b, param=name, desc=desc, value=v))
                continue
            c, ix, er, br = grid_cell(name, v, base, ctx)
            sig = signals_with(ix, ctx["cap"], er, br, ctx["mkt"], ctx["C"], c)
            sj, sb = run_period(c, ix, sig)
            core = std.b_core(sj, sb, extra)
            rows.append(dict(param=name, desc=desc, step=step, value=v, trades=sj.get("trades"),
                             avg_050=sj.get("avg"), trim5_035=sb.get("avg_trim5"),
                             total_050=sj.get("total_return"), ok=core["ok"]))
    return rows
