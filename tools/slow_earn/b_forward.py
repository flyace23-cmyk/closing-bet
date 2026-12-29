"""느린 전략 B(실적드리프트) 전향 모의 기록 — 사전등록 「느린전략B-전향모의-사전등록초안-2026-12」(12/18 확정)

규칙을 새로 짜지 않는다: 동결 엔진 engine.run_b 를 '시작일~오늘' 로 그대로 돌리고(청산 규칙 끔),
그 결과(신호·매매·보유·계좌·건너뜀)에 꼬리표 3개와 대조군 2개를 붙여 표로 남긴다.
매일 저녁: DART 새 정기보고서 받기 → fundamentals.py → (가격 받기 → krx_patch.py) → 이 스크립트.

사용
  모의:   python tools/slow_earn/b_forward.py --start 20270104 --out-dir <dir>
  되감기: python tools/slow_earn/b_forward.py --start 20250701 --end 20260911 --out-dir <dir>
출력: signals.csv, trades.csv(끝난 매매 + 보유 중), skipped.csv, equity.csv, summary.json
"""
import argparse, json, os, sys, time
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
from tools.slow_earn import engine as E  # noqa: E402
from tools.slow_earn import b_doc as BD  # noqa: E402

PX_KRX = os.path.join(ROOT, "records", "research", "swing_earn", "cache", "px.pkl")  # fetch_data.py 가 이미 9/14 이후 정규장 교체(market_data.daily)
HOLD = 40
SEED = 20270104


def trim5(x):
    return E.top5_trimmed_mean(list(x)) if len(x) else None


def tags_for(data, prep, kospi_ma_dist, code, entry):
    """매수일 전날 종가 기준 꼬리표 3개 (기록만, 고르는 데 안 씀)."""
    gi = data.pos[entry] - 1
    C, H = data.C, data.H
    out = {}
    hi = H[code].iloc[max(0, gi - 249):gi + 1].max() if code in H.columns else np.nan
    c = C[code].iloc[gi] if code in C.columns else np.nan
    pos52 = float(c / hi) if (np.isfinite(c) and np.isfinite(hi) and hi > 0) else np.nan
    out["t1_52주위치"] = round(pos52 * 100, 1) if np.isfinite(pos52) else None
    out["t1_칸"] = (None if not np.isfinite(pos52) else "70%미만" if pos52 < 0.70 else "70~85" if pos52 < 0.85
                   else "85~95" if pos52 < 0.95 else "95%이상")
    d = prep["daily"].iloc[max(0, gi - 19):gi + 1]
    mx = d.max()
    if code in mx.index and np.isfinite(mx[code]):
        out["t2_최대상승률_백분위"] = round(float((mx.dropna() < mx[code]).mean() * 100), 1)
    else:
        out["t2_최대상승률_백분위"] = None
    k = kospi_ma_dist.iloc[gi] if gi < len(kospi_ma_dist) else np.nan
    out["t3_코스피200일선거리"] = round(float(k) * 100, 2) if np.isfinite(k) else None
    out["t3_칸"] = (None if not np.isfinite(k) else "아래" if k < 0 else "0~5%" if k < 0.05
                   else "5~15%" if k < 0.15 else "15%이상")
    return out


def controls_for(data, prep, entry, cost, rng, end_idx):
    """같은 날 같은 대상(시총 1,000억↑·20일 거래대금 10억↑, 전날 기준) 무작위 1종목 + 전 종목 같은 비중, 40거래일."""
    half = cost / 200.0
    i = data.pos[entry]
    je = i + HOLD
    if je > end_idx:
        return dict(대조_무작위=None, 대조_전종목=None, 대조_상태="진행중")
    Cv = prep["Cv"]
    c_prev = Cv.iloc[i - 1].values
    cap = c_prev * data.shares.reindex(Cv.columns).fillna(0).values
    v20 = prep["value20"].iloc[i - 1].values
    o = data.O.iloc[i].values
    cx = Cv.iloc[je].values
    ok = (np.isfinite(o) & (o > 0) & np.isfinite(cx) & np.isfinite(cap) & (cap >= 1e11)
          & np.isfinite(v20) & (v20 >= 1e9))
    idx = np.where(ok)[0]
    if len(idx) == 0:
        return dict(대조_무작위=None, 대조_전종목=None, 대조_상태="대상없음")
    rr = ((cx[idx] * (1 - half)) / (o[idx] * (1 + half)) - 1) * 100
    pick = rng.choice(len(idx))
    return dict(대조_무작위=round(float(rr[pick]), 3), 대조_무작위종목=Cv.columns[idx[pick]],
                대조_전종목=round(float(rr.mean()), 3), 대조_상태="끝남")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", default=None)
    ap.add_argument("--px", default=PX_KRX)
    ap.add_argument("--out-dir", required=True)
    a = ap.parse_args()
    os.makedirs(a.out_dir, exist_ok=True)
    t0 = time.time()
    data = E.load_real(end=a.end or "20991231", px_path=a.px, verbose=False)
    end = data.dates[-1]
    if end < a.start:
        json.dump(dict(만든때=time.strftime("%Y-%m-%d %H:%M"), 시작=a.start, 마지막날=end, 상태="시작 전"),
                  open(os.path.join(a.out_dir, "summary.json"), "w"), ensure_ascii=False, indent=1)
        print("시작 전 — 기록 없음")
        return
    # 지금 코드판(동결 엔진 그대로) → out_dir, 문서판(사전등록 조건 5개 추가) → out_dir/doc
    record(a, data, end, a.out_dir, "코드판", t0)
    with BD.doc_signals():
        record(a, data, end, os.path.join(a.out_dir, "doc"), "문서판", t0)


