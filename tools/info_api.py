"""주식 정보 정리 (장 전 · 종가 판단 전 · 장 마감) — 깃허브 자동 실행 + Claude API

예전엔 Claude 예약 작업 3개가 정훈 PC 브라우저로 텔레그램을 읽어 하던 일을 옮긴 것 (12/15 정훈 결정).
비용은 Max 요금제의 월 Claude API 크레딧에서 빠짐.

실행: ANTHROPIC_API_KEY=... TELEGRAM_TOKEN=... python tools/info_api.py pre|close|after [--dry]
  pre   = 장 전 (08:25)  : 보유·관찰 종목 소식 + 큰 일정 카드 (소식이 없으면 보내지 않음)
  close = 종가 판단 전 (14:40) : 오늘 강세 테마 + 대상 종목 소식
  after = 장 마감 (15:45) : 강세·약세 테마 + 대상 종목 + 공시·리포트
하는 일
1. 휴장이면 끝 (네이버 코스피 일봉 마지막 날짜가 오늘이 아님)
2. 대상 종목: records/real/kiwoom_holdings.csv(보유) + records/watchlist.json(관찰)
3. 공개 텔레그램 채널(키움리서치·companyreport) 웹 미리보기에서 해당 시간대 글을 모음
4. Claude(웹 검색)가 정리 → 개인 방 글 / 같이 보는 방 공유본 / 기록용 글
5. 텔레그램으로 보내고 records/info/YYYYMMDD_kind.md 에 기록 (구글 문서 옮기기는 Claude 예약 작업이 함)
"""
import os, re, sys, csv, json, time, html, urllib.request, urllib.error
import datetime as dt
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
KST = dt.timezone(dt.timedelta(hours=9))
CHANNELS = ["KiwoomResearch", "companyreport"]
MODELS = {"pre": "claude-opus-5-5", "close": "claude-sonnet-5-5", "after": "claude-sonnet-5-5"}
TITLES = {"pre": "장 전 정보 정리", "close": "종가 판단 전 정보 정리", "after": "장 마감 정보 정리"}
UA = {"User-Agent": "Mozilla/5.0"}


def is_trading_day(now):
    try:
        r = requests.get("https://fchart.stock.naver.com/sise.nhn?symbol=KOSPI&timeframe=day&count=3&requestType=0",
                         headers=UA, timeout=20).text
        last = re.findall(r'data="(\d{8})\|', r)[-1]
        return last == now.strftime("%Y%m%d")
    except Exception as e:
        print("휴장 확인 실패, 평일이면 진행:", e, file=sys.stderr)
        return now.weekday() < 5


def targets():
    hold, watch = [], []
    p = os.path.join(ROOT, "records", "real", "kiwoom_holdings.csv")
    if os.path.exists(p):
        for r in csv.DictReader(open(p, encoding="utf-8")):
            hold.append({"name": r.get("종목"), "code": r.get("코드"), "avg": r.get("평단"), "price": r.get("현재가"),
                         "ret": r.get("수익률(%)"), "date": r.get("기준일")})
    w = os.path.join(ROOT, "records", "watchlist.json")
    if os.path.exists(w):
        watch = json.load(open(w, encoding="utf-8")).get("watch", [])
    return hold, watch


def price_info(code):
    """네이버 일봉으로 오늘 종가(장중이면 현재가)·등락·20일선 거리"""
    try:
        r = requests.get(f"https://fchart.stock.naver.com/sise.nhn?symbol={code}&timeframe=day&count=25&requestType=0",
                         headers=UA, timeout=20).text
        rows = [x.split("|") for x in re.findall(r'data="([^"]+)"', r)]
        closes = [float(x[4]) for x in rows]
        last, prev = closes[-1], closes[-2]
        ma20 = sum(closes[-20:]) / 20
        return f"{rows[-1][0]} {int(last):,}원 ({(last/prev-1)*100:+.1f}%), 20일선 대비 {(last/ma20-1)*100:+.1f}%"
    except Exception as e:
        return f"가격 못 받음({e})"


