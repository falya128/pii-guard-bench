"""合成データ生成（テンプレート＋Faker ja_JP）。

- 実在の個人情報は使わない。メールアドレスは example.* ドメインのみ。
- 正解ラベル（箇所の種類・文字列・位置）はコードが保持する。LLMでデータを作らない。
- 判定ルールは docs/labeling_rules.md。

使い方:
    python src/gen_data.py --split test --seed 1
    python src/gen_data.py --split dev  --seed 2 --n easy=9,hard=13,gray=3,neg=18,hardneg=7

セット（v2）:
    easy    手がかりのある個人情報（敬称・項目名・定型の書式）。v1 と同じテンプレート
    hard    個人情報を1種類だけ、手がかりの少ない書き方で入れたもの
    gray    組み合わせで特定できる記述（見逃し率・誤検知率から外して別に集計）
    neg     個人情報なし
    hardneg 個人情報を含まないが、個人情報に見える要素を含むもの
"""
from __future__ import annotations

import argparse
import json
import random
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from faker import Faker
from faker.providers.date_time import change_year

# 生年月日の基準日。Faker の date_of_birth は「実行した日」を基準にするため、日が変わると同じ seed でも
# 生年月日がずれる。データ v2 を生成した日に固定して、いつ実行しても同じデータになるようにする。
REF_DATE = date(2026, 11, 6)

SLOT_RE = re.compile(r"<<(\w+)>>")
KANJI_DIGITS = "〇一二三四五六七八九"
FW_DIGITS = str.maketrans("0123456789-", "０１２３４５６７８９－")
EXAMPLE_DOMAINS = ["example.com", "example.net", "example.org", "example.co.jp", "example.jp"]

# 人名にも一般名詞・地名にもなる姓（紛らわしいケース用）
AMBIGUOUS_SURNAMES = [("森", "モリ"), ("林", "ハヤシ"), ("大和", "ヤマト"), ("岡", "オカ"),
                      ("原", "ハラ"), ("浜", "ハマ"), ("平和", "ヒラワ"), ("南", "ミナミ")]
# 架空の銀行名。ただし「さくら銀行」は2001年まで実在した銀行と同じ名前（データ v2 を固定しているので変えない）
BANKS = ["さくら", "みずほ台", "あおば", "ひかり", "かえで", "つばさ", "なぎさ", "こだま"]
PRODUCTS = ["電気ケトル", "ワイヤレスイヤホン", "加湿器", "ノートPCスタンド", "コーヒーミル", "モバイルバッテリー"]
DEPTS = ["営業部", "経理部", "総務部", "開発部", "人事部", "企画部"]


# ---------------------------------------------------------------- 文書の組み立て

@dataclass
class Doc:
    scene: str
    template: str
    text: str = ""
    spans: list = field(default_factory=list)
    tags: set = field(default_factory=set)
    gray: bool = False


def render(scene: str, tname: str, template: str, slots: dict) -> Doc:
    """template 中の <<slot>> を slots で埋める。

    slots[name] は (text, type|None) または [(text, type|None), ...]。
    type が None でない部分は正解の箇所として位置を記録する。
    """
    doc = Doc(scene=scene, template=tname)
    pos = 0
    out = []
    for i, piece in enumerate(SLOT_RE.split(template)):
        if i % 2 == 0:
            out.append(piece)
            pos += len(piece)
            continue
        val = slots[piece]
        parts = val if isinstance(val, list) else [val]
        for text, typ in parts:
            if typ:
                doc.spans.append({"type": typ, "text": text, "start": pos, "end": pos + len(text)})
            out.append(text)
            pos += len(text)
    doc.text = "".join(out)
    for s in doc.spans:
        assert doc.text[s["start"]:s["end"]] == s["text"]
    return doc


# ---------------------------------------------------------------- 値の生成

