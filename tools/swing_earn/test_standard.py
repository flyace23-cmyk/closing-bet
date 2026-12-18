"""검증 표준 v2 코드 단위 확인 — python -m unittest tools/swing_earn/test_standard.py

실제 데이터(수십 년치 일봉) 없이 규칙만 확인한다. 백테스트 성적을 내는 것이 아니다.
"""
import os
import sys
import tempfile
import unittest

import json

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import standard as std                     # noqa: E402
import backtest_swing_earn as bt           # noqa: E402
import delist as dl                        # noqa: E402
import fetch_data as fd                    # noqa: E402


def frames(close, open_=None, high=None, low=None):
    """{코드: [종가...]} → C,O,H,L (+ Cv)"""
    idx = [f"2024010{i}" for i in range(1, len(next(iter(close.values()))) + 1)]
    C = pd.DataFrame(close, index=idx, dtype=float)
    O = pd.DataFrame(open_ if open_ is not None else C.values, index=idx, columns=C.columns, dtype=float)
    H = pd.DataFrame(high if high is not None else C.values * 1.01, index=idx, columns=C.columns, dtype=float)
    L = pd.DataFrame(low if low is not None else C.values * 0.99, index=idx, columns=C.columns, dtype=float)
    return C, O, H, L


def ix(C, ma=1.0):
    z = pd.DataFrame(ma, index=C.index, columns=C.columns)
    return dict(ma10=z, ma20=z, value20=pd.DataFrame(1e10, index=C.index, columns=C.columns))


CFG = dict(stop=0.05, target=0.10, trail=0.05, cost=0.50, pos=0.10, max_pos=10,
           fill="next_open", close_fill=False, no_ma20_exit=False)


class TestEntry(unittest.TestCase):
    def test_next_open_entry(self):
        """종가 신호 → 다음날 시가 매수 (다음날 시가가 매수 단가)"""
        C, O, H, L = frames({"A": [100, 100, 100, 100, 100]})
        O = pd.DataFrame({"A": [100, 100, 105, 100, 100]}, index=C.index)
        H = pd.DataFrame({"A": [101, 101, 110, 101, 101]}, index=C.index)
        L = pd.DataFrame({"A": [99, 99, 104, 100, 100]}, index=C.index)
        Cv = C.copy()
        sig = pd.DataFrame({"A": [False, True, False, False, False]}, index=C.index)
        ent = sig.shift(1).fillna(False)          # 백테스트가 하는 것과 같은 준비
        tr, eq, pos = bt.sim(C, O, H, L, Cv, ix(C), ent, CFG, C.index[0], C.index[-1])
        self.assertEqual(len(tr), 0)              # 아직 안 팔았으니 거래 0건, 보유 1
        self.assertIn("A", pos)
        self.assertAlmostEqual(pos["A"]["entry"], 105.0)   # 3일차 시가로 샀다
        self.assertEqual(pos["A"]["date"], C.index[2])

    def test_close_fill_sensitivity(self):
        """--fill close 는 그날 종가 매수"""
        C, O, H, L = frames({"A": [100, 100, 120, 120, 120]})
        cfg = dict(CFG, fill="close")
        sig = pd.DataFrame({"A": [False, True, False, False, False]}, index=C.index)
        tr, eq, pos = bt.sim(C, O, H, L, C, ix(C), sig, cfg, C.index[0], C.index[-1])
        self.assertAlmostEqual(pos["A"]["entry"], 100.0)
        self.assertEqual(pos["A"]["date"], C.index[1])


