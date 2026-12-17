"""중기 스윙 초안 — 백테스트 (실적 필터 + 눌림목)

사용
  python tools/backtest_swing_earn.py                      # 기본 규칙, 비용 0.35%·0.45% 둘 다
  python tools/backtest_swing_earn.py --no-earn            # 실적 필터 끄고 비교
  python tools/backtest_swing_earn.py --breakout --no-sens # 돌파 진입, 민감도 생략
  python tools/backtest_swing_earn.py --periods select     # 고르는 기간만
  python tools/backtest_swing_earn.py --check-only         # 데이터만 점검 (백테스트 안 돌림)

기간 (기본: 둘 다 따로 출력)
  고르는 기간 select   2016-01-01 ~ 2022-12-31   — 규칙·옵션을 고르는 데만 쓴다
  확인 기간   validate 2023-01-01 ~ 2026-09-11   — 고른 뒤에 한 번만 본다 (END_DEFAULT)
  2026-09-14부터 네이버 일봉에 애프터장이 섞여서 9/11에서 끊는다.

비용
  왕복 0.35%가 기본, 0.45%를 민감도로 같이 낸다 (민감도는 --no-sens 로 끔).
  'avg_trim5' = 수익률 상위 5% 거래를 뺀 평균 (대박 몇 건이 평균을 만드는지 보려고).

데이터는 미리 받아 둔 캐시를 쓴다 (만드는 스크립트: tools/swing_earn/fetch_data.py, earnings.py).
  기본값 records/research/swing_earn/cache/{px.pkl, earnings.pkl}
  예전 작업 공간 캐시(<작업공간>/work/swing_earn/cache)가 있으면 그것도 찾는다. 다른 위치면 --cache/--earn.

계산 방식
  - 신호는 그날 종가 기준, 매수도 그날 종가 (기존 모의 기록과 같음)
  - 손절은 장중 닿으면 손절가, 시가가 이미 손절가 아래면 시가
  - 종가 조건(20일선·10일선 이탈, 고점 -5%)으로 나가는 건 다음날 시가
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
import swing_earn as se  # noqa: E402

CACHE = os.path.join(ROOT, "records", "research", "swing_earn", "cache")
LEGACY = os.path.join(WORK, "work", "swing_earn", "cache")
EXP_PATH = os.path.join(ROOT, "records", "research", "swing_earn", "experiments.json")

PERIODS = {
    "select": ("고르는 기간", se.SEL_START, se.SEL_END),
    "validate": ("확인 기간", se.VAL_START, se.VAL_END),
}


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
def sim(C, O, H, L, Cv, IX, sig, cfg, start, end):
    """Cv = 자산 평가용 종가(거래정지일은 마지막 종가). 매매 판단은 C/O/H/L 원값."""
    dates = C.index[(C.index >= start) & (C.index <= end)]
    codes = list(C.columns)
    Ci, Oi, Hi, Li = C.values, O.values, H.values, L.values
    Cvi = Cv.reindex(columns=codes).values
    ma10, ma20 = IX["ma10"].values, IX["ma20"].values
    val = IX["value20"].values
    col = {c: i for i, c in enumerate(codes)}
    half_cost = cfg["cost"] / 200.0            # 왕복 비용% → 한쪽(매수·매도) 비율
    cash, pos, trades, curve = 1.0, {}, [], []
    for day in dates:
        ti = C.index.get_loc(day)
        # 1) 청산
        for code in list(pos):
            p, j = pos[code], col[code]
            o, h, l, c = Oi[ti, j], Hi[ti, j], Li[ti, j], Ci[ti, j]
            if not np.isfinite(c) or not np.isfinite(o):
                continue                      # 거래정지 등 → 그대로 보유 (평가는 Cv 로)
            for share, px, why in exit_actions(p, o, h, l, c, ma10[ti, j], ma20[ti, j], cfg):
                money = share * p["qty0"] * px * (1 - half_cost)   # share 는 처음 수량 대비 비중, 매도 비용
                cash += money
                p["proceeds"] += money
                if share >= 0.5:
                    p.setdefault("parts", []).append((day, why, px))
            if p["rest"] <= 1e-9:
                basis = p["basis"]
                trades.append(dict(code=code, name=p["name"], entry=p["date"], exit=day, buy=p["entry"],
                                   days=len(C.index[(C.index > p["date"]) & (C.index <= day)]),
                                   ret=round((p["proceeds"] / basis - 1) * 100, 2),
                                   why=p["parts"][-1][1], peak=round((p["peak"] / p["entry"] - 1) * 100, 1),
                                   half=any(x[1] == "익절" for x in p["parts"]), forced=False))
                del pos[code]
        # 2) 매수 (그날 종가)
        equity = cash + sum(p["rest"] * p["qty0"] * Cvi[ti, col[c]] for c, p in pos.items()
                            if np.isfinite(Cvi[ti, col[c]]))
        slots = cfg["max_pos"] - len(pos)
        if slots > 0:
            row = sig.values[ti]
            cand = np.where(row)[0]
            cand = [j for j in cand if codes[j] not in pos and np.isfinite(Ci[ti, j]) and Ci[ti, j] > 0]
            if len(cand) > slots:
                cand.sort(key=lambda j: -(val[ti, j] if np.isfinite(val[ti, j]) else 0))
            for j in cand[:slots]:
                px = Ci[ti, j]
                size = min(cfg["pos"] * equity, cash)      # 현금 한도 안에서만 (레버리지 없음)
                if size < 1e-4:
                    continue
                qty = size / px / (1 + half_cost)              # 매수 비용까지 포함해 현금을 뺀다
                cost_in = qty * px * (1 + half_cost)
                cash -= cost_in
                pos[codes[j]] = dict(new_state(px, day, cfg), qty0=qty, basis=cost_in, proceeds=0.0,
                                     parts=[], name=codes[j])
        tot = sum(p["rest"] * p["qty0"] * Cvi[ti, col[c]] for c, p in pos.items() if np.isfinite(Cvi[ti, col[c]]))
        curve.append((day, cash + tot, tot / (cash + tot) if (cash + tot) > 0 else 0.0))
    eq = pd.DataFrame(curve, columns=["date", "equity", "inv"]).set_index("date")
    return pd.DataFrame(trades), eq, pos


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
    out["trades_per_year"] = round(len(tr) / max(yrs, 1e-9), 0)
    return out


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=default_path("px.pkl"))
    ap.add_argument("--earn", default=default_path("earnings.pkl"))
    ap.add_argument("--periods", default="select,validate", help="select, validate, all, 또는 start-end (예: 20230101-20260911)")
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
    ap.add_argument("--cost", type=float, default=se.COST, help=f"왕복 비용 %% (기본 {se.COST})")
    ap.add_argument("--cost-sens", type=float, default=se.COST_SENS, help=f"민감도 비용 %% (기본 {se.COST_SENS})")
    ap.add_argument("--no-sens", action="store_true", help="민감도(0.45%%) 생략")
    ap.add_argument("--max-pos", type=int, default=se.MAX_POS)
    ap.add_argument("--close-fill", action="store_true", help="종가 조건 매도를 그날 종가로 (비교용)")
    ap.add_argument("--no-ma20-exit", action="store_true", help="20일선 이탈 청산을 끄고 손절·추적만 (진단용)")
    ap.add_argument("--check-only", action="store_true", help="데이터·이름 정합성만 확인하고 백테스트는 안 돌린다")
    ap.add_argument("--no-log", action="store_true", help="실험 기록을 남기지 않는다")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    d = pickle.load(open(a.cache, "rb"))
    px = d["px"]
    mkt = {r["code"]: r["mkt"] for r in d["list"]}
    shares = {r["code"]: r["shares"] for r in d["list"]}
    earn_series = pickle.load(open(a.earn, "rb")) if os.path.exists(a.earn) else {}

    C, O, H, L, V = se.tables(px)
    C = C.loc[:a.end]; O = O.loc[:a.end]; H = H.loc[:a.end]; L = L.loc[:a.end]; V = V.loc[:a.end]
    Cv = se.valuation_closes(C)                     # 거래정지일 = 마지막 종가 (자산 평가용)
    IX = se.indicators(C, H, V)
    cap = se.caps(C, {c: shares[c] for c in C.columns if c in shares})
    brake = se.market_brake(d["idx"])
    idx_of = se.check_market_index(mkt, brake, C.columns)      # 안 맞으면 여기서 멈춘다
    earn = se.earnings_pass(earn_series, C.index) if earn_series else pd.DataFrame(False, index=C.index, columns=C.columns)

    data_info = dict(cache=a.cache, stocks=len(C.columns), days=len(C.index),
                     first_day=str(C.index[0]), last_day=str(C.index[-1]),
                     markets={k: sum(1 for c in C.columns if idx_of[c] == k) for k in brake},
                     earn_codes=len(earn_series))

    if a.check_only:
        print(json.dumps(dict(ok=True, check="data", data=data_info), ensure_ascii=False, indent=1))
        return None

    cfg = dict(stop=se.STOP, target=se.TARGET, trail=se.TRAIL, cost=a.cost, pos=se.POS_SIZE, max_pos=a.max_pos,
               earn=not a.no_earn, brake=not a.no_brake, breakout=a.breakout, ma60=a.ma60,
               cap_min=a.cap, value_min=a.value, dry=a.dry, surge=a.surge,
               pull_hi=a.pull_hi, pull_lo=a.pull_lo, close_fill=a.close_fill,
               no_ma20_exit=a.no_ma20_exit)
    sig = se.signals(IX, cap, earn, brake, mkt, C, cfg)       # 기간 공통 신호 (옵션별 1회)

    if a.periods == "all":
        periods = [("전체", a.start or se.SEL_START, a.end)]
    elif a.start:
        periods = [(f"{a.start}~{a.end}", a.start, a.end)]
    elif "-" in a.periods and a.periods not in PERIODS:
        s, e = a.periods.split("-")
        periods = [(f"{s}~{e}", s, e)]
    else:
        keys = ["select", "validate"] if a.periods == "all" else [x.strip() for x in a.periods.split(",")]
        periods = [(PERIODS[k][0], PERIODS[k][1], PERIODS[k][2]) for k in keys if k in PERIODS]

    costs = [a.cost] + ([a.cost_sens] if not a.no_sens and a.cost_sens != a.cost else [])
    out = {"periods": {}, "data": data_info}
    for label, s, e in periods:
        ok, why = coverage_ok(C, s, e)
        if not ok:
            out["periods"][label] = {"label": label, "start": s, "end": e, "skipped": why}
            print(f"[기간 건너뜀] {label}: {why}", file=sys.stderr)
            continue
        bench = {k: bench_stats(v.set_index("date").c[(v.set_index("date").c.index >= s) &
                                                     (v.set_index("date").c.index <= min(e, str(C.index[-1])))])
                 for k, v in d["idx"].items()}
        runs = []
        for cost in costs:
            c = dict(cfg, cost=cost)
            tr, eq, pos = sim(C, O, H, L, Cv, IX, sig, c, s, e)
            st = stats(tr, eq, bench, c, f"{label} · 비용 {cost}%")
            forced = liquidate(pos, C, Cv, str(eq.index[-1]), c) if len(pos) else pd.DataFrame()
            both = pd.concat([tr, forced], ignore_index=True) if len(forced) else tr
            st["open_at_end"] = len(pos)
            st["liquidated_all"] = stats(both, eq, bench, c, f"{label} · 비용 {cost}% · 기말청산")
            runs.append(st)
        out["periods"][label] = {"label": label, "start": s, "end": e, "coverage": why, "runs": runs}

    if not a.no_log:
        key = {k: v for k, v in cfg.items() if k != "cost"}
        key["periods"] = periods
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
