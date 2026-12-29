"""중기 스윙 초안 — 실적 필터 + 눌림목 (2026-12-18 v2, 검증 표준 v2 반영)

정훈님이 제안한 규칙을 그대로 코드로 옮긴 초안이다. 실전 알림에는 아직 연결하지 않는다.
검증 기준은 사전등록 v2(`handoffs/🔧-closing-bet-pr1-수정-및-사전등록/preregistration-v2.md`)를 따른다.

규칙
  1) 종목 거르기 (매일 확인 — 장 끝난 뒤 그날 종가로 다시 계산한다)
     - 시가총액 3,000억 이상, 20일 평균 거래대금 100억 이상
     - 실적: 최근 분기 영업이익이 작년 같은 분기보다 +15% 이상 (적자→흑자는 통과, 적자 축소는 제외)
       * DART 공시 접수일 기준. 그날부터 알 수 있었던 값만 쓴다 (미래 정보 안 씀)
  2) 시장 브레이크
     - 그 종목이 속한 시장(코스피 종목→코스피, 코스닥 종목→코스닥) 지수가 20일선 위일 때만 신규 매수
  3) 진입 (종가에 신호 → **다음 거래일 시가 매수**, 종목당 자금 10% 이내)
     - 최근 10일 안에 20일 고점을 만들었거나, 1달(20거래일) 등락률이 +15% 이상이었고
     - 그 뒤 10일선~20일선 부근까지 눌렸고 (종가가 20일선 -2% ~ 10일선 +2%, 10일 고점보다 2% 이상 아래),
       5일 평균 거래량이 20일 평균의 0.8배 이하로 줄었을 때
     * 당일 종가 매수(FILL_SENS)는 민감도로만 같이 보고한다 (실제 15:10 알림 → 종가 주문 관례와 비교용)
  4) 청산
     - 손절: 매수가 -5% (장중 닿으면 그 가격, 시가가 이미 아래면 시가)
     - 20일선 아래로 종가가 내려오면 다음날 시가 매도
     - +10%에서 절반 매도, 남은 절반은 '고점(종가) -5%' 또는 10일선 이탈에서 다음날 시가 매도
     - 상장폐지 종목은 마지막 거래일(정리매매 종료) 종가로 강제 청산 — 백테스트에서 처리

비용 (검증 표준 v2)
  기본 COST 0.35% / 판정 COST_JUDGE 0.50% / 보고만 COST_REPORT 0.70%.
  판정은 0.50%에서 하고, 0.35%에서도 같은 결론이어야 한다. 0.70%는 참고로만 본다.

검증 기간 (검증 표준 v2)
  고르는 기간 2015-07-01~2022-12-31 / 확인 기간 2023-01-01~2026-09-11 (END_DEFAULT).
  하위 4구간(SUBPERIODS) 2015~19 · 2020~22 · 2023~24 · 2025~26 각각의 성적도 따로 내고,
  4구간 중 3개 이상에서 판정 기준을 넘어야 한다.
  2026-09-14부터 네이버 일봉에 애프터장이 섞이므로 2026-09-11에서 끊는다.

생존 편향
  - `tools/swing_earn/delist.py` 가 KRX 상장폐지 목록(FinanceData 캐시 CSV)을 받아
    2015-07 이후 상장폐지 종목의 시세까지 유니버스에 넣는다 (네이버 일봉에 상폐 종목도 남아 있음).
  - 이 경로를 못 쓰면 `생존 편향 있음` 을 결과 첫 줄에 찍고, 1회 평균 기준을 +0.1%p 엄하게 본다.

한계 (백테스트에서 꼭 같이 볼 것)
  - 시가총액은 '상장주식수 × 수정종가'로 추정한다. 유상증자·합병이 있던 종목은 그 시기 시총이 실제와 다르다.
    * 상장폐지 종목의 상장주식수는 KRX 목록의 ListingShares(상폐 시점 값)를 쓴다.
  - DART 실적은 records/research/dart_op.csv 만 쓴다. 받아 둔 실적이 없는 종목은 매수 대상에서 빠진다.
    * 실적을 상장폐지 종목까지 받지 않으면 실적 필터 쪽에 생존 편향이 남는다 (사전등록 v2에 적어 둠).
"""
import os
import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DART = f"{HERE}/records/research/dart_op.csv"