class TestExits(unittest.TestCase):
    def test_stop_loss_intraday(self):
        """장중 -5% 닿으면 손절가로 나간다"""
        C, O, H, L = frames({"A": [100, 100, 100, 100, 100]})
        O = pd.DataFrame({"A": [100, 100, 100, 100, 100]}, index=C.index)
        L = pd.DataFrame({"A": [99, 99, 99, 90, 99]}, index=C.index)
        H = pd.DataFrame({"A": [101, 101, 101, 101, 101]}, index=C.index)
        sig = pd.DataFrame({"A": [True, False, False, False, False]}, index=C.index)
        ent = sig.shift(1).fillna(False)
        tr, eq, pos = bt.sim(C, O, H, L, C, ix(C), ent, CFG, C.index[0], C.index[-1])
        self.assertEqual(len(tr), 1)
        self.assertAlmostEqual(tr.iloc[0]["buy"], 100.0)      # 2일차 시가 매수
        self.assertAlmostEqual(tr.iloc[0]["why"], "손절")
        # 손절가 95, 시가 100 → 95 로 체결
        self.assertAlmostEqual(tr.iloc[0]["ret"],
                               round((95 * 0.9975 / (100 * 1.0025) - 1) * 100, 2), places=1)

    def test_delist_forced_exit(self):
        """상장폐지 종목은 마지막 거래일 종가로 강제 청산 (이유: 상장폐지)"""
        C, O, H, L = frames({"A": [100, 100, 100, 40, np.nan]})
        O = pd.DataFrame({"A": [100, 100, 100, 40, np.nan]}, index=C.index)
        H = pd.DataFrame({"A": [101, 101, 101, 41, np.nan]}, index=C.index)
        L = pd.DataFrame({"A": [99, 99, 99, 39, np.nan]}, index=C.index)
        Cv = C.ffill()
        sig = pd.DataFrame({"A": [True, False, False, False, False]}, index=C.index)
        ent = sig.shift(1).fillna(False)
        delist = {"A": "20240104"}
        # 손절이 먼저 걸리지 않게 stop 을 크게 (상폐만 보려고)
        cfg = dict(CFG, stop=0.90)
        tr, eq, pos = bt.sim(C, O, H, L, Cv, ix(C), ent, cfg, C.index[0], C.index[-1],
                             delist=delist, last_bar={"A": C.index[3]})
        self.assertEqual(len(tr), 1)
        self.assertEqual(tr.iloc[0]["why"], "상장폐지")
        self.assertLess(tr.iloc[0]["ret"], -50)            # 40원으로 정리


class TestJudge(unittest.TestCase):
    """표준 v2 B 수익형 판정 (standard.judge)"""
    def mk(self, avg=1.0, trim=0.5, cagr=10.0, calmar=1.0, mdd=-15.0, kc=0.5):
        return dict(avg=avg, avg_trim5=trim, cagr=cagr, calmar=calmar, mdd=mdd, kospi=dict(calmar=kc))

    def args(self, **kw):
        good = dict(ok=True)
        base = dict(sel_j=self.mk(), sel_b=self.mk(), val_j=self.mk(), val_b=self.mk(),
                    sub_core={k: good for k in "abcd"}, control_t=3.0,
                    grid=dict(G6=True, share=0.9, edge=[]),
                    sample=std.sample_ok(400, 150, 120, 40), survivor_bias=False, trials=14)
        base.update(kw)
        return base

    def test_pass(self):
        self.assertEqual(std.judge(**self.args())["label"], "통과")

    def test_drop_when_both_periods_no_edge(self):
        bad = self.mk(avg=-0.2, trim=-0.5)
        j = std.judge(**self.args(sel_j=bad, sel_b=bad, val_j=bad, val_b=bad))
        self.assertEqual(j["label"], "버림")

    def test_reference_when_one_period_only(self):
        bad = self.mk(avg=-0.2, trim=-0.5)
        j = std.judge(**self.args(sel_j=bad, sel_b=bad))
        self.assertEqual(j["label"], "참고")

    def test_conditional_one_miss(self):
        j = std.judge(**self.args(control_t=1.5))
        self.assertEqual(j["label"], "조건부 통과")

    def test_watch_two_miss(self):
        j = std.judge(**self.args(control_t=1.5, grid=dict(G6=False, share=0.5, edge=["stop"])))
        self.assertEqual(j["label"], "관찰")

    def test_watch_when_account_misses(self):
        # B4(칼마 우위) 미달 1개 → 조건부가 아니라 관찰 (조건부 통과는 칼마 우위가 필수)
        j = std.judge(**self.args(val_j=self.mk(calmar=0.3, kc=0.5)))
        self.assertEqual(j["label"], "관찰")

    def test_watch_small_sample(self):
        j = std.judge(**self.args(sample=std.sample_ok(120, 40, 60, 30)))
        self.assertEqual(j["label"], "관찰")

    def test_survivor_stricter_b1(self):
        thin = self.mk(avg=0.05)
        j = std.judge(**self.args(sel_j=thin, val_j=thin, survivor_bias=True))
        self.assertEqual(j["label"], "버림")       # +0.10%p 기준이라 0.05 는 미달

    def test_trials_over_20_need_t25(self):
        j = std.judge(**self.args(control_t=2.2, trials=25))
        self.assertFalse(j["checks"]["B3"])

    def test_grid_edge(self):
        g = std.grid_ok([dict(param="stop", step=-1, ok=True), dict(param="stop", step=0, ok=True),
                         dict(param="stop", step=1, ok=False)])
        self.assertFalse(g["G6"])
        self.assertEqual(g["edge"], ["stop"])


