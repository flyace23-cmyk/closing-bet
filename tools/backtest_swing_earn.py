"""중기 스윙 초안 — 백테스트 (실적 필터 + 눌림목) · 검증 표준 v2

사용
  python tools/backtest_swing_earn.py                        # 표준 v2 기본: 6구간 × 비용 3개
  python tools/backtest_swing_earn.py --periods select       # 고르는 기간만
  python tools/backtest_swing_earn.py --periods validate     # 확인 기간만
  python tools/backtest_swing_earn.py --control 30           # 무작위 진입 대조군 30회
  python tools/backtest_swing_earn.py --neighbors            # 손절·거래량·눌림 구간 앞뒤 값 (보고만)
  python tools/backtest_swing_earn.py --fill close           # 당일 종가 매수 (민감도)
  python tools/backtest_swing_earn.py --no-delist            # 상폐 종목 빼고 (생존 편향 있음)
  python tools/backtest_swing_earn.py --check-only           # 데이터만 점검 (백테스트 안 돌림)

기간 (검증 표준 v2)
  고르는 기간 select   2015-07-01 ~ 2022-12-31   — 규칙·옵션을 고르는 데만 쓴다
  확인 기간   validate 2023-01-01 ~ 2026-09-11   — 고른 뒤에 한 번만 본다 (판정은 여기)
  하위 4구간 sub       2015~19 · 2020~22 · 2023~24 · 2025~26 — 3개 이상에서 기준을 넘어야 함
  2026-09-14부터 네이버 일봉에 애프터장이 섞여서 9/11에서 끊는다.

비용 (검증 표준 v2)
  기본 0.35% / 판정 0.50% / 보고만 0.70%. 판정은 0.50% 하나로 하고, 0.35%에서 같은 결론이어야 한다.
  'avg_trim5' = 수익률 상위 5% 거래를 뺀 평균 (대박 몇 건이 평균을 만드는지 보려고).

체결 (검증 표준 v2)
  기본은 '종가 신호 → 다음날 시가 매수'(FILL_ENTRY). 당일 종가 매수는 --fill close 로 민감도만.
  손절은 장중 닿으면 손절가, 시가가 이미 손절가 아래면 시가.
  종가 조건(20일선·10일선 이탈, 고점 -5%)으로 나가는 건 다음날 시가.
  상장폐지 종목은 마지막 거래일 종가로 강제 청산하고 그 거래를 성적에 넣는다.

대조군 (검증 표준 v2)
  같은 종목군에서 '아무 날 산 것' — 신호 대신 같은 날 같은 수만큼 무작위로 골라 사고,
  청산·칸 수·비용은 같게 두고 여러 번(기본 20회) 평균한다. --control N 으로 횟수 조절.

이웃 값 (검증 표준 v2, --neighbors)
  손절 -4/-5/-6%, 거래량 0.7/0.8/0.9배, 눌림 구간 넓게/기본/좁게 — '보고만' 한다.
  결과가 한 점(기본값)에만 몰려 좋은지 확인하는 용도이고, 판정에는 라벨 판단에만 쓴다.

판정 (tools/swing_earn/standard.py)
  통과 / 조건부 통과 / 관찰 / 참고 / 버림 — 확인 기간 · 비용 0.50% 성적 하나로 정한다.

데이터는 미리 받아 둔 캐시를 쓴다 (만드는 스크립트: tools/swing_earn/fetch_data.py, earnings.py, delist.py).
  기본값 records/research/swing_earn/cache/{px.pkl, earnings.pkl}
  예전 작업 공간 캐시(<작업공간>/work/swing_earn/cache)가 있으면 그것도 찾는다. 다른 위치면 --cache/--earn.

계산 방식
  - 종목당 자금 10%, 최대 10종목, 신호가 많으면 20일 평균 거래대금 큰 순서
  - 거래정지(결측)일은 사고팔지 않는다. 자산 평가는 '마지막 종가'로 한다 (0원 처리 안 함)
  - 기간 마지막 날까지 들고 있는 종목은 그날 종가로 정리한 성적(liquidated)을 따로 낸다
  - 옵션을 바꿔 돌릴 때마다 실험 번호를 매겨 records/research/swing_earn/experiments.json 에 남긴다
    (같은 설정은 한 번으로 센다. 사전등록의 '실험 개수 제한'을 세는 데 쓴다)
"""
import os, sys, json, argparse, pickle, hashlib, time
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.dirname(os.path.dirname(ROOT))   # 이 저장소를 클론해 둔 작업 공간
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools", "swing_earn"))
import swing_earn as se  # noqa: E402
import standard as std  # noqa: E402

CACHE = os.path.join(ROOT, "records", "research", "swing_earn", "cache")
LEGACY = os.path.join(WORK, "work", "swing_earn", "cache")
EXP_PATH = os.path.join(ROOT, "records", "research", "swing_earn", "experiments.json")