# ---------- 규칙 값 (여기 숫자만 바꾸면 규칙이 바뀐다) ----------
CAP_MIN = 3000        # 시가총액 하한 (억원)
VALUE_MIN = 100       # 20일 평균 거래대금 하한 (억원)
EARN_MIN = 0.15       # 분기 영업이익 YoY 하한
BRAKE_MA = 20         # 지수 이동평균 (신규 매수 허용 조건)
HI_WINDOW, HI_RECENT = 20, 10   # 20일 고점을 최근 10일 안에
SURGE_WINDOW, SURGE_MIN = 20, 0.15   # 1달 +15%
PULL_HI, PULL_LO = 1.02, 0.98   # 10일선 +2% ~ 20일선 -2% (눌림 구간)
PULL_HI_GAP = 0.98    # 10일 고점 대비 2% 이상 아래 (고점에 붙어 있으면 눌림이 아님)
DRY = 0.8             # 5일 평균 거래량 <= 20일 평균 × 0.8
POS_SIZE, MAX_POS = 0.10, 10     # 종목당 10%, 최대 10종목
STOP = 0.05           # 손절 -5%
TARGET = 0.10         # +10% 절반 익절
TRAIL = 0.05          # 남은 절반: 고점 -5%
TRAIL_MA = 10         # 남은 절반: 10일선 이탈
COST = 0.35           # 왕복 비용 (%) — 기본
COST_JUDGE = 0.50     # 왕복 비용 (%) — 판정은 이 값으로
COST_REPORT = 0.70    # 왕복 비용 (%) — 보고만 (넘어야 하는 기준 아님)

# ---------- 기간 ----------
END_DEFAULT = "20260911"        # 애프터장이 섞이기 시작한 2026-09-14 직전
SEL_START, SEL_END = "20150701", "20221231"   # 고르는(선별) 기간 — 표준 v2
VAL_START, VAL_END = "20230101", END_DEFAULT  # 확인 기간
# 하위 4구간 — 각각 따로 성적을 내고, 3개 이상에서 기준을 넘어야 한다
SUBPERIODS = {
    "2015~19": ("20150701", "20191231"),
    "2020~22": ("20200101", "20221231"),
    "2023~24": ("20230101", "20241231"),
    "2025~26": ("20250101", END_DEFAULT),
}
SUBPASS_MIN = 3        # 4구간 중 넘어야 하는 구간 수

# ---------- 체결 가정 ----------
FILL_ENTRY = "next_open"   # 종가 신호 → 다음날 시가 매수 (기본)
FILL_SENS = "close"        # 당일 종가 매수 (민감도로만 보고)

# 종목 시장 이름 → 지수 이름. 여기 없는 시장이 오면 조용히 0건이 되지 않고 멈춘다.
INDEX_KEY = {"KOSPI": "KOSPI", "KOSDAQ": "KOSDAQ"}


# ---------- 표 만들기 ----------
def tables(px):
    """{코드: 일봉} → 종목×날짜 넓은 표 (backfill_years.py 와 같은 방식)"""
    C = pd.DataFrame({c: d.set_index("date").c for c, d in px.items()}).sort_index()
    O = pd.DataFrame({c: d.set_index("date").o for c, d in px.items()}).reindex(C.index)
    H = pd.DataFrame({c: d.set_index("date").h for c, d in px.items()}).reindex(C.index)
    L = pd.DataFrame({c: d.set_index("date").l for c, d in px.items()}).reindex(C.index)
    V = pd.DataFrame({c: d.set_index("date").v for c, d in px.items()}).reindex(C.index)
    return C, O, H, L, V


def indicators(C, H, V):
    """신호 계산에 쓰는 지표들"""
    return dict(
        ma10=C.rolling(10).mean(),
        ma20=C.rolling(20).mean(),
        ma60=C.rolling(60).mean(),
        v5=V.rolling(5).mean(),
        v20=V.rolling(20).mean(),
        hi10=H.rolling(HI_RECENT).max(),
        hi20=H.rolling(HI_WINDOW).max(),
        r20=(C / C.shift(SURGE_WINDOW) - 1),
        value20=(C * V).rolling(20).mean() / 1e8,
    )


def caps(C, shares):
    """종목×날짜 시가총액 (억원) — 지금 상장주식수 × 수정종가"""
    s = pd.Series(shares, dtype=float)
    s = s[s > 0]
    return C[s.index].mul(s, axis=1) / 1e8


def valuation_closes(C):
    """자산 평가용 종가: 거래정지(결측)일은 '마지막 종가'로 메긴다.

    매매 판단에는 쓰지 않는다(그날 봉이 없으면 못 사고 못 판다). equity curve 만 이 값을 쓴다.
    ffill(limit_area="inside") 라서 상장 전이나 마지막 값 뒤로는 메우지 않는다.
    """
    return C.ffill(limit_area="inside")


def market_brake(idx):
    """지수별 '20일선 위' 여부 (날짜 → True/False)"""
    out = {}
    for k, d in idx.items():
        c = d.set_index("date").c
        out[k] = (c > c.rolling(BRAKE_MA).mean())
    return out


