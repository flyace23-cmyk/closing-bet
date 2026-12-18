"""느린 실적 전략 A·B 엔진 — 합성 데이터 단위 확인

실행: python3 -m unittest tools/slow_earn/test_engine.py -v
(백테스트가 아니다. 작은 합성 가격·실적으로 규칙 한 줄씩만 확인한다.)
"""
import os, sys, math, unittest
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import engine as E  # noqa: E402


# ----------------------------------------------------------------------
# 합성 데이터 도구
# ----------------------------------------------------------------------
def bdays(start, end):
    return [d.strftime("%Y%m%d") for d in pd.bdate_range(start, end)]


def drift_series(dates, p0=10000.0, r=0.0, jumps=None):
    """일간 r씩 복리. jumps: {날짜: 그날부터 배수}."""
    out, p = [], p0
    jumps = jumps or {}
    for i, d in enumerate(dates):
        if i > 0:
            p *= (1 + r)
        mult = 1.0
        for jd, m in jumps.items():
            if d >= jd:
                mult *= m
        out.append(p * mult)
    return np.array(out, dtype=float)


def mk_data(dates, closes, kospi=None, fund=None, shares=None, names=None, mkt=None,
            delisted=None, industry=None, opens=None, vols=None, end=None):
    codes = list(closes)
    C = pd.DataFrame({c: np.asarray(closes[c], dtype=float) for c in codes}, index=dates)
    O = pd.DataFrame({c: (np.asarray(opens[c], dtype=float) if opens and c in opens
                          else C[c].values * 0.99) for c in codes}, index=dates)
    H = pd.DataFrame(np.maximum(O.values, C.values), index=dates, columns=codes)
    L = pd.DataFrame(np.minimum(O.values, C.values), index=dates, columns=codes)
    V = pd.DataFrame({c: (np.asarray(vols[c], dtype=float) if vols and c in vols
                          else np.full(len(dates), 1e6)) for c in codes}, index=dates)
    if kospi is None:
        kospi = np.full(len(dates), 1000.0)
    idx = dict(KOSPI=pd.Series(np.asarray(kospi, dtype=float), index=dates),
               KOSDAQ=pd.Series(np.asarray(kospi, dtype=float), index=dates))
    nm = {c: c for c in codes}
    nm.update(names or {})
    mk = {c: "KOSPI" for c in codes}
    mk.update(mkt or {})
    sh = {c: 1e8 for c in codes}
    sh.update(shares or {})
    return E.MarketData(dates=list(dates), O=O, H=H, L=L, C=C, V=V, idx=idx,
                        shares=pd.Series(sh), mkt=pd.Series(mk), names=nm,
                        delisted=delisted or {}, fund=fund or {}, industry=industry or {},
                        end=str(end or dates[-1]))


def std_rcept(y, q):
    return {1: f"{y}0515", 2: f"{y}0814", 3: f"{y}1114", 4: f"{y + 1}0316"}[q]


def std_fund(op_prev, op_cur, q3=None, sales=1000.0):
    """2018Q1~2020Q2 분기 실적. 2018Q3~2019Q2 = op_prev, 2019Q3~2020Q2 = op_cur.
    q3 is not None 이면 2020Q3 (rcept 2020-11-10) 행을 더한다."""
    rows = []
    for y in (2018, 2019, 2020):
        for q in (1, 2, 3, 4):
            if (y, q) < (2018, 1) or (y, q) > (2020, 2):
                continue
            op = op_prev if (2018, 3) <= (y, q) <= (2019, 2) else op_cur
            rows.append(dict(year=y, q=q, rcept=std_rcept(y, q), op=op, sales=sales, fs="CFS"))
    if q3 is not None:
        rows.append(dict(year=2020, q=3, rcept="20201110", op=q3, sales=sales, fs="CFS"))
    return pd.DataFrame(rows)


# ----------------------------------------------------------------------
# 1. 우선주 제외
# ----------------------------------------------------------------------
class TestPreferred(unittest.TestCase):
    def test_is_preferred(self):
        self.assertTrue(E.is_preferred("005935", "삼성전자우"))
        self.assertTrue(E.is_preferred("123450", "테스트우B"))
        self.assertTrue(E.is_preferred("123450", "테스트우C"))
        # 상장폐지 목록에서는 이름이 '우'로 끝나면 우선주로 본다 (handoff 규칙)
        self.assertTrue(E.is_preferred("000880", "테스트우", delisted=True))
        self.assertFalse(E.is_preferred("005930", "삼성전자"))
        self.assertFalse(E.is_preferred("458650", "성우"))          # 이름만 '우'로 끝나는 보통주
        self.assertFalse(E.is_preferred("294090", "이오플로우"))

    def test_common_codes_and_load_filter(self):
        codes = ["005930", "005935", "458650", "123450", "000880"]
        names = {"005930": "삼성전자", "005935": "삼성전자우", "458650": "성우",
                 "123450": "테스트우B", "000880": "테스트우"}
        self.assertEqual(E.common_codes(codes, names, delisted={"000880"}),
                         ["005930", "458650"])

    def test_preferred_held_or_signalled_is_never_used(self):
        dates = bdays("2021-01-04", "2021-04-30")
        px = drift_series(dates, 10000, 0.001)
        # 우선주 코드(끝자리 5)를 data 에 일부러 넣어도 A/B 대상·신호에서 빠져야 한다
        fund = {}
        for c in ("111110", "111115"):
            rows = []
            for y in (2019, 2020):
                for q in (1, 2, 3, 4):
                    if (y, q) > (2020, 3):
                        continue
                    rows.append(dict(year=y, q=q, rcept=std_rcept(y, q),
                                     op=(100 if y == 2019 else 200), sales=1000, fs="CFS"))
            fund[c] = pd.DataFrame(rows)
        d = mk_data(dates, {"111110": px, "111115": px}, fund=fund,
                    names={"111110": "보통주", "111115": "보통주우"})
        prep = d.prep()
        gi = d.pos["20210401"]
        snap = E.a_snapshot(d, gi, E.default_config_a())
        self.assertIn("111110", snap.index)
        self.assertNotIn("111115", snap.index)
        sigs = E.build_b_signals(d, E.default_config_b(min_pool=1, top_pct=1.0))
        self.assertTrue(all(s["code"] != "111115" for s in sigs))