class TestTiming(unittest.TestCase):
    def test_stop_cash_not_used_same_open(self):
        """장중 손절로 생긴 현금은 그날 시가 매수에 못 쓴다 (시간 순서)"""
        C, O, H, L = frames({"A": [100, 100, 100], "B": [100, 100, 100]})
        L = pd.DataFrame({"A": [99, 90, 99], "B": [99, 99, 99]}, index=C.index)
        sig = pd.DataFrame({"A": [True, False, False], "B": [False, True, False]}, index=C.index)
        cfg = dict(CFG, pos=1.0, max_pos=2)
        tr, eq, pos = bt.sim(C, O, H, L, C.copy(), ix(C, 0.0), sig.shift(1).fillna(False), cfg,
                             C.index[0], C.index[-1])
        # A: 2일차 시가 매수 → 같은 날 장중 손절. B: 3일차 시가에 산다 (A 손절 현금은 3일차에 쓸 수 있음)
        self.assertEqual(len(tr), 1)
        self.assertIn("B", pos)

    def test_last_bar_only_for_early_stop(self):
        C, O, H, L = frames({"A": [100, 100, 100], "B": [100, 100, np.nan]})
        lb = bt.last_bar_map(C)
        self.assertNotIn("A", lb)                 # 끝까지 있는 종목은 강제 청산 대상 아님
        self.assertEqual(lb["B"], C.index[1])


class TestDelistList(unittest.TestCase):
    def test_filter_rules(self):
        csv = (",Symbol,Name,Market,SecuGroup,Kind,ListingDate,DelistingDate,Reason,"
               "ArrantEnforceDate,ArrantEndDate,Industry,ParValue,ListingShares,ToSymbol,ToName\n"
               "0,111111,정상상폐사,KOSPI,주권,,2010-01-01,2016-05-02,사유,2016-04-20,2016-04-29,,100,1000000,,\n"
               "1,222222,어떤스팩,KOSDAQ,주권,,2015-01-01,2018-01-02,합병,,,,\n"
               "2,333333,코넥스사,KONEX,주권,,2015-01-01,2018-01-02,사유,,,,\n"
               "3,444444,오래된사,KOSPI,주권,,1990-01-01,2010-01-02,사유,,,,\n"
               "4,555555,수익증권,KOSPI,수익증권,,2015-01-01,2018-01-02,사유,,,,\n"
               "5,666666,같은코드,KOSDAQ,주권,,2012-01-01,2017-01-01,사유,,,,\n"
               "6,666666,같은코드,KOSDAQ,주권,,2019-01-01,2021-01-01,사유,,,,\n")
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8") as f:
            f.write(csv)
            path = f.name
        got = dl.read_list(path, "2015-07-01")
        names = {r["name"]: r for r in got}
        self.assertEqual(set(names), {"정상상폐사", "같은코드"})     # 스팩·코넥스·수익증권·오래된 것 제외
        self.assertEqual(names["같은코드"]["delist_date"], "20210101")  # 같은 코드는 늦은 행
        self.assertEqual(names["정상상폐사"]["mkt"], "KOSPI")
        self.assertEqual(names["정상상폐사"]["shares"], 1000000.0)
        os.unlink(path)


