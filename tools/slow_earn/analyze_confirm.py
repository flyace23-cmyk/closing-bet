"""slow-earn 확인 기간(2023-01-02 ~ 2026-09-11) 1회 실행 — A 판정 + B 관찰

규칙·파라미터: engine.default_config_a/b 그대로 (동결 커밋 aff96c1).
실적: fundamentals.py(단위 오류 처리 포함)로 만든 fund.pkl.
전체(2014-09~2026-09-11)를 한 번에 돌리고 매매를 '진입일'로 고르는 기간/확인 기간에 나눈다.
(A는 2022-10~12 보유 0이라 나눠도 같다. B는 2022년 말 진입분은 고르는 기간 몫.)

판정 순서 (사전등록 6장)
 1. 최우선 관문: 두 기간 모두 0.35% 상위 5% 뺀 평균 > 0
 2. v3 필수 M2(두 기간 대조군 대비 월 초과수익 평균 > 0), M3(월 초과수익 t ≥ 2.5, 전체), M4(표본)
 3. 보조 B1(가장 좋은 달 5% 뺀 월평균 ≥ 대조군 같은 값) B2(4구간 중 3개 플러스) B3(이웃 27칸 70% 같은 결론)
    B4(전체 낙폭 −30% 이내 · 전체 칼마 > 코스피 · 확인 기간 연수익 > 0)
 관찰 ①② (판정에 안 씀): 확인 기간 A 매매를 TTM 매출 증가율 / 20일 거래대금 중앙값 위·아래로 나눠 비교.
사용: python tools/slow_earn/analyze_confirm.py --out-dir <dir> [--grid]
"""
import argparse, json, math, os, sys, time, warnings
import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from tools.slow_earn import engine as E  # noqa: E402
from tools.slow_earn import analyze_selection as S  # noqa: E402

END = "20260911"
SPLIT = "20230101"
COSTS = [0.35, 0.50, 0.70]
PERIODS = [("2016~19", "20160101", "20191231"), ("2020~22", "20200101", "20221231"),
           ("2023~24", "20230101", "20241231"), ("2025~26", "20250101", END)]


def tb(rets):
    return S.trade_block(list(rets))


def split_trades(tr):
    if not len(tr):
        return tr, tr
    e = tr["entry"].astype(str)
    return tr[e < SPLIT], tr[e >= SPLIT]


def seg_curve(eq, start, end):
    s = eq[(eq.index >= start) & (eq.index <= end)]
    pre = eq[eq.index < start]
    base = float(pre.iloc[-1]) if len(pre) else float(s.iloc[0])
    vals = np.concatenate([[base], s.values])
    n = len(s); yrs = n / 245.0
    tot = vals[-1] / base - 1
    cagr = (vals[-1] / base) ** (1 / yrs) - 1 if yrs > 0 else np.nan
    mdd = float((vals / np.maximum.accumulate(vals) - 1).min())
    return dict(total_return=round(tot * 100, 2), cagr=round(cagr * 100, 2), mdd=round(mdd * 100, 2),
                calmar=round(cagr / abs(mdd), 2) if mdd < 0 else None, years=round(yrs, 2))


def monthly(eq):
    m = eq.groupby(eq.index.str[:6]).last()
    return m.pct_change().dropna()


def tstat(x):
    x = np.asarray(x, float)
    if len(x) < 3 or x.std(ddof=1) == 0:
        return None
    return float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x))))


def trim_months(x, p=0.05):
    x = np.sort(np.asarray(x, float))
    k = max(1, int(round(len(x) * p)))
    return float(x[:-k].mean())