PERIODS = {
    "select": ("고르는 기간", se.SEL_START, se.SEL_END),
    "validate": ("확인 기간", se.VAL_START, se.VAL_END),
}
for _k, (_s, _e) in se.SUBPERIODS.items():
    PERIODS[f"sub:{_k}"] = (f"하위 {_k}", _s, _e)
STANDARD_KEYS = ["select", "validate"] + [f"sub:{k}" for k in se.SUBPERIODS]


# ---------- 청산 규칙 (모의 관리와 백테스트가 같이 쓴다) ----------
def new_state(entry_px, entry_date, cfg):
    return dict(entry=entry_px, date=entry_date, stop=entry_px * (1 - cfg["stop"]), half=False,
                peak=entry_px, rest=1.0, pending=None)


def exit_actions(st, o, h, l, c, ma10, ma20, cfg):
    """오늘 봉 하나로 할 일. [(비중, 체결가, 이유)] 를 돌려준다 (1.0=전량, 0.5=절반)."""
    acts = []
    if st["pending"]:                                  # 어제 종가 조건 → 오늘 시가
        acts.append((st["rest"], o, st["pending"]))
        st["rest"], st["pending"] = 0.0, None
        return acts
    if l <= st["stop"]:                                # 손절 (장중)
        acts.append((st["rest"], min(o, st["stop"]), "손절" if st["stop"] < st["entry"] else "추적손절"))
        st["rest"] = 0.0
        return acts
    if not st["half"] and h >= st["entry"] * (1 + cfg["target"]):   # +10% 절반 익절
        acts.append((0.5, max(o, st["entry"] * (1 + cfg["target"])), "익절"))
        st["half"], st["rest"] = True, 0.5
    st["peak"] = max(st["peak"], c)
    why = None
    if st["rest"] > 0:                                 # 종가 기준 → 다음날 시가
        if st["half"] and c <= st["peak"] * (1 - cfg["trail"]):
            why = "추적손절"
        elif st["half"] and c < ma10:
            why = "10일선 이탈"
        elif c < ma20 and not cfg.get("no_ma20_exit"):
            why = "20일선 이탈"
    if why and cfg.get("close_fill"):                  # 비교용: 그날 종가로 체결
        acts.append((st["rest"], c, why))
        st["rest"] = 0.0
    elif why:
        st["pending"] = why
    return acts


