"""느린 실적 전략 A(실적추세)·B(실적드리프트) — 엔진

근거: records/research/slow_earn/handoff-to-pickle.md + 정훈님이 보낸 추가 규칙 3가지.
  (원본 「느린전략-A실적추세·B-실적드리프트-사전등록-2026-12」 문서는 저장소 밖에 있어
   세부 숫자 일부는 아래 상수로 두었다 — 기본값 표시 ◆.)

공통
  - 대상: 코스피·코스닥 보통주(상장 + 2015-07 이후 상장폐지 320). 우선주는 뺀다.
    우선주 판별: 코드 끝자리가 0이 아니거나, 이름이 '우B'·'우C'로 끝나는 종목.
    ('성우'·'이오플로우' 같은 보통주 이름이 '우'로 끝나는 경우가 있어 이름만으로는 안 뺀다.)
  - 2026-09-14 이후 일봉은 쓰지 않는다. 모든 표는 end(기본 20260911)에서 잘라 쓴다.
  - 비용: 왕복 0.35% (매수·매도 각 0.175%). 매매 한 건 단위 수익 = (매도 대금 / 매수 원가 − 1).
  - 최우선 관문: 매매 한 건 단위 수익에서 상위 5%를 뺀 평균 > 0 (고르는 기간·확인 기간 둘 다).
    `top5_trimmed_mean()` / `trade_stats()` 참고.
  - 실적 값은 DART 접수일 다음 거래일부터 쓴다(미래 정보 차단). A 월말 판단은 그날 종가까지
    알 수 있었던 값만 쓰고 다음 거래일 시가에 체결한다.
  - 상장폐지 종목은 마지막 거래일 종가로 강제 청산한다.

A — 실적추세
  1) 매월 마지막 거래일에 판단 → 다음 거래일 시가 체결.
  2) 시장필터: 코스피 종가 > 200일 이동평균 (꺼지면 전부 매도·신규 매수 없음).
  3) 순위: 최근 4개 분기 합계 영업이익(TTM)의 전년 동기 대비 증가율. 높은 순.
  4) 필수 조건(실적): TTM 영업이익 > 0, 전년 TTM > 0, TTM 증가율 > 0.
     (둘 중 하나라도 ≤0이면 증가율을 만들지 않아 대상에서 빠진다 — 적자 축소 제외.)
  5) 새로 살 때만: 6개월 수익 > 0, 3개월 수익 상위 50%, 복권형 아님(최근 20일 최대 일수익률
     그날 대상 상위 10% 아님 ◆), 한 업종 최대 5종목(업종 제한 판; 상장폐지 종목은 업종 없음).
  6) 보유 종목 교체 버퍼 — 월말 보유 종목을 ①~⑥ 순서로 본다:
     ① 시장필터 꺼짐 → 전부 매도
     ② 대상 탈락(상장폐지·거래 불가 등으로 그날 대상에 없음) → 매도
     ③ 지난달 이후 새 실적 공시가 있고 필수 조건(실적) 미달 → 매도
     ④ 6개월 수익 ≤ 0 → 매도
     ⑤ 새 실적 공시가 없으면 순위 무관 유지
     ⑥ 새 공시가 있고 필수 조건을 넘으면 50등(×buffer_mult) 안이면 유지, 밖이면 매도
     * 3개월 상위 50%·복권형 빼기는 새로 살 때만 본다. 유지 종목 비중은 다시 맞추지 않는다.
  7) 칸 25개, 새로 사는 종목은 다음날 시가 평가액의 1/25씩(현금 한도 안), 같은 비중. 유지 종목은
     수량을 그대로 둔다(비중 재조정 없음).
  8) 버퍼 이웃값 {1.5, 2, 3}배 = ⑥의 등수 기준(50등 × 배수).

B — 실적드리프트
  1) 신호: 정기보고서 접수일·값만 쓴다. 그 보고서의 분기 단독 영업이익이 작년 같은 분기보다
     늘고(증가액 > 0, 흑자 유지 ◆), 매출도 늘었어야 한다.
     급증 비율 = 영업이익 증가액 / 신호일 종가 시가총액.
  2) '상위 10%' 비교 집단: 신호일까지 같은 분기에 보고서를 낸 기업만. 20개사 미만이면 신호 없음.
  3) t+1(접수일 다음 거래일) 시장 초과수익 > 0 → t+2 시가 매수.
  4) 40거래일 뒤 종가 청산. 손절 없음. 최대 20칸, 새 종목 비중은 그날 시가 평가액의 5%.
  5) 빈 칸 수는 t+2 시가 직전 기준. 후보가 빈 칸보다 많으면
     ① 급증 비율 ② t+1 초과수익 ③ 20일 거래대금 순.
     칸이 꽉 차면 새 신호는 건너뛴다(교체·대기 없음). 이미 가진 종목에 신호가 와도 건너뛴다.
  6) 건너뛴 신호의 40일 수익을 따로 모아 보고한다.
  7) B는 이미 본 기간이라 판정은 최대 '관찰'까지만.
"""
import os, json, pickle, math, bisect, time
from dataclasses import dataclass, field
from collections import Counter, defaultdict
import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SLOW_DIR = os.path.join(ROOT, "records", "research", "slow_earn")
PX_DEFAULT = os.path.join(ROOT, "records", "research", "swing_earn", "cache", "px.pkl")
FUND_DEFAULT = os.path.join(SLOW_DIR, "cache", "fund.pkl")
INDUSTRY_DEFAULT = os.path.join(SLOW_DIR, "industry.json")

END_DEFAULT = "20260911"        # 2026-09-14부터 네이버 일봉에 애프터장이 섞인다
COST_DEFAULT = 0.35             # 왕복 %

# 청산 규칙 사전등록 v1 (records/research/slow_earn/peregistration-exit-v1.md)
#   종류: None(기준선) / "ma200" / "stop15" / "trail20" — 각각 독립, 진입은 손대지 않는다.
EXIT_RULES = (None, "ma200", "stop15", "trail20")
EXIT_REASONS = {"ma200": "200일선이탈", "stop15": "손절15", "trail20": "트레일링20"}
MA200_EXIT_WINDOW = 200
STOP15_PCT = 15.0
TRAIL20_PCT = 20.0


def _norm_exit_rule(exit_rule):
    if exit_rule in (None, "", "none", "None"):
        return None
    if exit_rule not in ("ma200", "stop15", "trail20"):
        raise ValueError(f"알 수 없는 exit_rule: {exit_rule!r}")
    return exit_rule


def _ma200_exit(data):
    """종목별 종가(data.C)의 200거래일 단순이동평균. 한 번만 계산해 data에 붙여 둔다."""
    m = getattr(data, "_ma200_exit_cache", None)
    if m is None:
        m = data.C.rolling(MA200_EXIT_WINDOW, min_periods=MA200_EXIT_WINDOW).mean()
        data._ma200_exit_cache = m
    return m


