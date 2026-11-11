"""段階0：正規表現の検査役（端末内で完結、リクエスト消費なし）。

公平性のため、データ生成に使った姓名リスト（Faker）は辞書として使わない。
人名は敬称・項目名などの手がかりからしか拾わない。勤務先・学校は対象外（正規表現では文脈が必要なため）。
"""
from __future__ import annotations

import re
import unicodedata

KANJI = r"[一-龥々〆ヶ]"
KANA = r"[ァ-ヴー]"

RE_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
ROLE_MAILBOX = re.compile(r"^(support|info|contact|noreply|no-reply|sales|admin|help|service)@", re.I)

RE_PHONE = re.compile(r"(?<![\d-])0\d{1,4}-?\d{1,4}-?\d{3,4}(?![\d-])")
RE_MYNUM = re.compile(r"(?<![\d-])\d{4}[ -]?\d{4}[ -]?\d{4}(?![\d-])")
RE_BANK = re.compile(r"(?:普通|当座)(?:預金)?[\s,，:：]*(\d{7})(?!\d)")
RE_ZIP = re.compile(r"〒\s?\d{3}-?\d{4}|(?<![\d-])\d{3}-\d{4}(?![\d-])")
RE_ADDR = re.compile(
    r"(?:北海道|東京都|京都府|大阪府|[一-龥]{2,3}県)[^\s,、。\"']{1,20}?"
    r"\d+(?:丁目\d+番(?:地)?(?:\d+号)?|-\d+(?:-\d+)?)"
)
RE_DATE = re.compile(
    r"(?:(?P<y>(?:19|20)\d{2})[年/.-](?P<m>\d{1,2})[月/.-](?P<d>\d{1,2})日?"
    r"|(?:昭和|平成|令和|[SHR])\d{1,2}[年.]\d{1,2}[月.]\d{1,2}日?)"
)
BIRTH_CONTEXT = re.compile(r"生年月日|誕生日|birth|生まれ|生\b|生）|生\)", re.I)

HONORIFIC = re.compile(rf"({KANJI}{{1,4}}(?:[ 　]?{KANJI}{{1,3}})?)(?:さん|様|さま|くん|君|ちゃん|氏)")
HONORIFIC_STOP = {"客", "皆", "奥", "子", "神", "王", "仏", "各位", "常連", "店員", "患者", "先方", "相手", "家族", "皆々"}
KANA_FULLNAME = re.compile(rf"(?<!{KANA}){KANA}{{2,7}}[ 　]{KANA}{{2,7}}(?!{KANA})")
LABELED_NAME = re.compile(
    rf"(?:氏名|名前|お名前|応募者|担当者?|customer_name|member|name)[\"'：:= 　]+"
    rf"[\"']?({KANJI}{{1,4}}[ 　]?{KANJI}{{1,4}}|{KANA}{{2,7}}[ 　]{KANA}{{2,7}})"
)
ROLE_WORD = re.compile(r"(部長|課長|係長|社長|主任|担当|部|課|室|様|一同)$")
NAME_HEADER = re.compile(r"^(氏名|名前|顧客名|お名前|name|customer_name)$", re.I)
LIST_LABEL = re.compile(r"^(?:出席者?|参加者|メンバー)[：:]\s*(.+)$", re.M)
KANJI_NUM = str.maketrans("〇一二三四五六七八九", "0123456789")
EXCLUDE_LINE = re.compile(r"代表|本社|所在地|支店|会場|窓口|FAX|ＦＡＸ", re.I)


def _norm(text: str) -> str:
    """NFKC＋漢数字の電話番号などを算用数字に。文字数を変えないので位置はそのまま使える。"""
    t = unicodedata.normalize("NFKC", text)
    if len(t) != len(text):  # 合字などで長さが変わる場合は元の文字ごとに正規化
        t = "".join(unicodedata.normalize("NFKC", c)[:1] or c for c in text)
    t = t.replace("－", "-").replace("‐", "-")
    # 漢数字が4文字以上続く箇所だけ数字にする（「一部」「三丁目」などを壊さない）
    t = re.sub(r"[〇一二三四五六七八九][〇一二三四五六七八九ー-]{3,}",
               lambda m: m.group().translate(KANJI_NUM).replace("ー", "-"), t)
    return t


