"""장전 뉴스 브리핑을 Claude API로 쓰기 (깃허브 자동 실행용)

예전엔 Claude 예약 작업이 하던 일을 그대로 옮긴 것. 비용은 Max 요금제의 월 Claude API 크레딧에서 빠짐.
순서: tools/premarket.py 실행 → '휴장'이면 끝 → briefing/구성.md 를 규칙으로 Claude(오푸스 + 웹 검색)가 글을 씀
      → records/briefing/YYYYMMDD.md 저장. 보내기는 briefing_send.py 가 함.
실행: ANTHROPIC_API_KEY=... python tools/briefing_api.py
출력: "휴장" / "이미 있음" / "OK 경로"
"""
import os, re, sys, json, time, subprocess, urllib.request, urllib.error
import datetime as dt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = dt.timezone(dt.timedelta(hours=9))
MODEL = os.environ.get("BRIEF_MODEL", "claude-opus-5-5")


def call(messages, system):
    body = {"model": MODEL, "max_tokens": 12000, "system": system, "messages": messages,
            "tools": [{"type": "web_search_20260209", "name": "web_search", "max_uses": 10}]}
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


def main():
    req = urllib.request.Request("https://api.anthropic.com/v1/models?limit=1",
        headers={"x-api-key": os.environ.get("ANTHROPIC_API_KEY", ""), "anthropic-version": "2023-06-01"})
    try:
        urllib.request.urlopen(req, timeout=30).read(); print("키 확인 OK", file=sys.stderr)
    except Exception as e:
        raise RuntimeError(f"ANTHROPIC_API_KEY 확인 실패: {e}")
    now = dt.datetime.now(KST)
    day = now.strftime("%Y%m%d")
    out_path = os.path.join(ROOT, "records", "briefing", f"{day}.md")
    test = os.environ.get("BRIEF_TEST_DATA")  # 시험용: 프리마켓 대신 이 파일 내용을 쓰고 /tmp 에 저장
    if test:
        out_path = "/tmp/briefing_test.md"
    if os.path.exists(out_path) and not test:
        print("이미 있음"); return
    if now.hour >= 9 and not test:  # (12/19) 깃허브 예약이 늦게 돌면 장 시작 뒤 '장전' 브리핑을 보내지 않음
        print("늦음 — 장 시작 뒤라 보내지 않음"); return
    pm = subprocess.CompletedProcess([], 0, open(test, encoding="utf-8").read(), "") if test else subprocess.run([sys.executable, os.path.join(ROOT, "tools", "premarket.py")],
                        capture_output=True, text=True, cwd=ROOT, timeout=600)
    data = (pm.stdout or "").strip()
    if pm.returncode != 0:
        raise RuntimeError("premarket.py 실패: " + pm.stderr[-500:])
    if data.startswith("휴장") or data == "휴장":
        print("휴장"); return
    rules = open(os.path.join(ROOT, "briefing", "구성.md"), encoding="utf-8").read()

    system = ("너는 정훈과 아버지가 함께 보는 텔레그램 방에 보낼 '장전 뉴스 분석'을 쓰는 한국어 작가다. "
              "숫자는 아래 프리마켓 자료와 웹 검색으로 확인한 기사에 있는 것만 쓴다. 지어내지 않는다. "
              "매수 추천 표현 금지, 기사 문장을 길게 옮기지 않는다.")
    prompt = f"""오늘은 {now.strftime('%Y-%m-%d (%a)')} 한국 시각 {now.strftime('%H:%M')}.

아래 '구성표'가 이 글의 기준이다. 2장의 뉴스 검색을 항목별로 따로 하고(오늘 날짜 기준 최신 기사),
3장 형식 그대로, 4장 규칙을 지켜 메시지를 쓴다. 다 쓴 뒤 4장 규칙에 맞는지 스스로 3번 대조해 고친다.
최종 메시지 전체만 <msg> 와 </msg> 사이에 넣어 출력한다.

=== 구성표 (briefing/구성.md) ===
{rules}

=== 오늘 프리마켓 자료 (python tools/premarket.py 결과) ===
{data[:12000]}
"""
    messages = [{"role": "user", "content": prompt}]
    for _ in range(6):
        d = call(messages, system)
        if d.get("stop_reason") == "pause_turn":
            messages.append({"role": "assistant", "content": d["content"]}); continue
        break
    text = "".join(b.get("text", "") for b in d["content"] if b.get("type") == "text")
    m = re.search(r"<msg>\s*(.*?)\s*</msg>", text, re.S)
    if not m:
        raise RuntimeError("메시지를 못 찾음: " + text[-400:])
    msg = m.group(1).strip()
    if "장전 뉴스 분석" not in msg or len(msg.splitlines()) < 15:
        raise RuntimeError("메시지 형식이 이상함")
    u = d.get("usage", {})
    print(f"사용량(마지막 요청): 입력 {u.get('input_tokens')} 출력 {u.get('output_tokens')}", file=sys.stderr)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    open(out_path, "w", encoding="utf-8").write(msg + "\n")
    print("OK", out_path)


if __name__ == "__main__":
    main()
