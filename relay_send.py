"""시트 전송함 → 텔레그램 (2026-12-15 정훈 요청)

예약 작업(Claude)은 저장소에 파일을 못 올리는 경우가 있어서, 보낼 글을 구글 시트
'00_텔레그램 보낼 것 (자동 전송함)' 에 한 줄씩 적는다. 이 파일이 1분마다 시트를 읽어
아직 안 보낸 줄을 보낸다.
- 칸: 번호 | 방(개인 / 아빠방) | 적은 시각 | 보낸 작업 | 내용
- 개인 → 정훈 개인 방(TELEGRAM_CHAT_ID), 아빠방 → 같이 보는 방(⟦개인⟧ 표시 부분은 지우고 보냄)
- 보낸 번호는 records/relay/sent.txt 에 적어 두 번 보내지 않는다.
- 한국 시각 07:00~23:00 에만 돈다. 한 번 켜지면 최대 RUN_MINUTES 분 동안 1분마다 확인.
"""
import csv, io, os, subprocess, time, datetime as dt
import requests
import telegram as tg

ROOT = os.path.dirname(os.path.abspath(__file__))
SENT = os.path.join(ROOT, "records", "relay", "sent.txt")
SHEET = os.environ["RELAY_SHEET_ID"]
URL = f"https://docs.google.com/spreadsheets/d/{SHEET}/export?format=csv"
KST = dt.timezone(dt.timedelta(hours=9))
RUN_MIN = int(os.environ.get("RUN_MINUTES", "340"))


def now():
    return dt.datetime.now(KST)


def load_sent():
    return set(open(SENT, encoding="utf-8").read().split()) if os.path.exists(SENT) else set()


def save(ids):
    os.makedirs(os.path.dirname(SENT), exist_ok=True)
    with open(SENT, "a", encoding="utf-8") as f:
        for i in ids:
            f.write(i + "\n")
    sh = lambda c: subprocess.run(c, shell=True, cwd=ROOT)
    sh("git add records/relay/sent.txt")
    sh(f'git commit -qm "relay sent {now():%m%d_%H%M}"')
    for _ in range(3):
        if sh("git pull -q --rebase origin main && git push -q origin HEAD:main").returncode == 0:
            break
        time.sleep(5)


def rows():
    r = requests.get(URL, timeout=20)
    r.raise_for_status()
    data = list(csv.reader(io.StringIO(r.content.decode("utf-8"))))
    return [x for x in data[1:] if len(x) >= 5 and x[0].strip() and x[4].strip()]


def send(room, text):
    if room.strip() in ("아빠방", "같이", "share"):
        chat = tg.share_chat()
        text = tg._public_text(text)
    else:
        chat = tg.chat_id() if hasattr(tg, "chat_id") else os.environ.get("TELEGRAM_CHAT_ID")
        chat = chat or os.environ.get("TELEGRAM_CHAT_ID") or tg.CHAT
    if not tg.TOKEN or not chat or not text:
        print("방 번호·토큰 없음 또는 빈 글 — 건너뜀", room)
        return True
    for part in tg._chunks(text):
        tg._post(chat, part, False)
    return True


def once(sent):
    new = []
    for r in rows():
        i = r[0].strip()
        if i in sent:
            continue
        try:
            send(r[1], r[4].strip())
            print("보냄:", i, r[1])
        except Exception as e:
            print("보내기 실패(다음에 다시):", i, e)
            continue
        sent.add(i); new.append(i)
    if new:
        save(new)


def main():
    end = time.time() + RUN_MIN * 60
    sent = load_sent()
    while time.time() < end:
        h = now().hour
        if not (7 <= h < 23):
            print("쉬는 시간(23~07시)"); break
        try:
            once(sent)
        except Exception as e:
            print("시트 읽기 실패:", e)
        time.sleep(60)


if __name__ == "__main__":
    main()