def check_market_index(mkt, idx, columns):
    """종목 시장 이름과 지수 이름이 맞는지 확인. 안 맞으면 조용히 0건이 되지 않게 멈춘다.

    돌려주는 값: {종목코드: 지수 이름}
    """
    missing = [c for c in columns if c not in mkt]
    if missing:
        raise KeyError(f"시장 이름(mkt)이 없는 종목 {len(missing)}개 (예: {missing[:5]}). "
                       f"fetch_data.py 의 list 와 px 종목이 어긋났다.")
    used = {mkt[c] for c in columns}
    bad = sorted(used - set(idx))
    if bad:
        raise ValueError(f"종목 시장 {bad} 에 해당하는 지수(idx 키 {sorted(idx)}) 가 없다. "
                         f"INDEX_KEY={INDEX_KEY} 로 이름을 맞추거나 지수를 같이 받아야 한다.")
    unknown = sorted(used - set(INDEX_KEY))
    if unknown:
        raise ValueError(f"INDEX_KEY 에 없는 시장 이름 {unknown}. 지수 매핑을 먼저 정해야 한다.")
    return {c: INDEX_KEY[mkt[c]] for c in columns}


def _earn_ok(r):
    """(공시일, 연도, 분기, 영업이익, YoY, 전년값, [적자증가율], [fs]) → 실적 필터 통과 여부

    적자→흑자(전년 적자, 이번 흑자)는 통과. 적자 축소는 통과시키지 않는다(규칙에 없음).
    """
    op, yoy, prev = r[3], r[4], r[5]
    if op is not None and op > 0 and prev is not None and prev <= 0:
        return True                      # 적자 → 흑자 (턴어라운드)
    return bool(yoy is not None and yoy >= EARN_MIN)


def earnings_pass(series, dates):
    """종목×날짜 '실적 통과' 표. 공시 접수일 다음 거래일부터 그 값을 쓴다."""
    dv = np.asarray(dates)
    cols = {}
    for code, rows in series.items():
        if not rows:
            continue
        val = {r[0]: _earn_ok(r) for r in rows}          # 공시일이 겹치면 뒤 값
        k = np.array(sorted(val))
        v = np.array([val[x] for x in k], dtype=bool)
        # 공시는 장중·장후에 나므로 다음 거래일부터 쓴다 (하루 미루기)
        k = np.array([(pd.Timestamp(str(x)) + pd.Timedelta(days=1)).strftime("%Y%m%d") for x in k])
        j = np.searchsorted(k, dv, side="right") - 1      # 그날까지 공시된 마지막 값
        out = np.zeros(len(dv), dtype=bool)
        okj = j >= 0
        out[okj] = v[j[okj]]
        cols[code] = out
    return pd.DataFrame(cols, index=dates).reindex(dates)


def signals(IX, cap, earn, brake, mkt, C, cfg=None):
    """진입 신호 (종목×날짜 bool)

    주도 → 눌림 → 거래량 감소 → 실적·시총·거래대금·시장 브레이크 순서로 건다.
    cfg 로 낱개 조건을 끄거나 값을 바꿔 비교할 수 있다 (백테스트 실험용).
    """
    cfg = cfg or {}
    ma10, ma20, v5, v20 = IX["ma10"], IX["ma20"], IX["v5"], IX["v20"]

    # 1) 최근에 주도주였나: 최근 10일 안 20일 고점, 또는 1달 +15%
    led = (IX["hi10"] >= IX["hi20"] - 1e-9) | (IX["r20"].rolling(HI_RECENT).max() >= cfg.get("surge", SURGE_MIN))

    # 2) 눌림 + 3) 거래량 감소
    if cfg.get("breakout", False):      # 실험: 눌림 대신 신고가 돌파 매수
        zone = C >= IX["hi20"] * 0.97
        dry = pd.DataFrame(True, index=C.index, columns=C.columns)
    else:
        zone = ((C >= ma20 * cfg.get("pull_lo", PULL_LO)) & (C <= ma10 * cfg.get("pull_hi", PULL_HI))
                & (C <= IX["hi10"] * PULL_HI_GAP))
        dry = v5 <= cfg.get("dry", DRY) * v20
    if cfg.get("ma60", False):
        zone = zone & (C > IX["ma60"])

    ok = led & zone & dry & (IX["value20"] >= cfg.get("value_min", VALUE_MIN))
    if cfg.get("cap_min", CAP_MIN) > 0:
        ok = ok & (cap.reindex_like(ok) >= cfg.get("cap_min", CAP_MIN))

    # 4) 실적 필터
    if cfg.get("earn", True):
        ok = ok & earn.reindex(index=ok.index, columns=ok.columns).eq(True)

    # 5) 시장 브레이크 (종목이 속한 시장 지수). 이름이 안 맞으면 여기서 멈춘다.
    if cfg.get("brake", True):
        idx_of = check_market_index(mkt, brake, ok.columns)
        up = {k: ser.reindex(ok.index).eq(True).to_numpy(dtype=bool) for k, ser in brake.items()}
        no = np.zeros(len(ok), dtype=bool)
        keep = np.column_stack([up.get(idx_of[c], no) for c in ok.columns])
        ok = ok & pd.DataFrame(keep, index=ok.index, columns=ok.columns)

    return ok.fillna(False).astype(bool)
