#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""느린 실적 전략 A·B — 청산 규칙 사전등록 v1 (고르는 기간만).

사전등록 본문: records/research/slow_earn/peregistration-exit-v1.md
  * 확인 기간(2023-01-02 ~ 2026-09-11) 데이터는 실행·참조하지 않는다.
    E.load_real(end="20221230") 으로 2022-12-30 이후 봉·지수·공시를 메모리에 올리지 않는다.
  * 진입 규칙은 동결본 default_config_a() / default_config_b() 그대로.
    바꾸는 것은 run_a / run_b 의 exit_rule 하나뿐(None / ma200 / stop15 / trail20).
  * 비교: A·B × (기준선 + 세 청산 안) × 비용 0.35/0.50/0.70 = 24회. 각 1회 실행, 재시도 없음.

실행
  python3 tools/slow_earn/analyze_exit_v1.py --out <exit_v1_results.json>
  python3 tools/slow_earn/analyze_exit_v1.py --out <...json> --target A     # 부분 실행(이어 돌리기)
"""
import argparse
import hashlib
import json
import math
import os
import sys
import time

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
from tools.slow_earn import engine as E            # noqa: E402
from tools.slow_earn import analyze_selection as S  # noqa: E402

END = "20221230"
COSTS = [0.35, 0.50, 0.70]
A_START = "20180402"
B_START = "20170515"
EXITS = [None, "ma200", "stop15", "trail20"]
EXIT_LABEL = {None: "기준선(기존 청산만)", "ma200": "① 200일선 종가 이탈",
              "stop15": "② 진입가 -15% 손절", "trail20": "③ 최고가 -20% 트레일링"}
PREREG_SHA256 = "dff5ac656d43fdbc9d6e28d6ee3c70b9f7ddd37ad305add7f0bd4c8ae23362e5"
IMPROVE_MIN = 0.50        # %p, 사전등록 §7-2


def key_of(t, ex, c):
    return f"{t}|{ex if ex else 'base'}|{c:.2f}"


def raw_metrics(rets, eqs, start):
    """반올림 전 값: trim5(%), MDD(%), total(%), CAGR(%). curve_stats 와 같은 구간·관례."""
    r = [float(x) for x in rets if x is not None and np.isfinite(x)]
    n = len(r)
    trim5 = E.top5_trimmed_mean(r)
    s = pd.Series(eqs, dtype=float).dropna()
    raw = dict(n=int(n), trim5_raw=(None if trim5 is None else float(trim5)),
               mdd_raw=None, total_raw=None, cagr_raw=None)
    if len(s) < 2:
        return raw
    pre = s[s.index < str(start)]
    base = float(pre.iloc[-1]) if len(pre) else 1.0
    e = s[(s.index >= str(start)) & (s.index <= END)]
    if len(e) < 2 or base <= 0:
        return raw
    vals = np.concatenate([[base], e.values.astype(float)])
    n_d = len(e)
    yrs = max(n_d / 245.0, 1e-9)
    endv = float(vals[-1])
    peak = np.maximum.accumulate(vals)
    raw["mdd_raw"] = float((vals / peak - 1.0).min() * 100.0)
    raw["total_raw"] = float((endv / base - 1.0) * 100.0)
    g = (endv / base) ** (1.0 / yrs) - 1.0 if endv > 0 else None
    raw["cagr_raw"] = None if g is None else float(g * 100.0)
    return raw


def run_one(data, target, exit_rule, cost):
    t0 = time.time()
    if target == "A":
        cfg = E.default_config_a(cost=cost)
        r = E.run_a(data, cfg, verbose=False, exit_rule=exit_rule)
        start = A_START
    else:
        cfg = E.default_config_b(cost=cost)
        r = E.run_b(data, cfg, verbose=False, exit_rule=exit_rule)
        start = B_START
    tr, eqs = r["trades"], r["equity"]
    rets = tr["ret"].tolist() if len(tr) else []
    blk = S.full_block(rets, eqs, start, tr)
    blk["by_why"] = r["stats"].get("by_why", {})
    blk["open_positions"] = len(r["open_positions"])
    if len(tr):
        blk["avg_days"] = round(float(tr["days"].mean()), 1)
        blk["median_days"] = round(float(tr["days"].median()), 1)
        blk["first_entry"] = str(tr["entry"].min())
        blk["last_exit"] = str(tr["exit"].max())
        blk["data_end_trades"] = int((tr["why"] == "데이터끝").sum())
        blk["delisted_trades"] = int((tr["why"] == "상장폐지").sum())
        start_eff = str(tr["entry"].min())
    else:
        blk.update(avg_days=None, median_days=None, first_entry=None, last_exit=None,
                   data_end_trades=0, delisted_trades=0)
        start_eff = start
    raw = raw_metrics(rets, eqs, start_eff)
    blk["raw"] = {k: (round(v, 6) if isinstance(v, float) else v) for k, v in raw.items()}
    blk["exit_rule"] = exit_rule
    blk["target"] = target
    blk["cost"] = cost
    blk["elapsed_s"] = round(time.time() - t0, 1)
    return blk


def judge(blk, base):
    t = blk["raw"]["trim5_raw"]
    bt = base["raw"]["trim5_raw"]
    m = blk["raw"]["mdd_raw"]
    bm = base["raw"]["mdd_raw"]
    c1 = bool(t is not None and t > 0)
    c2 = bool(t is not None and bt is not None and (t - bt) >= IMPROVE_MIN - 1e-12)
    c3 = bool(m is not None and bm is not None and m >= bm - 1e-12)
    return dict(
        cond1_trim5_pos=c1,
        cond2_improve_ge_0_50=c2,
        cond3_mdd_not_worse=c3,
        delta_trim5_raw=(None if (t is None or bt is None) else round(t - bt, 6)),
        delta_mdd_raw=(None if (m is None or bm is None) else round(m - bm, 6)),
        verdict="관찰 후보" if (c1 and c2 and c3) else "폐기",
    )


def save(out_path, out):
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(S.sanitize(out), f, ensure_ascii=False, indent=1)
    os.replace(tmp, out_path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--target", default="all", choices=["all", "A", "B"])
    ap.add_argument("--costs", default=None, help="쉼표 목록, 예: 0.35")
    args = ap.parse_args()

    costs = COSTS if not args.costs else [float(x) for x in args.costs.split(",")]
    targets = ["A", "B"] if args.target == "all" else [args.target]

    if os.path.exists(args.out):
        out = json.load(open(args.out, encoding="utf-8"))
    else:
        out = dict(meta=dict(
            title="느린 전략 A·B 청산 규칙 사전등록 v1 — 고르는 기간 결과",
            prereg="records/research/slow_earn/peregistration-exit-v1.md",
            prereg_sha256_before_results=PREREG_SHA256,
            script="tools/slow_earn/analyze_exit_v1.py",
            end=END, costs=COSTS, exits=EXITS, exit_labels=EXIT_LABEL,
            A_period="2018-04-01~2022-12-29", B_period="2017-05-01~2022-12-29",
            A_start=A_START, B_start=B_START, improve_min_pp=IMPROVE_MIN,
            note="확인 기간(2023-01-02~2026-09-11) 데이터는 읽거나 돌리지 않았다. end=20221230 절단.",
            engine_commit=os.popen("git -C %s rev-parse HEAD" % ROOT).read().strip(),
            generated_at=time.strftime("%Y-%m-%d %H:%M:%S"),
        ), results={}, judgment={}, run_log=[])

    t0 = time.time()
    data = E.load_real(end=END, verbose=True)
    assert len(data.dates) and max(data.dates) <= END, "cutoff violation: dates"
    assert data.dates[-1] <= END
    bad_fund = sum(int((df["rcept"].astype(str) > END).sum())
                   for df in data.fund.values() if len(df))
    assert bad_fund == 0, f"fund rows after end: {bad_fund}"
    bad_px = sum(1 for c in data.C.columns if str(data.last_bar.get(c, "")) > END)
    assert bad_px == 0, f"last_bar after end: {bad_px}"
    print(f"[cutoff] dates {data.dates[0]}~{data.dates[-1]} ({len(data.dates)}), "
          f"stocks {len(data.C.columns)}, fund {len(data.fund)}, load {time.time() - t0:.1f}s", flush=True)

    out["meta"]["data_dates"] = [data.dates[0], data.dates[-1], len(data.dates)]
    out["meta"]["stocks"] = int(len(data.C.columns))
    out["meta"]["fund_codes"] = int(len(data.fund))
    out["meta"]["delisted"] = int(len(data.delisted))

    for target in targets:
        for ex in EXITS:
            for c in costs:
                k = key_of(target, ex, c)
                # 이미 계산된 판은 다시 돌리지 않는다(실험 1회 원칙). --force 없음.
                if target in out["results"] and ex in out["results"][target] \
                        and f"{c:.2f}" in out["results"][target][ex]:
                    continue
                blk = run_one(data, target, ex, c)
                out["results"].setdefault(target, {}).setdefault(ex, {})[f"{c:.2f}"] = blk
                out["run_log"].append(dict(key=k, elapsed_s=blk["elapsed_s"],
                                           n=blk["n"], trim5=blk["avg_trim5"],
                                           mdd=blk["mdd"], total=blk["total_return"]))
                print(f"[{k}] n={blk['n']} trim5={blk['avg_trim5']} avg={blk['avg']} "
                      f"win={blk['win_rate']} pf={blk['pf']} total={blk['total_return']}% "
                      f"cagr={blk['cagr']} mdd={blk['mdd']} calmar={blk['calmar']} "
                      f"({blk['elapsed_s']}s) why={blk['by_why']}", flush=True)
                save(args.out, out)
        # 판정: 같은 대상 기준선(0.35%)과 비교
        base35 = out["results"].get(target, {}).get(None, {}).get("0.35")
        if base35:
            out["judgment"].setdefault(target, {})
            for ex in EXITS:
                if ex is None:
                    continue
                b = out["results"].get(target, {}).get(ex, {}).get("0.35")
                if b:
                    out["judgment"][target][ex] = judge(b, base35)
            save(args.out, out)

    print(f"done in {time.time() - t0:.1f}s → {args.out}", flush=True)


if __name__ == "__main__":
    main()