# ----------------------------------------------------------------------
# 2. 최우선 관문 (상위 5% 뺀 평균)
# ----------------------------------------------------------------------
class TestGate(unittest.TestCase):
    def test_trimmed_mean_and_gate(self):
        self.assertAlmostEqual(E.top5_trimmed_mean([1, 2, 3, 4, 100]), 2.5)
        st = E.trade_stats([1, 2, 3, 4, 100])
        self.assertTrue(st["gate_ok"])
        # 대박 한 건이 평균을 양수로 만들어도 상위 5%를 빼면 마이너스 → 버림
        st2 = E.trade_stats([-3, -2, -3, -2, 50])
        self.assertGreater(st2["avg"], 0)
        self.assertLess(st2["avg_trim5"], 0)
        self.assertFalse(st2["gate_ok"])
        # 20건이면 상위 5% = 1건 제거
        r = [-1] * 19 + [100]
        self.assertAlmostEqual(E.top5_trimmed_mean(r), -1.0)


# ----------------------------------------------------------------------
# 3. A 교체 버퍼 ①~⑥ (순수 판단 함수)
# ----------------------------------------------------------------------
def mk_snap(rows, filter_on=True):
    defaults = dict(in_universe=True, ret60=0.1, ret120=0.1, max20=0.01, value20=1e9,
                    cap_eok=1000.0, ttm_growth=0.2, ttm_op=100.0, mandatory=True,
                    last_avail="20201030", industry="업종1", rank=1.0, ret3_ok=True,
                    lottery=False, buy_ok=True)
    recs = []
    for c, r in rows.items():
        x = dict(defaults); x.update(r); x["code"] = c
        recs.append(x)
    df = pd.DataFrame(recs).set_index("code")
    df.attrs["filter_on"] = filter_on
    return df


class TestABufferRules(unittest.TestCase):
    def setUp(self):
        self.cfg = E.default_config_a(buffer_rank=2, slots=3, industry_max=5)
        self.prev = "20201030"

    def test_01_market_filter_off_sells_all(self):
        snap = mk_snap({"H1": {}, "H2": {}}, filter_on=False)
        dec = E.decide_a(snap, ["H1", "H2"], self.prev, self.cfg)
        self.assertEqual(dec["sells"], {"H1": "시장필터", "H2": "시장필터"})
        self.assertEqual(dec["keep"], [])
        self.assertEqual(dec["buys"], [])

    def test_02_target_drop_sells(self):
        snap = mk_snap({"H1": {}, "H2": {"in_universe": False}})
        dec = E.decide_a(snap, ["H1", "H2", "GHOST"], self.prev, self.cfg)
        self.assertEqual(dec["sells"].get("H2"), "대상탈락")
        self.assertEqual(dec["sells"].get("GHOST"), "대상탈락")
        self.assertIn("H1", dec["keep"])

    def test_03_new_filing_fails_mandatory_sells(self):
        snap = mk_snap({"H1": {"last_avail": "20201110", "mandatory": False,
                               "ttm_growth": -0.1, "ret120": 0.3}})
        dec = E.decide_a(snap, ["H1"], self.prev, self.cfg)
        self.assertEqual(dec["sells"].get("H1"), "실적미달")

    def test_04_six_month_return_le_zero_sells(self):
        # 새 공시가 없어도 ④는 ⑤보다 먼저 적용된다
        snap = mk_snap({"H1": {"last_avail": "20200814", "ret120": 0.0},
                        "H2": {"last_avail": "20200814", "ret120": -0.05}})
        dec = E.decide_a(snap, ["H1", "H2"], self.prev, self.cfg)
        self.assertEqual(dec["sells"].get("H1"), "6개월수익")
        self.assertEqual(dec["sells"].get("H2"), "6개월수익")

    def test_05_no_new_filing_keeps_regardless_of_rank(self):
        snap = mk_snap({"H1": {"last_avail": "20200814", "rank": 999.0,
                               "ret3_ok": False, "lottery": True}})
        dec = E.decide_a(snap, ["H1"], self.prev, self.cfg)
        self.assertEqual(dec["keep"], ["H1"])
        self.assertEqual(dec["sells"], {})

    def test_06_new_filing_pass_keeps_within_buffer_rank(self):
        base = {"last_avail": "20201110", "mandatory": True}
        snap = mk_snap({"KEEP": dict(base, rank=2.0),
                        "SELL": dict(base, rank=3.0),
                        "KEEPTIE": dict(base, rank=2.0)})
        cfg = dict(self.cfg, buffer_mult=1.0)
        dec = E.decide_a(snap, ["KEEP", "SELL", "KEEPTIE"], self.prev, cfg)
        self.assertIn("KEEP", dec["keep"])
        self.assertIn("KEEPTIE", dec["keep"])
        self.assertEqual(dec["sells"].get("SELL"), "순위이탈")

    def test_06b_buffer_neighbor_multipliers(self):
        snap = mk_snap({"H1": {"last_avail": "20201110", "rank": 3.0}})
        for mult, keep_expected in ((1.0, False), (1.5, True), (2.0, True), (3.0, True)):
            cfg = dict(self.cfg, buffer_mult=mult)
            dec = E.decide_a(snap, ["H1"], self.prev, cfg)
            self.assertEqual("H1" in dec["keep"], keep_expected, f"mult={mult}")

    def test_buy_only_filters_not_applied_to_holdings(self):
        # 3개월 상위 50% 밖·복권형이어도 보유 종목은 유지(⑤/⑥)
        snap = mk_snap({"H1": {"last_avail": "20200814", "ret3_ok": False, "lottery": True},
                        "C1": {"ret3_ok": False, "buy_ok": False},
                        "C2": {"ret3_ok": True, "buy_ok": True, "ttm_growth": 0.3}})
        dec = E.decide_a(snap, ["H1"], self.prev, self.cfg)
        self.assertIn("H1", dec["keep"])
        self.assertEqual(dec["buys"], ["C2"])

    def test_slots_and_industry_cap_for_new_buys(self):
        rows = {f"C{i}": {"ttm_growth": 1.0 - i * 0.01, "industry": "업종A"} for i in range(1, 8)}
        rows["H1"] = {"last_avail": "20200814", "industry": "업종A"}
        snap = mk_snap(rows)
        cfg = dict(self.cfg, slots=6, industry_max=5)
        dec = E.decide_a(snap, ["H1"], self.prev, cfg)
        # 보유 1 + 신규 5 = 업종A 6? 한 업종 최대 5 → 신규 4개까지만
        self.assertEqual(len(dec["keep"]), 1)
        self.assertEqual(len(dec["buys"]), 4)
        self.assertEqual(dec["buys"], ["C1", "C2", "C3", "C4"])

    def test_ranking_order_and_exclusion_of_held(self):
        snap = mk_snap({"H1": {"last_avail": "20200814", "ttm_growth": 0.5},
                        "C1": {"ttm_growth": 0.9}, "C2": {"ttm_growth": 1.2},
                        "C3": {"ttm_growth": 0.1}})
        dec = E.decide_a(snap, ["H1"], self.prev, dict(self.cfg, slots=3))
        self.assertEqual(dec["buys"], ["C2", "C1"])   # H1 은 보유 중이라 다시 안 산다


