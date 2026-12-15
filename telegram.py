"""텔레그램 보내기·받기. 토큰은 GitHub Secrets(환경변수)에서만 읽습니다.
대화방 번호(TELEGRAM_CHAT_ID)를 따로 안 넣으면, 봇에게 메시지를 보낸 사람의 대화방을 자동으로 찾습니다."""
import os, requests

TOKEN = os.environ.get("TELEGRAM_TOKEN")
CHAT = os.environ.get("TELEGRAM_CHAT_ID")


def _raw_updates():
    if not TOKEN:
        return []
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=15).json()
    return [u["message"] for u in r.get("result", []) if "message" in u]


CHAT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "records", "chat_id.txt")


def chat_id():
    """대화방 번호: 비밀값 → 저장해 둔 파일 → 봇이 받은 최근 메시지(24시간) 순서로 찾음.
    텔레그램은 최근 24시간 메시지만 알려주므로, 한 번 찾으면 파일에 저장해 둔다."""
    global CHAT
    if not CHAT and os.path.exists(CHAT_FILE):
        CHAT = open(CHAT_FILE).read().strip() or None
    if not CHAT:
        msgs = [m for m in _raw_updates() if m["chat"].get("type") == "private"]
        if msgs:
            CHAT = str(msgs[-1]["chat"]["id"])
            os.makedirs(os.path.dirname(CHAT_FILE), exist_ok=True)
            open(CHAT_FILE, "w").write(CHAT)
    return CHAT


def _chunks(text, n=3800):
    """긴 메시지를 빈 줄 기준으로 나눔 (HTML 태그가 중간에 잘리지 않게)"""
    out, cur = [], ""
    for part in text.split("\n\n"):
        while len(part) > n:
            out.append(part[:n]); part = part[n:]
        if cur and len(cur) + len(part) + 2 > n:
            out.append(cur); cur = part
        else:
            cur = f"{cur}\n\n{part}" if cur else part
    if cur:
        out.append(cur)
    return out


def _archive(text, html):
    """보낸 알림을 records/messages/날짜.jsonl 에 저장 → 웹페이지(docs/)에서 일별·주별로 다시 봄"""
    try:
        import json, datetime as dt
        now = dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))
        d = os.path.join(os.path.dirname(os.path.abspath(__file__)), "records", "messages")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, now.strftime("%Y%m%d") + ".jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(t=now.strftime("%H:%M"), html=bool(html), text=text), ensure_ascii=False) + "\n")
    except Exception:
        pass


# ── 같이 보는 방(아버지와 공유) 함께 보내기 (12/9 정훈 요청) ──
# 모든 알림을 같이 보는 방에도 보낸다. 단, 내 실제 계좌 내용은 빼고 보낸다.
#  - 계좌 내용 부분은 private("...") 로 감싸 두면 같이 보는 방 사본에서만 지워진다
#  - 통째로 계좌 메시지면 send(..., share=False)
#  - 잠시 끄려면 records/share_off.txt 파일을 만든다
P_A, P_B = "\u27e6개인\u27e7", "\u27e6/개인\u27e7"
SHARE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "records", "share_chat_id.txt")
SHARE_OFF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "records", "share_off.txt")


def private(s):
    """같이 보는 방에는 안 보낼 부분 (실제 계좌·평단·내 매매)"""
    return f"{P_A}{s}{P_B}" if s else s


def _owner_text(text):
    return text.replace(P_A, "").replace(P_B, "")


def _public_text(text):
    import re as _re
    t = _re.sub(_re.escape(P_A) + r".*?" + _re.escape(P_B), "", text, flags=_re.S)
    t = _re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def share_chat():
    c = os.environ.get("TELEGRAM_SHARE_CHAT_ID")
    if c:
        return c
    if os.path.exists(SHARE_FILE):
        return open(SHARE_FILE).read().strip() or None
    return None


DISPLAY_NAMES = {"종가베팅": "종가 매수", "종가 베팅": "종가 매수"}  # 12/15 정훈: 보이는 이름만 바꿈(기록·코드 안의 이름은 그대로)


def _display(t):
    for a, b in DISPLAY_NAMES.items():
        t = t.replace(a, b)
    return t


def _post(chat, part, html):
    part = _display(part)
    data = dict(chat_id=chat, text=part, disable_web_page_preview="true")
    if html:
        data["parse_mode"] = "HTML"
    r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, timeout=15)
    if html and not r.json().get("ok"):   # 서식 오류면 서식 없이 다시 보냄
        import re as _re
        data.pop("parse_mode"); data["text"] = _re.sub(r"<[^>]+>", "", part).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        requests.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=data, timeout=15)


def send_share(text, html=False):
    """같이 보는 방에만 보냄 (계좌 부분은 지움). 방을 못 찾으면 조용히 넘어감"""
    if os.environ.get("PREVIEW") or os.path.exists(SHARE_OFF) or not TOKEN:
        return False
    chat = share_chat()
    pub = _public_text(text)
    if not chat or not pub or str(chat) == str(chat_id()):
        return False
    try:
        for part in _chunks(pub):
            _post(chat, part, html)
        return True
    except Exception as e:
        print("같이 보는 방 전송 실패:", e)
        return False


def send(text, html=False, share=True):
    """html=True 이면 <b>굵게</b>, <pre>줄 맞춤</pre> 같은 텔레그램 서식을 씀.
    share=True 이면 같이 보는 방에도 보냄 (private() 부분은 빼고)"""
    full = text
    text = _owner_text(text)
    if not os.environ.get("PREVIEW") and not text.startswith("🧪") and not text.startswith("✅ 종가베팅 봇 연결"):
        _archive(text, html)
    if os.environ.get("PREVIEW"):
        text = "🧪 미리보기 (지금 가격 기준, 실제 알림·기록 아님)\n" + text
    if not TOKEN or not chat_id():
        print("----- (텔레그램 설정 없음: 화면 출력) -----\n" + text)
        return
    for part in _chunks(text):
        _post(CHAT, part, html)
    if share:
        send_share(full, html)


def updates():
    """봇에게 보낸 최근 메시지 (최근 24시간)"""
    cid = chat_id()
    return [m for m in _raw_updates() if str(m["chat"]["id"]) == str(cid)]


if __name__ == "__main__":
    if not TOKEN:
        print("점검: TELEGRAM_TOKEN 비어 있음")
    else:
        me = requests.get(f"https://api.telegram.org/bot{TOKEN}/getMe", timeout=15).json()
        print("점검: 토큰 확인 →", "정상, 봇 아이디 @" + me["result"]["username"] if me.get("ok") else f"실패 ({me.get('description')})")
        raw = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=15).json()
        print("점검: getUpdates →", raw.get("ok"), raw.get("description", ""), "전체", len(raw.get("result", [])), "건", [list(u.keys()) for u in raw.get("result", [])][:5])
        wh = requests.get(f"https://api.telegram.org/bot{TOKEN}/getWebhookInfo", timeout=15).json()
        print("점검: 웹훅 →", (wh.get("result") or {}).get("url") or "없음")
        print("점검: 봇이 받은 개인 메시지 수 →", len([m for m in _raw_updates() if m["chat"].get("type") == "private"]))
    send("✅ 종가베팅 봇 연결 시험 메시지입니다. 평일 15:10 후보 알림, 19:00 저녁 정리를 보내드려요.")