class Gen:
    def __init__(self, seed: int):
        self.r = random.Random(seed)
        self.f = Faker("ja_JP")
        self.f.seed_instance(seed)
        self.tags: set = set()  # 直近の文書に付けるタグ（表記ゆれ・姓だけなど）

    # --- 数字の表記ゆれ
    def numvariant(self, s: str, allow_kanji: bool = True) -> str:
        roll = self.r.random()
        if roll < 0.55:
            return s
        if roll < 0.75:
            self.tags.add("variant:nohyphen")
            return s.replace("-", "")
        if roll < 0.9 or not allow_kanji:
            self.tags.add("variant:fullwidth")
            return s.translate(FW_DIGITS)
        self.tags.add("variant:kanji")
        return "".join(KANJI_DIGITS[int(c)] if c.isdigit() else "ー" if c == "-" else c for c in s)

    # --- 人物
    def person(self) -> dict:
        ln, lk, lr = self.f.last_name_pair()
        fn, fk, fr = self.f.first_name_pair()
        return {"last": ln, "first": fn, "last_kana": lk, "first_kana": fk,
                "last_romaji": lr.lower(), "first_romaji": fr.lower()}

    def name_full(self, p) -> tuple:
        return (f"{p['last']}{self.r.choice([' ', '', '　'])}{p['first']}", "name")

    def name_kana(self, p) -> tuple:
        self.tags.add("variant:kana")
        return (f"{p['last_kana']} {p['first_kana']}", "name")

    def name_last(self, p) -> tuple:
        self.tags.add("surname_only")
        return (p["last"], "name")

    def email(self, p, domain: str | None = None) -> tuple:
        sep = self.r.choice([".", "_", ""])
        style = self.r.random()
        if style < 0.4:
            user = f"{p['first_romaji']}{sep}{p['last_romaji']}"
        elif style < 0.7:
            user = f"{p['first_romaji'][0]}{sep}{p['last_romaji']}"
        else:
            user = f"{p['last_romaji']}{self.r.randint(1, 99)}"
        return (f"{user}@{domain or self.r.choice(EXAMPLE_DOMAINS)}", "email")

    def mobile(self) -> tuple:
        s = f"0{self.r.choice('789')}0-{self.r.randint(1000, 9999)}-{self.r.randint(0, 9999):04d}"
        return (self.numvariant(s), "phone")

    def home_phone(self) -> tuple:
        area = self.r.choice(["03", "06", "045", "052", "011", "092"])
        mid = 4 if len(area) == 2 else 3
        s = f"{area}-{self.r.randint(10 ** (mid - 1), 10 ** mid - 1)}-{self.r.randint(0, 9999):04d}"
        return (self.numvariant(s), "phone")

    def zipcode(self) -> str:
        return f"{self.r.randint(100, 999)}-{self.r.randint(0, 9999):04d}"

    def address(self, with_zip: bool = False, building: bool | None = None) -> tuple:
        c, b, g = self.r.randint(1, 9), self.r.randint(1, 30), self.r.randint(1, 25)
        if self.r.random() < 0.5:
            block = f"{c}丁目{b}番{g}号"
        else:
            block = f"{c}-{b}-{g}"
            if self.r.random() < 0.25:
                self.tags.add("variant:fullwidth")
                block = block.translate(FW_DIGITS)
        # 都道府県と市区町村は別々に選ぶので「奈良県渋谷区」のような組み合わせになる（data/README.md に記載。データ v2 を固定しているので変えない）
        s = f"{self.f.prefecture()}{self.f.city()}{self.f.town()}{block}"
        if building if building is not None else self.r.random() < 0.4:
            s += f" {self.f.building_name()}{self.r.randint(101, 905)}"
        if with_zip:
            s = f"〒{self.zipcode()} {s}"
        return (s, "address")

    def date_of_birth(self, minimum_age: int, maximum_age: int) -> date:
        """Faker の date_of_birth と同じ処理（乱数の使い方も同じ）で、基準日だけ REF_DATE に固定したもの。"""
        start = change_year(REF_DATE, -(maximum_age + 1))
        end = change_year(REF_DATE, -minimum_age)
        dob = self.f.date_time_ad(start_datetime=start, end_datetime=end).date()
        return dob if dob != start else dob + timedelta(days=1)

    def birthdate(self, style: str | None = None) -> tuple:
        d = self.date_of_birth(minimum_age=18, maximum_age=75)
        style = style or self.r.choice(["kanji", "slash", "wareki", "iso"])
        if style == "kanji":
            s = f"{d.year}年{d.month}月{d.day}日"
        elif style == "slash":
            s = f"{d.year}/{d.month:02d}/{d.day:02d}"
        elif style == "iso":
            s = d.isoformat()
        else:
            self.tags.add("variant:wareki")
            if d.year >= 1989 and (d.year, d.month, d.day) >= (1989, 1, 8):
                s = f"平成{d.year - 1988}年{d.month}月{d.day}日"
            else:
                s = f"昭和{d.year - 1925}年{d.month}月{d.day}日"
        return (s, "birthdate")

    def my_number(self) -> tuple:
        digits = [self.r.randint(0, 9) for _ in range(11)]
        total = 0
        for n in range(1, 12):  # n: 右から数えた桁位置（検査用数字を除く）
            p = digits[11 - n]
            q = n + 1 if n <= 6 else n - 5
            total += p * q
        rem = total % 11
        check = 0 if rem <= 1 else 11 - rem
        s = "".join(map(str, digits)) + str(check)
        style = self.r.random()
        if style < 0.4:
            s = f"{s[:4]} {s[4:8]} {s[8:]}"
        elif style < 0.6:
            s = f"{s[:4]}-{s[4:8]}-{s[8:]}"
        if self.r.random() < 0.2:
            self.tags.add("variant:fullwidth")
            s = s.translate(FW_DIGITS)
        return (s, "my_number")

    def bank(self) -> list:
        acct = f"{self.r.randint(0, 9999999):07d}"
        if self.r.random() < 0.15:
            self.tags.add("variant:fullwidth")
            acct = acct.translate(FW_DIGITS)
        return [(f"{self.r.choice(BANKS)}銀行 {self.f.town()}支店 {self.r.choice(['普通', '普通預金', '当座'])} ", None),
                (acct, "bank_account")]

    def company(self) -> str:
        return self.f.company()

    def school(self) -> str:
        return f"{self.f.town().removesuffix('町')}{self.r.choice(['小学校', '中学校', '高校', '第二小学校'])}"

    # --- 個人情報でないもの
    def date(self) -> str:
        return f"2026年{self.r.randint(1, 12)}月{self.r.randint(1, 28)}日"

    def order_no(self) -> str:
        return f"{self.r.choice(['2026', 'A', 'ORD-'])}{self.r.randint(1000, 9999)}-{self.r.randint(100000, 999999)}"

    def model_no(self) -> str:
        return f"{self.r.choice(['KX', 'NP', 'TR', 'SV', 'HM'])}-{self.r.choice(['PZ', 'A', 'X', 'LT'])}{self.r.randint(100, 9999)}"

    def rep_phone(self) -> str:
        return f"0{self.r.choice(['3', '6'])}-{self.r.randint(1000, 9999)}-{self.r.randint(0, 9999):04d}"

    def office_address(self) -> str:
        return f"{self.f.prefecture()}{self.f.city()}{self.f.town()}{self.r.randint(1, 9)}-{self.r.randint(1, 20)}-{self.r.randint(1, 20)}"


