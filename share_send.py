"""Claude 예약 작업의 알림을 '같이 보는 방'(아버지와 공유)으로 보내기 (12/9 정훈 요청)

Claude 예약 작업(정보 정리 ①②③, 주간 일정 브리핑 등)이 records/share/날짜_시각_이름.md 를 올리면
GitHub이 이 파일을 실행해 아직 안 보낸 파일을 같이 보는 방으로 보낸다.
- 파일에는 처음부터 계좌 내용(보유 종목·평단·손절선·수익률)을 넣지 않는다 (예약 작업이 지켜서 씀)
- 혹시 private 표시(⟦개인⟧…⟦/개인⟧)가 있으면 그 부분은 지우고 보낸다
- 보낸 파일은 records/share/sent.txt 에 이름을 적어 두 번 보내지 않는다
"""
import os, glob
import telegram as tg

ROOT = os.path.dirname(os.path.abspath(__file__))
D = os.path.join(ROOT, "records", "share")
SENT = os.path.join(D, "sent.txt")


def main():
    os.makedirs(D, exist_ok=True)
    done = set(open(SENT, encoding="utf-8").read().split()) if os.path.exists(SENT) else set()
    chat = tg.share_chat()
    for path in sorted(glob.glob(os.path.join(D, "*.md"))):
        name = os.path.basename(path)
        if name in done:
            continue
        text = open(path, encoding="utf-8").read().strip()
        if not text or text.startswith("SKIP"):
            ok = True
        elif not tg.TOKEN or not chat:
            print("토큰 또는 같이 보는 방 번호 없음 — 보내지 않음:", name); continue
        else:
            pub = tg._public_text(text)
            for part in tg._chunks(pub):
                tg._post(chat, part, False)
            ok = True
            print("보냄:", name)
        if ok:
            with open(SENT, "a", encoding="utf-8") as f:
                f.write(name + "\n")


if __name__ == "__main__":
    main()
