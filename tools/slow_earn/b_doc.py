"""B 문서판 — 동결 엔진(engine.py)은 고치지 않고, 신호 목록에서 사전등록 문서의 조건 5개만 더 거른다.

근거: 「느린전략B-코드불일치-점검·매수매도세트-사전등록초안-2026-12」 3-1 (2026-12-29 고정)
  시총      발표 전날 종가 × 주식 수 ≥ 1,000억
  거래대금  매수 전날까지 20일 평균 ≥ 10억
  복권형    매수 전날까지 20거래일 하루 최대 상승률이 전 종목 상위 20%면 뺌
  급등      발표 전날까지 20일 수익률이 대상(시총·거래대금 통과 종목) 상위 10%면 뺌
  시장      매수 전날 코스피 종가가 200일선 아래면 새로 안 삼
급증 상위 10%는 엔진 그대로(발표 기업 전체)에서 뽑은 뒤 거른다.
"""
from contextlib import contextmanager
import numpy as np
from tools.slow_earn import engine as E

_ORIG = E.build_b_signals


def tables(data):
    t = getattr(data, "_b_doc_tables", None)
    if t is None:
        p = data.prep()
        Cv, live = p["Cv"], data.C.notna()
        cap = Cv.mul(data.shares.reindex(Cv.columns), axis=1) / 1e8
        mx = p["daily"].rolling(20, min_periods=20).max().where(live)
        r20 = Cv / Cv.shift(20) - 1
        univ = live & (cap >= 1000) & (p["value20"] >= 1e9)
        k = data.idx["KOSPI"]
        t = dict(cap=cap, val=p["value20"], lot=mx.rank(axis=1, pct=True),
                 run=r20.where(univ).rank(axis=1, pct=True), k=k, ma=k.rolling(200, min_periods=200).mean())
        data._b_doc_tables = t
    return t


def passes(data, s):
    t, c = tables(data), s["code"]
    j = data.pos[s["t0"]]
    pre = data.dates[j if s["t0"] < s["rcept"] else j - 1]      # 발표 전날
    d = s["t1"]                                                 # 매수 전날
    # 거래대금이 발표 전날엔 모자랐다가 매수 전날 넘은 종목은 급등 순위가 없다 → 대상 안에서의 위치로 잰다
    rk = t["run"].at[pre, c]
    if not np.isfinite(rk):
        Cv = data.prep()["Cv"]
        jp = data.pos[pre]
        r = Cv.iloc[jp] / Cv.iloc[jp - 20] - 1
        u = r[t["run"].loc[pre].notna()]
        rk = float((u <= r[c]).mean()) if np.isfinite(r[c]) and len(u) else 1.0
    return bool(t["cap"].at[pre, c] >= 1000 and t["val"].at[d, c] >= 1e9 and t["lot"].at[d, c] <= 0.8
                and rk <= 0.9 and t["k"][d] >= t["ma"][d])


def build(data, cfg, lookup=None, prep=None, end=None):
    return [s for s in _ORIG(data, cfg, lookup, prep, end) if passes(data, s)]


@contextmanager
def doc_signals():
    E.build_b_signals = build
    try:
        yield
    finally:
        E.build_b_signals = _ORIG