# ======================================================================
# 공통 도구
# ======================================================================
def is_preferred(code, name="", delisted=False):
    """우선주인가 — handoff 규칙: 코드 끝자리가 0이 아니거나 이름이 '우'·'우B'로 끝나면.

    - 6자리 숫자 코드에만 적용한다(합성 데이터의 'B1' 같은 코드는 우선주가 아니다).
    - 현재 상장 목록은 fetch_data.py 가 이미 코드 끝자리 0만 받으므로, 이름이 '우'로 끝나는
      규칙은 상장폐지 목록(delisted=True)에서만 쓴다. 그래야 '성우'·'연우'·'이오플로우'·
      '에코글로우' 같은 보통주(코드 끝자리 0)를 잘못 빼지 않는다. 우선주 코드는 끝자리가
      5·7·9·K 등이라 코드 규칙에 이미 걸린다.
    """
    code = str(code)
    if not (len(code) == 6 and code.isdigit()):
        return False
    if not code.endswith("0"):
        return True
    nm = str(name or "").strip()
    if nm.endswith("우B") or nm.endswith("우C"):
        return True
    if delisted and len(nm) >= 3 and nm.endswith("우"):
        return True
    return False


def common_codes(codes, names, delisted=None):
    """우선주를 뺀 보통주 코드 목록 (입력 순서 유지). delisted=상장폐지 코드 집합(선택)."""
    dl = set(delisted or ())
    return [c for c in codes if not is_preferred(c, names.get(c, ""), delisted=(c in dl))]


def top5_trimmed_mean(returns):
    """수익률 목록에서 상위 5%를 뺀 평균. swing 통계와 같은 방식(반올림 5%, 최소 1건)."""
    r = pd.Series([x for x in returns if x is not None and np.isfinite(x)], dtype=float)
    if r.empty:
        return None
    k = max(1, int(round(len(r) * 0.05)))
    trimmed = r.sort_values().iloc[:-k] if len(r) > k else r.iloc[:0]
    return float(trimmed.mean()) if len(trimmed) else None


def trade_stats(returns):
    """매매 한 건 단위 성적. returns 는 이미 비용 0.35%가 반영된 %.

    최우선 관문(gate_ok): 상위 5% 뺀 평균 > 0.
    """
    r = pd.Series([x for x in returns if x is not None and np.isfinite(x)], dtype=float)
    out = dict(n=int(len(r)))
    if r.empty:
        out.update(avg=None, avg_trim5=None, median=None, win_rate=None, gate_ok=False)
        return out
    out.update(
        avg=round(float(r.mean()), 4),
        avg_trim5=None if top5_trimmed_mean(r) is None else round(top5_trimmed_mean(r), 4),
        median=round(float(r.median()), 4),
        win_rate=round(float((r > 0).mean() * 100), 1),
        best=round(float(r.max()), 2),
        worst=round(float(r.min()), 2),
        gate_ok=bool(top5_trimmed_mean(r) is not None and top5_trimmed_mean(r) > 0),
    )
    return out


def _num(x):
    if x is None:
        return None
    try:
        if pd.isna(x):
            return None
    except Exception:
        pass
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ======================================================================
# 기준 시점 실적 (DART 접수일 다음 거래일부터)
# ======================================================================
class FundLookup:
    """종목별 분기 실적을 '그 날 알 수 있었던 것만' 돌려준다.

    fund: {코드: DataFrame[year, q, rcept, op, sales, fs]}  (fundamentals.py 결과)
    dates: 거래일 달력 ('YYYYMMDD' 오름차순)

    각 보고서는 rcept(접수일) 다음 거래일(avail)부터 쓸 수 있다.
      get(code, asof)       → asof 종가까지 알 수 있는 최신 스냅샷
      last_avail(code,asof) → asof 까지 들어온 최신 공시의 avail 날짜
      events                → B 신호용 보고서 이벤트 목록 (보고서마다 하나)
    """

    def __init__(self, fund, dates):
        self.dates = list(dates)
        self.avail = {}
        self.snaps = {}
        self.events = []
        for code, df in (fund or {}).items():
            self._build(str(code), df)

    def _metrics(self, vals):
        qs = [k for k, v in vals.items() if v[0] is not None]
        if not qs:
            return dict(year=None, q=None, rcept=None, ttm_op=None, ttm_prev_op=None,
                        ttm_growth=None, last_op=None, last_sales=None, prev_y_op=None,
                        prev_y_sales=None, yoy_op_amt=None, yoy_sales=None)

        def op_at(y, q):
            v = vals.get((y, q))
            return None if v is None else v[0]

        def sales_at(y, q):
            v = vals.get((y, q))
            return None if v is None else v[1]

        ly, lq = max(qs)
        ttm_terms, prev_terms = [], []
        for k in range(4):
            q = lq - k
            y = ly
            while q <= 0:
                q += 4
                y -= 1
            ttm_terms.append(op_at(y, q))
            prev_terms.append(op_at(y - 1, q))
        ttm = None if any(x is None for x in ttm_terms) else float(sum(ttm_terms))
        ttm_prev = None if any(x is None for x in prev_terms) else float(sum(prev_terms))
        growth = None
        if ttm is not None and ttm_prev is not None and ttm > 0 and ttm_prev > 0:
            growth = ttm / ttm_prev - 1
        last_op, last_sales = op_at(ly, lq), sales_at(ly, lq)
        prev_op, prev_sales = op_at(ly - 1, lq), sales_at(ly - 1, lq)
        return dict(
            year=ly, q=lq, rcept=vals[(ly, lq)][2],
            ttm_op=ttm, ttm_prev_op=ttm_prev, ttm_growth=growth,
            last_op=last_op, last_sales=last_sales,
            prev_y_op=prev_op, prev_y_sales=prev_sales,
            yoy_op_amt=(last_op - prev_op) if (last_op is not None and prev_op is not None) else None,
            yoy_sales=((last_sales / prev_sales - 1) if (last_sales is not None and prev_sales not in (None, 0))
                       and prev_sales > 0 else None),
        )

    def _build(self, code, df):
        if df is None or len(df) == 0:
            return
        rows = []
        cols = {c.lower(): c for c in df.columns}
        for r in df.itertuples(index=False):
            vals_r = {c.lower(): v for c, v in zip(df.columns, r)}
            rec = str(vals_r.get("rcept") or "")
            if len(rec) != 8 or not rec.isdigit():
                continue
            j = bisect.bisect_right(self.dates, rec)      # rcept 다음 거래일
            if j >= len(self.dates):
                continue
            rows.append((self.dates[j], rec, int(vals_r.get("year")), int(vals_r.get("q")),
                         _num(vals_r.get("op")), _num(vals_r.get("sales"))))
        if not rows:
            return
        rows.sort(key=lambda x: (x[0], x[1], x[2], x[3]))
        vals, adates, snaps = {}, [], []
        i = 0
        while i < len(rows):
            av = rows[i][0]
            touched = []
            while i < len(rows) and rows[i][0] == av:
                _, rec, y, q, op, sales = rows[i]
                vals[(y, q)] = (op, sales, rec)
                touched.append((rec, y, q))
                i += 1
            snap = self._metrics(vals)
            snap["avail"] = av
            adates.append(av)
            snaps.append(snap)
            for rec, y, q in touched:
                cur = vals[(y, q)]
                prev = vals.get((y - 1, q))
                self.events.append(dict(
                    code=code, rcept=rec, avail=av, year=y, q=q,
                    op=cur[0], sales=cur[1],
                    prev_op=None if prev is None else prev[0],
                    prev_sales=None if prev is None else prev[1],
                ))
        if adates:
            self.avail[code] = adates
            self.snaps[code] = snaps

    def get(self, code, asof):
        a = self.avail.get(str(code))
        if not a:
            return None
        j = bisect.bisect_right(a, str(asof)) - 1
        return self.snaps[str(code)][j] if j >= 0 else None

    def last_avail(self, code, asof):
        a = self.avail.get(str(code))
        if not a:
            return None
        j = bisect.bisect_right(a, str(asof)) - 1
        return a[j] if j >= 0 else None