# ---------- 포트폴리오 ----------
def sim(C, O, H, L, Cv, IX, sig, cfg, start, end, delist=None, last_bar=None):
    """Cv = 자산 평가용 종가(거래정지일은 마지막 종가). 매매 판단은 C/O/H/L 원값.

    cfg['fill'] == 'next_open' 이면 sig 는 **어제** 신호가 오늘 행에 오도록 밀어 둔 표를 준다
    (호출하는 쪽에서 sig.shift(1) 로 만든다). 'close' 이면 그날 종가에 그날 신호로 산다.
    delist: {코드: 'YYYYMMDD'} 상장폐지일. last_bar: {코드: 마지막 봉} — 데이터 끝 전에 봉이 끊긴 종목만.
    마지막 거래일 종가로 강제 청산한다.

    하루 순서 (2026-12-18 고침 — 시간 순서를 실제와 맞춤)
      ① 시가: 어제 종가 조건으로 정해 둔 매도(다음날 시가) 체결
      ② 시가: 매수 (next_open). 크기·순서는 **어제까지** 값(어제 평가액, 어제 20일 거래대금)으로 정한다
      ③ 장중·종가: 손절·익절·종가 조건 판단 (오늘 산 종목 포함), 상장폐지 마지막 날 정리
      fill == 'close' 이면 ②를 ③ 뒤 종가에 한다 (민감도).
    """
    dates = C.index[(C.index >= start) & (C.index <= end)]
    codes = list(C.columns)
    Ci, Oi, Hi, Li = C.values, O.values, H.values, L.values
    Cvi = Cv.reindex(columns=codes).values
    ma10, ma20 = IX["ma10"].values, IX["ma20"].values
    val = IX["value20"].values
    col = {c: i for i, c in enumerate(codes)}
    half_cost = cfg["cost"] / 200.0            # 왕복 비용% → 한쪽(매수·매도) 비율
    fill = cfg.get("fill", se.FILL_ENTRY)
    S = sig.reindex(columns=codes).fillna(False).values
    dlast = delist or {}
    lbar = last_bar or {}
    cash, pos, trades, curve = 1.0, {}, [], []
    prev_eq = 1.0

    def sell(p, share, px, why, day, ti, j):
        nonlocal cash
        money = share * p["qty0"] * px * (1 - half_cost)
        cash += money
        p["proceeds"] += money
        p.setdefault("parts", []).append((day, why, px))
        if ti > 0 and np.isfinite(Ci[ti - 1, j]) and px == Oi[ti, j] and Oi[ti, j] / Ci[ti - 1, j] - 1 <= -0.05:
            p["gap"] = min(p.get("gap", 0.0), Oi[ti, j] / Ci[ti - 1, j] - 1)   # 갭 위험 기록

    def buy(day, ti):
        nonlocal cash
        slots = cfg["max_pos"] - len(pos)
        if slots <= 0:
            return []
        row = S[ti]
        cand = np.where(row)[0]
        px_of = Oi[ti] if fill == se.FILL_ENTRY else Ci[ti]
        rank_t = ti - 1 if (fill == se.FILL_ENTRY and ti > 0) else ti     # 미래 정보 없이 순서 정하기
        cand = [j for j in cand if codes[j] not in pos and np.isfinite(px_of[j]) and px_of[j] > 0
                and not (codes[j] in dlast and day >= dlast[codes[j]])]
        if len(cand) > slots:
            cand.sort(key=lambda j: -(val[rank_t, j] if np.isfinite(val[rank_t, j]) else 0))
        base_eq = prev_eq if fill == se.FILL_ENTRY else (
            cash + sum(p["rest"] * p["qty0"] * Cvi[ti, col[c]] for c, p in pos.items() if np.isfinite(Cvi[ti, col[c]])))
        new = []
        for j in cand[:slots]:
            px = px_of[j]
            size = min(cfg["pos"] * base_eq, cash)      # 현금 한도 안에서만 (레버리지 없음)
            if size < 1e-4:
                continue
            qty = size / px / (1 + half_cost)              # 매수 비용까지 포함해 현금을 뺀다
            cost_in = qty * px * (1 + half_cost)
            cash -= cost_in
            code = codes[j]
            pos[code] = dict(new_state(px, day, cfg), qty0=qty, basis=cost_in, proceeds=0.0,
                             parts=[], name=code)
            new.append(code)
        return new

    for day in dates:
        ti = C.index.get_loc(day)
        # ① 시가 — 어제 정한 매도
        for code in list(pos):
            p, j = pos[code], col[code]
            if p.get("pending") and np.isfinite(Oi[ti, j]):
                for share, px, why in exit_actions(p, Oi[ti, j], Hi[ti, j], Li[ti, j], Ci[ti, j],
                                                   ma10[ti, j], ma20[ti, j], cfg):
                    sell(p, share, px, why, day, ti, j)
                if p["rest"] <= 1e-9:
                    _close_trade(trades, pos, code, p, day, C, half_cost)
        # ② 시가 매수
        if fill == se.FILL_ENTRY:
            buy(day, ti)
        # ③ 장중·종가
        for code in list(pos):
            p, j = pos[code], col[code]
            o, h, l, c = Oi[ti, j], Hi[ti, j], Li[ti, j], Ci[ti, j]
            gone = (code in dlast and day >= dlast[code]) or (code in lbar and day >= lbar[code])
            if gone:                          # 상장폐지·데이터 끊김 — 마지막 거래일 종가로 정리
                px = c if np.isfinite(c) else Cvi[ti, j]
                if not np.isfinite(px):
                    continue
                sell(p, p["rest"], px, "상장폐지", day, ti, j)
                p["rest"] = 0.0
                _close_trade(trades, pos, code, p, day, C, half_cost)
                continue
            if p["date"] == day and fill == se.FILL_SENS:
                continue                      # 종가에 산 날은 판단하지 않음
            if not np.isfinite(c) or not np.isfinite(o) or p.get("pending"):
                continue                      # 거래정지 → 그대로 보유 (평가는 Cv) / 이미 내일 시가 매도 예정
            for share, px, why in exit_actions(p, o, h, l, c, ma10[ti, j], ma20[ti, j], cfg):
                sell(p, share, px, why, day, ti, j)
            if p["rest"] <= 1e-9:
                _close_trade(trades, pos, code, p, day, C, half_cost)
        if fill == se.FILL_SENS:
            buy(day, ti)
        tot = sum(p["rest"] * p["qty0"] * Cvi[ti, col[c]] for c, p in pos.items() if np.isfinite(Cvi[ti, col[c]]))
        prev_eq = cash + tot
        curve.append((day, cash + tot, tot / (cash + tot) if (cash + tot) > 0 else 0.0))
    eq = pd.DataFrame(curve, columns=["date", "equity", "inv"]).set_index("date")
    return pd.DataFrame(trades), eq, pos


def _close_trade(trades, pos, code, p, day, C, half_cost):
    """포지션을 거래 한 건으로 기록하고 목록에서 지운다 (전량 청산된 경우)."""
    if p["rest"] > 1e-9:
        return
    trades.append(dict(code=code, name=p["name"], entry=p["date"], exit=day, buy=p["entry"],
                       days=len(C.index[(C.index > p["date"]) & (C.index <= day)]),
                       ret=round((p["proceeds"] / p["basis"] - 1) * 100, 2),
                       why=p["parts"][-1][1] if p["parts"] else "기타",
                       peak=round((p["peak"] / p["entry"] - 1) * 100, 1),
                       half=any(x[1] == "익절" for x in p["parts"]), forced=False,
                       gap=round(p.get("gap", 0.0) * 100, 1)))
    pos.pop(code, None)