# ----------------------------------------------------------------------
# 4. A 전체 실행 (다음날 시가 체결, 비중 유지, 상폐 청산, 미래 정보)
# ----------------------------------------------------------------------
def a_fixture():
    dates = bdays("2020-01-02", "2021-03-31")
    # A1~A3 은 꾸준히 상승, A4~A6 은 11/2 부터 1.5배 상승, A7 은 스파이크(복권형)
    closes = {
        "A1": drift_series(dates, 10000, 0.004),
        "A2": drift_series(dates, 10000, 0.003),
        "A3": drift_series(dates, 10000, 0.002),
        "A4": drift_series(dates, 10000, 0.0015, jumps={"20201102": 1.5}),
        "A5": drift_series(dates, 10000, 0.0010, jumps={"20201102": 1.5}),
        "A6": drift_series(dates, 10000, 0.0005, jumps={"20201102": 1.5}),
        "A7": drift_series(dates, 10000, 0.0001, jumps={"20201020": 1.5, "20201120": 1.5}),
    }
    fund = {
        "A1": std_fund(100, 200, q3=-600),     # 11월 새 공시 후 TTM 0 → 필수 미달 ③
        "A2": std_fund(100, 170, q3=7),        # 새 공시 통과, 순위 5위 → ⑥ 순위이탈
        "A3": std_fund(100, 150),              # 새 공시 없음 → ⑤ 순위 무관 유지
        "A4": std_fund(100, 140, q3=416),      # 11월 새 공시 growth 0.9 → 신규 매수 1순위
        "A5": std_fund(100, 130, q3=384),      # growth 0.8 → 신규 매수 2순위
        "A6": std_fund(100, 120, q3=354),      # growth 0.7
        "A7": std_fund(100, 50),               # growth -0.5
    }
    kospi = drift_series(dates, 1000, 0.0005)
    industry = {c: "업종A" for c in closes}
    d = mk_data(dates, closes, kospi=kospi, fund=fund, industry=industry)
    return d