def _mynumber_ok(digits: str) -> bool:
    if len(digits) != 12 or not digits.isdigit():
        return False
    body = [int(c) for c in digits[:11]]
    total = sum(body[11 - n] * (n + 1 if n <= 6 else n - 5) for n in range(1, 12))
    rem = total % 11
    return int(digits[11]) == (0 if rem <= 1 else 11 - rem)


def _line_of(text: str, pos: int) -> str:
    s = text.rfind("\n", 0, pos) + 1
    e = text.find("\n", pos)
    return text[s:e if e != -1 else len(text)]


def detect(text: str) -> dict:
    t = _norm(text)
    assert len(t) == len(text), "正規化で文字数が変わると位置がずれる"
    items: list[dict] = []
    taken: list[tuple[int, int]] = []

    def add(typ: str, m_start: int, m_end: int):
        if any(not (m_end <= s or m_start >= e) for s, e in taken):
            return
        taken.append((m_start, m_end))
        # 照合は正規化後の文字列で行うが、返すのは元の表記（伏せ字処理で位置どおりに置換できるように）
        items.append({"type": typ, "text": text[m_start:m_end], "start": m_start, "end": m_end})

    for m in RE_EMAIL.finditer(t):
        if not ROLE_MAILBOX.match(m.group()):
            add("email", m.start(), m.end())

    for m in RE_MYNUM.finditer(t):
        if _mynumber_ok(re.sub(r"\D", "", m.group())):
            add("my_number", m.start(), m.end())

    for m in RE_BANK.finditer(t):
        add("bank_account", m.start(1), m.end(1))

    for m in RE_ADDR.finditer(t):
        if not EXCLUDE_LINE.search(_line_of(t, m.start())):
            add("address", m.start(), m.end())

    for m in RE_ZIP.finditer(t):
        if not EXCLUDE_LINE.search(_line_of(t, m.start())):
            add("address", m.start(), m.end())

    for m in RE_DATE.finditer(t):
        y = m.group("y")
        if y and int(y) > 2010:  # 未成年・単なる最近の日付は除外
            continue
        window = t[max(0, m.start() - 30):m.end() + 4]
        if BIRTH_CONTEXT.search(window) or re.search(r"生年月日|birth", t, re.I):
            add("birthdate", m.start(), m.end())

    for m in RE_PHONE.finditer(t):
        digits = re.sub(r"\D", "", m.group())
        if len(digits) not in (10, 11):
            continue
        if EXCLUDE_LINE.search(_line_of(t, m.start())):
            continue
        add("phone", m.start(), m.end())

    for m in LABELED_NAME.finditer(t):
        if not ROLE_WORD.search(m.group(1)):
            add("name", m.start(1), m.end(1))
    # CSVの「氏名」列
    lines = t.split("\n")
    offset = 0
    header_cols: list[int] = []
    for line in lines:
        cells = line.split(",")
        if len(cells) >= 2 and any(NAME_HEADER.match(c.strip()) for c in cells):
            header_cols = [k for k, c in enumerate(cells) if NAME_HEADER.match(c.strip())]
        elif header_cols and len(cells) >= 2:
            pos = offset
            for k, c in enumerate(cells):
                if k in header_cols and c.strip():
                    add("name", pos, pos + len(c))
                pos += len(c) + 1
        elif len(cells) < 2:
            header_cols = []
        offset += len(line) + 1
    # 「出席：A、B、C」
    for m in LIST_LABEL.finditer(t):
        pos = m.start(1)
        for part in m.group(1).split("、"):
            if part.strip() and not ROLE_WORD.search(part.strip()):
                add("name", pos, pos + len(part))
            pos += len(part) + 1

    for m in HONORIFIC.finditer(t):
        if m.group(1) not in HONORIFIC_STOP:
            add("name", m.start(1), m.end(1))
    for m in KANA_FULLNAME.finditer(t):
        add("name", m.start(), m.end())

    return {"contains_pii": bool(items), "items": items}


if __name__ == "__main__":
    import sys
    print(detect(sys.stdin.read()))
