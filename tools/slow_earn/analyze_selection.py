#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""느린 실적 전략 A·B — 고르는 기간(~2022-12-30) 백테스트·대조군·상위 5% 분석.

경계(엄수)
  * 확인 기간(2023-01 ~ 2026-09-11)은 실행·참조하지 않는다.
    `E.load_real(end="20221230")`으로 2022-12-30 이후 봉·지수·공시를 메모리에 올리지 않는다.
  * 전략 규칙·파라미터는 확정본 `default_config_a()` / `default_config_b()` 그대로다.
    격자는 '진단용'이며 어느 칸도 확정 설정으로 바꾸지 않는다.
  * B는 이미 본 기간이므로 최대 '관찰'용.

실행
  python3 tools/slow_earn/analyze_selection.py --stage base --out-dir <dir>
  python3 tools/slow_earn/analyze_selection.py --stage grid_a --slice 0:14 --out-dir <dir>
  python3 tools/slow_earn/analyze_selection.py --stage grid_a --slice 14:27 --out-dir <dir>
  python3 tools/slow_earn/analyze_selection.py --stage grid_b --out-dir <dir>
  python3 tools/slow_earn/analyze_selection.py --stage chart --out-dir <dir> --chart <png>
"""
import argparse
import json
import math
import os
import sys
import time
import warnings
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from tools.slow_earn import engine as E  # noqa: E402

END = "20221230"
COSTS = [0.35, 0.50, 0.70]
A_START = "20180402"          # A 첫 매매일 (2018-03-30 월말 판단 → 2018-04-02 시가)
B_START = "20170515"          # B 첫 매매일 (첫 신호 접수 → t+2 시가)
A_FIRST_DECISION = "20180330" # A 첫 매수 판단일
GRID_A_AXES = dict(slots=[20, 25, 30], buffer_rank=[25, 50, 100], top3_pct=[0.3, 0.5, 0.7])
GRID_B_AXES = dict(top_pct=[0.05, 0.10, 0.15, 0.20], hold=[30, 40, 50], min_excess=[0.0, 0.01, 0.02])


# ======================================================================
# 공통 통계
# ======================================================================
def sanitize(o):
    """numpy 타입·NaN/Inf를 JSON 안전한 값으로 바꾼다."""
    if isinstance(o, dict):
        return {str(k): sanitize(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [sanitize(v) for v in o]
    if isinstance(o, (np.floating, float)):
        v = float(o)
        if not math.isfinite(v):
            return None
        return v
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp,)):
        return str(o)
    return o


def profit_factor(rets):
    """PF = 이익 합 / |손실 합| (매매 건 단위 수익률 %, 동일 가중)."""
    r = [float(x) for x in rets if x is not None and np.isfinite(x)]
    gp = sum(x for x in r if x > 0)
    gl = -sum(x for x in r if x < 0)
    if gl <= 0:
        return None
    return round(gp / gl, 2)


def trade_block(rets):
    rets = list(rets)
    st = E.trade_stats(rets)
    st["pf"] = profit_factor(rets)
    return st


def curve_stats(eqs, start, end=END):
    """start 첫 거래일 직전 평가액을 base로, start~end 구간 성적을 계산.

    엔진 `_curve_stats`와 같은 245거래일/년 관례를 쓰되 구간을 전략 시작일부터 자른다.
    """
    s = pd.Series(eqs, dtype=float).dropna()
    if len(s) == 0:
        return dict(total_return=None, cagr=None, mdd=None, calmar=None, days=0, years=None)
    pre = s[s.index < str(start)]
    base = float(pre.iloc[-1]) if len(pre) else 1.0
    e = s[(s.index >= str(start)) & (s.index <= str(end))]
    if len(e) < 2 or base <= 0:
        return dict(total_return=None, cagr=None, mdd=None, calmar=None, days=int(len(e)), years=None)
    vals = np.concatenate([[base], e.values.astype(float)])
    n = len(e)
    yrs = max(n / 245.0, 1e-9)
    endv = float(vals[-1])
    tot = endv / base - 1
    cagr = (endv / base) ** (1.0 / yrs) - 1 if endv > 0 else None
    peak = np.maximum.accumulate(vals)
    mdd = float((vals / peak - 1).min())
    return dict(total_return=round(tot * 100, 2),
                cagr=round(cagr * 100, 2) if cagr is not None else None,
                mdd=round(mdd * 100, 2),
                calmar=round((cagr * 100) / abs(mdd * 100), 2) if (mdd < 0 and cagr is not None) else None,
                days=int(n), years=round(yrs, 2), final_equity=round(endv, 4))


def full_block(rets, eqs, start, trades=None):
    if trades is not None and len(trades):
        start = str(trades["entry"].min())
    blk = trade_block(rets)
    blk.update(curve_stats(eqs, start))
    return blk


# ======================================================================
# A 대조군 — 같은 대상 전 종목 동일 비중 + 같은 시장필터(코스피 200일선)
# ======================================================================
def equal_weight_control(data, decisions, cost=0.35, use_filter=True, first_decision=A_FIRST_DECISION):
    """월말 판단일에 같은 대상(in_universe) 전 종목 동일 비중, 다음 거래일 시가 리밸런스.

    시장필터가 꺼진 판단이면 같은 시각에 전량 현금. 비용은 회전 금액의 왕복 cost%
    (매수·매도 각 cost/2 %)를 적용. 상장폐지 종목은 엔진과 같이 마지막 종가로 평가(Cv ffill).
    """
    prep = data.prep()
    Cv = prep["Cv"].values
    O = data.O.values
    cal = data.dates
    pos = data.pos
    codes = list(data.C.columns)
    n = len(codes)
    delisted = np.array([data.delisted.get(c) or "" for c in codes])
    half = cost / 200.0

    plan = {}
    for dec in decisions:
        d = dec["date"]
        if d < first_decision:
            continue
        gi = pos[d]
        if gi + 1 >= len(cal):
            continue
        filt = bool(dec["filter_on"]) if use_filter else True
        if not filt:
            plan[gi + 1] = None
        else:
            row = Cv[gi]
            inuniv = np.isfinite(row) & ((delisted == "") | (delisted > d))
            plan[gi + 1] = np.where(inuniv)[0]

    g0 = pos[first_decision]
    w = np.zeros(n)          # 보유 비중(현금은 합이 1 미만)
    V = 1.0
    eq = [(cal[g0], 1.0)]
    for t in range(g0 + 1, len(cal)):
        cprev = Cv[t - 1]
        cnow = Cv[t]
        o = O[t]
        ok_o = np.isfinite(o) & (o > 0)
        ratio_open = np.ones(n)
        m = ok_o & np.isfinite(cprev) & (cprev > 0)
        ratio_open[m] = o[m] / cprev[m]
        v_open = w * V * ratio_open
        cash = V - float(np.sum(w * V))
        V_open = float(np.sum(v_open)) + cash
        if t in plan:
            tgt = plan[t]
            held_untrad = (w > 0) & (~ok_o)
            keep_val = np.where(held_untrad, v_open, 0.0)
            if tgt is None:
                new_val = keep_val.copy()
            else:
                T = tgt[ok_o[tgt]]
                new_val = keep_val.copy()
                avail = V_open - float(np.sum(keep_val))
                if len(T) > 0 and avail > 0:
                    new_val[T] = avail / len(T)
            traded = float(np.sum(np.abs(new_val - v_open)))
            cost_amt = half * traded
            V_after = V_open - cost_amt
            if V_after > 0:
                new_val = new_val * (V_after / V_open)
                w = new_val / V_after
            else:
                w = np.zeros(n)
            V = V_after
            # 시가 → 종가
            ratio_close = np.ones(n)
            mc = ok_o & np.isfinite(cnow)
            ratio_close[mc] = cnow[mc] / o[mc]
            V = V * (1.0 + float(np.sum(w * (ratio_close - 1.0))))
        else:
            ratio = np.ones(n)
            m2 = np.isfinite(cnow) & np.isfinite(cprev) & (cprev > 0)
            ratio[m2] = cnow[m2] / cprev[m2]
            V = V * (1.0 + float(np.sum(w * (ratio - 1.0))))
        eq.append((cal[t], float(V)))
    return pd.Series(dict(eq), dtype=float)


# ======================================================================
# B 대조군
# ======================================================================
def _exit_index(data, idx, hold):
    return min(idx + hold, len(data.dates) - 1)


def b_random_control(data, trades, cost=0.35, per=20, seed=20221230, hold=40):
    """같은 날 '아무 종목'을 사서 40거래일 보유 — B 매매일마다 무작위 per×매매수 종목."""
    prep = data.prep()
    Cv = prep["Cv"]
    O = data.O
    cal = data.dates
    pos = data.pos
    half = cost / 200.0
    rng = np.random.default_rng(seed)
    vals = []
    tr = trades.sort_values("entry")
    for d, grp in tr.groupby("entry"):
        idx = pos[d]
        je = _exit_index(data, idx, hold)
        o_row = O.iloc[idx].values
        c_exit = Cv.iloc[je].values
        elig = np.where(np.isfinite(o_row) & (o_row > 0) & np.isfinite(c_exit))[0]
        if len(elig) == 0:
            continue
        k = per * len(grp)
        picks = rng.choice(elig, size=k, replace=True)
        rr = (c_exit[picks] * (1 - half)) / (o_row[picks] * (1 + half)) - 1
        vals.extend((rr * 100).tolist())
    return trade_block(vals)


def b_all_universe_control(data, trades, cost=0.35, hold=40):
    """같은 날 전 종목 동일 비중 40거래일 보유 수익률(매매일별 평균을 B 매매 건수만큼 반복)."""
    prep = data.prep()
    Cv = prep["Cv"]
    O = data.O
    pos = data.pos
    half = cost / 200.0
    tr = trades.sort_values("entry")
    out = []
    per_date = []
    for d, grp in tr.groupby("entry"):
        idx = pos[d]
        je = _exit_index(data, idx, hold)
        o_row = O.iloc[idx].values
        c_exit = Cv.iloc[je].values
        ok = np.isfinite(o_row) & (o_row > 0) & np.isfinite(c_exit)
        if not ok.any():
            continue
        rr = ((c_exit[ok] * (1 - half)) / (o_row[ok] * (1 + half)) - 1) * 100
        m = float(np.mean(rr))
        per_date.append(dict(date=d, n_stocks=int(ok.sum()), mean=round(m, 3),
                             median=round(float(np.median(rr)), 3),
                             win_rate=round(float((rr > 0).mean() * 100), 1)))
        out.extend([m] * len(grp))
    blk = trade_block(out)
    blk["dates"] = per_date
    return blk


def build_b_low50(data, cfg, lookup, prep, end, cost=0.35):
    """B와 같은 신호 규칙이되 '급증 비율 하위 50%'를 고른 뒤 40거래일 보유 성적(용량 제한 없음)."""
    Cv = prep["Cv"]
    dates, pos = data.dates, data.pos
    events = [e for e in lookup.events if e["code"] in data.C.columns and e["rcept"] <= end]
    ev = []
    for e in events:
        av = e["avail"]
        if av not in pos:
            continue
        j1 = pos[av]
        j0, j2 = j1 - 1, j1 + 1
        if j0 < 0 or j2 >= len(dates) or dates[j2] > end:
            continue
        code = e["code"]
        if E.is_preferred(code, data.names.get(code, ""), delisted=(code in data.delisted)):
            continue
        op, prev_op = e["op"], e["prev_op"]
        op_amt = (op - prev_op) if (op is not None and prev_op is not None) else None
        sh = E._num(data.shares.get(code)) or 0.0
        c0 = Cv.at[dates[j0], code] if code in Cv.columns else np.nan
        cap = (float(c0) * sh) if (np.isfinite(c0) and sh > 0) else None
        ratio = (op_amt / cap) if (op_amt is not None and cap and cap > 0) else None
        if ratio is None:
            continue
        sales_grew = bool(e["sales"] is not None and e["prev_sales"] is not None
                          and e["prev_sales"] > 0 and e["sales"] > e["prev_sales"])
        profit_ok = bool(op is not None and op > 0 and prev_op is not None and prev_op > 0)
        ev.append(dict(code=code, rcept=e["rcept"], year=e["year"], q=e["q"],
                       t0=dates[j0], t1=dates[j1], entry_date=dates[j2], entry_idx=j2,
                       op_amt=op_amt, ratio=ratio, sales_grew=sales_grew, profit_ok=profit_ok))
    by_q = defaultdict(list)
    for x in ev:
        by_q[(x["year"], x["q"])].append(x)
    picks = []
    for key, lst in by_q.items():
        lst.sort(key=lambda x: (x["rcept"], x["code"]))
        i = 0
        while i < len(lst):
            r = lst[i]["rcept"]
            while i < len(lst) and lst[i]["rcept"] == r:
                i += 1
            day_events = [x for x in lst[:i] if x["rcept"] <= r]
            latest = {}
            for x in day_events:
                old = latest.get(x["code"])
                if old is None or x["rcept"] >= old["rcept"]:
                    latest[x["code"]] = x
            pool = list(latest.values())
            if len(pool) < cfg["min_pool"]:
                continue
            pool_low = sorted(pool, key=lambda x: (x["ratio"], x["code"]))
            cut_low = max(1, int(len(pool_low) * 0.5))
            low = {(x["rcept"], x["code"]) for x in pool_low[:cut_low]}
            for x in lst:
                if x["rcept"] != r:
                    continue
                if latest.get(x["code"]) is not x:
                    continue
                if (x["rcept"], x["code"]) not in low:
                    continue
                if not (x["sales_grew"] and x["profit_ok"]):
                    continue
                code = x["code"]
                mkt = data.mkt.get(code)
                ix = data.idx.get(mkt)
                if ix is None:
                    continue
                j0, j1 = pos[x["t0"]], pos[x["t1"]]
                c0 = Cv.at[x["t0"], code] if code in Cv.columns else np.nan
                c1 = Cv.at[x["t1"], code] if code in Cv.columns else np.nan
                i0, i1 = ix.iloc[j0], ix.iloc[j1]
                if not all(np.isfinite(v) for v in (c0, c1, i0, i1)) or c0 <= 0 or i0 <= 0:
                    continue
                excess = (float(c1) / float(c0) - 1) - (float(i1) / float(i0) - 1)
                if excess <= cfg["min_excess"]:
                    continue
                picks.append(x)
    half = cost / 200.0
    rets = []
    for x in picks:
        r = E._b_skipped_return(data, x, cfg, half, end)
        if r is not None:
            rets.append(r)
    blk = trade_block(rets)
    blk["signals"] = len(picks)
    return blk


# ======================================================================
# 상위 5% 매매 공통점
# ======================================================================
def ttm_sales_growth(df_fund, asof):
    """asof(거래일 종가)까지 알 수 있는 보고서로 계산한 TTM 매출 증가율."""
    if df_fund is None or len(df_fund) == 0:
        return None, None
    d = df_fund[df_fund["rcept"].astype(str) < str(asof)].sort_values("rcept")
    if len(d) == 0:
        return None, None
    vals = {}
    for row in d.itertuples(index=False):
        vals[(int(row.year), int(row.q))] = (E._num(row.op), E._num(row.sales))
    qs = [k for k, v in vals.items() if v[0] is not None]
    if not qs:
        qs = [k for k, v in vals.items() if v[1] is not None]
    if not qs:
        return None, None
    ly, lq = max(qs)

    def sm(y, q):
        v = vals.get((y, q))
        return None if v is None else v[1]

    terms, prev = [], []
    for k in range(4):
        q = lq - k
        y = ly
        while q <= 0:
            q += 4
            y -= 1
        terms.append(sm(y, q))
        prev.append(sm(y - 1, q))
    ttm_s = None
    if not any(x is None for x in terms) and not any(x is None for x in prev) and sum(prev) > 0:
        ttm_s = sum(terms) / sum(prev) - 1
    last_s, prev_s = sm(ly, lq), sm(ly - 1, lq)
    q_yoy = (last_s / prev_s - 1) if (last_s is not None and prev_s not in (None, 0) and prev_s > 0) else None
    return ttm_s, q_yoy


def enrich_a_trades(data, ra, ra_decisions, cfg):
    lookup = data.lookup()
    prep = data.prep()
    Cv = prep["Cv"]
    K = data.idx["KOSPI"]
    ma200 = K.rolling(cfg["ma_market"], min_periods=cfg["ma_market"]).mean()
    dist = K / ma200 - 1
    dec_dates = sorted(set(d["date"] for d in ra_decisions))
    snap_cache = {}
    rows = []
    tr = ra["trades"].sort_values("entry").reset_index(drop=True)
    for t in tr.itertuples(index=False):
        gi_e = data.pos[t.entry]
        gi_s = gi_e - 1
        # 안전장치: entry 직전 거래일이 판단일(월말)이어야 한다
        if data.dates[gi_s] not in dec_dates:
            cands = [d for d in dec_dates if d < t.entry]
            if not cands:
                continue
            gi_s = data.pos[cands[-1]]
        if gi_s not in snap_cache:
            snap_cache[gi_s] = E.a_snapshot(data, gi_s, cfg, lookup, prep)
        snap = snap_cache[gi_s]
        d_s = data.dates[gi_s]
        d_e = data.dates[gi_e]
        r = snap.loc[t.code] if t.code in snap.index else None
        mkt = data.mkt.get(t.code)
        ix = data.idx.get(mkt)
        t1_ex = np.nan
        if ix is not None and t.code in Cv.columns:
            c0 = Cv.at[d_s, t.code]
            c1 = Cv.at[d_e, t.code]
            i0 = ix.iloc[gi_s]
            i1 = ix.iloc[gi_e]
            if all(np.isfinite(v) for v in (c0, c1, i0, i1)) and c0 > 0 and i0 > 0:
                t1_ex = (float(c1) / float(c0) - 1) - (float(i1) / float(i0) - 1)
        ttm_sales, q_sales = ttm_sales_growth(data.fund.get(t.code), d_s)
        md = dist.iloc[gi_s] if gi_s < len(dist) else np.nan
        rows.append(dict(
            code=t.code, name=t.name, entry=t.entry, exit=t.exit, ret=float(t.ret),
            why=t.why, days=int(t.days), year=str(t.entry)[:4],
            industry=(r["industry"] if r is not None else None),
            cap_eok=(float(r["cap_eok"]) if r is not None and np.isfinite(r["cap_eok"]) else np.nan),
            ret60=(float(r["ret60"]) if r is not None and np.isfinite(r["ret60"]) else np.nan),
            ret120=(float(r["ret120"]) if r is not None and np.isfinite(r["ret120"]) else np.nan),
            value20=(float(r["value20"]) / 1e8 if r is not None and np.isfinite(r["value20"]) else np.nan),
            max20=(float(r["max20"]) if r is not None and np.isfinite(r["max20"]) else np.nan),
            ttm_growth=(float(r["ttm_growth"]) if r is not None and np.isfinite(r["ttm_growth"]) else np.nan),
            ttm_op=(float(r["ttm_op"]) if r is not None and np.isfinite(r["ttm_op"]) else np.nan),
            ttm_sales_growth=(ttm_sales if ttm_sales is not None else np.nan),
            q_sales_yoy=(q_sales if q_sales is not None else np.nan),
            t1_excess=(t1_ex if np.isfinite(t1_ex) else np.nan),
            kospi_ma_dist=(float(md) if np.isfinite(md) else np.nan),
            rank=(float(r["rank"]) if r is not None and np.isfinite(r["rank"]) else np.nan),
        ))
    return pd.DataFrame(rows)


def enrich_b_trades(data, rb, cfg):
    lookup = data.lookup()
    prep = data.prep()
    Cv = prep["Cv"]
    K = data.idx["KOSPI"]
    ma200 = K.rolling(E.default_config_a()["ma_market"], min_periods=E.default_config_a()["ma_market"]).mean()
    dist = K / ma200 - 1
    sig_map = {}
    for s in rb["signals"]:
        sig_map.setdefault((s["code"], s["entry_date"]), s)
    ev_map = {}
    for e in lookup.events:
        ev_map[(e["code"], e["rcept"], e["year"], e["q"])] = e
    rows = []
    tr = rb["trades"].sort_values("entry").reset_index(drop=True)
    for t in tr.itertuples(index=False):
        s = sig_map.get((t.code, t.entry))
        if s is None:
            continue
        gi1 = data.pos[s["t1"]]
        d1 = s["t1"]
        code = t.code
        ev = ev_map.get((code, s["rcept"], s["year"], s["q"]))
        op_yoy = np.nan
        sales_yoy = np.nan
        if ev is not None:
            if ev["op"] is not None and ev["prev_op"] not in (None, 0) and ev["prev_op"] > 0:
                op_yoy = ev["op"] / ev["prev_op"] - 1
            if ev["sales"] is not None and ev["prev_sales"] not in (None, 0) and ev["prev_sales"] > 0:
                sales_yoy = ev["sales"] / ev["prev_sales"] - 1
        sh = E._num(data.shares.get(code)) or 0.0
        c1 = Cv.at[d1, code] if code in Cv.columns else np.nan
        cap = (float(c1) * sh / 1e8) if (np.isfinite(c1) and sh > 0) else np.nan
        ret60 = ret120 = np.nan
        if code in Cv.columns and gi1 >= 120:
            ret60 = float(Cv.iloc[gi1][code] / Cv.iloc[gi1 - 60][code] - 1) if np.isfinite(Cv.iloc[gi1 - 60][code]) else np.nan
            ret120 = float(Cv.iloc[gi1][code] / Cv.iloc[gi1 - 120][code] - 1) if np.isfinite(Cv.iloc[gi1 - 120][code]) else np.nan
        md = dist.iloc[gi1] if gi1 < len(dist) else np.nan
        rows.append(dict(
            code=code, name=t.name, entry=t.entry, exit=t.exit, ret=float(t.ret),
            why=t.why, days=int(t.days), year=str(t.entry)[:4],
            industry=data.industry.get(code),
            cap_eok=(cap if np.isfinite(cap) else np.nan),
            ret60=(ret60 if np.isfinite(ret60) else np.nan),
            ret120=(ret120 if np.isfinite(ret120) else np.nan),
            value20=(float(s["value20"]) / 1e8 if np.isfinite(s["value20"]) else np.nan),
            ratio=float(s["ratio"]),
            op_yoy=(op_yoy if np.isfinite(op_yoy) else np.nan),
            sales_yoy=(sales_yoy if np.isfinite(sales_yoy) else np.nan),
            t1_excess=float(s["excess"]),
            kospi_ma_dist=(float(md) if np.isfinite(md) else np.nan),
            pool_n=int(s.get("pool_n", 0)),
        ))
    return pd.DataFrame(rows)


def _f(x, nd=4):
    if x is None:
        return None
    try:
        v = float(x)
    except Exception:
        return None
    if not np.isfinite(v):
        return None
    return round(v, nd)


def cap_bucket(x):
    if x is None or not np.isfinite(x):
        return "정보없음"
    if x < 1000:
        return "소형(<1,000억)"
    if x < 5000:
        return "중형(1,000~5,000억)"
    return "대형(≥5,000억)"


CAP_BUCKETS = ["소형(<1,000억)", "중형(1,000~5,000억)", "대형(≥5,000억)", "정보없음"]


def top5_summary(df, num_fields, label="", examples=4):
    """완결 매매를 수익률 내림차순 정렬, 상위 5%(반올림, 최소 1건) vs 나머지 95%."""
    df = df.sort_values("ret", ascending=False).reset_index(drop=True)
    n = len(df)
    k = max(1, int(round(n * 0.05)))
    top = df.head(k).copy()
    rest = df.iloc[k:].copy()
    out = dict(label=label, n=int(n), k_top5=int(k), cutoff_ret_5pct=_f(top["ret"].iloc[-1], 2),
               top_ret_summary=dict(avg=_f(top["ret"].mean(), 2), median=_f(top["ret"].median(), 2),
                                    min=_f(top["ret"].min(), 2), max=_f(top["ret"].max(), 2)),
               rest_ret_summary=dict(avg=_f(rest["ret"].mean(), 2), median=_f(rest["ret"].median(), 2),
                                     win_rate=_f((rest["ret"] > 0).mean() * 100, 1)),
               all_avg=_f(df["ret"].mean(), 2), trim5_avg=_f(rest["ret"].mean(), 2),
               top5_share_of_total_return=_f(top["ret"].sum() / df["ret"].sum() * 100, 1)
               if abs(df["ret"].sum()) > 1e-9 else None)

    # 업종
    top_ind = top["industry"].fillna("(업종 없음)").value_counts()
    rest_ind = rest["industry"].fillna("(업종 없음)").value_counts()
    ind_rows = []
    for ind, cnt in top_ind.items():
        rn = int(rest_ind.get(ind, 0))
        ind_rows.append(dict(industry=str(ind), top_n=int(cnt), top_pct=_f(cnt / len(top) * 100, 1),
                             rest_n=rn, rest_pct=_f(rn / max(1, len(rest)) * 100, 1),
                             lift=_f((cnt / len(top)) / (rn / max(1, len(rest))), 2) if rn > 0 else None))
    out["industries_top5"] = ind_rows
    out["industry_top1_share"] = _f(top_ind.iloc[0] / len(top) * 100, 1) if len(top_ind) else None
    out["industry_n_distinct_top5"] = int(len(top_ind))
    out["industry_n_distinct_rest"] = int(len(rest_ind))

    # 시가총액
    out["cap"] = {}
    for name, sub in (("top5", top), ("rest", rest)):
        cap = pd.to_numeric(sub["cap_eok"], errors="coerce")
        b = sub["cap_eok"].map(cap_bucket).value_counts()
        out["cap"][name] = dict(
            n_valid=int(cap.notna().sum()),
            median_eok=_f(cap.median(), 0), mean_eok=_f(cap.mean(), 0),
            buckets={bk: dict(n=int(b.get(bk, 0)), pct=_f(b.get(bk, 0) / max(1, len(sub)) * 100, 1)) for bk in CAP_BUCKETS},
        )

    # 실적·진입 특성
    out["features"] = {}
    for col in num_fields:
        a = pd.to_numeric(top[col], errors="coerce").dropna()
        b = pd.to_numeric(rest[col], errors="coerce").dropna()
        out["features"][col] = dict(
            top_n=int(len(a)), rest_n=int(len(b)),
            top_median=_f(a.median(), 4), top_mean=_f(a.mean(), 4),
            rest_median=_f(b.median(), 4), rest_mean=_f(b.mean(), 4),
        )

    # 연도별
    years = sorted(set(df["year"].astype(str)))
    yr_rows = []
    for y in years:
        tn = int((top["year"].astype(str) == y).sum())
        rn = int((rest["year"].astype(str) == y).sum())
        yr_rows.append(dict(year=y, top_n=tn, top_pct=_f(tn / max(1, len(top)) * 100, 1),
                            rest_n=rn, rest_pct=_f(rn / max(1, len(rest)) * 100, 1),
                            top_avg_ret=_f(top.loc[top["year"].astype(str) == y, "ret"].mean(), 2),
                            rest_avg_ret=_f(rest.loc[rest["year"].astype(str) == y, "ret"].mean(), 2)))
    out["years"] = yr_rows

    # 대표 사례
    ex = []
    for row in top.head(examples).itertuples(index=False):
        d = {c: (None if (isinstance(v, float) and not np.isfinite(v)) else v) for c, v in row._asdict().items()}
        ex.append(d)
    out["examples"] = sanitize(ex)
    return out


# ======================================================================
# stage: base
# ======================================================================
def stage_base(args):
    os.makedirs(args.out_dir, exist_ok=True)
    t0 = time.time()
    data = E.load_real(end=END, verbose=True)
    assert max(data.dates) <= END, "cutoff violation"
    # 공시 접수일도 END 이하만 남아 있어야 한다
    bad_fund = sum(int((df["rcept"].astype(str) > END).sum()) for df in data.fund.values() if len(df))
    assert bad_fund == 0, f"fund rows after end: {bad_fund}"
    print(f"data loaded in {time.time() - t0:.1f}s; dates {data.dates[0]}~{data.dates[-1]} ({len(data.dates)}), "
          f"stocks {len(data.C.columns)}", flush=True)

    out = dict(
        meta=dict(
            generated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
            end=END, last_trading_day=data.dates[-1],
            note="2022-12-30은 거래일이 아니다(휴장). 마지막 거래일은 2022-12-29이며, "
                 "end=20221230 실행에서는 이 날 종가로 남은 보유분이 engine '데이터끝' 규칙으로 청산된다.",
            costs=COSTS, A_start=A_START, B_start=B_START,
            stocks=int(len(data.C.columns)), dates=int(len(data.dates)),
            first_date=data.dates[0], fund_codes=int(len(data.fund)),
            delisted=int(len(data.delisted)), industry_codes=int(len(data.industry)),
            a_first_trade_date=A_START, b_first_trade_date=B_START,
            grid_a_axes=GRID_A_AXES, grid_b_axes=GRID_B_AXES,
        )
    )

    lookup = data.lookup()
    prep = data.prep()
    cfg_a_default = E.default_config_a(cost=0.35)
    cfg_b_default = E.default_config_b(cost=0.35)

    # ---------- A 비용별 ----------
    ra_by_cost = {}
    A = {}
    for c in COSTS:
        r = E.run_a(data, E.default_config_a(cost=c), verbose=True)
        ra_by_cost[c] = r
        blk = full_block(r["trades"]["ret"].tolist(), r["equity"], A_START, r["trades"])
        blk["by_why"] = r["stats"].get("by_why", {})
        blk["open_positions"] = len(r["open_positions"])
        blk["data_end_trades"] = int((r["trades"]["why"] == "데이터끝").sum()) if len(r["trades"]) else 0
        A[f"{c:.2f}"] = blk

    ra35 = ra_by_cost[0.35]
    ta = ra35["trades"]
    dec_first_buy = next((d for d in ra35["decisions"] if d["buys"]), None)
    first_tr = ta.sort_values("entry").iloc[0]
    last_tr = ta.sort_values("exit").iloc[-1]
    # 시장필터 전환
    trans, prev = [], None
    for dec in ra35["decisions"]:
        if dec["date"] < A_FIRST_DECISION:
            continue
        if dec["filter_on"] != prev:
            trans.append(dict(date=dec["date"], filter_on=bool(dec["filter_on"])))
            prev = dec["filter_on"]
    out["meta"]["A_first_trade"] = dict(
        first_buy_decision=dec_first_buy["date"] if dec_first_buy else None,
        first_buy_decision_filter_on=bool(dec_first_buy["filter_on"]) if dec_first_buy else None,
        first_buy_decision_n=len(dec_first_buy["buys"]) if dec_first_buy else 0,
        entry=first_tr["entry"], code=first_tr["code"], name=first_tr["name"],
        first_exit=str(ta.sort_values("exit").iloc[0]["exit"]),
        last_entry=str(ta["entry"].max()), last_exit=str(ta["exit"].max()),
        filter_transitions=trans,
        cash_tail_note=f"마지막 매매 청산일 {ta['exit'].max()}; 이후 2022-12-29까지 보유 0(현금).",
    )
    out["A"] = A

    # ---------- A 업종 비교 ----------
    r_noind = E.run_a(data, E.default_config_a(cost=0.35, use_industry=False), verbose=False)
    t1 = ra35["trades"][["code", "entry", "exit", "ret"]].reset_index(drop=True)
    t2 = r_noind["trades"][["code", "entry", "exit", "ret"]].reset_index(drop=True)
    same_trades = (len(t1) == len(t2)) and bool(t1.equals(t2))
    b1 = [(d["date"], tuple(d["buys"])) for d in ra35["decisions"]]
    b2 = [(d["date"], tuple(d["buys"])) for d in r_noind["decisions"]]
    same_buys = b1 == b2
    out["A_industry_compare"] = dict(
        industry_true=full_block(ra35["trades"]["ret"].tolist(), ra35["equity"], A_START, ra35["trades"]),
        industry_false=full_block(r_noind["trades"]["ret"].tolist(), r_noind["equity"], A_START, r_noind["trades"]),
        identical_trades=bool(same_trades), identical_buy_decisions=bool(same_buys),
        trades_without_industry=int(sum(1 for c in ta["code"] if c not in data.industry)),
        n_trades=int(len(ta)),
    )

    # ---------- A 빼보기 3판 ----------
    abl = {}
    for name, kw in [("use_market_filter=False", dict(use_market_filter=False)),
                     ("use_3m=False", dict(use_3m=False)),
                     ("use_lottery=False", dict(use_lottery=False))]:
        r = E.run_a(data, E.default_config_a(cost=0.35, **kw), verbose=False)
        blk = full_block(r["trades"]["ret"].tolist(), r["equity"], A_START, r["trades"])
        blk["by_why"] = r["stats"].get("by_why", {})
        blk["last_exit"] = str(r["trades"]["exit"].max()) if len(r["trades"]) else None
        abl[name] = blk
        print(f"[A ablation] {name}: n={blk['n']} trim5={blk['avg_trim5']} total={blk['total_return']}%", flush=True)
    out["A_ablations"] = abl

    # ---------- A 대조군 ----------
    ctrl_eq = equal_weight_control(data, ra35["decisions"], cost=0.35, use_filter=True)
    ctrl_eq_nf = equal_weight_control(data, ra35["decisions"], cost=0.35, use_filter=False)
    out["A_controls"] = dict(
        equal_weight_filtered=curve_stats(ctrl_eq, A_START),
        equal_weight_nofilter=curve_stats(ctrl_eq_nf, A_START),
        kospi=curve_stats(data.idx["KOSPI"], A_START),
        kosdaq=curve_stats(data.idx["KOSDAQ"], A_START),
        note="대조군: 매월 말 같은 대상(상장·거래 가능 보통주) 전 종목 동일 비중, 다음 거래일 시가 리밸런스, "
             "시장필터 꺼지면 전량 현금, 회전 금액 왕복 0.35% 비용.",
    )
    print(f"[A control] eq+filter: total={out['A_controls']['equal_weight_filtered']['total_return']}% "
          f"cagr={out['A_controls']['equal_weight_filtered']['cagr']} mdd={out['A_controls']['equal_weight_filtered']['mdd']}", flush=True)
    print(f"[A control] eq nofilter: total={out['A_controls']['equal_weight_nofilter']['total_return']}%", flush=True)
    print(f"[index A] KOSPI {out['A_controls']['kospi']}", flush=True)
    print(f"[index A] KOSDAQ {out['A_controls']['kosdaq']}", flush=True)

    # ---------- B 비용별 ----------
    rb_by_cost = {}
    B = {}
    for c in COSTS:
        r = E.run_b(data, E.default_config_b(cost=c), verbose=True)
        rb_by_cost[c] = r
        blk = full_block(r["trades"]["ret"].tolist(), r["equity"], B_START, r["trades"])
        blk["by_why"] = r["stats"].get("by_why", {})
        blk["open_positions"] = len(r["open_positions"])
        tr = r["trades"]
        de = tr[tr["why"] == "데이터끝"]
        blk["end_liquidated"] = dict(
            n=int(len(de)),
            stats=trade_block(de["ret"].tolist()) if len(de) else trade_block([]),
            note="기간 끝(2022-12-29 종가) 강제 청산된 미청산 보유분.",
        )
        blk["completed_40d_only"] = trade_block(tr.loc[tr["why"] != "데이터끝", "ret"].tolist())
        blk["skipped"] = r["stats"].get("skipped", {})
        B[f"{c:.2f}"] = blk
    rb35 = rb_by_cost[0.35]
    tb = rb35["trades"]
    sigs = rb35["signals"]
    sig0 = sigs[0] if sigs else None
    first_b = tb.sort_values("entry").iloc[0]
    out["meta"]["B_first_trade"] = dict(
        first_signal=(dict(rcept=sig0["rcept"], t0=sig0["t0"], t1=sig0["t1"], entry=sig0["entry_date"],
                           code=sig0["code"], name=sig0["name"], ratio=sig0["ratio"], excess=sig0["excess"])
                      if sig0 else None),
        entry=first_b["entry"], code=first_b["code"], name=first_b["name"],
        first_exit=str(tb.sort_values("exit").iloc[0]["exit"]),
        last_entry=str(tb["entry"].max()), last_exit=str(tb["exit"].max()),
        n_signals=int(len(sigs)),
        n_signals_total=int(len(sigs)),
    )
    out["B"] = B
    print("[B] costs done", flush=True)

    # ---------- B 대조군 ----------
    rnd = b_random_control(data, tb, cost=0.35, per=20, seed=20221230, hold=40)
    allu = b_all_universe_control(data, tb, cost=0.35, hold=40)
    low50 = build_b_low50(data, cfg_b_default, lookup, prep, END, cost=0.35)
    half = 0.35 / 200.0
    sig_all_rets = []
    for s in sigs:
        rr = E._b_skipped_return(data, s, cfg_b_default, half, END)
        if rr is not None:
            sig_all_rets.append(rr)
    sig_all = trade_block(sig_all_rets)
    out["B_controls"] = dict(
        random_any_stock_40d=rnd,
        all_universe_equalweight_40d=allu,
        low50_ratio_signals=low50,
        top10_signals_ignore_capacity=sig_all,
        kospi=curve_stats(data.idx["KOSPI"], B_START),
        kosdaq=curve_stats(data.idx["KOSDAQ"], B_START),
        note="random: B 매매일마다 그날 거래 가능한 전 상장 보통주 중 무작위 20×매매수 종목, t+2 시가 매수 → 40거래일 뒤 종가, "
             "왕복 0.35% 비용. all_universe: 같은 날 전 종목 동일 비중 평균(매매 건수 가중). "
             "low50: B와 같은 신호 규칙·t+1 초과수익>0·흑자·매출증가 조건에서 급증 비율 하위 50%를 40거래일 보유(용량 제한 없음).",
    )
    print(f"[B controls] random trim5={rnd['avg_trim5']} avg={rnd['avg']} | allU avg={allu['avg']} | "
          f"low50 n={low50['n']} trim5={low50['avg_trim5']} avg={low50['avg']} | top10 sigs trim5={sig_all['avg_trim5']}", flush=True)
    print(f"[index B] KOSPI {out['B_controls']['kospi']['total_return']}% KOSDAQ {out['B_controls']['kosdaq']['total_return']}%", flush=True)

    # ---------- 상위 5% 리서치 ----------
    print("enrich A trades...", flush=True)
    df_a = enrich_a_trades(data, ra35, ra35["decisions"], cfg_a_default)
    print("enrich B trades...", flush=True)
    df_b = enrich_b_trades(data, rb35, cfg_b_default)
    top_a = top5_summary(
        df_a,
        num_fields=["ttm_growth", "ttm_sales_growth", "q_sales_yoy", "cap_eok", "ret60", "ret120",
                    "value20", "t1_excess", "kospi_ma_dist"],
        label="A 실적추세 (완결 매매, 비용 0.35%)", examples=4)
    top_b = top5_summary(
        df_b,
        num_fields=["ratio", "op_yoy", "sales_yoy", "cap_eok", "ret60", "ret120",
                    "value20", "t1_excess", "kospi_ma_dist"],
        label="B 실적드리프트 (완결 매매, 비용 0.35%)", examples=4)
    out["top5"] = dict(A=top_a, B=top_b)

    # ---------- CSV 저장 (차트용) ----------
    def save_series(s, name):
        pd.DataFrame({"date": s.index.astype(str), "value": s.values}).to_csv(
            os.path.join(args.out_dir, name), index=False)

    save_series(ra35["equity"], "equity_A.csv")
    save_series(rb35["equity"], "equity_B.csv")
    save_series(ctrl_eq, "equity_A_control_filtered.csv")
    save_series(ctrl_eq_nf, "equity_A_control_nofilter.csv")
    save_series(data.idx["KOSPI"], "index_kospi.csv")
    save_series(data.idx["KOSDAQ"], "index_kosdaq.csv")
    df_a.to_csv(os.path.join(args.out_dir, "trades_A_enriched.csv"), index=False)
    df_b.to_csv(os.path.join(args.out_dir, "trades_B_enriched.csv"), index=False)

    path = os.path.join(args.out_dir, "selection_results.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sanitize(out), f, ensure_ascii=False, indent=1)
    print(f"saved {path} ({time.time() - t0:.1f}s)", flush=True)


# ======================================================================
# stage: grid_a / grid_b
# ======================================================================
def _merge_grid(out_dir, fname, cells, slice_str=None):
    path = os.path.join(out_dir, fname)
    existing = {}
    if os.path.exists(path):
        try:
            for row in json.load(open(path, encoding="utf-8")):
                key = tuple(str(row.get(k)) for k in cells["keys"])
                existing[key] = row
        except Exception:
            existing = {}
    rows = []
    lo, hi = 0, len(cells["cells"])
    if slice_str:
        lo, hi = [int(x) for x in slice_str.split(":")]
    for cell in cells["cells"][lo:hi]:
        r = cells["run"](cell)
        rows.append(r)
        key = tuple(str(r.get(k)) for k in cells["keys"])
        existing[key] = r
        print("cell", r.get("idx"), {k: r.get(k) for k in cells["keys"]}, "n=", r.get("n"),
              "trim5=", r.get("avg_trim5"), "avg=", r.get("avg"), flush=True)
    # 정렬: 원래 격자 순서 기준
    order = {}
    for i, c in enumerate(cells["cells"]):
        order[tuple(str(v) for v in c)] = i
    merged = sorted(existing.values(), key=lambda r: order.get(tuple(str(r.get(k)) for k in cells["keys"]), 10**6))
    for i, r in enumerate(merged):
        r["idx"] = i
    with open(path, "w", encoding="utf-8") as f:
        json.dump(sanitize(merged), f, ensure_ascii=False, indent=1)
    print(f"wrote {path} ({len(merged)} cells)", flush=True)


def stage_grid_a(args):
    data = E.load_real(end=END, verbose=False)
    assert max(data.dates) <= END
    cells = []
    for s in GRID_A_AXES["slots"]:
        for b in GRID_A_AXES["buffer_rank"]:
            for t in GRID_A_AXES["top3_pct"]:
                cells.append((s, b, t))

    def run(c):
        slots, buf, top3 = c
        cfg = E.default_config_a(cost=0.35, slots=slots, buffer_rank=buf, top3_pct=top3)
        r = E.run_a(data, cfg, start="20180301", verbose=False)
        st = trade_block(r["trades"]["ret"].tolist())
        cs = curve_stats(r["equity"], A_START)
        return dict(slots=slots, buffer_rank=buf, top3_pct=top3, n=st["n"], avg=st["avg"],
                    avg_trim5=st["avg_trim5"], win_rate=st["win_rate"], pf=st["pf"],
                    median=st["median"], gate_ok=st["gate_ok"],
                    total_return=cs["total_return"], mdd=cs["mdd"])

    spec = dict(cells=cells, run=run, keys=["slots", "buffer_rank", "top3_pct"])
    _merge_grid(args.out_dir, "grid_A.json", spec, args.slice)


def stage_grid_b(args):
    data = E.load_real(end=END, verbose=False)
    assert max(data.dates) <= END
    cells = []
    for tp in GRID_B_AXES["top_pct"]:
        for h in GRID_B_AXES["hold"]:
            for me in GRID_B_AXES["min_excess"]:
                cells.append((tp, h, me))

    def run(c):
        tp, h, me = c
        cfg = E.default_config_b(cost=0.35, top_pct=tp, hold=h, min_excess=me)
        r = E.run_b(data, cfg, start="20170501", verbose=False)
        st = trade_block(r["trades"]["ret"].tolist())
        cs = curve_stats(r["equity"], B_START)
        return dict(top_pct=tp, hold=h, min_excess=me, n=st["n"], avg=st["avg"],
                    avg_trim5=st["avg_trim5"], win_rate=st["win_rate"], pf=st["pf"],
                    median=st["median"], gate_ok=st["gate_ok"],
                    total_return=cs["total_return"], mdd=cs["mdd"])

    spec = dict(cells=cells, run=run, keys=["top_pct", "hold", "min_excess"])
    _merge_grid(args.out_dir, "grid_B.json", spec, args.slice)


# ======================================================================
# stage: chart
# ======================================================================
def stage_chart(args):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams["font.family"] = ["Noto Sans CJK KR", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False

    d = args.out_dir

    def load(name):
        df = pd.read_csv(os.path.join(d, name), dtype={"date": str})
        return pd.Series(df["value"].values, index=df["date"].astype(str))

    eq_a = load("equity_A.csv")
    eq_ctrl = load("equity_A_control_filtered.csv")
    eq_b = load("equity_B.csv")
    kospi = load("index_kospi.csv")
    kosdaq = load("index_kosdaq.csv")

    def norm(s, base_date, start_date, end=END):
        ss = s[(s.index >= base_date) & (s.index <= end)]
        base = float(s[s.index <= base_date].iloc[-1])
        ss = ss / base
        return ss[ss.index >= start_date]

    a_base = "20180330"
    b_base = "20170512"
    fig, axes = plt.subplots(1, 2, figsize=(15, 6.2))

    ax = axes[0]
    ax.plot(norm(eq_a, a_base, A_START).index, norm(eq_a, a_base, A_START).values, lw=1.8, label="전략 A (실적추세, 비용 0.35%)")
    ax.plot(norm(eq_ctrl, a_base, A_START).index, norm(eq_ctrl, a_base, A_START).values, lw=1.4, ls="--", label="대조군: 전 종목 동일비중 + 200일선 필터")
    ax.plot(norm(kospi, a_base, A_START).index, norm(kospi, a_base, A_START).values, lw=1.2, alpha=0.8, label="코스피")
    ax.plot(norm(kosdaq, a_base, A_START).index, norm(kosdaq, a_base, A_START).values, lw=1.2, alpha=0.8, label="코스닥")
    ax.set_title("A 실적추세 — 고르는 기간 (2018-04-02 ~ 2022-12-29)")
    ax.set_ylabel("수익배수 (2018-03-30 = 1.0)")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8, loc="upper left")
    xt = [i for i, x in enumerate(norm(eq_a, a_base, A_START).index) if x.endswith("0101") or x.endswith("0430")]
    idx = norm(eq_a, a_base, A_START).index
    ticks = [x for x in idx if x.endswith("1230") or x.endswith("1229") or x.endswith("0102")][::1]
    # 연 단위 눈금(각 해 1월 첫 거래일 근처)
    yticks, ylabels = [], []
    seen = set()
    for i, x in enumerate(idx):
        y = x[:4]
        if y not in seen and i > 0:
            yticks.append(i); ylabels.append(y); seen.add(y)
    ax.set_xticks(yticks[::2] if len(yticks) > 8 else yticks)
    ax.set_xticklabels(ylabels[::2] if len(ylabels) > 8 else ylabels, fontsize=8)

    ax = axes[1]
    nb = norm(eq_b, b_base, B_START)
    ax.plot(nb.index, nb.values, lw=1.8, label="전략 B (실적드리프트, 비용 0.35%)")
    ax.plot(norm(kospi, b_base, B_START).index, norm(kospi, b_base, B_START).values, lw=1.2, alpha=0.8, label="코스피")
    ax.plot(norm(kosdaq, b_base, B_START).index, norm(kosdaq, b_base, B_START).values, lw=1.2, alpha=0.8, label="코스닥")
    ax.set_title("B 실적드리프트(관찰용) — 고르는 기간 (2017-05-15 ~ 2022-12-29)")
    ax.set_ylabel("수익배수 (2017-05-12 = 1.0)")
    ax.grid(alpha=0.25)
    ax.legend(fontsize=8, loc="upper left")
    idxb = nb.index
    yticks, ylabels, seen = [], [], set()
    for i, x in enumerate(idxb):
        y = x[:4]
        if y not in seen and i > 0:
            yticks.append(i); ylabels.append(y); seen.add(y)
    ax.set_xticks(yticks[::2] if len(yticks) > 8 else yticks)
    ax.set_xticklabels(ylabels[::2] if len(ylabels) > 8 else ylabels, fontsize=8)

    fig.suptitle("slow-earn 고르는 기간 백테스트 — 전략 A·B vs 코스피·코스닥·대조군 (확인 기간 미사용)", fontsize=12)
    fig.tight_layout()
    chart_path = args.chart or os.path.join(d, "selection_equity.png")
    fig.savefig(chart_path, dpi=150)
    print("saved", chart_path, flush=True)


# ======================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", required=True, choices=["base", "grid_a", "grid_b", "chart"])
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--chart", default=None)
    ap.add_argument("--slice", default=None)
    args = ap.parse_args()
    if args.stage == "base":
        stage_base(args)
    elif args.stage == "grid_a":
        stage_grid_a(args)
    elif args.stage == "grid_b":
        stage_grid_b(args)
    elif args.stage == "chart":
        stage_chart(args)


if __name__ == "__main__":
    main()