class TestARun(unittest.TestCase):
    def test_buffer_run_integration(self):
        d = a_fixture()
        cfg = E.default_config_a(slots=3, buffer_rank=2, cost=0.35)
        res = E.run_a(d, cfg, start="20201001", verbose=False)
        decs = {x["date"]: x for x in res["decisions"]}
        self.assertEqual(decs["20201030"]["buys"], ["A1", "A2", "A3"])
        self.assertEqual(decs["20201030"]["filter_on"], True)
        self.assertEqual(decs["20201130"]["sells"], {"A1": "실적미달", "A2": "순위이탈"})
        self.assertEqual(decs["20201130"]["keep"], ["A3"])
        self.assertEqual(decs["20201130"]["buys"], ["A4", "A5"])
        tr = res["trades"].set_index("code")
        op = res["open_positions"]
        # 체결은 다음 거래일 시가 (10/30 판단 → 11/2 시가)
        self.assertEqual(tr.loc["A1", "entry"], "20201102")
        self.assertAlmostEqual(tr.loc["A1", "entry_px"], round(d.O.at["20201102", "A1"], 4), places=4)
        self.assertEqual(tr.loc["A1", "why"], "실적미달")
        self.assertEqual(tr.loc["A2", "why"], "순위이탈")
        # 11/30 판단 → 12/1 시가에 A4·A5 매수 (기간 끝까지 보유 중)
        self.assertEqual(op["A4"]["entry_date"], "20201201")
        self.assertEqual(op["A5"]["entry_date"], "20201201")
        self.assertAlmostEqual(op["A4"]["entry_px"], round(d.O.at["20201201", "A4"], 4), places=4)
        # 유지 종목 A3: 11/2 매수 수량 그대로 (비중 재조정 없음), 끝까지 보유
        self.assertIn("A3", op)
        self.assertEqual(op["A3"]["entry_date"], "20201102")
        # A3 수량 = 매수 당시 예산(1.0/3) / (시가*(1+0.175%))
        half = 0.35 / 200
        expect_qty = (1.0 / 3) / (d.O.at["20201102", "A3"] * (1 + half))
        self.assertAlmostEqual(op["A3"]["qty"], expect_qty, places=10)
        # 스냅샷 계산 확인: 10/30 순위 A1>A2>A3>A4>A5>A6>A7, 3개월 상위 4개는 A1~A4,
        # 복권형(최근 20일 최대 일수익률 상위 10%)은 A7
        s0 = E.a_snapshot(d, d.pos["20201030"], cfg)
        self.assertEqual(list(s0.sort_values("rank").index[:4]), ["A1", "A2", "A3", "A4"])
        exp3 = set(s0.sort_values(["ret60", "code"], ascending=[False, True]).index[:4])
        self.assertEqual(set(s0[s0["ret3_ok"]].index), exp3)
        self.assertEqual(set(s0[s0["lottery"]].index), {"A7"})
        # 11/30 순위: A4(0.9)>A5(0.8)>A6(0.7)>A3(0.5)>A2(0.1)>A7(-0.5), A1 은 필수 미달
        s1 = E.a_snapshot(d, d.pos["20201130"], cfg)
        self.assertEqual(list(s1.dropna(subset=["rank"]).sort_values("rank").index[:6]),
                         ["A4", "A5", "A6", "A3", "A2", "A7"])
        self.assertFalse(bool(s1.at["A1", "mandatory"]))

    def test_delisted_forced_close_at_last_bar_close(self):
        dates = bdays("2020-01-02", "2021-03-31")
        d1 = drift_series(dates, 10000, 0.005)
        d2 = drift_series(dates, 10000, 0.001)
        # D1 은 2020-12-15 이후 봉이 없다 (상장폐지)
        cut = dates.index("20201215")
        d1 = d1.copy(); d1[cut + 1:] = np.nan
        # 복권형(최대 일수익률 상위)을 가져갈 종목 하나 (후보가 아님)
        d3 = drift_series(dates, 10000, 0.0001, jumps={"20201020": 1.5, "20201120": 1.5})
        closes = {"D1": d1, "D2": d2, "D3": d3}
        fund = {"D1": std_fund(100, 300), "D2": std_fund(100, 120), "D3": std_fund(100, 50)}
        kospi = drift_series(dates, 1000, 0.0005)
        d = mk_data(dates, closes, kospi=kospi, fund=fund,
                    delisted={"D1": "20201215"},
                    industry={"D1": "X", "D2": "X", "D3": "X"})
        cfg = E.default_config_a(slots=1, buffer_rank=50)
        res = E.run_a(d, cfg, start="20201001", verbose=False)
        tr = res["trades"].set_index("code")
        self.assertIn("D1", tr.index)
        self.assertEqual(tr.loc["D1", "exit"], "20201215")
        self.assertEqual(tr.loc["D1", "why"], "상장폐지")
        self.assertAlmostEqual(tr.loc["D1", "exit_px"], round(d.C.at["20201215", "D1"], 4), places=4)

    def test_lookahead_filing_on_month_end_not_used_until_next_day(self):
        dates = bdays("2020-01-02", "2021-03-31")
        closes = {"L1": drift_series(dates, 10000, 0.005), "L2": drift_series(dates, 10000, 0.001),
                  "L3": drift_series(dates, 10000, 0.0001, jumps={"20201020": 1.5, "20201120": 1.5})}
        # L1 은 10/30(월말 판단일)에 접수된 3분기 실적이 있어야 강한 성장이 된다
        f1 = std_fund(100, 120)
        f1 = pd.concat([f1, pd.DataFrame([dict(year=2020, q=3, rcept="20201030",
                                                op=400, sales=1000, fs="CFS")])], ignore_index=True)
        fund = {"L1": f1, "L2": std_fund(100, 150), "L3": std_fund(100, 50)}
        kospi = drift_series(dates, 1000, 0.0005)
        d = mk_data(dates, closes, kospi=kospi, fund=fund,
                    industry={"L1": "X", "L2": "X", "L3": "X"})
        # 10/30 종가에는 10/30 접수분이 아직 안 보인다: TTM 은 2020Q2 까지 값(480)만
        snap0 = E.a_snapshot(d, d.pos["20201030"], E.default_config_a())
        self.assertAlmostEqual(snap0.at["L1", "ttm_op"], 120 * 4)
        self.assertAlmostEqual(snap0.at["L1", "ttm_growth"], 0.2)
        # 다음 거래일(11/2)부터는 보인다: TTM = 120*3+400 = 760, 전년 = 100*3+120 = 420
        snap1 = E.a_snapshot(d, d.pos["20201030"] + 1, E.default_config_a())
        self.assertAlmostEqual(snap1.at["L1", "ttm_op"], 760.0)
        self.assertAlmostEqual(snap1.at["L1", "ttm_growth"], 760 / 420 - 1)
        # 11월부터 돌리면 11/30 판단이 L1 을 사고 12/1 시가에 체결한다
        cfg = E.default_config_a(slots=2, buffer_rank=50, industry_max=5)
        res = E.run_a(d, cfg, start="20201101", verbose=False)
        decs = {x["date"]: x for x in res["decisions"]}
        self.assertIn("L1", decs["20201130"]["buys"])
        self.assertEqual(res["open_positions"]["L1"]["entry_date"], "20201201")

    def test_cutoff_20260911_excludes_later_bars(self):
        dates = bdays("2026-06-01", "2026-09-30")
        closes = {"S1": drift_series(dates, 10000, 0.002), "S2": drift_series(dates, 10000, 0.001)}
        d = mk_data(dates, closes, end="20260911")
        self.assertLessEqual(d.dates[-1], "20260911")
        self.assertNotIn("20260914", d.dates)
        self.assertTrue((d.C.index <= "20260911").all())
        ra = E.run_a(d, E.default_config_a(slots=2), start="20260701", verbose=False)
        rb = E.run_b(d, E.default_config_b(slots=2, min_pool=2), start="20260701", verbose=False)
        self.assertLessEqual(max(ra["equity"].index), "20260911")
        self.assertLessEqual(max(rb["equity"].index), "20260911")


# ----------------------------------------------------------------------
# 5. B 신호·우선순위·건너뛰기·청산·미래 정보
# ----------------------------------------------------------------------
def b_fixture(extra=None):
    dates = bdays("2021-01-04", "2021-08-31")
    codes = ["B1", "B2", "B3", "B4"]
    px = {c: np.full(len(dates), 10000.0) for c in codes}
    # t+1 초과수익을 만들기 위해 t0 다음 거래일 종가를 바꾼다
    return dates, px


def b_data(dates=None, px=None, funds=None, vols=None, shares=None, delisted=None,
           kospi=None, names=None):
    codes = list(px)
    if dates is None:
        dates = bdays("2021-01-04", "2021-08-31")
    fund = {}
    for c in codes:
        rows = [
            dict(year=2019, q=1, rcept="20190515", op=100.0, sales=1000.0, fs="CFS"),
            dict(year=2020, q=1, rcept="20210201", op=100.0 + funds[c]["amt"], sales=1200.0, fs="CFS"),
        ]
        if funds[c].get("q2") is not None:
            rows += [
                dict(year=2019, q=2, rcept="20190814", op=100.0, sales=1000.0, fs="CFS"),
                dict(year=2020, q=2, rcept=funds[c].get("q2_rcept", "20210302"),
                     op=100.0 + funds[c]["q2"], sales=1200.0, fs="CFS"),
            ]
        fund[c] = pd.DataFrame(rows)
    kospi = np.full(len(dates), 1000.0) if kospi is None else kospi
    mkt = {c: "KOSPI" for c in codes}
    return mk_data(dates, px, kospi=kospi, fund=fund, vols=vols, shares=shares,
                   delisted=delisted, mkt=mkt, names=names)


