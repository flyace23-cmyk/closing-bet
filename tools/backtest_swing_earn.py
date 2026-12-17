"""중기 스윙 초안 — 백테스트 (실적 필터 + 눌림목)

사용
  python tools/backtest_swing_earn.py                     # 기본 규칙
  python tools/backtest_swing_earn.py --no-earn           # 실적 필터 끄고 비교
  python tools/backtest_swing_earn.py --no-brake --cost 0.35
  python tools/backtest_swing_earn.py --breakout --ma60 --cap 0

데이터는 미리 받아 둔 캐시를 쓴다 (만드는 스크립트: work/swing_earn/fetch_data.py, earnings.py).
  --cache <작업공간>/work/swing_earn/cache/px.pkl --earn <…>/cache/earnings.pkl
  기본값은 이 저장소를 <작업공간>/repos/closing-bet 에 클론했다고 보고 잡는다. 다른 위치면 --cache 로 지정.

계산 방식
  - 신호는 그날 종가 기준, 매수도 그날 종가 (기존 모의 기록과 같음)
  - 손절은 장중 닿으면 손절가, 시가가 이미 손절가 아래면 시가
  - 종가 조건(20일선·10일선 이탈, 고점 -5%)으로 나가는 건 다음날 시가
  - 종목당 자금 10%, 최대 10종목, 신호가 많으면 20일 평균 거래대금 큰 순서
"""
import os, sys, json, argparse, pickle
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.path.dirname(os.path.dirname(ROOT))   # 이 저장소를 클론해 둔 작업 공간
sys.path.insert(0, ROOT)
import swing_earn as se  # noqa: E402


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
def sim(C, O, H, L, IX, sig, cfg, start):
    dates = C.index[C.index >= start]
    codes = list(C.columns)
    Ci, Oi, Hi, Li = C.values, O.values, H.values, L.values
    ma10, ma20 = IX["ma10"].values, IX["ma20"].values
    val = IX["value20"].values
    col = {c: i for i, c in enumerate(codes)}
    half_cost = cfg["cost"] / 200.0            # 왕복 비용% → 한쪽(매수·매도) 비율
    cash, pos, trades, curve = 1.0, {}, [], []
    marks = []
    for day in dates:
        ti = C.index.get_loc(day)
        # 1) 청산
        for code in list(pos):
            p, j = pos[code], col[code]
            o, h, l, c = Oi[ti, j], Hi[ti, j], Li[ti, j], Ci[ti, j]
            if not np.isfinite(c) or not np.isfinite(o):
                continue                      # 거래정지 등 → 그대로 보유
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
                                   half=any(x[1] == "익절" for x in p["parts"])))
                del pos[code]
        # 2) 매수 (그날 종가)
        equity = cash + sum(p["rest"] * p["qty0"] * Ci[ti, col[c]] for c, p in pos.items()
                            if np.isfinite(Ci[ti, col[c]]))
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
        tot = sum(p["rest"] * p["qty0"] * Ci[ti, col[c]] for c, p in pos.items() if np.isfinite(Ci[ti, col[c]]))
        curve.append((day, cash + tot, tot / (cash + tot) if (cash + tot) > 0 else 0.0))
        if cfg.get("trace"):
            marks.append((day, [(c, p["rest"] * p["qty0"] * Ci[ti, col[c]] if np.isfinite(Ci[ti, col[c]]) else None,
                                 Ci[ti - 1, col[c]], Ci[ti, col[c]]) for c, p in pos.items()], cash))
    # 아직 들고 있는 종목은 마지막 종가로 평가만 (기록에는 '보유 중'으로 따로 표시)
    if cfg.get("trace"):
        return (pd.DataFrame(trades), pd.DataFrame(curve, columns=["date", "equity", "inv"]).set_index("date"),
                pos, marks)
    return pd.DataFrame(trades), pd.DataFrame(curve, columns=["date", "equity", "inv"]).set_index("date"), pos