# ======================================================================
# 시세·데이터 묶음
# ======================================================================
@dataclass
class MarketData:
    dates: list
    O: pd.DataFrame
    H: pd.DataFrame
    L: pd.DataFrame
    C: pd.DataFrame
    V: pd.DataFrame
    idx: dict                 # {'KOSPI': Series(close, index=date), 'KOSDAQ': ...}
    shares: pd.Series
    mkt: pd.Series
    names: dict
    delisted: dict            # {코드: 상장폐지일 'YYYYMMDD'}
    fund: dict                # {코드: DataFrame}
    industry: dict = field(default_factory=dict)   # {코드: 업종 이름}
    end: str = END_DEFAULT
    _lookup: object = None
    _prep: object = None

    def __post_init__(self):
        end = str(self.end)
        self.end = end
        self.dates = sorted(str(d) for d in self.dates if str(d) <= end)
        idxs = self.dates
        want = pd.Index(idxs)
        for nm in ("O", "H", "L", "C", "V"):
            df = getattr(self, nm)
            if len(df.index) != len(want) or not df.index.equals(want):
                setattr(self, nm, df.reindex(index=idxs))
        ix = {}
        for k, v in (self.idx or {}).items():
            if isinstance(v, pd.DataFrame):
                s = v.set_index("date").c if "c" in v.columns else v.iloc[:, 0]
            else:
                s = v
            ix[k] = pd.to_numeric(pd.Series(s), errors="coerce").reindex(idxs)
        self.idx = ix
        self.mkt = pd.Series(self.mkt, dtype=object)
        self.shares = pd.to_numeric(pd.Series(self.shares), errors="coerce")
        self.names = dict(self.names or {})
        self.delisted = {str(k): str(v) for k, v in (self.delisted or {}).items()}
        self.industry = dict(self.industry or {})
        self._pos = {d: i for i, d in enumerate(self.dates)}
        self.last_bar = {}
        for c in self.C.columns:
            s = self.C[c].dropna()
            if len(s):
                self.last_bar[str(c)] = str(s.index[-1])

    @property
    def pos(self):
        return self._pos

    def lookup(self):
        if self._lookup is None:
            self._lookup = FundLookup(self.fund, self.dates)
        return self._lookup

    def valuation_close(self):
        return self.C.ffill()

    def prep(self):
        """A 계산용 미리 만든 표 (ffill 종가·일수익률·20일 거래대금)."""
        if self._prep is None:
            Cv = self.valuation_close()
            self._prep = dict(
                Cv=Cv,
                daily=Cv.pct_change(),
                value20=(self.C * self.V).rolling(20, min_periods=20).mean(),
            )
        return self._prep


def load_real(end=END_DEFAULT, px_path=PX_DEFAULT, fund_path=FUND_DEFAULT,
              industry_path=INDUSTRY_DEFAULT, codes=None, verbose=True):
    """실제 캐시(px.pkl, fund.pkl, industry.json) → MarketData. end 이후는 버린다."""
    t0 = time.time()
    px = pickle.load(open(px_path, "rb"))
    names = {str(r["code"]): str(r.get("name", "")) for r in px["list"]}
    mkt = {str(r["code"]): str(r.get("mkt", "")) for r in px["list"]}
    shares = {str(r["code"]): _num(r.get("shares")) or 0.0 for r in px["list"]}
    dl_all = {str(k) for k in (px.get("delisted") or {})}
    keep = [c for c in names if not is_preferred(c, names.get(c, ""), delisted=(c in dl_all))]
    if codes is not None:
        want = set(codes)
        keep = [c for c in keep if c in want]
    keep_set = set(keep)

    # 달력: 코스피 지수 날짜 (end 이전)
    kidx = px["idx"]["KOSPI"]
    if "date" in kidx.columns:
        cal = [str(x) for x in kidx["date"] if str(x) <= str(end)]
    else:
        cal = [str(x) for x in kidx.index if str(x) <= str(end)]
    cal = sorted(set(cal))
    cidx = {d: i for i, d in enumerate(cal)}

    # 2,800종목 × 2,900봉이라 dict-of-Series 로 DataFrame 을 만들면 메모리를 많이 쓴다.
    # numpy 배열을 미리 잡고 종목마다 바로 채운다.
    codes_ok = [c for c in keep if c in px["px"]]
    m, n = len(cal), len(codes_ok)
    arrs = {k: np.full((m, n), np.nan, dtype=np.float64) for k in ("o", "h", "l", "c", "v")}
    for j, c in enumerate(codes_ok):
        df = px["px"][c]
        ds = df["date"].values
        ii = np.fromiter((cidx.get(x, -1) for x in ds), dtype=np.int64, count=len(ds))
        ok = ii >= 0
        if not ok.any():
            continue
        sel = ii[ok]
        for k in ("o", "h", "l", "c", "v"):
            arrs[k][sel, j] = pd.to_numeric(df[k].values[ok], errors="coerce")
    idx = {}
    for k in ("KOSPI", "KOSDAQ"):
        d = px["idx"].get(k)
        if d is None:
            continue
        s = pd.Series(pd.to_numeric(d["c"], errors="coerce").values,
                      index=d["date"].astype(str).values)
        idx[k] = s[s.index <= str(end)].reindex(cal)
    delisted = {c: str(d) for c, d in (px.get("delisted") or {}).items() if c in keep_set and c in codes_ok}
    # px.pkl(약 950MB)을 먼저 놓아준다
    del px
    import gc
    gc.collect()
    O = pd.DataFrame(arrs.pop("o"), index=cal, columns=codes_ok, copy=False)
    H = pd.DataFrame(arrs.pop("h"), index=cal, columns=codes_ok, copy=False)
    L = pd.DataFrame(arrs.pop("l"), index=cal, columns=codes_ok, copy=False)
    C = pd.DataFrame(arrs.pop("c"), index=cal, columns=codes_ok, copy=False)
    V = pd.DataFrame(arrs.pop("v"), index=cal, columns=codes_ok, copy=False)
    del arrs
    keep_set = set(codes_ok)
    keep = codes_ok

    try:
        fund_all = pickle.load(open(fund_path, "rb"))
    except Exception:
        fund_all = {}
    fund = {c: df for c, df in fund_all.items() if c in keep_set}
    for c, df in fund.items():
        if "rcept" in df.columns:
            df = df[df["rcept"].astype(str) <= str(end)].copy()
            fund[c] = df

    industry = {}
    if industry_path and os.path.exists(industry_path):
        try:
            ind = json.load(open(industry_path))
            industry = {c: v.get("name") for c, v in ind.get("by_code", {}).items() if c in keep_set}
        except Exception:
            industry = {}

    data = MarketData(dates=cal, O=O, H=H, L=L, C=C, V=V, idx=idx,
                      shares=pd.Series(shares), mkt=pd.Series(mkt), names=names,
                      delisted=delisted, fund=fund, industry=industry, end=end)
    if verbose:
        print(f"load_real: {len(keep)}종목(우선주 제외), {len(cal)}거래일 "
              f"({cal[0] if cal else '-'}~{cal[-1] if cal else '-'}), 실적 {len(fund)}종목, "
              f"상장폐지 {len(delisted)}, 업종 {len(industry)}, {time.time() - t0:.1f}s", flush=True)
    return data