def m1_monthly(cal):
    """M1(한·미 지수 ETF 월간) 월 수익률 근사 — 보고만. 월말 종가 판단 → 다음 달 종가 대 종가."""
    import market_data as md
    px = {}
    for s in ["069500", "133690", "138230", "153130"]:
        d = md.daily(s, 4000)
        px[s] = d.set_index("date")["c"].astype(float)
    df = pd.DataFrame(px).sort_index()
    df = df[(df.index >= "20170101") & (df.index <= END)].ffill()
    me = df.groupby(df.index.str[:6]).tail(1)
    out = {}
    prev = None
    for d in me.index:
        if prev is not None:
            out[d[:6]] = float(df.at[d, prev] / df.at[last_d, prev] - 1)
        full = df[df.index <= d]
        pick = None; best = -9
        for s in ["069500", "133690"]:
            c = full[s]
            if len(c) < 200 or not np.isfinite(c.iloc[-1]):
                continue
            on = c.iloc[-1] > c.iloc[-200:].mean() and c.iloc[-1] / c.iloc[-121] - 1 > 0
            r = c.iloc[-1] / c.iloc[-121] - 1
            if on and r > best:
                best, pick = r, s
        if pick is None:
            c = full["138230"]
            pick = "138230" if c.iloc[-1] / c.iloc[-61] - 1 > 0 else "153130"
        prev, last_d = pick, d
    return pd.Series(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--grid", action="store_true")
    args = ap.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    t0 = time.time()
    data = E.load_real(end=END, verbose=True)
    assert max(data.dates) <= END
    out = dict(meta=dict(end=END, split=SPLIT, last_day=data.dates[-1], generated=time.strftime("%Y-%m-%d %H:%M")))

    # ---------------- A ----------------
    A = {}
    runs = {}
    for c in COSTS:
        r = E.run_a(data, E.default_config_a(cost=c), verbose=True)
        runs[c] = r
        sel, conf = split_trades(r["trades"])
        A[f"{c:.2f}"] = dict(sel=tb(sel.ret), conf=tb(conf.ret), all=tb(r["trades"].ret),
                             conf_data_end=int((conf.why == "데이터끝").sum()) if len(conf) else 0,
                             open_positions=len(r["open_positions"]))
    r35 = runs[0.35]
    eq = r35["equity"]
    sel, conf = split_trades(r35["trades"])
    A["curve_all"] = seg_curve(eq, S.A_START, END)
    A["curve_sel"] = seg_curve(eq, S.A_START, "20221231")
    A["curve_conf"] = seg_curve(eq, "20230101", END)
    A["by_year_conf"] = {y: tb(g.ret) for y, g in conf.groupby(conf.entry.astype(str).str[:4])}
    A["by_why_conf"] = conf.why.value_counts().to_dict()
    A["periods"] = {}
    for name, a, b in PERIODS:
        g = r35["trades"][(r35["trades"].entry.astype(str) >= a) & (r35["trades"].entry.astype(str) <= b)]
        A["periods"][name] = dict(trades=tb(g.ret), curve=seg_curve(eq, max(a, S.A_START), b))
    # 시장필터 전환 (확인 기간)
    trans, prev = [], None
    for dec in r35["decisions"]:
        if dec["date"] < "20221201":
            continue
        if dec["filter_on"] != prev:
            trans.append((dec["date"], bool(dec["filter_on"]))); prev = dec["filter_on"]
    A["filter_transitions_conf"] = trans
    # 대조군 (같은 대상 전 종목 동일비중 + 같은 필터)
    ctl = S.equal_weight_control(data, r35["decisions"], cost=0.35, use_filter=True)
    A["control_all"] = seg_curve(ctl, S.A_START, END)
    A["control_sel"] = seg_curve(ctl, S.A_START, "20221231")
    A["control_conf"] = seg_curve(ctl, "20230101", END)
    ma = monthly(eq[eq.index >= "20180330"]); mc = monthly(ctl)
    j = pd.concat([ma.rename("a"), mc.rename("c")], axis=1).dropna()
    j = j[j.index >= "201804"]
    ex = j.a - j.c
    exs, exc = ex[ex.index < "202301"], ex[ex.index >= "202301"]
    A["M2"] = dict(sel_mean_excess=round(exs.mean() * 100, 3), conf_mean_excess=round(exc.mean() * 100, 3),
                   ok=bool(exs.mean() > 0 and exc.mean() > 0))
    A["M3"] = dict(t_all=round(tstat(ex), 2), t_sel=round(tstat(exs), 2), t_conf=round(tstat(exc), 2),
                   months=int(len(ex)), ok=bool(tstat(ex) >= 2.5))
    A["M4"] = dict(n_all=int(len(r35["trades"])), n_conf=int(len(conf)),
                   ok=bool(len(r35["trades"]) >= 100 and len(conf) >= 30),
                   note="순위형은 외표본 기준이 원칙이나 외표본 실적 자료가 없어 '드물게 매매' 건수 기준(100건·확인 30건)으로 대신 봄")
    A["B1"] = dict(a_trim=round(trim_months(j.a) * 100, 3), c_trim=round(trim_months(j.c) * 100, 3))
    A["B1"]["ok"] = bool(A["B1"]["a_trim"] >= A["B1"]["c_trim"])
    plus = [A["periods"][p]["curve"]["total_return"] > 0 for p in A["periods"]]
    A["B2"] = dict(plus=plus, ok=bool(sum(plus) >= 3))
    kospi = data.idx["KOSPI"]
    kc = seg_curve(pd.Series(kospi.values, index=data.dates), S.A_START, END)
    kconf = seg_curve(pd.Series(kospi.values, index=data.dates), "20230101", END)
    A["kospi_all"], A["kospi_conf"] = kc, kconf
    A["B4"] = dict(mdd_ok=A["curve_all"]["mdd"] >= -30, calmar_ok=(A["curve_all"]["calmar"] or 0) > (kc["calmar"] or 0),
                   conf_cagr_ok=A["curve_conf"]["cagr"] > 0)
    A["B4"]["ok"] = bool(all(A["B4"].values()))
    A["stress_0.50_conf_avg_ok"] = bool(A["0.50"]["conf"]["avg"] > 0)
    # 관찰 ①② (확인 기간 매매)
    en = S.enrich_a_trades(data, r35, r35["decisions"], E.default_config_a(cost=0.35))
    en.to_csv(os.path.join(args.out_dir, "trades_A_all_enriched.csv"), index=False)
    ec = en[en.entry.astype(str) >= SPLIT]
    obs = {}
    for col, lab in (("ttm_sales_growth", "TTM 매출 증가율"), ("value20", "20일 거래대금")):
        g = ec.dropna(subset=[col]); med = float(g[col].median())
        obs[lab] = dict(median=round(med, 4), above=tb(g[g[col] > med].ret), below=tb(g[g[col] <= med].ret),
                        missing=int(ec[col].isna().sum()))
    A["observations"] = obs
    # 상위 5% (확인 기간)
    cs = ec.sort_values("ret", ascending=False)
    k = max(1, int(round(len(cs) * 0.05)))
    A["top5_conf"] = cs.head(k)[["code", "name", "entry", "exit", "ret", "ttm_sales_growth", "value20"]].to_dict("records")
    A["top5_share_conf"] = round(float(cs.head(k).ret.sum() / cs.ret.sum() * 100), 1) if cs.ret.sum() != 0 else None
    # M1 상관 (보고만)
    try:
        m1 = m1_monthly(data.dates)
        jj = pd.concat([ma.rename("a"), m1.rename("m1")], axis=1).dropna()
        jc = jj[jj.index >= "202301"]
        A["m1_corr"] = dict(all=round(float(jj.a.corr(jj.m1)), 2), conf=round(float(jc.a.corr(jc.m1)), 2),
                            months=int(len(jj)),
                            both_down_conf=int(((jc.a < 0) & (jc.m1 < 0)).sum()), conf_months=int(len(jc)))
    except Exception as e:  # 네트워크 등
        A["m1_corr"] = dict(error=str(e))
    out["A"] = A
    print("[A] 확인기간", A["0.35"]["conf"], A["curve_conf"], "M2", A["M2"], "M3", A["M3"], flush=True)

    # ---------------- B (관찰) ----------------
    B = {}
    for c in COSTS:
        rb = E.run_b(data, E.default_config_b(cost=c), verbose=True)
        s_, c_ = split_trades(rb["trades"])
        B[f"{c:.2f}"] = dict(sel=tb(s_.ret), conf=tb(c_.ret), conf_data_end=int((c_.why == "데이터끝").sum()) if len(c_) else 0)
        if c == 0.35:
            rb35 = rb
    eqb = rb35["equity"]
    _, cb = split_trades(rb35["trades"])
    B["curve_conf"] = seg_curve(eqb, "20230101", END)
    B["curve_all"] = seg_curve(eqb, S.B_START, END)
    B["random_conf"] = S.b_random_control(data, cb, cost=0.35)
    B["allU_conf"] = S.b_all_universe_control(data, cb, cost=0.35); B["allU_conf"].pop("dates", None)
    B["by_year_conf"] = {y: tb(g.ret) for y, g in cb.groupby(cb.entry.astype(str).str[:4])}
    out["B"] = B
    print("[B] 확인기간", B["0.35"]["conf"], B["curve_conf"], flush=True)

    # ---------------- 이웃 격자 A (B3) ----------------
    if args.grid:
        cells = []
        for s in S.GRID_A_AXES["slots"]:
            for b in S.GRID_A_AXES["buffer_rank"]:
                for t in S.GRID_A_AXES["top3_pct"]:
                    r = E.run_a(data, E.default_config_a(cost=0.35, slots=s, buffer_rank=b, top3_pct=t),
                                start="20180301", verbose=False)
                    s1, s2 = split_trades(r["trades"])
                    a1, a2 = tb(s1.ret), tb(s2.ret)
                    cells.append(dict(slots=s, buffer_rank=b, top3_pct=t, sel_trim5=a1["avg_trim5"],
                                      conf_trim5=a2["avg_trim5"], conf_n=a2["n"],
                                      conf_curve=seg_curve(r["equity"], "20230101", END)))
                    print("grid", s, b, t, a1["avg_trim5"], a2["avg_trim5"], flush=True)
        same = [c for c in cells if c["sel_trim5"] > 0 and c["conf_trim5"] > 0]
        out["A"]["B3"] = dict(cells=cells, same=len(same), total=len(cells), ok=bool(len(same) >= 0.7 * len(cells)))
    json.dump(S.sanitize(out), open(os.path.join(args.out_dir, "confirm_results.json"), "w"), ensure_ascii=False, indent=1)
    print(f"saved ({time.time() - t0:.0f}s)")


if __name__ == "__main__":
    main()