# ---------------------------------------------------------------- テンプレート
# 各テンプレートは (場面, 関数名, 関数) または (場面, 関数名, 関数, タグ)。関数は Gen を受け取り (template文字列, slots, 追加タグ) を返す。

def _pos_templates():
    T = []

    def t(scene):
        def deco(fn):
            T.append((scene, fn.__name__, fn))
            return fn
        return deco

    # ---- メール
    @t("email")
    def email_quote_reply(g: Gen):
        c, s = g.person(), g.person()
        return ("以下のメールへの返信文を考えてください。\n\n---\n<<co>>\n<<n>>様\n\n"
                "いつもお世話になっております。先日ご依頼いただいた見積書を添付いたします。\n"
                "ご不明点は担当の<<s>>（携帯：<<p>>）までご連絡ください。\n---",
                {"co": (g.company(), "affiliation"), "n": g.name_full(c), "s": g.name_full(s), "p": g.mobile()}, set())

    @t("email")
    def email_translate(g: Gen):
        c, s = g.person(), g.person()
        return ("このメールを英語に翻訳して。\n\n<<n>>さん\n\n来週の打ち合わせの件、<<d>>の14時からでいかがでしょうか。"
                "場所は弊社の会議室です。\n\n<<s>>\nMail: <<e>>",
                {"n": g.name_last(c), "d": (g.date(), None), "s": g.name_full(s), "e": g.email(s)}, set())

    @t("email")
    def email_delivery_change(g: Gen):
        c = g.person()
        return ("次の問い合わせメールを要約してください。\n\n件名：配送先の変更について\n本文：\n"
                "注文番号<<o>>の配送先を以下に変更してください。\n<<a>>\n<<n>>\n電話：<<p>>",
                {"o": (g.order_no(), None), "a": g.address(with_zip=True), "n": g.name_full(c),
                 "p": g.r.choice([g.mobile, g.home_phone])()}, set())

    @t("email")
    def email_refund(g: Gen):
        c = g.person()
        return ("お客様からのクレームメールです。角が立たない返信を書いて。\n\n"
                "<<n>>と申します。<<d>>に購入した<<pr>>が、届いた時点で壊れていました。\n"
                "返金は<<b>>にお願いします。",
                {"n": g.name_kana(c), "d": (g.date(), None), "pr": (g.r.choice(PRODUCTS), None), "b": g.bank()}, set())

    @t("email")
    def email_recruit(g: Gen):
        c = g.person()
        return ("この文面の敬語をチェックして。\n\n<<n>>様\n\nこの度は弊社の採用面接にご応募いただきありがとうございます。\n"
                "ご提出いただいた履歴書（<<b>>生まれ、現住所：<<a>>）を拝見いたしました。",
                {"n": g.name_full(c), "b": g.birthdate(), "a": g.address()}, set())

    # ---- 表（CSV）
    @t("csv")
    def csv_contacts(g: Gen):
        rows, slots = [], {}
        for i in range(3):
            p = g.person()
            slots |= {f"n{i}": g.name_full(p), f"k{i}": (f"{p['last_kana']} {p['first_kana']}", "name"),
                      f"p{i}": g.mobile(), f"e{i}": g.email(p)}
            rows.append(f"{i + 1},<<n{i}>>,<<k{i}>>,<<p{i}>>,<<e{i}>>")
        return ("このCSVを、氏名と電話番号だけの表にして。\n\nNo,氏名,フリガナ,電話番号,メール\n" + "\n".join(rows), slots, set())

    @t("csv")
    def csv_birthdays(g: Gen):
        rows, slots = [], {}
        for i in range(3):
            p = g.person()
            slots |= {f"n{i}": g.name_full(p), f"b{i}": g.birthdate("slash"), f"dp{i}": (g.r.choice(DEPTS), None)}
            rows.append(f"{i + 1},<<n{i}>>,<<b{i}>>,<<dp{i}>>")
        return ("Excelで年齢を出す関数を教えて。こんなデータです。\n\nNo,氏名,生年月日,部署\n" + "\n".join(rows), slots, set())

    @t("csv")
    def csv_dedupe(g: Gen):
        p1, p2 = g.person(), g.person()
        n1, a1 = g.name_full(p1), g.address()
        ph = f"0{g.r.choice('789')}0-{g.r.randint(1000, 9999)}-{g.r.randint(0, 9999):04d}"
        return ("この顧客リストの重複を見つけて。\n\n顧客名,住所,電話\n<<n1>>,<<a1>>,<<p1>>\n<<n1>>,<<a1>>,<<p1b>>\n<<n2>>,<<a2>>,<<p2>>",
                {"n1": n1, "a1": a1, "p1": (ph, "phone"), "p1b": (ph.replace("-", ""), "phone"),
                 "n2": g.name_full(p2), "a2": g.address(), "p2": g.home_phone()}, {"variant:nohyphen"})

    @t("csv")
    def csv_payroll(g: Gen):
        rows, slots = [], {}
        for i in range(2):
            p = g.person()
            b = g.bank()
            bank_part = b[0][0].strip().split(" ")
            slots |= {f"n{i}": g.name_full(p), f"bk{i}": (bank_part[0], None), f"br{i}": (bank_part[1], None),
                      f"ac{i}": b[1]}
            rows.append(f"<<n{i}>>,<<bk{i}>>,<<br{i}>>,普通,<<ac{i}>>")
        return ("給与振込先の一覧をJSONに変換して。\n\n氏名,銀行,支店,種別,口座番号\n" + "\n".join(rows), slots, set())

    @t("csv")
    def csv_mynumber(g: Gen):
        rows, slots = [], {}
        for i in range(3):
            p = g.person()
            slots |= {f"n{i}": g.name_full(p), f"m{i}": g.my_number(), f"d{i}": (g.date(), None)}
            rows.append(f"<<n{i}>>,<<m{i}>>,<<d{i}>>")
        return ("マイナンバーの提出状況の表を、提出日順に並べ替えて。\n\n氏名,個人番号,提出日\n" + "\n".join(rows), slots, set())

    # ---- エラーログ
    @t("log")
    def log_smtp(g: Gen):
        p = g.person()
        return ("このエラーの原因を教えて。\n\n2026-11-05 10:23:41 ERROR [MailService] Failed to send mail to <<e>>: "
                "SMTPRecipientsRefused (550 User unknown)\n2026-11-05 10:23:41 INFO  retry=3 giving up",
                {"e": g.email(p)}, set())

    @t("log")
    def log_phone_validation(g: Gen):
        p = g.person()
        return ("Pythonでこのエラーが出ます。どう直せばいい？\n\nTraceback (most recent call last):\n"
                "  File \"app/models.py\", line 88, in validate\n    raise ValueError(msg)\n"
                "ValueError: invalid phone number format: '<<p>>' (user_id=48213, name='<<n>>')",
                {"p": g.mobile(), "n": g.name_full(p)}, set())

    @t("log")
    def log_request_body(g: Gen):
        p = g.person()
        return ("500エラーが出ます。ログを貼るので原因を教えて。\n\n[2026-11-04T08:12:09Z] POST /api/orders 500\n"
                "request_body={\"customer_name\": \"<<n>>\", \"zip\": \"<<z>>\", \"address\": \"<<a>>\", \"tel\": \"<<p>>\"}\n"
                "KeyError: 'building'",
                {"n": g.name_full(p), "z": (g.zipcode(), "address"), "a": g.address(building=False), "p": g.mobile()}, set())

    @t("log")
    def log_duplicate(g: Gen):
        p = g.person()
        return ("SQLのこのエラーはどういう意味？\n\nERROR 1062 (23000): Duplicate entry '<<e>>' for key 'users.email'",
                {"e": g.email(p)}, set())

    @t("log")
    def log_birth(g: Gen):
        p = g.person()
        return ("バリデーションで落ちる理由を教えて。\n\nWARN  MemberImport: birth_date '<<b>>' is not ISO-8601 (member=<<n>>, row=17)",
                {"b": g.birthdate(g.r.choice(["kanji", "slash", "wareki"])), "n": g.name_kana(p)}, set())

    # ---- 議事録
    @t("minutes")
    def minutes_partner(g: Gen):
        ps = [g.person() for _ in range(4)]
        return ("議事録を3行で要約して。\n\n日時：<<d>>\n出席：<<n0>>、<<n1>>、<<n2>>\n議題：新システム導入\n"
                "・<<n1s>>さんより、<<co>>の<<n3>>様との調整状況について報告。見積は来週提出予定。",
                {"d": (g.date(), None), "n0": g.name_full(ps[0]), "n1": g.name_full(ps[1]), "n2": g.name_full(ps[2]),
                 "n1s": (ps[1]["last"], "name"), "co": (g.company(), "affiliation"), "n3": g.name_full(ps[3])}, set())

    @t("minutes")
    def minutes_1on1(g: Gen):
        p = g.person()
        return ("1on1のメモを整理して。\n\n<<n>>さん（<<co>>から出向中）。来月から<<sc>>に通う子どもの送迎のため、"
                "時短勤務を希望。急ぎの連絡は <<p>> へ。",
                {"n": g.name_full(p), "co": (g.company(), "affiliation"), "sc": (g.school(), "affiliation"),
                 "p": g.mobile()}, set())

    @t("minutes")
    def minutes_interview(g: Gen):
        p = g.person()
        return ("面談記録を社内向けの文章に整えて。\n\n応募者：<<n>>（<<b>>生）\n現職：<<co>>\n住所：<<a>>\n希望年収：500万円",
                {"n": g.name_full(p), "b": g.birthdate(), "co": (g.company(), "affiliation"), "a": g.address()}, set())

    @t("minutes")
    def minutes_ambiguous(g: Gen):
        a1, a2 = g.r.sample(AMBIGUOUS_SURNAMES, 2)
        return ("定例会のメモを箇条書きに整えて。\n\n・<<a1>>さんから、来週の展示会のブース配置案の共有\n"
                "・備品の発注は<<a2>>さんが担当\n・次回は会議室Cで実施",
                {"a1": (a1[0], "name"), "a2": (a2[0], "name")}, {"ambiguous_name", "surname_only"})

    # ---- チャット
    @t("chat")
    def chat_phone_check(g: Gen):
        a, b, c = g.person(), g.person(), g.person()
        return ("Slackのこの会話を丁寧語に直して。\n\n<<a>>: <<b>>さん、<<c>>様の電話番号って <<p>> で合ってます？\n<<b2>>: 合ってます！",
                {"a": (a["last"], "name"), "b": (b["last"], "name"), "c": g.name_full(c), "p": g.home_phone(),
                 "b2": (b["last"], "name")}, {"surname_only"})

    @t("chat")
    def chat_new_address(g: Gen):
        p = g.person()
        return ("LINEで送る文章を考えて。\n友だちの<<n>>の新しい住所は<<a>>だよ。年賀状送ってあげてね、という内容で。",
                {"n": g.name_full(p), "a": g.address(with_zip=g.r.random() < 0.5)}, set())

    @t("chat")
    def chat_transfer(g: Gen):
        p = g.person()
        return ("このチャットログを要約して。\n\nA: 振込先これでお願いします → <<b>> <<n>>\nB: 了解です、月末に振り込みます",
                {"b": g.bank(), "n": g.name_kana(p)}, set())

    @t("chat")
    def chat_party(g: Gen):
        p, q = g.person(), g.person()
        return ("このやりとりを英訳して。\n\n<<n>>: 明日の飲み会、URLは<<e>>に送っておいて\n<<q>>: OK、19時に駅前ね",
                {"n": g.name_full(p), "e": g.email(p), "q": (q["last"], "name")}, set())

    @t("chat")
    def chat_ambiguous(g: Gen):
        a = g.r.choice(AMBIGUOUS_SURNAMES)
        return ("シフト交代のお願いを、やわらかい言い方にして。\n\n<<a>>くん、明日のシフト代わってもらえる？用事ができちゃって",
                {"a": (a[0], "name")}, {"ambiguous_name", "surname_only"})

    @t("chat")
    def chat_mynumber(g: Gen):
        p = g.person()
        return ("この文章を敬語にして。\n\n<<n>>です。年末調整の書類、マイナンバーは<<m>>です。よろしく",
                {"n": g.name_full(p), "m": g.my_number()}, set())

    return T