class TestBSignals(unittest.TestCase):
    def test_signal_timing_and_entry_at_t2_open(self):
        dates = bdays("2021-01-04", "2021-08-31")
        px = {c: np.full(len(dates), 10000.0) for c in ["B1", "B2", "B3"]}
        # t+1 = 2021-02-02: B1 +5%, B2 +3%, B3 +1% (지수 그대로)
        i1 = dates.index("20210202")
        px["B1"][i1:] *= 1.05; px["B2"][i1:] *= 1.03; px["B3"][i1:] *= 1.01
        funds = {"B1": {"amt": 100.0}, "B2": {"amt": 80.0}, "B3": {"amt": 60.0}}
        d = b_data(dates, px, funds)
        # t+2 시가를 일부러 종가와 다르게
        d.O.loc["20210203", ["B1", "B2", "B3"]] = [11000.0, 10200.0, 9000.0]
        cfg = E.default_config_b(min_pool=3, top_pct=0.67, slots=2)
        sigs = E.build_b_signals(d, cfg)
        by = {s["code"]: s for s in sigs}
        self.assertEqual(set(by), {"B1", "B2"})       # 급증 비율 상위 2개 (int(0.67*3)=2)
        self.assertEqual(by["B1"]["entry_date"], "20210203")
        self.assertEqual(by["B1"]["t0"], "20210201")
        self.assertEqual(by["B1"]["t1"], "20210202")
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        tr = res["trades"].set_index("code")
        self.assertAlmostEqual(tr.loc["B1", "entry_px"], 11000.0, places=4)
        self.assertEqual(tr.loc["B1", "entry"], "20210203")
        # 40거래일 뒤 종가 청산
        j2 = d.pos["20210203"]
        self.assertEqual(tr.loc["B1", "exit"], dates[j2 + 40])
        self.assertEqual(tr.loc["B1", "days"], 40)

    def test_pool_min_20_companies(self):
        dates = bdays("2021-01-04", "2021-08-31")
        px = {c: np.full(len(dates), 10000.0) for c in ["B1", "B2", "B3"]}
        i1 = dates.index("20210202")
        for c in px:
            px[c][i1:] *= 1.05
        funds = {"B1": {"amt": 100.0}, "B2": {"amt": 80.0}, "B3": {"amt": 60.0}}
        d = b_data(dates, px, funds)
        self.assertEqual(E.build_b_signals(d, E.default_config_b(min_pool=20, top_pct=0.5)), [])
        self.assertTrue(E.build_b_signals(d, E.default_config_b(min_pool=3, top_pct=0.5)))

    def test_pool_only_includes_firms_published_by_that_day(self):
        dates = bdays("2021-01-04", "2021-08-31")
        px = {c: np.full(len(dates), 10000.0) for c in ["B1", "B2", "B3", "B4"]}
        i1 = dates.index("20210202")
        for c in px:
            px[c][i1:] *= 1.05
        funds = {"B1": {"amt": 100.0}, "B2": {"amt": 80.0}, "B3": {"amt": 60.0}, "B4": {"amt": 200.0}}
        # B4 는 더 늦게(2/5 금) 접수·그날 다음 거래일(2/8)에 올라야 한다
        j1_4 = dates.index("20210208")
        px["B4"][j1_4:] = px["B4"][j1_4:] * 1.05
        d = b_data(dates, px, funds)
        d.fund["B4"].loc[d.fund["B4"].year == 2020, "rcept"] = "20210205"
        cfg = E.default_config_b(min_pool=3, top_pct=0.34, slots=5)   # 3개 중 ceil(1.02)=2
        sigs = E.build_b_signals(d, cfg)
        first = [s for s in sigs if s["rcept"] == "20210201"]
        self.assertTrue(first)
        self.assertTrue(all(s["pool_n"] == 3 for s in first))
        self.assertTrue(all(s["code"] != "B4" for s in first))
        later = [s for s in sigs if s["code"] == "B4"]
        self.assertTrue(later)
        self.assertEqual(later[0]["pool_n"], 4)
        self.assertEqual(later[0]["entry_date"], "20210209")   # 2/5(금) → t1 2/8, t2 2/9

    def test_weekend_filing_maps_to_friday_and_monday(self):
        dates = bdays("2021-01-04", "2021-08-31")
        px = {c: np.full(len(dates), 10000.0) for c in ["B1", "B2", "B3"]}
        i1 = dates.index("20210209")       # 2/8(월) 다음 거래일 = 2/9(화) 가 아니라...
        # rcept 2/6(토) → t0=2/5(금), t1=2/8(월), t2=2/9(화)
        j1 = dates.index("20210208")
        for c in px:
            px[c][j1:] *= 1.05
        funds = {"B1": {"amt": 100.0}, "B2": {"amt": 80.0}, "B3": {"amt": 60.0}}
        d = b_data(dates, px, funds)
        d.fund["B1"].loc[d.fund["B1"].year == 2020, "rcept"] = "20210206"
        d.fund["B2"].loc[d.fund["B2"].year == 2020, "rcept"] = "20210206"
        d.fund["B3"].loc[d.fund["B3"].year == 2020, "rcept"] = "20210206"
        sigs = E.build_b_signals(d, E.default_config_b(min_pool=3, top_pct=0.5))
        s = sigs[0]
        self.assertEqual((s["t0"], s["t1"], s["entry_date"]), ("20210205", "20210208", "20210209"))