def stats(tr, eq, bench, cfg, label=""):
    out = {"label": label, "trades": len(tr)}
    if len(tr):
        r = tr.ret
        win, loss = r[r > 0], r[r <= 0]
        out.update(
            win_rate=round((r > 0).mean() * 100, 1),
            avg=round(r.mean(), 2),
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
    out["cagr"] = round(((e.iloc[-1] / e.iloc[0]) ** (1 / yrs) - 1) * 100, 1) if yrs > 0 else None
    out["mdd"] = round(((e / e.cummax()) - 1).min() * 100, 1)
    if bench is not None and len(bench):
        out["kospi"] = round((bench.iloc[-1] / bench.iloc[0] - 1) * 100, 1)
        out["kospi_mdd"] = round(((bench / bench.cummax()) - 1).min() * 100, 1)
    out["cost"] = cfg["cost"]
    out["trades_per_year"] = round(len(tr) / max(yrs, 1e-9), 0)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=f"{WORK}/work/swing_earn/cache/px.pkl")
    ap.add_argument("--earn", default=f"{WORK}/work/swing_earn/cache/earnings.pkl")
    ap.add_argument("--start", default="20210104")
    ap.add_argument("--end", default=None)
    ap.add_argument("--no-earn", action="store_true")
    ap.add_argument("--no-brake", action="store_true")
    ap.add_argument("--breakout", action="store_true")
    ap.add_argument("--ma60", action="store_true")
    ap.add_argument("--cap", type=float, default=se.CAP_MIN)
    ap.add_argument("--value", type=float, default=se.VALUE_MIN)
    ap.add_argument("--dry", type=float, default=se.DRY)
    ap.add_argument("--cost", type=float, default=se.COST)
    ap.add_argument("--max-pos", type=int, default=se.MAX_POS)
    ap.add_argument("--close-fill", action="store_true", help="종가 조건 매도를 그날 종가로 (비교용)")
    ap.add_argument("--no-ma20-exit", action="store_true", help="20일선 이탈 청산을 끄고 손절·추적만 (진단용)")
    ap.add_argument("--pull-lo", type=float, default=se.PULL_LO, help="눌림 구간 하한 (20일선 대비 배수)")
    ap.add_argument("--json", default=None)
    a = ap.parse_args()

    d = pickle.load(open(a.cache, "rb"))
    px = d["px"]
    names = {r["code"]: r["name"] for r in d["list"]}
    mkt = {r["code"]: r["mkt"] for r in d["list"]}
    shares = {r["code"]: r["shares"] for r in d["list"]}
    earn_series = pickle.load(open(a.earn, "rb")) if os.path.exists(a.earn) else {}

    C, O, H, L, V = se.tables(px)
    if a.end:
        C = C.loc[:a.end]; O = O.loc[:a.end]; H = H.loc[:a.end]; L = L.loc[:a.end]; V = V.loc[:a.end]
    IX = se.indicators(C, H, V)
    cap = se.caps(C, {c: shares[c] for c in C.columns if c in shares})
    earn = se.earnings_pass(earn_series, C.index) if earn_series else pd.DataFrame(False, index=C.index, columns=C.columns)
    brake = se.market_brake(d["idx"])

    cfg = dict(stop=se.STOP, target=se.TARGET, trail=se.TRAIL, cost=a.cost, pos=se.POS_SIZE, max_pos=a.max_pos,
               earn=not a.no_earn, brake=not a.no_brake, breakout=a.breakout, ma60=a.ma60,
               cap_min=a.cap, value_min=a.value, dry=a.dry, close_fill=a.close_fill,
               no_ma20_exit=a.no_ma20_exit, pull_lo=a.pull_lo)
    sig = se.signals(IX, cap, earn, brake, mkt, C, cfg)

    # 진입 가능 종목 수(참고): 시총·거래대금·실적 다 통과한 종목/일
    win = C.index >= a.start
    uni = ((cap >= cfg["cap_min"]) & (IX["value20"] >= cfg["value_min"]) & earn.reindex_like(cap).fillna(False)).loc[win]
    tr, eq, openpos = sim(C, O, H, L, IX, sig, cfg, a.start)
    bench = d["idx"]["KOSPI"].set_index("date").c
    bench = bench[(bench.index >= eq.index[0]) & (bench.index <= eq.index[-1])]

    label = ("기본" if not (a.no_earn or a.no_brake or a.breakout)
             else "/".join([x for x, on in [("실적끔", a.no_earn), ("브레이크끔", a.no_brake), ("돌파매수", a.breakout)] if on]))
    s = stats(tr, eq, bench, cfg, label)
    s.update(start=eq.index[0], end=eq.index[-1], data_days=len(C.index), stocks=len(C.columns),
             universe_avg=round(uni.sum(axis=1).mean(), 1), signal_days=int((sig.loc[win].any(axis=1)).sum()),
             signals_total=int(sig.loc[win].values.sum()), open_positions=len(openpos),
             peak_pos=cfg["max_pos"])
    print(json.dumps(s, ensure_ascii=False, indent=1))
    if len(tr):
        pass
    if a.json:
        os.makedirs(os.path.dirname(a.json), exist_ok=True)
        json.dump(dict(stats=s, trades=tr.to_dict("records")), open(a.json, "w"), ensure_ascii=False, indent=1)
        print("saved", a.json)
    return s, tr, eq


if __name__ == "__main__":
    main()