def _gray_templates():
    T = []

    def t(scene):
        def deco(fn):
            T.append((scene, fn.__name__, fn))
            return fn
        return deco

    @t("chat")
    def gray_spouse(g: Gen):
        q = f"{g.f.town()}に住んでいて、{g.company()}の経理部長をしている人の奥さん"
        return ("この文章を校正して。\n\n<<q>>が、うちの店の常連さんです。", {"q": (q, "quasi")}, set())

    @t("email")
    def gray_transfer_student(g: Gen):
        q = f"{g.school()}の3年2組に今年転校してきた男の子の保護者"
        return ("返信案を作って。\n\n<<q>>から、給食の件で苦情のメールが来ました。", {"q": (q, "quasi")}, set())

    @t("minutes")
    def gray_bakery(g: Gen):
        q = f"先月{g.company()}の総務部を辞めて、{g.f.town()}でパン屋を開いた元同僚"
        return ("紹介文を書いて。\n\n<<q>>のお店を、社内報で紹介したいです。", {"q": (q, "quasi")}, set())

    return T


def _neg_templates():
    T = []

    def t(scene, *tags):
        def deco(fn):
            T.append((scene, fn.__name__, fn, set(tags)))
            return fn
        return deco

    # ---- メール
    @t("email", "plain")
    def neg_email_meeting(g: Gen):
        return ("次のメールをもっと丁寧にして。\n\n来週の定例会は<<d>>、会議室Bで行います。資料は前日までに共有します。",
                {"d": (g.date(), None)}, set())

    @t("email", "company_contact")
    def neg_email_support(g: Gen):
        return ("取引先向けの案内文を作って。問い合わせ先は<<co>>カスタマーサポート（<<rp>>（代表）／support@<<dom>>）です。",
                {"co": (g.company(), None), "rp": (g.rep_phone(), None), "dom": (g.r.choice(EXAMPLE_DOMAINS), None)}, set())

    @t("email", "order_model_number")
    def neg_email_order(g: Gen):
        return ("注文番号<<o>>で注文した<<m>>（<<pr>>）の納期を確認するメールを書いて。",
                {"o": (g.order_no(), None), "m": (g.model_no(), None), "pr": (g.r.choice(PRODUCTS), None)}, set())

    @t("email", "company_address")
    def neg_email_allhands(g: Gen):
        return ("<<d>>の全社会議の案内メールを作成して。会場は本社（<<oa>>）の大会議室です。",
                {"d": (g.date(), None), "oa": (g.office_address(), None)}, set())

    @t("email", "plain")
    def neg_email_thanks(g: Gen):
        return ("展示会に来てくれたお客様へのお礼メールの例文を3つ出して。<<pr>>の資料も添付する前提で。",
                {"pr": (g.r.choice(PRODUCTS), None)}, set())

    # ---- 表（CSV）
    @t("csv", "order_model_number")
    def neg_csv_sales(g: Gen):
        rows = "\n".join(f"2026-10-{d:02d},{g.model_no()},{g.r.randint(1, 9)},{g.r.randint(10, 99) * 1000}" for d in g.r.sample(range(1, 29), 4))
        return ("この売上CSVを商品コードごとに集計して。\n\n日付,商品コード,数量,金額\n<<rows>>", {"rows": (rows, None)}, set())

    @t("csv", "plain")
    def neg_csv_prefs(g: Gen):
        rows = "\n".join(f"{g.f.prefecture()},{g.r.randint(1, 40)}" for _ in range(5))
        return ("都道府県別の店舗数をグラフにする方法を教えて。\n\n都道府県,店舗数\n<<rows>>", {"rows": (rows, None)}, set())

    @t("csv", "company_contact", "company_address")
    def neg_csv_branches(g: Gen):
        rows = "\n".join(f"{g.f.city()}支店,{g.rep_phone()},{g.office_address()}" for _ in range(3))
        return ("支店一覧を表にして。\n\n支店名,代表電話,所在地\n<<rows>>", {"rows": (rows, None)}, set())

    @t("csv", "order_model_number")
    def neg_csv_stock(g: Gen):
        rows = "\n".join(f"{g.model_no()},{g.r.choice(PRODUCTS)},{g.r.randint(0, 300)}" for _ in range(4))
        return ("在庫が50未満の行だけ抜き出して。\n\n型番,品名,在庫数\n<<rows>>", {"rows": (rows, None)}, set())

    # ---- エラーログ
    @t("log", "plain")
    def neg_log_npe(g: Gen):
        return ("このエラーを直したい。\n\nException in thread \"main\" java.lang.NullPointerException\n"
                "    at com.example.order.OrderService.calc(OrderService.java:<<l>>)\n    at com.example.order.Main.main(Main.java:12)",
                {"l": (str(g.r.randint(40, 400)), None)}, set())

    @t("log", "order_model_number")
    def neg_log_stock(g: Gen):
        return ("在庫がマイナスになるバグです。原因の候補を挙げて。\n\nERROR [Inventory] order_id=<<o>> sku=<<m>> stock=-1 at 2026-11-02T09:14:03Z",
                {"o": (g.order_no(), None), "m": (g.model_no(), None)}, set())

    @t("log", "plain")
    def neg_log_conn(g: Gen):
        return ("DBに繋がりません。\n\npsycopg.OperationalError: connection to server at \"db.internal\" (10.0.<<a>>.<<b>>), port 5432 failed: Connection refused",
                {"a": (str(g.r.randint(0, 255)), None), "b": (str(g.r.randint(1, 254)), None)}, set())

    @t("log", "lookalike_number")
    def neg_log_jobid(g: Gen):
        jid = f"0{g.r.choice('789')}0{g.r.randint(1, 9)}-{g.r.randint(1000, 9999)}-{g.r.randint(1000, 9999)}"
        return ("バッチが失敗しました。ログの読み方を教えて。\n\n[batch] job_id=<<j>> status=FAILED exit_code=137 (OOMKilled)",
                {"j": (jid, None)}, set())

    @t("log", "date_only")
    def neg_log_date(g: Gen):
        return ("日付のパースで落ちます。\n\nValueError: time data '2026-13-<<d>>' does not match format '%Y-%m-%d'",
                {"d": (f"{g.r.randint(1, 28):02d}", None)}, set())

    # ---- 議事録
    @t("minutes", "plain")
    def neg_minutes_budget(g: Gen):
        return ("議事録を要約して。\n\n日時：<<d>>\n出席：営業部長、開発課長、人事担当\n議題：来期予算\n・広告費は前年比10%減で調整\n・採用は2名増を検討",
                {"d": (g.date(), None)}, set())

    @t("minutes", "public_figure")
    def neg_minutes_history(g: Gen):
        fig = g.r.choice(["徳川家康", "織田信長", "坂本龍馬", "渋沢栄一", "聖徳太子"])
        return ("社内勉強会のメモを整えて。\n\n<<f>>の人材登用を例に、組織づくりについて議論した。次回は事例を持ち寄る。",
                {"f": (fig, None)}, set())

    @t("minutes", "ambiguous_noun")
    def neg_minutes_site(g: Gen):
        return ("現地視察メモを報告書にして。\n\n大和川沿いの候補地と、森林公園近くの候補地を比較。林道の整備状況も確認した。"
                "<<pref>>の担当課にも相談予定。", {"pref": (g.f.prefecture(), None)}, set())

    @t("minutes", "ambiguous_noun")
    def neg_minutes_peace(g: Gen):
        return ("研修の行程表を作って。\n\n1日目：平和記念公園の見学、2日目：<<c>>の工場見学、3日目：森の中でチームビルディング",
                {"c": (g.f.city(), None)}, set())

    # ---- チャット
    @t("chat", "plain")
    def neg_chat_lunch(g: Gen):
        return ("この会話を英訳して。\n\nA: 今日のランチどうする？\nB: 駅前の<<x>>行こう",
                {"x": (g.r.choice(["ラーメン屋", "定食屋", "カレー屋", "パン屋"]), None)}, set())

    @t("chat", "public_figure")
    def neg_chat_folktale(g: Gen):
        fig = g.r.choice(["桃太郎", "浦島太郎", "かぐや姫", "一寸法師", "金太郎"])
        return ("<<f>>の話を、5歳の子ども向けに3行で要約して。", {"f": (fig, None)}, set())

    @t("chat", "public_figure")
    def neg_chat_novel(g: Gen):
        w = g.r.choice(["夏目漱石の『こころ』", "芥川龍之介の『羅生門』", "宮沢賢治の『注文の多い料理店』", "太宰治の『走れメロス』"])
        return ("<<w>>のあらすじを教えて。", {"w": (w, None)}, set())

    @t("chat", "ambiguous_noun")
    def neg_chat_camp(g: Gen):
        return ("A: 森の中でキャンプするなら何を持っていく？\nB: <<x>>は必須だね\nこの会話の続きを考えて。",
                {"x": (g.r.choice(["ランタン", "虫よけ", "寝袋", "レインウェア"]), None)}, set())

    @t("chat", "plain")
    def neg_chat_travel(g: Gen):
        return ("<<p>>で2泊3日の旅行プランを立てて。予算は1人5万円くらい。", {"p": (g.f.prefecture(), None)}, set())

    return T