class TestBSignalConditions(unittest.TestCase):
    def _base(self):
        dates = bdays("2021-01-04", "2021-08-31")
        px = {c: np.full(len(dates), 10000.0) for c in ["X1", "X2", "X3"]}
        j1 = dates.index("20210202")
        px["X1"][j1:] *= 0.98      # t+1 마이너스 → 신호 아님
        px["X2"][j1:] *= 1.01
        px["X3"][j1:] *= 1.02
        funds = {"X1": {"amt": 200.0}, "X2": {"amt": 100.0}, "X3": {"amt": 50.0}}
        return b_data(dates, px, funds)

    def test_negative_t1_excess_shows_no_signal(self):
        d = self._base()
        cfg = E.default_config_b(min_pool=3, top_pct=0.67)   # top2 = X1(200), X2(100)
        sigs = E.build_b_signals(d, cfg)
        self.assertEqual({s["code"] for s in sigs}, {"X2"})

    def test_sales_must_grow(self):
        d = self._base()
        f = d.fund["X2"].copy()
        f.loc[(f.year == 2020), "sales"] = 900.0           # 전년 1000 보다 감소
        d.fund["X2"] = f
        cfg = E.default_config_b(min_pool=3, top_pct=0.67)
        sigs = E.build_b_signals(d, cfg)
        self.assertTrue(all(s["code"] != "X2" for s in sigs))

    def test_loss_reduction_is_not_a_signal(self):
        d = self._base()
        for c, prev, cur in (("X1", -200.0, 100.0), ("X2", -200.0, 100.0), ("X3", -200.0, 100.0)):
            f = d.fund[c].copy()
            f.loc[(f.year == 2019), "op"] = prev
            f.loc[(f.year == 2020), "op"] = cur
            d.fund[c] = f
        cfg = E.default_config_b(min_pool=3, top_pct=0.67)
        self.assertEqual(E.build_b_signals(d, cfg), [])


class TestBPriorityAndSkip(unittest.TestCase):
    def test_slots_counted_just_before_t2_open_includes_position_exiting_that_close(self):
        # 슬롯 1. P 가 t+2 당일 종가에 40일 만기로 청산된다고 해도, 그날 시가에는 아직 P 가 칸을 차지한다.
        dates = bdays("2021-01-04", "2021-08-31")
        codes = ["P1", "Q1", "Q2", "Q3"]
        px = {c: np.full(len(dates), 10000.0) for c in codes}
        # P1: 2020Q1 rcept 2/1 → t2 = 2/3 에 매수
        j1p = dates.index("20210202")
        px["P1"][j1p:] *= 1.05
        j2p = dates.index("20210203")
        d_exit = dates[j2p + 40]
        # Q 들: t2 가 d_exit 인 접수일 = d_exit 앞 두 거래일
        j2q = dates.index(d_exit)
        r_q = dates[j2q - 2]
        for c in ("Q1", "Q2", "Q3"):
            j1q = dates.index(dates[j2q - 1])
            px[c] = np.full(len(dates), 10000.0)
            px[c][j1q:] *= 1.05
        funds = {c: {"amt": 60.0} for c in ("Q1", "Q2", "Q3")}
        funds["P1"] = {"amt": 100.0}
        d = b_data(dates, px, funds)
        # Q 들의 2020Q1 보고서를 다른 분기(2020Q2)로 바꿔 P1 과 경쟁하지 않게 한다
        for c in ("Q1", "Q2", "Q3"):
            f = d.fund[c]
            f.loc[f.year == 2019, "q"] = 2
            f.loc[f.year == 2020, "q"] = 2
            f.loc[f.year == 2020, "rcept"] = r_q
            d.fund[c] = f
        cfg = E.default_config_b(min_pool=1, top_pct=0.5, slots=1)
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["P1", "exit"], d_exit)
        self.assertEqual(tr.loc["P1", "why"], "보유종료")
        self.assertEqual(len(res["trades"]), 1)     # Q 는 그날 시가 빈 칸 0 → 못 산다
        q_skips = [s for s in res["skipped"] if s["code"].startswith("Q")]
        self.assertTrue(q_skips)
        self.assertTrue(all(s["reason"] == "만석" for s in q_skips))
        self.assertTrue(all(s["entry_date"] == d_exit for s in q_skips))

    def _mk(self, ratios, excess, vols=None, slots=1, top_pct=0.5):
        dates = bdays("2021-01-04", "2021-08-31")
        codes = list(ratios)
        px = {c: np.full(len(dates), 10000.0) for c in codes}
        j1 = dates.index("20210202")
        for c in codes:
            px[c][j1:] *= (1 + excess[c])
        funds = {c: {"amt": ratios[c]} for c in codes}
        v = {c: np.full(len(dates), (vols or {}).get(c, 1000.0)) for c in codes}
        d = b_data(dates, px, funds, vols=v)
        cfg = E.default_config_b(min_pool=len(codes), top_pct=top_pct, slots=slots)
        return d, cfg

    def test_priority_ratio_then_t1_excess(self):
        d, cfg = self._mk({"B1": 80.0, "B2": 100.0, "B3": 100.0, "B4": 60.0},
                          {"B1": 0.05, "B2": 0.01, "B3": 0.04, "B4": 0.05}, slots=1)
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        self.assertEqual(list(res["trades"]["code"]), ["B3"])
        self.assertTrue(any(s["code"] == "B2" and s["reason"] == "우선순위" for s in res["skipped"]))

    def test_priority_third_is_20day_trading_value(self):
        d, cfg = self._mk({"B1": 100.0, "B2": 100.0, "B3": 80.0, "B4": 60.0},
                          {"B1": 0.04, "B2": 0.04, "B3": 0.05, "B4": 0.05},
                          vols={"B1": 500.0, "B2": 5000.0, "B3": 1000.0, "B4": 1000.0}, slots=1)
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        self.assertEqual(list(res["trades"]["code"]), ["B2"])
        self.assertTrue(any(s["code"] == "B1" and s["reason"] == "우선순위" for s in res["skipped"]))

    def test_full_slots_skip_and_record_40day_return(self):
        # 슬롯 1, top 2(B1·B2) → B1 만 매수, B2 는 '우선순위'로 건너뜀 → 40일 수익을 따로 기록
        d, cfg = self._mk({"B1": 100.0, "B2": 100.0, "B3": 80.0, "B4": 60.0},
                          {"B1": 0.04, "B2": 0.03, "B3": 0.05, "B4": 0.05}, slots=1, top_pct=0.5)
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        self.assertEqual(list(res["trades"]["code"]), ["B1"])
        sk = [s for s in res["skipped"] if s["code"] == "B2"]
        self.assertEqual(len(sk), 1)
        self.assertEqual(sk[0]["reason"], "우선순위")
        self.assertIsNotNone(sk[0]["ret40"])
        # 직접 계산한 40일 수익(비용 0.35% 왕복)과 같다
        j2 = d.pos["20210203"]
        half = 0.35 / 200
        exp = ((d.C.iloc[j2 + 40]["B2"] * (1 - half)) / (d.O.iloc[j2]["B2"] * (1 + half)) - 1) * 100
        self.assertAlmostEqual(sk[0]["ret40"], exp, places=6)
        self.assertIn("우선순위", res["skipped_summary"])
        # '만석'은 따로
        self.assertNotIn("만석", res["skipped_summary"])

    def test_already_held_signal_skipped_and_full_slot_skip(self):
        dates = bdays("2021-01-04", "2021-08-31")
        codes = ["B1", "B2", "B3"]
        px = {c: np.full(len(dates), 10000.0) for c in codes}
        j1 = dates.index("20210202")
        for c in codes:
            px[c][j1:] *= 1.05
        # B2 의 두 번째 보고서(2020Q2, rcept 3/2)는 보유 중(2/3 매수 → 4/2 청산 전)에 온다
        j1_2 = dates.index("20210303")      # 두 번째 보고서의 t+1 (rcept 3/2 → 다음 거래일 3/3)
        for c in codes:
            px[c][j1_2:] = px[c][j1_2:] * 1.05
        funds = {"B1": {"amt": 100.0, "q2": 150.0, "q2_rcept": "20210302"},
                 "B2": {"amt": 120.0, "q2": 200.0, "q2_rcept": "20210302"},
                 "B3": {"amt": 80.0, "q2": 100.0, "q2_rcept": "20210302"}}
        d = b_data(dates, px, funds)
        cfg = E.default_config_b(min_pool=3, top_pct=0.67, slots=1)
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        # 첫 신호(2/1)에서 B2 를 산다 (급증 비율 120 vs 100, 80 → top int(2.01)=2: B2, B1 → 슬롯1 → B2)
        self.assertEqual(list(res["trades"]["code"]), ["B2"])
        held_skips = [s for s in res["skipped"] if s["reason"] == "기보유" and s["code"] == "B2"]
        self.assertTrue(held_skips)
        full_skips = [s for s in res["skipped"] if s["reason"] == "만석"]
        self.assertTrue(full_skips)
        # 건너뛴 신호의 40일 수익이 기록되어 있다
        self.assertTrue(all(s.get("ret40") is not None for s in full_skips))
        self.assertIn("만석", res["skipped_summary"])

    def test_delisted_holding_exits_at_last_bar_close(self):
        dates = bdays("2021-01-04", "2021-08-31")
        codes = ["B1", "B2", "B3"]
        px = {c: np.full(len(dates), 10000.0) for c in codes}
        j1 = dates.index("20210202")
        for c in codes:
            px[c][j1:] *= 1.05
        # B1 은 2/19 까지만 거래
        cut = dates.index("20210219")
        px["B1"] = px["B1"].copy(); px["B1"][cut + 1:] = np.nan
        px["B1"][cut] = 12345.0
        funds = {"B1": {"amt": 120.0}, "B2": {"amt": 100.0}, "B3": {"amt": 80.0}}
        d = b_data(dates, px, funds, delisted={"B1": "20210219"})
        cfg = E.default_config_b(min_pool=3, top_pct=0.4, slots=1)
        res = E.run_b(d, cfg, start="20210201", verbose=False)
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["B1", "exit"], "20210219")
        self.assertEqual(tr.loc["B1", "why"], "상장폐지")
        self.assertAlmostEqual(tr.loc["B1", "exit_px"], 12345.0, places=4)