# ======================================================================
# A — 실적추세
# ======================================================================
def default_config_a(**kw):
    cfg = dict(
        slots=25,                  # 보유 칸
        buffer_rank=50,            # ⑥ 유지 등수 (50등 안)
        buffer_mult=1.0,           # 이웃값 {1.5,2,3}배
        ma_market=200,             # 시장필터: 코스피 200일선
        lookback_3m=60,            # 3개월 = 60거래일
        lookback_6m=120,           # 6개월 = 120거래일
        top3_pct=0.50,             # 3개월 수익 상위 50%
        lottery_window=20,         # 복권형: 최근 20일 최대 일수익률
        lottery_pct=0.10,          # 그날 대상 상위 10% (◆ 기본값)
        industry_max=5,            # 한 업종 최대 5종목
        cost=COST_DEFAULT,         # 왕복 %
        use_market_filter=True,    # 빼보기 3판용 스위치
        use_3m=True,
        use_lottery=True,
        use_industry=True,
    )
    cfg.update(kw)
    return cfg


def _month_end(dates, gi):
    """dates[gi] 가 그 달의 마지막 거래일인가."""
    if gi < 0 or gi >= len(dates):
        return False
    d = dates[gi]
    if gi == len(dates) - 1:
        return False            # 데이터 끝(기준일)은 달력상 월말이 아니면 판단하지 않는다
    return dates[gi + 1][:6] != d[:6]


def a_snapshot(data, gi, cfg, lookup=None, prep=None):
    """signal day(data.dates[gi]) 종가 기준 A 판단 표.

    열: in_universe, ret60, ret120, max20, value20, cap_eok, ttm_growth, ttm_op,
        mandatory(실적 필수), rank, ret3_ok, lottery, buy_ok, last_avail, industry
    표.attrs: filter_on
    """
    lookup = lookup or data.lookup()
    prep = prep or data.prep()
    d = data.dates[gi]
    Cv, daily, value20 = prep["Cv"], prep["daily"], prep["value20"]
    codes = list(data.C.columns)

    close = Cv.iloc[gi]
    ret60 = (Cv.iloc[gi] / Cv.iloc[gi - 60] - 1) if gi >= 60 else pd.Series(np.nan, index=codes)
    ret120 = (Cv.iloc[gi] / Cv.iloc[gi - 120] - 1) if gi >= 120 else pd.Series(np.nan, index=codes)
    win = cfg["lottery_window"]
    max20 = daily.iloc[gi - win + 1: gi + 1].max() if gi >= win else pd.Series(np.nan, index=codes)
    v20 = value20.iloc[gi] if len(value20) else pd.Series(np.nan, index=codes)
    cap = close * data.shares.reindex(codes) / 1e8      # 억원

    rows = []
    for c in codes:
        if is_preferred(c, data.names.get(c, ""), delisted=(c in data.delisted)):
            continue
        dl = data.delisted.get(c)
        in_univ = bool(close.get(c) is not None and np.isfinite(close.get(c))
                       and (dl is None or str(dl) > d))
        snap = lookup.get(c, d)
        g = snap.get("ttm_growth") if snap else None
        ttm = snap.get("ttm_op") if snap else None
        mand = bool(snap is not None and g is not None and g > 0 and ttm is not None and ttm > 0)
        rows.append(dict(code=c, in_universe=in_univ, ret60=ret60.get(c), ret120=ret120.get(c),
                         max20=max20.get(c), value20=v20.get(c), cap_eok=cap.get(c),
                         ttm_growth=(np.nan if g is None else g), ttm_op=(np.nan if ttm is None else ttm),
                         mandatory=mand, last_avail=lookup.last_avail(c, d),
                         industry=data.industry.get(c)))
    df = pd.DataFrame(rows).set_index("code") if rows else pd.DataFrame(
        columns=["in_universe", "ret60", "ret120", "max20", "value20", "cap_eok",
                 "ttm_growth", "ttm_op", "mandatory", "last_avail", "industry"])

    # 순위: 대상 종목 중 TTM 증가율이 있는 종목을 증가율 높은 순(동률은 코드 순)
    ranked = df[df["in_universe"] & df["ttm_growth"].notna()].copy()
    ranked = ranked.sort_values(["ttm_growth", "code"], ascending=[False, True])
    rank = {c: i + 1 for i, c in enumerate(ranked.index)}
    df["rank"] = pd.Series([rank.get(c) for c in df.index], index=df.index, dtype=float)

    # 3개월 수익 상위 50%
    r3 = df[df["in_universe"] & df["ret60"].notna()].sort_values(["ret60", "code"], ascending=[False, True])
    n3 = len(r3)
    cut3 = max(1, int(math.ceil(cfg["top3_pct"] * n3))) if n3 else 0
    top3 = set(r3.index[:cut3])
    df["ret3_ok"] = [bool(cfg["use_3m"] and (c in top3)) if cfg["use_3m"] else True for c in df.index]

    # 복권형: 그날 대상 상위 (lottery_pct) 의 최근 20일 최대 일수익률
    rr = df[df["in_universe"] & df["max20"].notna()].sort_values(["max20", "code"], ascending=[False, True])
    nl = len(rr)
    cutl = max(1, int(math.ceil(cfg["lottery_pct"] * nl))) if nl else 0
    lot = set(rr.index[:cutl])
    if cfg["use_lottery"]:
        df["lottery"] = [bool((c in lot) or (not np.isfinite(df.at[c, "max20"]))) for c in df.index]
    else:
        df["lottery"] = False

    df["buy_ok"] = (df["in_universe"] & df["mandatory"] & df["ret3_ok"] & (~df["lottery"])
                    & df["ret120"].notna() & (df["ret120"] > 0))

    # 시장 필터
    if not cfg["use_market_filter"]:
        filter_on = True
    else:
        k = data.idx.get("KOSPI")
        if k is None or len(k) == 0:
            filter_on = False
        else:
            ma = k.rolling(cfg["ma_market"], min_periods=cfg["ma_market"]).mean()
            v, m = k.iloc[gi], ma.iloc[gi]
            filter_on = bool(np.isfinite(v) and np.isfinite(m) and v > m)
    df.attrs["filter_on"] = filter_on
    df.attrs["date"] = d
    return df