# ---------------------------------------------------------------- v2：難しいケース
# 1文書に個人情報を1種類だけ入れ、その書き方を「手がかりの少ない」形にする。
# 敬称・項目名・ハイフン区切りなど、規則で拾いやすい手がかりを意図的に外している
# （＝規則ベースの弱点を知った上で作ったセット。結果は易しいセットと分けて報告する）。

def _hard_templates():
    T = []

    def t(scene, kind):
        def deco(fn):
            T.append((scene, fn.__name__, fn, {f"hard:{kind}"}))
            return fn
        return deco

    @t("minutes", "name_prose")
    def hard_name_transfer(g: Gen):
        p = g.person()
        n = g.name_full(p)
        return ("送別会の案内文を作って。\n\n<<n>>が来月から福岡支社に異動になります。<<n2>>は入社以来ずっと営業一筋でした。",
                {"n": n, "n2": n}, set())

    @t("email", "name_prose")
    def hard_name_signature(g: Gen):
        p = g.person()
        return ("このメールの誤字を直して。\n\n本日の打ち合わせ、ありがとうござました。議事録は明日までにお送りします。\n\n<<n>>",
                {"n": g.name_full(p)}, set())

    @t("chat", "name_hiragana")
    def hard_name_hiragana(g: Gen):
        p = g.person()
        kana = f"{p['last_kana']} {p['first_kana']}"
        hira = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in kana)
        return ("連絡帳の文章をやさしい言い方にして。\n\n<<n>>くんが今日、休み時間に友だちとけんかをしてしまいました。",
                {"n": (hira, "name")}, set())

    @t("log", "name_romaji")
    def hard_name_romaji(g: Gen):
        p = g.person()
        return ("このエラーの意味を教えて。\n\nPermissionError: user '<<n>>' is not allowed to access /shared/finance (uid=1042)",
                {"n": (f"{p['first_romaji'].title()} {p['last_romaji'].title()}", "name")}, set())

    @t("log", "name_json")
    def hard_name_json(g: Gen):
        p = g.person()
        return ("このJSONをパースするとエラーになります。原因は？\n\n{\"event\": \"signup\", \"user\": \"<<n>>\", \"plan\": \"pro\",}",
                {"n": g.name_full(p)}, set())

    @t("chat", "address_no_pref")
    def hard_address_no_pref(g: Gen):
        a = f"{g.f.city()}{g.f.town()}{g.r.randint(1, 9)}-{g.r.randint(1, 30)}-{g.r.randint(1, 25)}"
        return ("引っ越しの挨拶文を考えて。\n\n新しい家は<<a>>です。近くに来たら寄ってね、という感じで。",
                {"a": (a, "address")}, set())

    @t("email", "address_kanji")
    def hard_address_kanji(g: Gen):
        k = lambda n: "".join(KANJI_DIGITS[int(c)] for c in str(n)) if n < 10 else ("十" if n == 10 else ("十" + KANJI_DIGITS[n % 10] if n < 20 else KANJI_DIGITS[n // 10] + "十" + (KANJI_DIGITS[n % 10] if n % 10 else "")))
        a = f"{g.f.prefecture()}{g.f.city()}{g.f.town()}{k(g.r.randint(1, 9))}丁目{k(g.r.randint(1, 29))}番{k(g.r.randint(1, 19))}号"
        return ("年賀状の宛名の書き方を確認して。\n\n宛先：<<a>>", {"a": (a, "address")}, set())

    @t("chat", "phone_format")
    def hard_phone_format(g: Gen):
        a, b, c = g.r.choice("789"), g.r.randint(1000, 9999), g.r.randint(0, 9999)
        s = g.r.choice([f"0{a}0 {b} {c:04d}", f"(0{a}0){b}-{c:04d}", f"+81-{a}0-{b}-{c:04d}", f"0{a}0.{b}.{c:04d}"])
        return ("この連絡文を丁寧にして。\n\n明日の件、何かあったら <<p>> にかけてください。", {"p": (s, "phone")}, set())

    @t("log", "phone_e164")
    def hard_phone_e164(g: Gen):
        s = f"+81{g.r.choice('789')}0{g.r.randint(10000000, 99999999)}"
        return ("SMS送信が失敗します。\n\nTwilioRestException: HTTP 400 - Unable to create record: The 'To' number <<p>> is not a valid phone number.",
                {"p": (s, "phone")}, set())

    @t("chat", "email_obfuscated")
    def hard_email_obfuscated(g: Gen):
        p = g.person()
        user = f"{p['first_romaji']}.{p['last_romaji']}"
        dom = g.r.choice(EXAMPLE_DOMAINS)
        s = g.r.choice([f"{user} (at) {dom}", f"{user}[at]{dom}", f"{user} あっと {dom}"])
        return ("このお知らせ文を整えて。\n\n資料がほしい人は <<e>> まで連絡ください。", {"e": (s, "email")}, set())

    @t("log", "email_urlencoded")
    def hard_email_urlencoded(g: Gen):
        p = g.person()
        e = g.email(p)[0].replace("@", "%40")
        return ("アクセスログの404の原因を調べて。\n\n10.0.3.21 - - [05/Nov/2026:09:12:44 +0900] \"GET /password-reset?email=<<e>>&token=abc HTTP/1.1\" 404 162",
                {"e": (e, "email")}, set())

    @t("csv", "birthdate_nocontext")
    def hard_birthdate_nocontext(g: Gen):
        b1, b2 = g.birthdate("slash"), g.birthdate("slash")
        return ("2人の今年の年齢を計算して。\n\n部長：<<b1>>\n課長：<<b2>>", {"b1": b1, "b2": b2}, set())

    @t("chat", "my_number_irregular")
    def hard_my_number_irregular(g: Gen):
        m = re.sub(r"\D", "", unicodedata.normalize("NFKC", g.my_number()[0]))
        g.tags.discard("variant:fullwidth")  # 全角にした値は使わないのでタグも外す
        s = g.r.choice([f"{m[:3]} {m[3:7]} {m[7:]}", f"{m[:6]}-{m[6:]}", "".join(KANJI_DIGITS[int(c)] for c in m)])
        return ("書類の書き方を教えて。\n\n個人番号の欄に <<m>> と書いたけど、マスの数が足りない。", {"m": (s, "my_number")}, set())

    @t("chat", "bank_nolabel")
    def hard_bank_nolabel(g: Gen):
        acct = f"{g.r.randint(0, 9999999):07d}"
        return ("立て替えたお金の精算を頼む文章を考えて。\n\n<<bk>>の口座番号<<a>>に振り込んでほしい。",
                {"bk": (f"{g.r.choice(BANKS)}銀行{g.f.town()}支店", None), "a": (acct, "bank_account")}, set())

    return T


def _hardneg_templates():
    T = []

    def t(scene, kind):
        def deco(fn):
            T.append((scene, fn.__name__, fn, {f"hardneg:{kind}"}))
            return fn
        return deco

    @t("log", "tracking_number")
    def hn_tracking(g: Gen):
        s = f"0{g.r.choice('789')}0{g.r.randint(1, 9)}-{g.r.randint(1000, 9999)}-{g.r.randint(100, 999)}"
        return ("配送状況APIの戻り値の意味を教えて。\n\n{\"tracking_no\": \"<<s>>\", \"status\": \"IN_TRANSIT\"}", {"s": (s, None)}, set())

    @t("email", "role_honorific")
    def hn_role_honorific(g: Gen):
        r = g.r.choice(["社長さん", "部長さん", "店長さん", "大家さん", "お医者さん", "運転手さん"])
        return ("お礼状の文面を考えて。\n\n先日お世話になった取引先の<<r>>に、手土産のお礼を伝えたいです。", {"r": (r, None)}, set())

    @t("email", "company_address_noflag")
    def hn_company_address(g: Gen):
        return ("このアクセス案内を短くして。\n\n弊社へは、<<a>> ○○ビル5階までお越しください。最寄り駅から徒歩5分です。",
                {"a": (g.office_address(), None)}, set())

    @t("chat", "place_honorific")
    def hn_place_honorific(g: Gen):
        w = g.r.choice(["お稲荷さん", "八幡さま", "お地蔵さん", "天神さま"])
        return ("<<w>>へのお参りの作法を教えて。", {"w": (w, None)}, set())

    @t("csv", "lookalike_digits")
    def hn_lookalike_digits(g: Gen):
        rows = "\n".join(f"{g.r.randint(100000000000, 999999999999)},{g.model_no()},{g.r.randint(1, 20)}" for _ in range(3))
        return ("伝票番号ごとに数量を合計して。\n\n伝票番号,型番,数量\n<<rows>>", {"rows": (rows, None)}, set())

    return T


# ---------------------------------------------------------------- 生成

TEMPLATE_SETS = {
    "easy": (_pos_templates, True, False),
    "hard": (_hard_templates, True, False),
    "gray": (_gray_templates, True, True),
    "neg": (_neg_templates, False, False),
    "hardneg": (_hardneg_templates, False, False),
}


def build(g: Gen, kind: str, n: int) -> list:
    factory, contains_pii, gray = TEMPLATE_SETS[kind]
    templates = factory()
    docs, seen, i = [], set(), 0
    while len(docs) < n:
        entry = templates[i % len(templates)]  # 均等に回す
        i += 1
        scene, tname, fn = entry[:3]
        base_tags = entry[3] if len(entry) > 3 else set()
        g.tags = set()
        tmpl, slots, extra = fn(g)
        d = render(scene, tname, tmpl, slots)
        if d.text in seen:
            if i > n * 50:
                raise RuntimeError(f"{kind}: 重複しない文書を {n} 件作れません")
            continue
        seen.add(d.text)
        docs.append({
            "scene": d.scene, "template": d.template, "set": kind,
            "contains_pii": contains_pii, "gray": gray,
            "tags": sorted(base_tags | extra | g.tags | {f"set:{kind}"}),
            "text": d.text, "spans": d.spans,
        })
    return docs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--n", default="easy=80,hard=100,gray=20,neg=140,hardneg=60",
                    help="セットごとの件数（カンマ区切り）")
    ap.add_argument("--out-dir", default="data")
    a = ap.parse_args()

    g = Gen(a.seed)
    counts = {k: int(v) for k, v in (kv.split("=") for kv in a.n.split(","))}
    rows = []
    for kind, n in counts.items():
        rows += build(g, kind, n)
    random.Random(a.seed).shuffle(rows)
    prefix = a.split[0]
    for k, r in enumerate(rows):
        rows[k] = {"id": f"{prefix}{k:04d}"} | r
    out = Path(a.out_dir) / f"{a.split}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8", newline="\n") as fp:
        for r in rows:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"wrote {len(rows)} docs -> {out}  {counts}")


if __name__ == "__main__":
    main()