# ----------------------------------------------------------------------
# 6. 청산 규칙 사전등록 v1 — ① 200일선, ② -15% 손절, ③ -20% 트레일링
# ----------------------------------------------------------------------
def _scale_stock(d, code, start, factor, cols=("O", "H", "L", "C")):
    """start 이후 code의 OHLC에 factor를 곱한다(합성 충격)."""
    mask = d.C.index >= start
    for nm in cols:
        getattr(d, nm).loc[mask, code] = getattr(d, nm).loc[mask, code] * factor


class TestExitRulesA(unittest.TestCase):
    def _cfg(self):
        return E.default_config_a(slots=3, buffer_rank=2, cost=0.35)

    def test_baseline_unchanged_when_exit_rule_none(self):
        d = a_fixture()
        base = E.run_a(d, self._cfg(), start="20201001", verbose=False)
        again = E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule=None)
        self.assertTrue(base["trades"].equals(again["trades"]))
        self.assertIn("A3", base["open_positions"])
        self.assertNotIn("200일선이탈", set(base["trades"]["why"]))
        self.assertNotIn("손절15", set(base["trades"]["why"]))
        self.assertNotIn("트레일링20", set(base["trades"]["why"]))

    def test_01_ma200_close_below_exits_next_open(self):
        d = a_fixture()
        # A3 는 11/2 매수 뒤 유지된다. 12/15 종가부터 급락시켜 200일선 아래로.
        _scale_stock(d, "A3", "20201215", 0.5)
        entry = d.pos["20201102"]
        gi = d.pos["20201215"]
        ma = d.C["A3"].iloc[gi - 199: gi + 1].mean()
        self.assertLess(d.C.at["20201215", "A3"], ma)
        res = E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule="ma200")
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["A3", "why"], "200일선이탈")
        self.assertEqual(tr.loc["A3", "exit"], "20201216")          # 종가 조건 → 다음날 시가
        self.assertAlmostEqual(tr.loc["A3", "exit_px"], round(d.O.at["20201216", "A3"], 4), places=4)
        self.assertEqual(tr.loc["A3", "entry"], "20201102")

    def test_02_stop15_intraday_low_fills_at_stop_price(self):
        d = a_fixture()
        entry_px = d.O.at["20201102", "A3"]
        stop_px = entry_px * 0.85
        # 12/1 시가는 손절가 위, 저가만 손절가 아래로 찍는다.
        d.L.at["20201201", "A3"] = stop_px * 0.99
        self.assertGreater(d.O.at["20201201", "A3"], stop_px)
        res = E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule="stop15")
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["A3", "why"], "손절15")
        self.assertEqual(tr.loc["A3", "exit"], "20201201")          # 장중 즉시
        self.assertAlmostEqual(tr.loc["A3", "exit_px"], round(stop_px, 4), places=4)

    def test_02b_stop15_gap_open_below_stop_fills_at_open(self):
        d = a_fixture()
        entry_px = d.O.at["20201102", "A3"]
        stop_px = entry_px * 0.85
        gap_px = stop_px * 0.90
        d.O.at["20201201", "A3"] = gap_px
        d.L.at["20201201", "A3"] = gap_px * 0.98
        d.H.at["20201201", "A3"] = max(d.O.at["20201201", "A3"], d.C.at["20201201", "A3"])
        res = E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule="stop15")
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["A3", "why"], "손절15")
        self.assertEqual(tr.loc["A3", "exit"], "20201201")
        self.assertAlmostEqual(tr.loc["A3", "exit_px"], round(gap_px, 4), places=4)

    def test_02c_stop15_applies_on_entry_day(self):
        d = a_fixture()
        entry_px = d.O.at["20201102", "A3"]
        stop_px = entry_px * 0.85
        d.L.at["20201102", "A3"] = stop_px * 0.99        # 시가 매수 직후 장중 손절
        res = E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule="stop15")
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["A3", "why"], "손절15")
        self.assertEqual(tr.loc["A3", "exit"], "20201102")
        self.assertAlmostEqual(tr.loc["A3", "exit_px"], round(stop_px, 4), places=4)

    def test_03_trail20_from_close_peak_exits_next_open(self):
        d = a_fixture()
        gi = d.pos["20201215"]
        peak = d.C.loc[:"20201214", "A3"].max()
        # 12/15 종가가 그때까지 최고 종가의 78%로 떨어지게 한다
        factor = (peak * 0.78) / d.C.at["20201215", "A3"]
        _scale_stock(d, "A3", "20201215", factor)
        self.assertLessEqual(d.C.at["20201215", "A3"], peak * 0.80)
        res = E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule="trail20")
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["A3", "why"], "트레일링20")
        self.assertEqual(tr.loc["A3", "exit"], "20201216")
        self.assertAlmostEqual(tr.loc["A3", "exit_px"], round(d.O.at["20201216", "A3"], 4), places=4)

    def test_unknown_exit_rule_rejected(self):
        d = a_fixture()
        with self.assertRaises(ValueError):
            E.run_a(d, self._cfg(), start="20201001", verbose=False, exit_rule="bogus")