def decide_a(snap, holdings, prev_signal_date, cfg):
    """월말 판단(순수 함수). 반환 {sells:{코드:이유}, keep:[...], buys:[...]}.

    holdings: 지금 들고 있는 종목코드 목록. prev_signal_date: 지난달 판단일(없으면 None).
    """
    sells, keep, buys = {}, [], []
    filter_on = bool(snap.attrs.get("filter_on", True))
    held = list(holdings)
    if not filter_on:
        return dict(sells={c: "시장필터" for c in held}, keep=[], buys=[],
                    filter_on=False)
    for c in held:
        if c not in snap.index or not bool(snap.at[c, "in_universe"]):
            sells[c] = "대상탈락"
            continue
        r = snap.loc[c]
        la = r["last_avail"]
        new_filing = bool(la is not None and prev_signal_date is not None
                          and str(la) > str(prev_signal_date))
        if new_filing and not bool(r["mandatory"]):
            sells[c] = "실적미달"
            continue
        if not np.isfinite(r["ret120"]) or r["ret120"] <= 0:
            sells[c] = "6개월수익"
            continue
        if new_filing:
            rk = r["rank"]
            limit = cfg["buffer_rank"] * cfg.get("buffer_mult", 1.0)
            if not np.isfinite(rk) or rk > limit:
                sells[c] = "순위이탈"
                continue
        keep.append(c)

    # 새로 살 후보
    cand = snap[snap["buy_ok"]].copy()
    cand = cand[~cand.index.isin(set(held))]
    cand = cand.sort_values(["ttm_growth", "value20", "code"], ascending=[False, False, True])
    slots = int(cfg["slots"]) - len(keep)
    ind_max = cfg["industry_max"] if cfg.get("use_industry", True) else None
    ind_count = Counter(snap.at[c, "industry"] for c in keep
                        if isinstance(snap.at[c, "industry"], str) and snap.at[c, "industry"])
    for c, r in cand.iterrows():
        if slots <= 0:
            break
        ind = r["industry"]
        if ind_max is not None and isinstance(ind, str) and ind:
            if ind_count[ind] >= ind_max:
                continue
            ind_count[ind] += 1
        buys.append(c)
        slots -= 1
    return dict(sells=sells, keep=keep, buys=buys, filter_on=True)


def run_a(data, cfg=None, start=None, end=None, verbose=True, exit_rule=None):
    """A 실적추세 백테스트(엔진). start~end(기본은 data 전체, end 는 data.end 로 자른다).

    exit_rule: None(기준선) / "ma200" / "stop15" / "trail20" — 청산 규칙 사전등록 v1의 추가 청산.
    진입 결정(decide_a)·기존 청산은 exit_rule 과 무관하게 그대로다.
    반환: dict(trades=DataFrame, equity=Series, decisions=list, open_positions=dict, stats=dict)
    """
    cfg = dict(default_config_a(), **(cfg or {}))
    exit_rule = _norm_exit_rule(exit_rule)
    end = str(end or data.end)
    end = min(end, data.end)
    dates = [d for d in data.dates if d <= end and (start is None or d >= str(start))]
    if not dates:
        return dict(trades=pd.DataFrame(), equity=pd.Series(dtype=float), decisions=[], open_positions={}, stats={})
    lookup = data.lookup()
    prep = data.prep()
    O, C, Cv = data.O, data.C, prep["Cv"]
    L = data.L
    half = cfg["cost"] / 200.0
    cash, pos, trades, decisions, curve = 1.0, {}, [], [], []
    pending_sells, pending_buys = {}, []
    prev_signal_date = None
    ma200 = _ma200_exit(data) if exit_rule == "ma200" else None
    overlay_pending = {}          # {코드: 사유} — 다음 거래일 시가 청산 예약 (①·③)
    stop_mult = 1.0 - STOP15_PCT / 100.0
    trail_mult = 1.0 - TRAIL20_PCT / 100.0

    def close_pos(code, day, px, why):
        nonlocal cash
        p = pos.pop(code)
        proceeds = p["qty"] * px * (1 - half)
        cash += proceeds
        ret = (proceeds / p["basis"] - 1) * 100
        trades.append(dict(code=code, name=data.names.get(code, code), entry=p["entry_date"],
                           exit=day, entry_px=round(p["entry_px"], 4), exit_px=round(float(px), 4),
                           qty=round(p["qty"], 4), ret=round(float(ret), 4), why=why,
                           days=int(data.pos[day] - data.pos[p["entry_date"]])))

    for d in dates:
        gi = data.pos[d]
        # 1) 시가: 어제(월말) 정한 매도 → 매수
        for code in list(pending_sells):
            if code not in pos:
                pending_sells.pop(code, None)
                continue
            px = O.at[d, code] if code in O.columns else np.nan
            if np.isfinite(px) and px > 0:
                close_pos(code, d, float(px), pending_sells.pop(code))
        # 1b) 추가 청산 예약(①·③) 시가 체결 — 기존 매도 다음, 매수 전
        for code in list(overlay_pending):
            if code not in pos:
                overlay_pending.pop(code, None)
                continue
            px = O.at[d, code] if code in O.columns else np.nan
            if np.isfinite(px) and px > 0:
                close_pos(code, d, float(px), overlay_pending.pop(code))
        # 1c) ② 손절: 시가가 손절가 이하인 전일 보유분은 시가 청산
        if exit_rule == "stop15":
            for code in list(pos):
                p = pos[code]
                if p["entry_date"] == d:
                    continue
                o = O.at[d, code] if code in O.columns else np.nan
                stop_px = p["entry_px"] * stop_mult
                if np.isfinite(o) and o > 0 and o <= stop_px:
                    close_pos(code, d, float(o), EXIT_REASONS["stop15"])
        if pending_buys:
            eq_open = cash + sum(p["qty"] * (O.at[d, c] if (c in O.columns and np.isfinite(O.at[d, c]) and O.at[d, c] > 0)
                                            else Cv.at[d, c]) for c, p in pos.items()
                                 if np.isfinite(Cv.at[d, c]))
            todo = [c for c in pending_buys if c not in pos]
            pending_buys = []
            n = len(todo)
            for k, code in enumerate(todo):
                px = O.at[d, code] if code in O.columns else np.nan
                if not (np.isfinite(px) and px > 0):
                    continue
                budget = min(eq_open / cfg["slots"], cash / max(1, n - k))
                if budget < 1e-6:
                    continue
                qty = budget / (float(px) * (1 + half))
                cash -= qty * float(px) * (1 + half)
                pos[code] = dict(qty=qty, basis=qty * float(px) * (1 + half), entry_date=d,
                                 entry_px=float(px), peak=float(px))
        # 1d) ② 손절: 장중 저가가 손절가 이하 (그날 시가 매수분 포함)
        if exit_rule == "stop15":
            for code in list(pos):
                p = pos[code]
                lo = L.at[d, code] if code in L.columns else np.nan
                o = O.at[d, code] if code in O.columns else np.nan
                stop_px = p["entry_px"] * stop_mult
                if np.isfinite(lo) and lo > 0 and np.isfinite(o) and o > 0 and lo <= stop_px:
                    px = float(o) if o < stop_px else float(stop_px)
                    close_pos(code, d, px, EXIT_REASONS["stop15"])
        # 2) 장중·종가: 상장폐지/데이터 끝 강제 청산 (마지막 거래일 종가)
        for code in list(pos):
            lb = data.last_bar.get(code)
            if lb == d and (d < end or code in data.delisted):
                px = C.at[d, code] if code in C.columns else np.nan
                if np.isfinite(px) and px > 0:
                    close_pos(code, d, float(px), "상장폐지" if code in data.delisted else "데이터끝")
        # 2b) 종가 조건 청산(①·③) → 다음 거래일 시가 예약
        if exit_rule in ("ma200", "trail20"):
            for code in list(pos):
                if code in pending_sells or code in overlay_pending:
                    continue
                c = C.at[d, code] if code in C.columns else np.nan
                if not (np.isfinite(c) and c > 0):
                    continue
                if exit_rule == "trail20":
                    p = pos[code]
                    pk = max(float(p.get("peak", p["entry_px"])), float(c))
                    p["peak"] = pk
                    if c <= pk * trail_mult:
                        overlay_pending[code] = EXIT_REASONS["trail20"]
                else:
                    ma = ma200.at[d, code] if code in ma200.columns else np.nan
                    if np.isfinite(ma) and c < ma:
                        overlay_pending[code] = EXIT_REASONS["ma200"]
        # 3) 월말 판단 (오늘 종가까지 알 수 있었던 값만)
        if _month_end(data.dates, gi):
            snap = a_snapshot(data, gi, cfg, lookup, prep)
            dec = decide_a(snap, list(pos.keys()), prev_signal_date, cfg)
            pending_sells = dict(dec["sells"])
            pending_buys = list(dec["buys"])
            decisions.append(dict(date=d, filter_on=dec["filter_on"], sells=dec["sells"],
                                  keep=list(dec["keep"]), buys=list(dec["buys"])))
            prev_signal_date = d
        # 4) 일별 평가액
        eq = cash + sum(p["qty"] * (Cv.at[d, c] if (c in Cv.columns and np.isfinite(Cv.at[d, c]))
                                     else p["entry_px"]) for c, p in pos.items())
        curve.append((d, eq))

    eqs = pd.Series(dict(curve), dtype=float)
    tr = pd.DataFrame(trades)
    out = dict(trades=tr, equity=eqs, decisions=decisions, open_positions=pos,
               stats=a_stats(tr, eqs), exit_rule=exit_rule)
    if verbose:
        print(f"[A] 거래 {len(tr)}건 · 완료 거래 평균 {out['stats'].get('trade', {}).get('avg')}% "
              f"· 상위5% 뺀 평균 {out['stats'].get('trade', {}).get('avg_trim5')}% "
              f"· 총수익 {out['stats'].get('total_return')}%")
    return out