def liquidate(pos, C, Cv, last_day, cfg):
    """기간 마지막 날까지 들고 있는 종목을 그날 종가로 정리했다고 보고 거래를 만든다."""
    half_cost = cfg["cost"] / 200.0
    rows = []
    for code, p in pos.items():
        px = Cv.at[last_day, code] if code in Cv.columns and last_day in Cv.index else np.nan
        if not np.isfinite(px):                       # 마지막 날 값이 없으면 그 전 마지막 종가
            ser = Cv[code].dropna() if code in Cv.columns else pd.Series(dtype=float)
            if ser.empty:
                continue
            px = ser.iloc[-1]
        proceeds = p["proceeds"] + p["rest"] * p["qty0"] * px * (1 - half_cost)
        rows.append(dict(code=code, name=p["name"], entry=p["date"], exit=last_day, buy=p["entry"],
                         days=len(C.index[(C.index > p["date"]) & (C.index <= last_day)]),
                         ret=round((proceeds / p["basis"] - 1) * 100, 2),
                         why="기간종료(종가)", peak=round((p["peak"] / p["entry"] - 1) * 100, 1),
                         half=any(x[1] == "익절" for x in p["parts"]), forced=True))
    return pd.DataFrame(rows)


# ---------- 성적표 ----------
def bench_stats(series):
    """벤치마크 수익률·MDD·칼마"""
    s = series.dropna()
    if s.empty:
        return {}
    yrs = len(s) / 245
    tot = s.iloc[-1] / s.iloc[0] - 1
    mdd = ((s / s.cummax()) - 1).min()
    cagr = (s.iloc[-1] / s.iloc[0]) ** (1 / yrs) - 1 if yrs > 0 else np.nan
    return dict(ret=round(tot * 100, 1),
                cagr=round(cagr * 100, 1) if np.isfinite(cagr) else None,
                mdd=round(mdd * 100, 1),
                calmar=round(cagr / abs(mdd), 2) if mdd < 0 and np.isfinite(cagr) else None)


def stats(tr, eq, bench, cfg, label=""):
    out = {"label": label, "trades": int(len(tr))}
    if len(tr):
        r = tr.ret
        win, loss = r[r > 0], r[r <= 0]
        k = max(1, int(round(len(r) * 0.05)))          # 상위 5% 제외
        trimmed = r.sort_values().iloc[:-k] if len(r) > k else r.iloc[:0]
        out.update(
            win_rate=round((r > 0).mean() * 100, 1),
            avg=round(r.mean(), 2),
            avg_trim5=round(trimmed.mean(), 2) if len(trimmed) else None,
            median=round(r.median(), 2),
            avg_win=round(win.mean(), 2) if len(win) else 0.0,
            avg_loss=round(loss.mean(), 2) if len(loss) else 0.0,
            profit_factor=round(win.sum() / abs(loss.sum()), 2) if len(loss) and loss.sum() != 0 else None,
            best=round(r.max(), 1), worst=round(r.min(), 1),
            avg_days=round(tr.days.mean(), 1),
            half_exit=round(tr.half.mean() * 100, 1),
            by_why=tr.why.value_counts().to_dict(),
        )
        yrs = pd.to_datetime(tr["exit"], format="%Y%m%d").dt.year
        out["by_year"] = {int(y): dict(n=int(len(g)), avg=round(g.ret.mean(), 2),
                                       win=round((g.ret > 0).mean() * 100, 1)) for y, g in tr.groupby(yrs)}
    e = eq.equity
    out["exposure"] = round(eq["inv"].mean() * 100, 1) if "inv" in eq else None
    out["total_return"] = round((e.iloc[-1] / e.iloc[0] - 1) * 100, 1)
    yrs = len(e) / 245
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / yrs) - 1 if yrs > 0 else np.nan
    mdd = ((e / e.cummax()) - 1).min()
    out["cagr"] = round(cagr * 100, 1) if np.isfinite(cagr) else None
    out["mdd"] = round(mdd * 100, 1)
    out["calmar"] = round(cagr / abs(mdd), 2) if mdd < 0 and np.isfinite(cagr) else None
    if bench:
        out["kospi"] = bench.get("KOSPI", {})
        out["kosdaq"] = bench.get("KOSDAQ", {})
    out["cost"] = cfg["cost"]
    out["fill"] = cfg.get("fill", se.FILL_ENTRY)
    out["trades_per_year"] = round(len(tr) / max(yrs, 1e-9), 0)
    return out