class TestMergeDelisted(unittest.TestCase):
    def test_merge_adds_only_new_codes(self):
        """상폐 종목은 px/L 에 더해지고 delisted 사전이 만들어진다 (이미 있는 코드는 그대로)"""
        import pickle
        px = {"A": "bars-A"}
        L = [dict(code="A", name="현재상장", mkt="KOSPI", price=100, cap=1, shares=1)]
        pkl = dict(list=[dict(code="A", name="현재상장", mkt="KOSPI", shares=1, delist_date="20160101"),
                         dict(code="B", name="상폐사", mkt="KOSDAQ", shares=500, delist_date="20170102")],
                   px={"A": "bars-A2", "B": "bars-B"})
        path = tempfile.mktemp(suffix=".pkl")
        pickle.dump(pkl, open(path, "wb"))
        got = fd.merge_delisted(px, L, path, 3000, 1, 1, "2015-07-01")
        self.assertEqual(got, {"B": "20170102"})
        self.assertEqual(px["B"], "bars-B")
        self.assertEqual(sorted(r["code"] for r in L), ["A", "B"])
        os.unlink(path)


class TestControl(unittest.TestCase):
    def test_random_signal_same_counts(self):
        idx = [f"2024010{i}" for i in range(1, 6)]
        cols = [f"S{i}" for i in range(6)]
        C = pd.DataFrame(np.ones((5, 6)) * 100, index=idx, columns=cols)
        sig = pd.DataFrame(False, index=idx, columns=cols)
        sig.loc[idx[1], ["S0", "S1"]] = True
        sig.loc[idx[3], ["S2"]] = True
        rs = bt.random_signal(sig, C, 7)
        self.assertEqual(rs.values.sum(axis=1).tolist(), [0, 2, 0, 1, 0])


class TestSmoke(unittest.TestCase):
    """합성 데이터로 main() 전체 흐름만 확인한다 (실제 성적 아님 — 판정 배선 확인용)"""

    def test_main_runs(self):
        import pickle, io, contextlib
        dates = pd.bdate_range("2015-01-05", "2026-09-11").strftime("%Y%m%d").tolist()
        rng = np.random.default_rng(3)
        px, lst = {}, []
        for k, code in enumerate(["000001", "000002", "000003", "000004", "000005", "000006"]):
            n = len(dates)
            drift = 0.0003 + 0.0002 * k
            c = 5000 * np.exp(np.cumsum(rng.normal(drift, 0.02, n)))
            o = c * (1 + rng.normal(0, 0.003, n))
            h = np.maximum(o, c) * 1.01
            l = np.minimum(o, c) * 0.99
            v = rng.integers(1e5, 5e6, n).astype(float)
            px[code] = pd.DataFrame(dict(date=dates, o=o, h=h, l=l, c=c, v=v))
            lst.append(dict(code=code, name=code, mkt="KOSPI" if k % 2 else "KOSDAQ",
                            price=1.0, cap=1e5, shares=1e8))
        idx = {}
        for name in ["KOSPI", "KOSDAQ"]:
            ic = 2000 * np.exp(np.cumsum(rng.normal(0.0002, 0.01, len(dates))))
            idx[name] = pd.DataFrame(dict(date=dates, o=ic, h=ic * 1.01, l=ic * 0.99, c=ic,
                                          v=np.full(len(dates), 1e6)))
        tmp = tempfile.mkdtemp()
        cache = os.path.join(tmp, "px.pkl")
        pickle.dump(dict(px=px, list=lst, idx=idx, bars=len(dates),
                         delisted={"000006": "20200102"}), open(cache, "wb"))
        out_json = os.path.join(tmp, "out.json")
        argv = ["backtest", "--cache", cache, "--earn", os.path.join(tmp, "none.pkl"),
                "--no-earn", "--periods", "standard", "--control", "1", "--neighbors",
                "--no-log", "--json", out_json]
        old = sys.argv
        sys.argv = argv
        try:
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                bt.main()
        finally:
            sys.argv = old
        first = buf.getvalue().splitlines()[0]
        self.assertEqual(first, "상장폐지 종목 포함 — 생존 편향 보정됨")
        with open(out_json) as fh:
            out = json.load(fh)
        self.assertIn("judgment", out)                # 확인 기간이 돌았는지
        self.assertTrue(out["periods"])
        for p in out["periods"].values():
            if "runs" in p:
                self.assertGreater(len(p["runs"]), 0)
                break
        self.assertIn(out["judgment"]["label"], std.LABELS)
        self.assertIsNotNone(out["judgment"]["control"]["t"])
        self.assertEqual(len(out["neighbors"]["rows"]), 3 * len(__import__("v2eval").GRID))


if __name__ == "__main__":
    unittest.main(verbosity=2)