def _curve_stats(eqs):
    if eqs is None or len(eqs) < 2:
        return dict(total_return=None, cagr=None, mdd=None, calmar=None)
    e = eqs.dropna()
    if len(e) < 2:
        return dict(total_return=None, cagr=None, mdd=None, calmar=None)
    yrs = max(len(e) / 245.0, 1e-9)
    tot = e.iloc[-1] / e.iloc[0] - 1
    cagr = (e.iloc[-1] / e.iloc[0]) ** (1 / yrs) - 1
    mdd = ((e / e.cummax()) - 1).min()
    return dict(total_return=round(float(tot) * 100, 2),
                cagr=round(float(cagr) * 100, 2) if np.isfinite(cagr) else None,
                mdd=round(float(mdd) * 100, 2),
                calmar=round(float(cagr / abs(mdd)), 2) if mdd < 0 and np.isfinite(cagr) else None)


def a_stats(trades, equity):
    rets = trades["ret"].tolist() if len(trades) else []
    return dict(trades=int(len(trades)), trade=trade_stats(rets),
                by_why=(trades["why"].value_counts().to_dict() if len(trades) else {}),
                **_curve_stats(equity))


# ======================================================================
# B — 실적드리프트
# ======================================================================
def default_config_b(**kw):
    cfg = dict(
        slots=20,
        pos_pct=0.05,             # 그날 평가액의 5%
        hold=40,                  # 40거래일 뒤 종가
        top_pct=0.10,             # 급증 비율 상위 10%
        min_pool=20,              # 같은 분기 발표 기업 20개사 미만이면 신호 없음
        value_window=20,          # 20일 거래대금
        cost=COST_DEFAULT,
        require_profit=True,      # 영업이익 흑자 유지 ◆ (적자 축소 제외)
        require_sales_grow=True,  # 매출도 늘었을 것
        min_excess=0.0,           # t+1 시장 초과수익 > 0
    )
    cfg.update(kw)
    return cfg