# ---------- 대조군 (무작위 진입) ----------
def random_signal(sig, C, seed):
    """같은 날 같은 수만큼, 종목만 무작위로 바꾼 신호 (대조군).

    '아무 날 산 것'과 비교하기 위한 것이다. 청산·칸 수·비용은 실제 실행과 같다.
    """
    rng = np.random.default_rng(seed)
    codes = list(sig.columns)
    S = np.zeros((len(sig), len(codes)), dtype=bool)
    valid = np.isfinite(C.reindex(columns=codes).values) & (C.reindex(columns=codes).values > 0)
    counts = sig.values.sum(axis=1)
    for t in range(len(counts)):
        n = int(counts[t])
        if n <= 0:
            continue
        pool = np.where(valid[t])[0]
        if len(pool) == 0:
            continue
        pick = rng.choice(pool, size=min(n, len(pool)), replace=False)
        S[t, pick] = True
    return pd.DataFrame(S, index=sig.index, columns=codes)


def control_run(C, O, H, L, Cv, IX, sig, cfg, s, e, delist, last_bar, n=20, shift=True):
    """무작위 진입 n회 → 평균 성적"""
    base = sig.shift(1).fillna(False) if shift else sig
    rows = []
    for k in range(n):
        rs = random_signal(sig, C, 1000 + k)
        rs = rs.shift(1).fillna(False) if shift else rs
        tr, eq, pos = sim(C, O, H, L, Cv, IX, rs, cfg, s, e, delist=delist, last_bar=last_bar)
        forced = liquidate(pos, C, Cv, str(eq.index[-1]), cfg) if len(pos) else pd.DataFrame()
        both = pd.concat([tr, forced], ignore_index=True) if len(forced) else tr
        rows.append(stats(both, eq, {}, cfg, f"무작위 {k}"))
    avg = lambda k: round(float(np.mean([r.get(k) for r in rows if r.get(k) is not None])), 2)
    return dict(runs=n, trades=avg("trades"), avg=avg("avg"), avg_trim5=avg("avg_trim5"),
                total_return=avg("total_return"), mdd=avg("mdd"))


# ---------- 데이터 ----------
def default_path(name):
    p = os.path.join(CACHE, name)
    if os.path.exists(p):
        return p
    p2 = os.path.join(LEGACY, name)
    return p2 if os.path.exists(p2) else p


def coverage_ok(C, start, end, min_share=0.5):
    """기간을 돌릴 만큼 종목이 있는지 확인한다.

    표의 첫 날짜만 보면 안 된다 — 오래된 종목 몇 개 때문에 표는 일찍 시작하지만,
    대부분 종목의 봉이 나중에 시작하면 그 기간은 사실상 몇 종목으로 도는 것이다.
    그래서 '기간 초반 5거래일에 종가가 있는 종목 비율'로 본다.
    """
    first, last = str(C.index[0]), str(C.index[-1])
    if last < end:
        return False, f"가격 캐시가 {last} 까지라 {end} 까지 가는 기간은 돌릴 수 없다"
    head = C.loc[(C.index >= start)].iloc[:5]
    if head.empty:
        return False, f"가격 캐시에 {start} 이후 봉이 없다"
    share = float(head.notna().any(axis=0).mean())
    if share < min_share:
        return False, (f"{start} 무렵 종가가 있는 종목이 {share:.1%}뿐이다 "
                       f"(캐시 시작 {first}, {int(head.notna().any(axis=0).sum())}/{C.shape[1]}종목). "
                       f"가격을 다시 받아야 한다: python tools/swing_earn/fetch_data.py --bars 3000")
    warm = int((C.index < start).sum())
    return True, f"기간 시작 시점 종목 {share:.0%}, 워밍업 {warm}거래일"