def telegram_posts(since):
    out = []
    for ch in CHANNELS:
        try:
            h = requests.get(f"https://t.me/s/{ch}", headers=UA, timeout=20).text
        except Exception as e:
            out.append(f"[{ch}] 못 읽음: {e}"); continue
        for blk in h.split('class="tgme_widget_message_wrap')[1:]:
            t = re.search(r'<time datetime="([^"]+)"', blk)
            x = re.search(r'class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.S)
            if not t or not x:
                continue
            when = dt.datetime.fromisoformat(t.group(1).replace("Z", "+00:00")).astimezone(KST)
            if when < since:
                continue
            txt = html.unescape(re.sub(r"<br\s*/?>", "\n", x.group(1)))
            txt = re.sub(r"<[^>]+>", "", txt).strip()[:500]
            out.append(f"[{ch} {when.strftime('%m/%d %H:%M')}] {txt}")
    return out


def call(model, messages, system):
    body = {"model": model, "max_tokens": 10000, "system": system, "messages": messages,
            "tools": [{"type": "web_search_20260209", "name": "web_search", "max_uses": 8}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                                 headers={"x-api-key": os.environ["ANTHROPIC_API_KEY"],
                                          "anthropic-version": "2023-06-01", "content-type": "application/json"})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=600) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            msg = e.read().decode()[:400]
            if e.code in (429, 500, 502, 503, 529) and i < 3:
                time.sleep(15 * (i + 1)); continue
            raise RuntimeError(f"API {e.code}: {msg}")


RULES = {
"pre": """[장 전 정보 정리]
- 대상 종목에 해당하는 것만: 새 리포트(목표가 변화), 공시(실적·공급계약·유상증자·CB·소송·거래정지 등), 큰 뉴스. 종목마다 웹 검색은 따로(보유 종목 우선).
- 큰 일정 확인: ① 어젯밤~오늘 새벽 결과가 나온 큰 일정 ② 오늘 장중~내일 아침 예정된 큰 일정 (FOMC·연준 의장 발언, 미국 CPI·PCE·고용, 한국은행 금통위, 선물·옵션 만기(3·6·9·12월 둘째 목요일은 동시만기), 엔비디아 등 미국 대형 기술주 실적, 대형 관세·정책). 일정마다 예상치와 (나왔으면) 결과·반응.
- personal(개인 방): 대상 종목 소식이나 큰 일정이 있을 때만. 없으면 빈 문자열.
  · 보유 종목 악재 공시(유상증자·CB·관리종목·거래정지·실적 크게 감소)나 큰 호재: 종목, 내용, 출처, "규칙대로(손절선·자동감시) 확인하세요". 관찰 종목 소식은 한 줄 요약.
  · 큰 일정이 있으면 '📅 일정 대응 카드'(10줄 이내): ① 일정 한 줄씩(한국 시각·무엇·예상치, 어젯밤 결과면 예상보다 좋음/나쁨/비슷+반응) ② 나쁠 때 약해지기 쉬운 쪽 / 좋을 때 강해지기 쉬운 쪽(업종, "경향이지 예측 아님") ③ 보유 종목마다 현재가와 이 일정에 민감한 이유 한 줄 ④ "일정을 보고 미리 사는 규칙은 없어요(검증 전). 시장 조건이 꺼져 있으면 신규 매수 쉼. 결정·주문은 정훈." ⑤ 동시만기일이면 "종가 동시호가 출렁임 — 종가 매수 쉬는 게 안전".
  · 첫 줄 "🗓 장 전 정보 정리 MM/DD".
- share(아빠방): personal 이 있을 때만. 첫 줄 "🗓 장 전 정보 정리 MM/DD", 15줄 이내, 마지막 줄 "ℹ️ 정보용 — 매수 추천 아님". 남는 내용이 없으면 빈 문자열.
- urgent: 보유 종목에 악재 공시가 있으면 true.""",
"close": """[종가 판단 전 정보 정리]
- 정리: ① 오늘 강세 테마 3~5개와 이유 한 줄씩(출처) ② 대상 종목 중 오늘 테마·뉴스에 걸린 종목과 내용 ③ 오늘 나온 대상 종목 공시. 웹 검색: 인포스탁데일리 '테마시황' 오늘 기사, 오늘 특징주·테마 기사, 대상 종목 오늘 공시.
- personal(개인 방, 10줄 이내, 항상 씀): 첫 줄 "🔥 종가 판단 전 정보 정리 MM/DD 14:40", 강세 테마 요약 + 대상 종목 소식, 맨 끝 "15:00 봇 계획과 비교해 보세요 — 뉴스만 보고 추가 매수 금지(추격 매수 주의)".
- share(아빠방): 첫 줄 "🔥 오늘 강세 테마 MM/DD 14:40", 12줄 이내, 끝에 "뉴스만 보고 따라 사지 않기(추격 매수 주의)"와 "ℹ️ 정보용 — 매수 추천 아님".
- urgent: 보유 종목에 악재 공시가 있으면 true.""",
"after": """[장 마감 정보 정리]
- 정리: ① 오늘 강세·약세 테마 각 3~5개와 이유(출처) ② 대상 종목 중 오늘 테마에 걸린 종목: 실적 덕인지 뉴스·기대감 덕인지 구분 ③ 대상 종목 오늘 공시·리포트(목표가 변화) ④ 관찰 종목이 테마로 급등했으면 '과열(20일선 +30% 초과)' 여부 한 줄. 웹 검색: 인포스탁 오후장 테마동향, 오늘 장 마감 시황, 증권사 리포트, 대상 종목 공시.
- personal(개인 방, 10줄 이내, 항상 씀): 첫 줄 "🌆 장 마감 정보 정리 MM/DD", 대상 종목 관련 소식을 맨 위에.
- share(아빠방): 첫 줄 "🌆 장 마감 정리 MM/DD", 15줄 이내, 마지막 줄 "ℹ️ 정보용 — 매수 추천 아님".
- urgent: 보유 종목에 악재 공시가 있으면 true.""",
}


def main():
    kind = sys.argv[1] if len(sys.argv) > 1 else "after"
    dry = "--dry" in sys.argv
    now = dt.datetime.now(KST)
    day = now.strftime("%Y%m%d")
    rec = os.path.join(ROOT, "records", "info", f"{day}_{kind}.md")
    if os.path.exists(rec) and not dry:
        print("이미 있음"); return
    if not is_trading_day(now) and not dry:
        print("휴장"); return
    if kind == "pre" and now.hour >= 9 and not dry:  # (12/19) 늦게 돌면 장 시작 뒤 '장 전' 정리를 보내지 않음
        print("늦음 — 장 시작 뒤라 보내지 않음"); return
    hold, watch = targets()
    if kind == "pre":
        y = now - dt.timedelta(days=3 if now.weekday() == 0 else 1)
        since = y.replace(hour=15, minute=30, second=0, microsecond=0)
    else:
        since = now.replace(hour=0, minute=0, second=0, microsecond=0)
    posts = telegram_posts(since)
    for t in hold + watch:
        t["naver"] = price_info(t.get("code"))

    system = ("너는 정훈(비전공자)의 주식 정보 정리 담당이다. 한국어, 쉬운 말. 실제 매수·매도 주문·추천 표현은 쓰지 않는다. "
              "Claude는 투자 자문가가 아니며 결정은 정훈. 추천주·급등 예고·리딩방·출처 없는 소문은 버린다. "
              "숫자는 자료·기사에 있는 것만, 기사 문장을 길게 옮기지 않는다. 텔레그램 서식 없이 일반 글(이모지·줄바꿈만).")
    prompt = f"""오늘은 {now.strftime('%Y-%m-%d (%a) %H:%M')} 한국 시각.

보유 종목(정훈 실계좌 — 개인 방에만 쓸 수 있음): {json.dumps(hold, ensure_ascii=False)}
관찰 종목: {json.dumps(watch, ensure_ascii=False)}

공개 텔레그램 채널 글 ({since.strftime('%m/%d %H:%M')} 이후, {len(posts)}개):
{chr(10).join(posts)[:15000] if posts else '(읽은 글 없음 — 웹 검색으로 대신 확인)'}

{RULES[kind]}

공유본(share) 규칙: 정훈의 실제 계좌 내용을 절대 넣지 않는다 — 보유 종목 이름과 그 종목 소식, 수량, 평단, 수익률, 손절선, 계좌 금액·비중, 사고판 기록. 보유 종목 줄은 통째로 뺀다(관찰 종목이기도 해도 뺀다).
record: 구글 문서 기록용 — 종목별 한 줄씩(종목 — 무엇이 나왔나 — 출처), 테마는 이유와 출처, 큰 일정은 "큰 일정:" 줄. 아무것도 없으면 "해당 없음 (텔레그램 글 N개 읽음)".

마지막에 아래 JSON 하나만 <json> 와 </json> 사이에 출력한다:
{{"personal": "...", "share": "...", "record": "...", "urgent": false, "summary": "직원 보고용 5줄 이내 요약"}}"""
    messages = [{"role": "user", "content": prompt}]
    for _ in range(6):
        d = call(MODELS[kind], messages, system)
        if d.get("stop_reason") == "pause_turn":
            messages.append({"role": "assistant", "content": d["content"]}); continue
        break
    text = "".join(b.get("text", "") for b in d["content"] if b.get("type") == "text")
    m = re.search(r"<json>\s*(\{.*\})\s*</json>", text, re.S)
    if not m:
        raise RuntimeError("JSON을 못 찾음: " + text[-400:])
    out = json.loads(m.group(1))
    held = [h["name"] for h in hold if h.get("name")]
    if out.get("share") and any(n in out["share"] for n in held):
        print("공유본에 보유 종목 이름이 있어 공유본을 보내지 않음", file=sys.stderr)
        out["share"] = ""
    if dry:
        print(f"[시험] 텔레그램 글 {len(posts)}개 읽음:", *posts[:3], sep="\n")
        print(json.dumps(out, ensure_ascii=False, indent=1)); return

    import telegram as tg
    sent = []
    if out.get("personal"):
        tg.send(out["personal"], share=False); sent.append("개인 방")
    if out.get("share"):
        if tg.send_share(out["share"]):
            sent.append("아빠방")
    os.makedirs(os.path.dirname(rec), exist_ok=True)
    body = (f"# {day} {TITLES[kind]}\n\n## 기록\n{out.get('record','')}\n\n## 직원 보고 요약\n{out.get('summary','')}\n"
            f"급함: {'예' if out.get('urgent') else '아니오'} · 보냄: {', '.join(sent) or '없음'} · 텔레그램 글 {len(posts)}개 읽음\n\n"
            f"## 개인 방 글\n{out.get('personal','')}\n\n## 아빠방 글\n{out.get('share','')}\n")
    open(rec, "w", encoding="utf-8").write(body)
    print("OK", rec, "보냄:", sent)


if __name__ == "__main__":
    main()