def build_b_signals(data, cfg, lookup=None, prep=None, end=None):
    """B 신호 목록. 미래 정보 없이 접수일·값과 t+1 종가까지로 만든다.

    반환: list of dict(code, rcept, year, q, t0, t1, entry_date, entry_idx,
                       ratio, excess, value20, op_amt, sales_grew, top_rank, pool_n)
    """
    lookup = lookup or data.lookup()
    prep = prep or data.prep()
    Cv = prep["Cv"]
    end = str(end or data.end)
    dates, pos = data.dates, data.pos
    events = [e for e in lookup.events if e["code"] in data.C.columns and e["rcept"] <= end]

    # t0·t1·t2 계산 + 급증 비율 (신호일 종가 시가총액)
    ev = []
    for e in events:
        av = e["avail"]
        if av not in pos:
            continue
        j1 = pos[av]                     # t+1 = 접수일 다음 거래일
        j0, j2 = j1 - 1, j1 + 1
        if j0 < 0 or j2 >= len(dates) or dates[j2] > end:
            continue
        code = e["code"]
        if is_preferred(code, data.names.get(code, ""), delisted=(code in data.delisted)):
            continue
        op, prev_op = e["op"], e["prev_op"]
        op_amt = (op - prev_op) if (op is not None and prev_op is not None) else None
        sh = _num(data.shares.get(code)) or 0.0
        c0 = Cv.at[dates[j0], code] if code in Cv.columns else np.nan
        cap = (float(c0) * sh) if (np.isfinite(c0) and sh > 0) else None
        ratio = (op_amt / cap) if (op_amt is not None and cap and cap > 0) else None
        if ratio is None:
            continue
        ev.append(dict(code=code, rcept=e["rcept"], year=e["year"], q=e["q"],
                       t0=dates[j0], t1=dates[j1], entry_date=dates[j2], entry_idx=j2,
                       op_amt=op_amt, ratio=ratio,
                       sales_grew=bool(e["sales"] is not None and e["prev_sales"] is not None
                                       and e["prev_sales"] > 0 and e["sales"] > e["prev_sales"])
                       if cfg.get("require_sales_grow", True) else True,
                       profit_ok=bool(op is not None and op > 0 and prev_op is not None and prev_op > 0)
                       if cfg.get("require_profit", True) else True))

    # 같은 분기·같은 접수일까지 낸 기업으로 비교 집단 → 상위 10%
    by_q = defaultdict(list)
    for e in ev:
        by_q[(e["year"], e["q"])].append(e)

    signals = []
    for key, lst in by_q.items():
        lst.sort(key=lambda x: (x["rcept"], x["code"]))
        # 접수일이 같은 날 여러 건이면 그날까지 한 집단으로 본다
        i = 0
        while i < len(lst):
            r = lst[i]["rcept"]
            while i < len(lst) and lst[i]["rcept"] == r:
                i += 1
            day_events = [x for x in lst[:i] if x["rcept"] <= r]
            # 기업별 가장 최근 보고서 하나만
            latest = {}
            for x in day_events:
                old = latest.get(x["code"])
                if old is None or x["rcept"] >= old["rcept"]:
                    latest[x["code"]] = x
            pool = list(latest.values())
            if len(pool) < cfg["min_pool"]:
                continue
            pool.sort(key=lambda x: (-x["ratio"], x["code"]))
            # 상위 10%: 순위/N <= top_pct (N=20 → 2개, N=21 → 2개)
            cut = max(1, int(len(pool) * cfg["top_pct"]))
            top = pool[:cut]
            for x in lst:
                if x["rcept"] != r:
                    continue
                if latest.get(x["code"]) is not x:
                    continue
                if not any(t is x for t in top):
                    continue
                # t+1 초과수익 (그 종목 시장 지수 대비)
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
                if not (x["sales_grew"] and x["profit_ok"]):
                    continue
                vw = cfg["value_window"]
                val = (Cv.iloc[j1 - vw + 1:j1 + 1][code] * data.V.iloc[j1 - vw + 1:j1 + 1][code]).mean() \
                    if code in data.V.columns and j1 >= vw - 1 else np.nan
                signals.append(dict(
                    code=code, name=data.names.get(code, code), rcept=x["rcept"],
                    year=x["year"], q=x["q"], t0=x["t0"], t1=x["t1"],
                    entry_date=x["entry_date"], entry_idx=x["entry_idx"],
                    ratio=float(x["ratio"]), excess=float(excess),
                    value20=float(val) if np.isfinite(val) else 0.0,
                    op_amt=float(x["op_amt"]), pool_n=len(pool), top_n=cut,
                ))
    signals.sort(key=lambda x: (x["entry_date"], -x["ratio"], x["code"]))
    return signals


def _b_skipped_return(data, sig, cfg, half, end):
    """건너뛴 신호의 40일 수익(비용 0.35% 반영)."""
    O, Cv = data.O, data.prep()["Cv"]
    code = sig["code"]
    j2 = sig["entry_idx"]
    if j2 >= len(data.dates) or code not in O.columns:
        return None
    o = O.at[data.dates[j2], code]
    if not (np.isfinite(o) and o > 0):
        return None
    je = j2 + cfg["hold"]
    if je >= len(data.dates):
        s = Cv[code].iloc[j2:].dropna()
        if s.empty:
            return None
        px = float(s.iloc[-1])
    else:
        s = Cv[code].iloc[j2 + 1: je + 1].dropna()
        px = float(s.iloc[-1]) if not s.empty else np.nan
    if not np.isfinite(px):
        return None
    return ((px * (1 - half)) / (float(o) * (1 + half)) - 1) * 100