def log_experiment(cfg_key, argv, path=EXP_PATH):
    """옵션을 바꿔 돌릴 때마다 실험 번호를 남긴다. 같은 설정은 한 번으로 센다."""
    key = hashlib.sha1(json.dumps(cfg_key, sort_keys=True, default=str).encode()).hexdigest()[:12]
    data = {"count": 0, "experiments": []}
    if os.path.exists(path):
        try:
            data = json.load(open(path))
        except Exception:
            pass
    for e in data.get("experiments", []):
        if e.get("key") == key:
            e["runs"] = e.get("runs", 1) + 1
            e["last_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            json.dump(data, open(path, "w"), ensure_ascii=False, indent=1)
            return e["n"], len(data.get("experiments", []))
    n = len(data.get("experiments", [])) + 1
    data.setdefault("experiments", []).append(dict(n=n, key=key, cfg=cfg_key, argv=argv,
                                                   at=time.strftime("%Y-%m-%d %H:%M:%S")))
    data["count"] = n
    os.makedirs(os.path.dirname(path), exist_ok=True)
    json.dump(data, open(path, "w"), ensure_ascii=False, indent=1)
    return n, n


def load_data(cache, earn, end):
    d = pickle.load(open(cache, "rb"))
    px = d["px"]
    mkt = {r["code"]: r["mkt"] for r in d["list"]}
    shares = {r["code"]: r["shares"] for r in d["list"]}
    earn_series = pickle.load(open(earn, "rb")) if os.path.exists(earn) else {}
    C, O, H, L, V = se.tables(px)
    st = "20140101"        # 고르는 기간(2015-07) 워밍업에 충분. 2003년부터 있는 상폐 종목 봉 때문에 표가 커지는 것 방지
    C = C.loc[st:end]; O = O.loc[st:end]; H = H.loc[st:end]; L = L.loc[st:end]; V = V.loc[st:end]
    return d, mkt, shares, earn_series, C, O, H, L, V


def last_bar_map(C):
    """{코드: 마지막 종가가 있는 날짜} — 상장폐지 종목 강제 청산에 쓴다."""
    out = {}
    end = str(C.index[-1])
    for c in C.columns:
        s = C[c].dropna()
        if len(s) and str(s.index[-1]) < end:      # 데이터 끝 전에 봉이 끊긴 종목만 (끝까지 있는 종목은 기말 청산으로)
            out[c] = str(s.index[-1])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=default_path("px.pkl"))
    ap.add_argument("--earn", default=default_path("earnings.pkl"))
    ap.add_argument("--periods", default="standard",
                    help="standard(기본: 고르는·확인 + 하위 4구간) / select / validate / sub / all / start-end")
    ap.add_argument("--end", default=se.END_DEFAULT, help=f"가격을 여기까지만 쓴다 (기본 {se.END_DEFAULT})")
    ap.add_argument("--start", default=None, help="--periods 대신 직접 기간을 줄 때")
    ap.add_argument("--no-earn", action="store_true")
    ap.add_argument("--no-brake", action="store_true")
    ap.add_argument("--breakout", action="store_true")
    ap.add_argument("--ma60", action="store_true")
    ap.add_argument("--cap", type=float, default=se.CAP_MIN)
    ap.add_argument("--value", type=float, default=se.VALUE_MIN)
    ap.add_argument("--dry", type=float, default=se.DRY)
    ap.add_argument("--surge", type=float, default=se.SURGE_MIN)
    ap.add_argument("--pull-hi", type=float, default=se.PULL_HI)
    ap.add_argument("--pull-lo", type=float, default=se.PULL_LO)
    ap.add_argument("--stop", type=float, default=se.STOP, help=f"손절 폭 (기본 {se.STOP})")
    ap.add_argument("--cost", type=float, default=se.COST, help=f"기본 비용 %% (기본 {se.COST})")
    ap.add_argument("--cost-judge", type=float, default=se.COST_JUDGE, help=f"판정 비용 %% (기본 {se.COST_JUDGE})")
    ap.add_argument("--cost-report", type=float, default=se.COST_REPORT, help=f"보고만 비용 %% (기본 {se.COST_REPORT})")
    ap.add_argument("--no-report-cost", action="store_true", help="0.70%% 보고용 비용 생략")
    ap.add_argument("--fill", default=se.FILL_ENTRY, choices=[se.FILL_ENTRY, se.FILL_SENS],
                    help=f"매수 시점 (기본 {se.FILL_ENTRY} = 종가 신호 → 다음날 시가)")
    ap.add_argument("--max-pos", type=int, default=se.MAX_POS)
    ap.add_argument("--close-fill", action="store_true", help="종가 조건 매도를 그날 종가로 (비교용)")
    ap.add_argument("--no-ma20-exit", action="store_true", help="20일선 이탈 청산을 끄고 손절·추적만 (진단용)")
    ap.add_argument("--control", type=int, default=0, help="무작위 진입 대조군 횟수 (0이면 안 함)")
    ap.add_argument("--neighbors", action="store_true", help="손절·거래량·눌림 구간 앞뒤 값 (보고만)")
    ap.add_argument("--no-delist", action="store_true", help="상장폐지 종목을 빼고 (생존 편향 있음)")
    ap.add_argument("--check-only", action="store_true", help="데이터·이름 정합성만 확인하고 백테스트는 안 돌린다")
    ap.add_argument("--no-log", action="store_true", help="실험 기록을 남기지 않는다")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    d, mkt, shares, earn_series, C, O, H, L, V = load_data(a.cache, a.earn, a.end)
    Cv = se.valuation_closes(C)                     # 거래정지일 = 마지막 종가 (자산 평가용)
    IX = se.indicators(C, H, V)
    cap = se.caps(C, {c: shares[c] for c in C.columns if c in shares})
    brake = se.market_brake(d["idx"])
    idx_of = se.check_market_index(mkt, brake, C.columns)      # 안 맞으면 여기서 멈춘다
    earn = se.earnings_pass(earn_series, C.index) if earn_series else pd.DataFrame(False, index=C.index, columns=C.columns)

    # 상장폐지 (유니버스에 들어 있으면 강제 청산 / 없으면 '생존 편향 있음')
    delist = {} if a.no_delist else dict(d.get("delisted") or {})
    delist = {k: v for k, v in delist.items() if k in C.columns}
    survivor = dict(delisted_in_universe=len(delist),
                    note=("상장폐지 종목 포함 — 생존 편향 보정됨" if delist
                          else "생존 편향 있음 — 종목 풀이 현재 상장 종목만이라 성과가 좋게 나오는 방향. "
                               "fetch_data.py --delist 로 상폐 종목을 넣거나 기준을 +0.10%p 엄하게 본다"))
    first_line = ("상장폐지 종목 포함 — 생존 편향 보정됨" if delist else "생존 편향 있음")
    print(first_line, flush=True)

    data_info = dict(cache=a.cache, stocks=len(C.columns), days=len(C.index),
                     first_day=str(C.index[0]), last_day=str(C.index[-1]),
                     markets={k: sum(1 for c in C.columns if idx_of[c] == k) for k in brake},
                     earn_codes=len(earn_series), delisted=len(delist))
    if a.check_only:
        print(json.dumps(dict(ok=True, check="data", first_line=first_line, data=data_info),
                         ensure_ascii=False, indent=1))
        return None

    cfg = dict(stop=a.stop, target=se.TARGET, trail=se.TRAIL, cost=a.cost, pos=se.POS_SIZE,
               max_pos=a.max_pos, earn=not a.no_earn, brake=not a.no_brake, breakout=a.breakout, ma60=a.ma60,
               cap_min=a.cap, value_min=a.value, dry=a.dry, surge=a.surge,
               pull_hi=a.pull_hi, pull_lo=a.pull_lo, close_fill=a.close_fill,
               no_ma20_exit=a.no_ma20_exit, fill=a.fill)
    sig = se.signals(IX, cap, earn, brake, mkt, C, cfg)       # 기간 공통 신호 (옵션별 1회)
    # 매수는 '어제 신호 → 오늘 시가' 가 기본
    ent = sig.shift(1).fillna(False) if a.fill == se.FILL_ENTRY else sig
    lbar = last_bar_map(C)

    if a.periods in ("standard", "all"):
        keys = STANDARD_KEYS
    elif a.periods == "sub":
        keys = [f"sub:{k}" for k in se.SUBPERIODS]
    elif a.periods == "select":
        keys = ["select"]
    elif a.periods == "validate":
        keys = ["validate"]
    elif "-" in a.periods and a.periods not in PERIODS:
        s, e = a.periods.split("-")
        keys = None
    else:
        keys = [x.strip() for x in a.periods.split(",")]
    if keys is None:
        periods = [(f"{s}~{e}", s, e)]
    else:
        periods = [(PERIODS[k][0], PERIODS[k][1], PERIODS[k][2]) for k in keys if k in PERIODS]

    costs = [a.cost, a.cost_judge] + ([] if a.no_report_cost else [a.cost_report])
    costs = list(dict.fromkeys(costs))
    out = {"standard": "검증 표준 v2", "fill": a.fill,
           "costs": dict(base=a.cost, judge=a.cost_judge, report=None if a.no_report_cost else a.cost_report),
           "survivor": survivor, "first_line": first_line,
           "periods": {}, "data": data_info}

    for label, s, e in periods:
        ok, why = coverage_ok(C, s, e)
        if not ok:
            out["periods"][label] = {"label": label, "start": s, "end": e, "skipped": why}
            print(f"[기간 건너뜀] {label}: {why}", file=sys.stderr)
            continue
        c_idx = d["idx"]
        bench = {}
        for k, v in c_idx.items():
            cc = v.set_index("date").c
            bench[k] = bench_stats(cc[(cc.index >= s) & (cc.index <= min(e, str(C.index[-1])))])
        runs, keep = [], None
        for cost in costs:
            c = dict(cfg, cost=cost)
            tr, eq, pos = sim(C, O, H, L, Cv, IX, ent, c, s, e, delist=delist, last_bar=lbar)
            st = stats(tr, eq, bench, c, f"{label} · 비용 {cost}%")
            forced = liquidate(pos, C, Cv, str(eq.index[-1]), c) if len(pos) else pd.DataFrame()
            both = pd.concat([tr, forced], ignore_index=True) if len(forced) else tr
            st["open_at_end"] = len(pos)
            st["liquidated_all"] = stats(both, eq, bench, c, f"{label} · 비용 {cost}% · 기말청산")
            runs.append(st)
            if abs(cost - a.cost_judge) < 1e-9:
                keep = both
        out["periods"][label] = {"label": label, "start": s, "end": e, "coverage": why, "runs": runs,
                                 "_trades": keep}

    # ---- 판정 (표준 v2 B 수익형 — tools/swing_earn/standard.py, v2eval.py) ----
    def run_at(period_label, cost):
        p = out["periods"].get(period_label)
        if not p or "runs" not in p:
            return None
        for r in p["runs"]:
            if abs(r["cost"] - cost) < 1e-9:
                return r
        return None

    validate = out["periods"].get("확인 기간", {})
    if "runs" in validate:
        import v2eval as ev
        trials_prev = 13                          # 사전등록 10장: 이전 탐색 13개
        trials = trials_prev + (len(json.load(open(EXP_PATH)).get("experiments", []))
                                if (os.path.exists(EXP_PATH) and not a.no_log) else 1)
        strict = (not bool(delist)) or trials > std.TRIALS_STRICT
        extra = std.STRICT_ADD if strict else 0.0
        sub_core = {}
        for k in se.SUBPERIODS:
            rj, rb = run_at(f"하위 {k}", a.cost_judge), run_at(f"하위 {k}", a.cost)
            if rj and rb:
                sub_core[k] = std.b_core(rj, rb, extra)
        control = None
        if a.control:
            pool = ev.universe_mask(IX, cap, earn, brake, mkt, C, cfg)
            control = ev.control_test(sig, pool, C, O, H, L, IX, dict(cfg, cost=a.cost_judge),
                                      se.VAL_START, se.VAL_END, delist, lbar, n=a.control)
            control["select"] = ev.control_test(sig, pool, C, O, H, L, IX, dict(cfg, cost=a.cost_judge),
                                                se.SEL_START, se.SEL_END, delist, lbar, n=max(1, a.control // 4))
        grid_rows, grid = [], dict(G6=None, share=None, edge=[])
        if a.neighbors:
            ctx = dict(C=C, H=H, V=V, IX=IX, earn=earn, brake=brake, cfg=cfg, earn_series=earn_series,
                       idx_raw=d["idx"], cap=cap, mkt=mkt)

            def run_period(c, ix, sg):
                e2 = sg.shift(1).fillna(False) if a.fill == se.FILL_ENTRY else sg
                res = []
                for cost in (a.cost_judge, a.cost):
                    cc = dict(c, cost=cost)
                    tr, eq, pos = sim(C, O, H, L, Cv, ix, e2, cc, se.VAL_START, se.VAL_END,
                                      delist=delist, last_bar=lbar)
                    forced = liquidate(pos, C, Cv, str(eq.index[-1]), cc) if len(pos) else pd.DataFrame()
                    both = pd.concat([tr, forced], ignore_index=True) if len(forced) else tr
                    res.append(stats(both, eq, {}, cc))
                return res[0], res[1]
            grid_rows = ev.run_grid(ctx, run_period, extra)
            grid = std.grid_ok(grid_rows)
        tr_sel = out["periods"].get("고르는 기간", {}).get("_trades")
        tr_val = validate.get("_trades")
        n_tot = (len(tr_sel) if tr_sel is not None else 0) + (len(tr_val) if tr_val is not None else 0)
        stocks = len(set(tr_sel.code if tr_sel is not None and len(tr_sel) else [])
                     | set(tr_val.code if tr_val is not None and len(tr_val) else []))
        yrs = (len(C.index[(C.index >= se.SEL_START) & (C.index <= se.VAL_END)]) / 245)
        sample = std.sample_ok(n_tot, len(tr_val) if tr_val is not None else 0, stocks,
                               round(n_tot / yrs, 1) if yrs else None)
        j = std.judge(run_at("고르는 기간", a.cost_judge), run_at("고르는 기간", a.cost),
                      run_at("확인 기간", a.cost_judge), run_at("확인 기간", a.cost),
                      sub_core, control["t"] if control else None, grid, sample,
                      survivor_bias=not bool(delist), trials=trials)
        out["judgment"] = dict(period="확인 기간", judge_cost=a.cost_judge, label=j["label"],
                               reasons=j["reasons"], checks=j["checks"], detail=j["detail"],
                               subperiods=sub_core, control=control, trials=trials,
                               gap=ev.gap_report(tr_val), labels=list(std.LABELS))
        if grid_rows:
            out["neighbors"] = dict(period="확인 기간", rows=grid_rows, summary=grid)
    for p in out["periods"].values():
        t = p.pop("_trades", None)
        if a.json and t is not None and len(t):
            os.makedirs(os.path.dirname(a.json), exist_ok=True)
            t.to_csv(os.path.splitext(a.json)[0] + f"_trades_{p['start']}_{p['end']}.csv", index=False)

    if not a.no_log:
        key = {k: v for k, v in cfg.items() if k != "cost"}
        key["periods"] = [p[0] for p in periods]
        n, total = log_experiment(key, sys.argv[1:])
        out["experiment"] = {"no": n, "total": total, "path": os.path.relpath(EXP_PATH, ROOT)}

    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    if a.json:
        os.makedirs(os.path.dirname(a.json), exist_ok=True)
        json.dump(out, open(a.json, "w"), ensure_ascii=False, indent=1, default=str)
        print("saved", a.json)
    return out


if __name__ == "__main__":
    main()