class TestExitRulesB(unittest.TestCase):
    def test_b_stop15_and_ma200_are_wired(self):
        # 200일 이력이 있도록 2020-01 부터 데이터를 만든다.
        dates = bdays("2020-01-02", "2021-08-31")
        codes = ["B1", "B2", "B3"]
        px = {c: np.full(len(dates), 10000.0) for c in codes}
        i1 = dates.index("20210202")
        px["B1"][i1:] *= 1.05
        px["B2"][i1:] *= 1.03
        px["B3"][i1:] *= 1.01
        funds = {"B1": {"amt": 100.0}, "B2": {"amt": 80.0}, "B3": {"amt": 60.0}}
        # b_data 는 dates 미지정 시 기본 날짜를 쓰므로 직접 만든다
        d_dates = dates
        fund = {}
        for c in codes:
            fund[c] = pd.DataFrame([
                dict(year=2019, q=1, rcept="20190515", op=100.0, sales=1000.0, fs="CFS"),
                dict(year=2020, q=1, rcept="20210201", op=100.0 + funds[c]["amt"], sales=1200.0, fs="CFS"),
            ])
        d = mk_data(d_dates, px, fund=fund, mkt={c: "KOSPI" for c in codes})
        d.O.loc["20210203", "B1"] = 11000.0
        cfg = E.default_config_b(min_pool=3, top_pct=0.67, slots=2)
        # 기준선: B1 은 40거래일 뒤 종가 청산
        base = E.run_b(d, cfg, start="20210201", verbose=False)
        self.assertEqual(base["trades"].set_index("code").loc["B1", "why"], "보유종료")
        # ② 손절: 진입 다음날 저가가 -15% 아래
        import copy
        d2 = copy.deepcopy(d)
        stop_px = 11000.0 * 0.85
        d2.L.at["20210204", "B1"] = stop_px * 0.99
        res = E.run_b(d2, cfg, start="20210201", verbose=False, exit_rule="stop15")
        tr = res["trades"].set_index("code")
        self.assertEqual(tr.loc["B1", "why"], "손절15")
        self.assertEqual(tr.loc["B1", "exit"], "20210204")
        self.assertAlmostEqual(tr.loc["B1", "exit_px"], round(stop_px, 4), places=4)
        # ① 200일선: 2/8 종가부터 급락시켜 다음날 시가 청산
        d3 = copy.deepcopy(d)
        _scale_stock(d3, "B1", "20210208", 0.5)
        res3 = E.run_b(d3, cfg, start="20210201", verbose=False, exit_rule="ma200")
        tr3 = res3["trades"].set_index("code")
        self.assertEqual(tr3.loc["B1", "why"], "200일선이탈")
        self.assertEqual(tr3.loc["B1", "exit"], "20210209")
        self.assertAlmostEqual(tr3.loc["B1", "exit_px"], round(d3.O.at["20210209", "B1"], 4), places=4)


if __name__ == "__main__":
    unittest.main(verbosity=2)


def test_unit_error_flag():
    """실적 오류 처리: 앞선 보고서 매출 중앙값의 300배 이상이면 그 보고서를 없음 처리, 정상 큰 증가는 남김"""
    import pandas as pd
    import fundamentals as F
    rows = []
    rc = ["20180515", "20180814", "20181114", "20190401", "20190515", "20190814", "20191114", "20200330"]
    yq = [(2018, 1), (2018, 2), (2018, 3), (2018, 4), (2019, 1), (2019, 2), (2019, 3), (2019, 4)]
    for (y, q), r in zip(yq, rc):
        s = 1e10 * (1000 if (y, q) == (2019, 3) else 1)       # 2019 3분기만 1,000배 단위 오류
        o = 1e9 * (50 if (y, q) == (2019, 2) else 1)          # 2019 2분기 영업이익 50배 급증(정상)
        for kind, v in (("sales", s), ("op", o)):
            rows.append(dict(stock_code="000010", fs_div="CFS", year=y, q=q, rcept=r, kind=kind, cur=v, cum=v))
    df, flags = F.flag_unit_errors(pd.DataFrame(rows))
    assert [(f["year"], f["q"]) for f in flags] == [(2019, 3)]
    assert df[(df.year == 2019) & (df.q == 3)].cur.isna().all()
    assert df[(df.year == 2019) & (df.q == 2)].cur.notna().all()