def run_b(data, cfg=None, start=None, end=None, verbose=True, exit_rule=None):
    """B 실적드리프트 백테스트(엔진).

    exit_rule: None(기준선) / "ma200" / "stop15" / "trail20" — 청산 규칙 사전등록 v1의 추가 청산.
    신호·매수 규칙은 exit_rule 과 무관하게 그대로다.
    """
    cfg = dict(default_config_b(), **(cfg or {}))
    exit_rule = _norm_exit_rule(exit_rule)
    end = min(str(end or data.end), data.end)
    lookup = data.lookup()
    prep = data.prep()
    O, C, Cv = data.O, data.C, prep["Cv"]
    L = data.L
    half = cfg["cost"] / 200.0
    ma200 = _ma200_exit(data) if exit_rule == "ma200" else None
    overlay_pending = {}          # {코드: 사유} — 다음 거래일 시가 청산 예약 (①·③)
    stop_mult = 1.0 - STOP15_PCT / 100.0
    trail_mult = 1.0 - TRAIL20_PCT / 100.0
    signals = build_b_signals(data, cfg, lookup, prep, end)
    by_entry = defaultdict(list)
    for s in signals:
        dm = data.dates[s["entry_idx"]]
        if dm <= end and (start is None or dm >= str(start)):
            by_entry[dm].append(s)

    dates = [d for d in data.dates if d <= end and (start is None or d >= str(start))]
    cash, pos, trades, curve, skipped = [1.0], {}, [], [], []

    def close_pos(code, day, px, why):
        p = pos.pop(code)
        proceeds = p["qty"] * px * (1 - half)
        cash[0] += proceeds
        ret = (proceeds / p["basis"] - 1) * 100
        trades.append(dict(code=code, name=data.names.get(code, code), entry=p["entry_date"], exit=day,
                           entry_px=round(p["entry_px"], 4), exit_px=round(float(px), 4),
                           qty=round(p["qty"], 4), ret=round(float(ret), 4), why=why,
                           days=int(data.pos[day] - data.pos[p["entry_date"]]),
                           ratio=round(p.get("ratio", float("nan")), 8)))

    for d in dates:
        gi = data.pos[d]
        # 1a) 추가 청산 예약(①·③) 시가 체결 — 매수 전
        for code in list(overlay_pending):
            if code not in pos:
                overlay_pending.pop(code, None)
                continue
            px = O.at[d, code] if code in O.columns else np.nan
            if np.isfinite(px) and px > 0:
                close_pos(code, d, float(px), overlay_pending.pop(code))
        # 1b) ② 손절: 시가가 손절가 이하인 전일 보유분은 시가 청산
        if exit_rule == "stop15":
            for code in list(pos):
                p = pos[code]
                if p["entry_date"] == d:
                    continue
                o = O.at[d, code] if code in O.columns else np.nan
                stop_px = p["entry_px"] * stop_mult
                if np.isfinite(o) and o > 0 and o <= stop_px:
                    close_pos(code, d, float(o), EXIT_REASONS["stop15"])
        # 1) 시가: t+2 매수
        cands = by_entry.get(d, [])
        if cands:
            held = set(pos.keys())
            slots = cfg["slots"] - len(pos)
            elig, seen_today = [], set()
            for s in cands:
                if s["code"] in held:
                    skipped.append(dict(s, reason="기보유"))
                    continue
                if s["code"] in seen_today:
                    skipped.append(dict(s, reason="중복신호"))
                    continue
                px = O.at[d, s["code"]] if s["code"] in O.columns else np.nan
                if not (np.isfinite(px) and px > 0):
                    skipped.append(dict(s, reason="거래불가"))
                    continue
                seen_today.add(s["code"])
                elig.append(s)
            if slots <= 0:
                for s in elig:
                    skipped.append(dict(s, reason="만석"))
                elig = []
            elif len(elig) > slots:
                elig.sort(key=lambda x: (-x["ratio"], -x["excess"], -x["value20"], x["code"]))
                for s in elig[slots:]:
                    skipped.append(dict(s, reason="우선순위"))
                elig = elig[:slots]
            if elig:
                eq_open = cash[0] + sum(p["qty"] * (O.at[d, c] if (c in O.columns and np.isfinite(O.at[d, c]) and O.at[d, c] > 0)
                                                     else Cv.at[d, c]) for c, p in pos.items()
                                        if np.isfinite(Cv.at[d, c]))
                for s in elig:
                    code = s["code"]
                    px = float(O.at[d, code])
                    size = min(cfg["pos_pct"] * eq_open, cash[0])
                    if size < 1e-6:
                        continue
                    qty = size / (px * (1 + half))
                    cash[0] -= qty * px * (1 + half)
                    pos[code] = dict(qty=qty, basis=qty * px * (1 + half), entry_date=d,
                                     entry_px=px, entry_idx=gi, exit_due=gi + cfg["hold"],
                                     ratio=s["ratio"], excess=s["excess"], peak=px)
        # 1c) ② 손절: 장중 저가가 손절가 이하 (그날 시가 매수분 포함)
        if exit_rule == "stop15":
            for code in list(pos):
                p = pos[code]
                lo = L.at[d, code] if code in L.columns else np.nan
                o = O.at[d, code] if code in O.columns else np.nan
                stop_px = p["entry_px"] * stop_mult
                if np.isfinite(lo) and lo > 0 and np.isfinite(o) and o > 0 and lo <= stop_px:
                    px = float(o) if o < stop_px else float(stop_px)
                    close_pos(code, d, px, EXIT_REASONS["stop15"])
        # 2) 종가: 40거래일 뒤 청산 / 상장폐지 강제 청산
        for code in list(pos):
            p = pos[code]
            lb = data.last_bar.get(code)
            px = C.at[d, code] if code in C.columns else np.nan
            if lb == d and (d < end or code in data.delisted):
                if np.isfinite(px) and px > 0:
                    close_pos(code, d, float(px), "상장폐지" if code in data.delisted else "데이터끝")
                continue
            if gi >= p["exit_due"] and np.isfinite(px) and px > 0:
                close_pos(code, d, float(px), "보유종료")
        # 2b) 종가 조건 청산(①·③) → 다음 거래일 시가 예약
        if exit_rule in ("ma200", "trail20"):
            for code in list(pos):
                if code in overlay_pending:
                    continue
                c = C.at[d, code] if code in C.columns else np.nan
                if not (np.isfinite(c) and c > 0):
                    continue
                if exit_rule == "trail20":
                    p = pos[code]
                    pk = max(float(p.get("peak", p["entry_px"])), float(c))
                    p["peak"] = pk
                    if c <= pk * trail_mult:
                        overlay_pending[code] = EXIT_REASONS["trail20"]
                else:
                    ma = ma200.at[d, code] if code in ma200.columns else np.nan
                    if np.isfinite(ma) and c < ma:
                        overlay_pending[code] = EXIT_REASONS["ma200"]
        # 3) 평가액
        eq = cash[0] + sum(p["qty"] * (Cv.at[d, c] if (c in Cv.columns and np.isfinite(Cv.at[d, c]))
                                        else p["entry_px"]) for c, p in pos.items())
        curve.append((d, eq))

    # 건너뛴 신호의 40일 수익
    for s in skipped:
        s["ret40"] = _b_skipped_return(data, s, cfg, half, end)
    sk_by = defaultdict(list)
    for s in skipped:
        if s.get("ret40") is not None:
            sk_by[s["reason"]].append(s["ret40"])
    skipped_summary = {k: dict(n=len(v), avg40=round(float(np.mean(v)), 3),
                               trim5=round(top5_trimmed_mean(v), 3) if top5_trimmed_mean(v) is not None else None)
                       for k, v in sk_by.items()}
    skipped_summary["전체"] = dict(
        n=len(skipped),
        avg40=round(float(np.mean([s["ret40"] for s in skipped if s.get("ret40") is not None])), 3)
        if any(s.get("ret40") is not None for s in skipped) else None)

    eqs = pd.Series(dict(curve), dtype=float)
    tr = pd.DataFrame(trades)
    out = dict(trades=tr, equity=eqs, skipped=skipped, skipped_summary=skipped_summary,
               signals=signals, open_positions=pos, stats=b_stats(tr, eqs, skipped_summary),
               exit_rule=exit_rule)
    if verbose:
        print(f"[B] 신호 {len(signals)} · 거래 {len(tr)}건 · 평균 {out['stats'].get('trade', {}).get('avg')}% "
              f"· 상위5% 뺀 평균 {out['stats'].get('trade', {}).get('avg_trim5')}% "
              f"· 건너뜀 {len(skipped)}")
    return out


def b_stats(trades, equity, skipped_summary=None):
    rets = trades["ret"].tolist() if len(trades) else []
    return dict(trades=int(len(trades)), trade=trade_stats(rets),
                by_why=(trades["why"].value_counts().to_dict() if len(trades) else {}),
                skipped=skipped_summary or {}, **_curve_stats(equity))


# ======================================================================
# 데이터 점검 (백테스트 없이)
# ======================================================================
def check_data(data, verbose=True):
    """캐시 상태만 확인한다(전략 실행 아님)."""
    dates = data.dates
    nl = [d for d in dates if d > "20260911"]
    info = dict(dates=len(dates), first=dates[0] if dates else None, last=dates[-1] if dates else None,
                stocks=int(len(data.C.columns)), delisted=len(data.delisted),
                has_bars_after_cutoff=bool(nl), fund_codes=len(data.fund),
                industry_codes=len(data.industry),
                end=data.end)
    if verbose:
        print(json.dumps(info, ensure_ascii=False))
    return info
