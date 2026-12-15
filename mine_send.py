"""Claude 예약 작업의 '정훈 개인 알림'을 텔레그램 개인 방(TELEGRAM_CHAT_ID)으로 보내기 (2026-12-10 정훈 요청)

예약 작업이 records/mine/YYYYMMDD_HHMM_이름.md 를 올리면 GitHub이 실행해 아직 안 보낸 파일을 보낸다.
- 받는 곳: 정훈 개인 방(비밀값 TELEGRAM_CHAT_ID). 같이 보는 방으로는 보내지 않는다.
- 보낸 파일 이름은 records/mine/sent.txt 에 적어 두 번 보내지 않는다.
"""
import os, glob
import telegram as tg

ROOT = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(ROOT, "records", "mine")
SENT = os.path.join(D, "sent.txt")


def main():
    os.makedirs(D, exist_ok=True)
    done = set(open(SENT, encoding="utf-8").read().split()) if os.path.exists(SENT) else set()
    chat = tg.chat_id() if hasattr(tg, "chat_id") else os.environ.get("TELEGRAM_CHAT_ID")
    for path in sorted(glob.glob(os.path.join(D, "*.md"))):
        name = os.path.basename(path)
        if name in done:
            continue
        text = open(path, encoding="utf-8").read().strip()
        if text and not text.startswith("SKIP"):
            if not tg.TOKEN or not chat:
                print("토큰 또는 개인 방 번호 없음 — 보내지 않음:", name); continue
            for part in tg._chunks(text):
                tg._post(chat, part, False)
            print("보냄:", name)
        with open(SENT, "a", encoding="utf-8") as f:
            f.write(name + "\n")


if __name__ == "__main__":
    main()