def record(a, data, end, out_dir, ver, t0):
    os.makedirs(out_dir, exist_ok=True)
    prep = data.prep()
    K = data.idx["KOSPI"]
    kdist = K / K.rolling(200, min_periods=200).mean() - 1
    res = {}
    for cost in (0.35, 0.50):
        res[cost] = E.run_b(data, E.default_config_b(cost=cost), start=a.start, end=end, verbose=False)
    rb = res[0.35]
    rng = np.random.default_rng(SEED)

    # 매매 (끝난 것 + 보유 중)
    rows = []
    tr = rb["trades"]
    for t in (tr.itertuples(index=False) if len(tr) else []):
        r = dict(종목=t.code, 이름=t.name, 매수일=t.entry, 매도일=t.exit, 상태="끝남", 사유=t.why,
                 수익률_035=round(float(t.ret), 3))
        rows.append(r)
    Cv = prep["Cv"]
    half = 0.35 / 200
    for code, p in rb["open_positions"].items():
        px = Cv.at[end, code]
        rows.append(dict(종목=code, 이름=data.names.get(code, code), 매수일=p["entry_date"], 매도일=None,
                         상태="보유중", 사유="", 수익률_035=round((float(px) * p["qty"] * (1 - half) / p["basis"] - 1) * 100, 3)))
    t50 = res[0.50]["trades"]
    m50 = {(x.code, x.entry): float(x.ret) for x in t50.itertuples(index=False)} if len(t50) else {}
    end_idx = data.pos[end]
    for r in rows:
        r["수익률_050"] = round(m50[(r["종목"], r["매수일"])], 3) if (r["종목"], r["매수일"]) in m50 else None
        r.update(tags_for(data, prep, kdist, r["종목"], r["매수일"]))
        r.update(controls_for(data, prep, r["매수일"], 0.35, rng, end_idx))
    trades = pd.DataFrame(rows).sort_values(["매수일", "종목"]) if rows else pd.DataFrame()
    trades.to_csv(os.path.join(out_dir, "trades.csv"), index=False, encoding="utf-8-sig")

    sig = pd.DataFrame([s for s in rb["signals"] if str(s.get("entry_date", "")) >= a.start])
    sig.to_csv(os.path.join(out_dir, "signals.csv"), index=False, encoding="utf-8-sig")
    sk = pd.DataFrame([s for s in rb["skipped"] if str(s.get("entry_date", "")) >= a.start])
    sk.to_csv(os.path.join(out_dir, "skipped.csv"), index=False, encoding="utf-8-sig")
    eq = rb["equity"]
    pd.DataFrame(dict(날짜=eq.index, 자산=eq.values)).to_csv(os.path.join(out_dir, "equity.csv"),
                                                          index=False, encoding="utf-8-sig")

    done = trades[trades.상태 == "끝남"] if len(trades) else trades
    cdone = done[done.대조_상태 == "끝남"] if len(done) else done
    mdd = float((eq / eq.cummax() - 1).min() * 100) if len(eq) else None
    summary = dict(판=ver,
        만든때=time.strftime("%Y-%m-%d %H:%M"), 시작=a.start, 마지막날=end, 가격파일=os.path.basename(a.px),
        가격_krx교체=pickle_meta(a.px), 신호=len(sig), 매매_끝남=int(len(done)),
        보유중=int((trades.상태 == "보유중").sum()) if len(trades) else 0, 건너뜀=int(len(sk)),
        평균_035=round(float(done.수익률_035.mean()), 3) if len(done) else None,
        상위5뺀_035=trim5(done.수익률_035) if len(done) else None,
        평균_050=round(float(done.수익률_050.dropna().mean()), 3) if len(done) else None,
        대조_무작위_평균=round(float(cdone.대조_무작위.mean()), 3) if len(cdone) else None,
        대조_무작위_상위5뺀=trim5(cdone.대조_무작위.dropna()) if len(cdone) else None,
        대조_전종목_평균=round(float(cdone.대조_전종목.mean()), 3) if len(cdone) else None,
        계좌_수익=round(float(eq.iloc[-1] / eq.iloc[0] - 1) * 100, 2) if len(eq) else None,
        계좌_최대낙폭=round(mdd, 2) if mdd is not None else None,
        멈춤조건_낙폭25=bool(mdd is not None and mdd < -25),
        판정가능=bool(len(done) >= 30), 걸린초=round(time.time() - t0),
    )
    json.dump(summary, open(os.path.join(out_dir, "summary.json"), "w"), ensure_ascii=False, indent=1, default=str)
    print(json.dumps(summary, ensure_ascii=False, default=str))


def pickle_meta(path):
    try:
        m = json.load(open(os.path.splitext(path)[0] + "_meta.json"))
        return dict(바꾼봉=m.get("replaced"), 못바꾼봉=m.get("not_replaced"), 만든때=m.get("built_at"))
    except Exception:
        return None


if __name__ == "__main__":
    main()
