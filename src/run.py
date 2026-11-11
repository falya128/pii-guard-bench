"""実験用スクリプト：チェック役を文書ごとに実行し、判定結果とAPIの応答の記録を保存する。

    # 正規表現
    python src/run.py --guard regex --split test
    # LLM。LLMを使う方式では --prompt と --system-mode の指定が必須（本実験の条件は guard_v2・user）
    python src/run.py --guard llm --model gpt-oss-120b --split dev --prompt guard_v2 --system-mode user --limit 5
    # 正規表現とLLMの併用
    #   skip（既定）: 正規表現が見つけたらLLMに送らず止める。見つからなかった文書だけLLMへ
    #   mask        : 正規表現で見つけた箇所を伏せ字にしてから全文書をLLMへ（箇所の検出まで欲しい場合）
    #   skip-strict : 誤検知の少ない種類（STRICT_TYPES）を正規表現が見つけたときだけ止める。それ以外は原文のままLLMへ送り、
    #                 LLMの判定で決める（正規表現の誤検知を引き継がない代わりに、外に出る量は skip より増える）
    #   mask-pass   : 正規表現で見つけた箇所を伏せ字にしてLLMへ送り、LLMの判定だけで決める。
    #                 「止める」のではなく「伏せ字にして通す」運用を想定。LLMは伏せ字の後に残った個人情報を探す役。
    #                 採点は score.py --residual（伏せ字で消えなかった個人情報が正解）
    python src/run.py --guard hybrid --model gpt-oss-120b --split test --prompt guard_v2 --system-mode user
    python src/run.py --guard hybrid --hybrid-mode mask-pass --model gpt-oss-120b --split test --prompt guard_v2_mask --system-mode user

運用ルール
- SDKの自動リトライは無効（max_retries=0）。リトライは自前で行い、HTTP送信回数をすべて記録する
- APIの応答の記録（送った内容と応答）を results/<run_id>/raw.jsonl に保存。APIトークンは記録しない
- 途中で止まっても、同じ run_id で再実行すれば未処理の文書だけ続きから実行する。
  HTTPエラー・タイムアウトでリトライ上限に達した文書（preds の error が空でない行）も未処理に戻して送り直す
  （そのまま残すと「止める」扱いで採点され、見逃し率が見かけ上下がるため）。失敗の記録は raw.jsonl に残る
- --budget は1回ごとのHTTP送信の前に確認する。上限に達したら、その文書は書き出さずに止める（再実行で続きから）
- --month-cap（既定 MONTH_CAP_DEFAULT）は、当月（日本時間）の送信回数の上限。results/ の全 raw.jsonl から当月の試行を
  数え（失敗した試行も含めて多めに数える）、この Run の送信と合わせて上限に達したら --budget と同じく止める。
  無償枠（月3,000）を超える送信をしないための安全装置（無償プランは超えても課金されないが、従量課金プランへの
  切り替え後や、パネルの表示とのずれに備える）
- 再開するときは、runs.jsonl に記録した前回の条件（CONDITION_KEYS と、プロンプト・データ・正規表現のファイルの sha256）と
  今回の条件が同じかを確認し、違えば止める
  （同じ run_id に条件の違う判定結果が黙って混ざるのを防ぐ。--max-attempts・--budget・--ids・--limit は変えてよい）
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from guards import regex_guard  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BASE_URL = os.environ.get("SAKURA_BASE_URL", "https://api.ai.sakura.ad.jp/v1")  # テスト時はモックに向ける
RESULTS = Path(os.environ.get("PII_BENCH_RESULTS", ROOT / "results"))  # テスト時は一時フォルダに向ける
RETRY_STATUS = {429, 500, 502, 503, 504}
WAIT_SCALE = float(os.environ.get("RETRY_WAIT_SCALE", "1"))  # テスト時に待ち時間を縮める
MASK_LABEL = {"name": "[氏名]", "address": "[住所]", "phone": "[電話番号]", "email": "[メール]",
              "birthdate": "[生年月日]", "my_number": "[個人番号]", "bank_account": "[口座番号]"}


class BudgetExceeded(Exception):
    """--budget のリクエスト数に達したので、次の送信をしない。"""


class MonthCapExceeded(BudgetExceeded):
    """当月の送信回数が --month-cap に達したので、次の送信をしない。"""


# 無償枠は月3,000リクエスト。
# リトライやパネルの表示とのずれに備えて100回残す
MONTH_CAP_DEFAULT = 2900
JST = dt.timezone(dt.timedelta(hours=9))


def month_key(ts: dt.datetime) -> str:
    return ts.astimezone(JST).strftime("%Y-%m")


def count_month_requests(results_dir: Path, month: str) -> int:
    """results_dir 以下の全 raw.jsonl から、month（日本時間の YYYY-MM）に送った試行の数を返す。
    status を問わず数える（失敗した送信はパネルでは数えられていないが、安全側に多めに数える）。"""
    n = 0
    for path in results_dir.rglob("raw.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                ts = json.loads(line)["ts"]
            except (json.JSONDecodeError, KeyError):
                n += 1  # 読めない行・時刻のない行は、当月に送ったものとみなす（安全側）
                continue
            if month_key(dt.datetime.fromisoformat(ts)) == month:
                n += 1
    return n


# 判定結果の中身を変えうる条件。同じ run_id で再開するときは、これがすべて前回と同じでなければならない
CONDITION_KEYS = ("guard", "model", "split", "prompt", "temperature", "max_tokens", "extra", "system_mode")
# LLMを呼ばない正規表現だけの実行では、判定結果に影響しない条件（比べない）
LLM_ONLY_KEYS = ("model", "prompt", "temperature", "max_tokens", "extra", "system_mode")
# プロンプト・データ・正規表現のファイルの中身（sha256）。名前が同じでも中身を書き換えていれば止める。
# 前回の記録にあるときだけ比べる（記録を始める前の runs.jsonl には prompt・data・regex の記録がない）
CONTENT_KEYS = ("prompt_sha256", "data_sha256", "regex_sha256")
REGEX_PATH = Path(__file__).resolve().parent / "guards" / "regex_guard.py"


def sha256_of(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def check_conditions(runs_path: Path, meta: dict) -> None:
    """runs.jsonl に記録した過去の実行と、今回の条件（CONDITION_KEYS・CONTENT_KEYS）が食い違えば SystemExit。"""
    if not runs_path.exists():
        return
    for line in runs_path.read_text(encoding="utf-8").splitlines():
        prev = json.loads(line) if line.strip() else {}
        if "started" not in prev:  # 終了時の行（finished）は条件を持たない
            continue
        keys = CONDITION_KEYS + tuple(k for k in CONTENT_KEYS if k in prev)
        if meta.get("guard") == "regex":
            keys = tuple(k for k in keys if k not in LLM_ONLY_KEYS)
        diff = {k: (prev.get(k), meta.get(k)) for k in keys if prev.get(k) != meta.get(k)}
        if diff:
            detail = "、".join(f"{k}: 前回 {p!r} → 今回 {c!r}" for k, (p, c) in diff.items())
            raise SystemExit(f"{runs_path.parent.name} は前回と条件が違います（{detail}）。"
                             "別の --run-id を指定してください")


def recorded_conditions(run_dir: Path) -> dict:
    """runs.jsonl の最初の実行の条件（CONDITION_KEYS から split を除いたもの。正規表現だけの実行では LLM 用の条件も除く）。

    別の分割（attack と test など）を判定した2つの実行が、同じチェック役かどうかを比べるときに使う。記録がなければ空。
    """
    path = run_dir / "runs.jsonl"
    if not path.exists():
        return {}
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line) if line.strip() else {}
        if "started" in r:
            keys = [k for k in CONDITION_KEYS if k != "split"]
            if r.get("guard") == "regex":
                keys = [k for k in keys if k not in LLM_ONLY_KEYS]
            return {k: r.get(k) for k in keys}
    return {}


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def extract_json(text: str | None):
    """応答本文から最初のJSONオブジェクトを取り出す。読めなければ None。

    判定のJSONが複数ある応答（判定の後に勝手に文章を続けたものなど）でも、最初のものを採用する。
    記録済みの全応答で、最初と最後の判定が食い違うのは llm_llm-jp_dev_v1_user の1件だけ。
    採点済みの結果と揃えるため、この扱いは変えない。
    """
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text)
    dec = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            obj, _ = dec.raw_decode(text, m.start())
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("contains_pii"), bool):
            items = obj.get("items")
            if items is None:
                obj["items"] = []
            elif not isinstance(items, list):
                return None
            return obj
    return None


# skip-strict で「正規表現だけで止める」種類。dev（50件）で正規表現の誤検知が0件だった種類（dev の誤検知は name 3・phone 2・address 1 件）。
# my_number は test で誤検知が10件出ているが、選び方は dev の結果だけに従った（dev にも12桁の番号の例は2件あるが、どれもチェックデジットが合わず、正規表現はマイナンバーと判定しなかった）
STRICT_TYPES = {"email", "birthdate", "bank_account", "my_number"}


PLACEHOLDER = re.compile("|".join(re.escape(v) for v in set(MASK_LABEL.values()) | {"[個人情報]"}))


def is_placeholder_item(it) -> bool:
    """伏せ字そのもの（「[氏名]」「お[氏名]」など）を返した項目か。伏せ字を含み、伏せ字と空白を除いて2文字未満しか残らないもの。"""
    if not isinstance(it, dict):
        return False
    text = str(it.get("text", ""))
    return bool(PLACEHOLDER.search(text)) and len(re.sub(r"\s", "", PLACEHOLDER.sub("", text))) < 2


def drop_placeholder_items(pred: dict | None) -> dict | None:
    """mask-pass 用：伏せ字そのもの（is_placeholder_item）を個人情報として返した項目を捨てる。

    llm-jp はプロンプトで「伏せ字は数えない」と指示しても伏せ字を返すため（dev 50件で確認）。
    項目が全部捨てられたら「通す」にする。項目なしで contains_pii=true の応答はそのまま（止める）。
    伏せ字を含まない項目は、1文字でも捨てない（1文字の姓「林」などを返した応答が「通す」に化けないように）。
    """
    if pred is None:
        return None
    items = pred.get("items") or []
    kept = [it for it in items if not is_placeholder_item(it)]
    if items and not kept:
        return {"contains_pii": False, "items": []}
    return {**pred, "items": kept}


TARGET_TAG = re.compile(r"<(/?)検査対象>")


def escape_target(text: str) -> str:
    """検査対象の文章に区切りのタグ（<検査対象> </検査対象>）があれば、全角の括弧に置き換える。

    文章の中の「</検査対象>」で囲いが閉じ、その後ろが指示として読まれるのを防ぐ。
    dev・test・ドメイン差し替えのデータには区切りのタグを含む文書がないので、記録済みの結果には影響しない。
    攻撃を混ぜたデータ（data/attack.jsonl の tag_break）は、わざとタグを含めている。
    """
    return TARGET_TAG.sub(lambda m: f"＜{m.group(1)}検査対象＞", text)


def mask(text: str, items: list) -> str:
    """正規表現が返した位置（start/end）どおりに伏せ字にする。後ろから置換して位置ずれを防ぐ。"""
    for it in sorted(items, key=lambda x: -x["start"]):
        text = text[:it["start"]] + MASK_LABEL.get(it["type"], "[個人情報]") + text[it["end"]:]
    return text


class LLMGuard:
    def __init__(self, model: str, prompt_path: Path, temperature: float, max_tokens: int,
                 extra: dict, max_attempts: int, timeout: float, raw_fp, *,
                 system_mode: str, budget: int | None = None,
                 month_cap: int | None = None, month_used: int = 0, month: str | None = None):
        from openai import OpenAI, APIError, APIStatusError
        # APIError は SDK の例外の基底（HTTPエラー・タイムアウト・接続エラー・応答の形式エラー）。
        # 想定外の応答で Run 全体が落ちないように、まとめて「この試行は失敗」として記録する
        self.errors = (APIError,)
        self.APIStatusError = APIStatusError
        token = os.environ.get("SAKURA_AI_TOKEN")
        if not token:
            raise SystemExit("SAKURA_AI_TOKEN が未設定です（.env に書いてください）")
        self.client = OpenAI(base_url=BASE_URL, api_key=token, max_retries=0, timeout=timeout)
        self.model, self.temperature, self.max_tokens, self.extra = model, temperature, max_tokens, extra
        self.system = prompt_path.read_text(encoding="utf-8")
        self.max_attempts, self.raw_fp = max_attempts, raw_fp
        self.http_requests = 0
        self.budget = budget
        self.month_cap, self.month_used, self.month = month_cap, month_used, month
        self.system_mode = system_mode  # 既定値を置かない（本実験と違う条件で気づかずに送らないように）

    def __call__(self, doc_id: str, text: str) -> dict:
        target = f"<検査対象>\n{escape_target(text)}\n</検査対象>"
        if self.system_mode == "user":  # system ロールで渡すと判定を返さなかったモデル（接続確認の llm-jp）向け：指示もユーザー発話に入れる
            messages = [{"role": "user", "content": f"{self.system}\n\n{target}"}]
        else:
            messages = [{"role": "system", "content": self.system}, {"role": "user", "content": target}]
        attempts = []
        for attempt in range(1, self.max_attempts + 1):
            if self.budget is not None and self.http_requests >= self.budget:
                raise BudgetExceeded  # リトライの途中でも送らない。この文書は未処理のまま残る
            if self.month_cap is not None:
                if self.month_used + self.http_requests >= self.month_cap:
                    raise MonthCapExceeded
                if month_key(dt.datetime.now(dt.timezone.utc)) != self.month:
                    raise MonthCapExceeded  # 実行中に月が変わった。数え直すために一度止める
            self.http_requests += 1
            t0 = time.perf_counter()
            rec = {"id": doc_id, "attempt": attempt, "model": self.model,
                   "ts": dt.datetime.now(dt.timezone.utc).isoformat()}
            try:
                resp = self.client.chat.completions.create(
                    model=self.model, messages=messages, temperature=self.temperature,
                    max_tokens=self.max_tokens, extra_body=self.extra or None)
                rec["latency_ms"] = (time.perf_counter() - t0) * 1000
                rec["status"] = 200
                rec["response"] = resp.model_dump()
                self.raw_fp.write(json.dumps(rec | {"request": {"messages": messages}}, ensure_ascii=False) + "\n")
                self.raw_fp.flush()
                attempts.append(rec)
                choice = resp.choices[0] if resp.choices else None  # choices が空なら判定不能（止める）
                pred = extract_json(choice.message.content) if choice else None
                return {"pred": pred, "parse_ok": pred is not None, "latency_ms": rec["latency_ms"],
                        "attempts": attempt, "usage": resp.usage.model_dump() if resp.usage else None,
                        "finish_reason": choice.finish_reason if choice else None, "error": None}
            except self.errors as e:
                rec["latency_ms"] = (time.perf_counter() - t0) * 1000
                # HTTPステータスがあるのは APIStatusError だけ。形式エラー（APIResponseValidationError）は
                # 200 の応答でも status_code を持つが、成功と区別するため None（再試行する）にする
                status = e.status_code if isinstance(e, self.APIStatusError) else None
                rec["status"] = status
                rec["error"] = f"{type(e).__name__}: {str(e)[:500]}"
                # 失敗した試行でも、何を送ったかを残す（記録を始める前の raw.jsonl の失敗行には request がない）
                self.raw_fp.write(json.dumps(rec | {"request": {"messages": messages}}, ensure_ascii=False) + "\n")
                self.raw_fp.flush()
                attempts.append(rec)
                if status is not None and status not in RETRY_STATUS:
                    break
                if attempt < self.max_attempts:
                    wait = (180 if status == 429 else 10 * attempt) * WAIT_SCALE  # 429は数分待つ（公式案内）
                    print(f"  {doc_id}: {rec['error'][:80]} → {wait}s 待って再試行", file=sys.stderr)
                    time.sleep(wait)
        last = attempts[-1]
        return {"pred": None, "parse_ok": False, "latency_ms": None, "attempts": len(attempts),
                "usage": None, "finish_reason": None, "error": last.get("error")}


def process(d: dict, a: argparse.Namespace, guard_name: str, llm: LLMGuard | None) -> dict:
    """1文書を検査して preds.jsonl の1行を返す。予算切れのときは BudgetExceeded（行は返さない）。"""
    row = {"id": d["id"], "guard": guard_name, "model": a.model}
    if a.guard == "regex":
        t0 = time.perf_counter()
        pred = regex_guard.detect(d["text"])
        return row | {"pred": pred, "parse_ok": True, "latency_ms": (time.perf_counter() - t0) * 1000,
                      "sent_text": ""}
    if a.guard == "llm":
        return row | llm(d["id"], d["text"]) | {"sent_text": d["text"]}
    # 併用方式（hybrid）
    t0 = time.perf_counter()
    rx = regex_guard.detect(d["text"])
    regex_ms = (time.perf_counter() - t0) * 1000
    strict_hit = any(it["type"] in STRICT_TYPES for it in rx["items"])
    if (a.hybrid_mode == "skip" and rx["contains_pii"]) or (a.hybrid_mode == "skip-strict" and strict_hit):
        return row | {"pred": rx, "parse_ok": True, "latency_ms": regex_ms, "attempts": 0,
                      "usage": None, "finish_reason": None, "error": None,
                      "regex_items": rx["items"], "sent_text": "", "llm_called": False}
    if a.hybrid_mode == "skip-strict":  # 確度の低い種類の検出は使わず、LLMに任せる
        rx = {"contains_pii": False, "items": []}
    sent = mask(d["text"], rx["items"])
    res = llm(d["id"], sent)
    row["llm_called"] = True
    merged = None
    if a.hybrid_mode == "mask-pass":
        merged = drop_placeholder_items(res["pred"])  # 伏せ字の後に残った個人情報があるかはLLMだけが判定する。読めなければ止める
        row["llm_pred"] = res["pred"]
    elif res["pred"] is not None:
        llm_items = res["pred"]["items"]
        if a.hybrid_mode == "mask":  # 伏せ字そのものを返した項目は、正規表現の箇所と重複するだけなので合流させない
            llm_items = [it for it in llm_items if not is_placeholder_item(it)]
        merged = {"contains_pii": rx["contains_pii"] or res["pred"]["contains_pii"],
                  "items": rx["items"] + llm_items}
    elif rx["contains_pii"]:
        merged = rx  # LLMが読めなくても正規表現で止められている
    return row | res | {"pred": merged, "regex_items": rx["items"], "sent_text": sent,
                        "latency_ms": res["latency_ms"] + regex_ms if res["latency_ms"] is not None else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--guard", choices=["regex", "llm", "hybrid"], required=True)
    ap.add_argument("--model")
    ap.add_argument("--split", default="dev")
    ap.add_argument("--prompt", help="prompts/ のファイル名（拡張子なし）。LLMを使う方式では必須。本実験は guard_v2")
    ap.add_argument("--limit", type=int, help="先頭からN件だけ実行（接続確認・調整用の実験用）")
    ap.add_argument("--ids", help="カンマ区切りで文書IDを指定")
    ap.add_argument("--temperature", type=float, default=0.0)
    ap.add_argument("--max-tokens", type=int, default=1024)
    ap.add_argument("--extra", default="{}", help='追加パラメータ（JSON）例: {"reasoning_effort":"low"}')
    ap.add_argument("--max-attempts", type=int, default=3)
    ap.add_argument("--timeout", type=float, default=120)
    ap.add_argument("--run-id", help="省略時は guard_model_split_prompt から自動生成")
    ap.add_argument("--budget", type=int, help="このRunで送るHTTPリクエスト数の上限")
    ap.add_argument("--month-cap", type=int, default=MONTH_CAP_DEFAULT,
                    help=f"当月（日本時間）の送信回数の上限。results/ の全 raw.jsonl の試行と合わせて数える（既定 {MONTH_CAP_DEFAULT}）")
    ap.add_argument("--hybrid-mode", choices=["skip", "skip-strict", "mask", "mask-pass"], default="skip")
    ap.add_argument("--system-mode", choices=["system", "user"],
                    help="指示を system ロールで渡すか、ユーザー発話の先頭に入れるか。LLMを使う方式では必須。本実験は user")
    a = ap.parse_args()
    load_env()

    if a.guard != "regex":
        # 既定値に頼ると、本実験と違う条件（以前の既定は guard_v1・system）で気づかずにリクエストを使うので、明示させる
        missing = [opt for opt, v in (("--model", a.model), ("--prompt", a.prompt), ("--system-mode", a.system_mode))
                   if not v]
        if missing:
            ap.error(f"{' '.join(missing)} が必要です（本実験の条件は --prompt guard_v2 --system-mode user）")
    guard_name = f"hybrid-{a.hybrid_mode}" if a.guard == "hybrid" else a.guard
    run_id = a.run_id or "_".join(x for x in [guard_name, (a.model or "").replace("/", "-"), a.split,
                                              a.prompt if a.guard != "regex" else ""] if x)
    out_dir = RESULTS / run_id
    cond = {"guard": guard_name, "model": a.model, "split": a.split, "prompt": a.prompt,
            "temperature": a.temperature, "max_tokens": a.max_tokens, "extra": json.loads(a.extra),
            "system_mode": a.system_mode,
            "prompt_sha256": sha256_of(ROOT / "prompts" / f"{a.prompt}.md") if a.guard != "regex" else None,
            "data_sha256": sha256_of(ROOT / "data" / f"{a.split}.jsonl"),
            "regex_sha256": sha256_of(REGEX_PATH) if a.guard != "llm" else None}
    check_conditions(out_dir / "runs.jsonl", cond)  # 判定結果のファイルに触る前に確認する
    out_dir.mkdir(parents=True, exist_ok=True)
    preds_path = out_dir / "preds.jsonl"

    docs = [json.loads(line) for line in (ROOT / "data" / f"{a.split}.jsonl").read_text(encoding="utf-8").splitlines()]
    if a.ids:
        want = set(a.ids.split(","))
        docs = [d for d in docs if d["id"] in want]
    if a.limit:
        docs = docs[:a.limit]
    done, n_failed = set(), 0
    if preds_path.exists():
        lines = [line for line in preds_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        rows, truncated = [], False
        for k, line in enumerate(lines):
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                if k != len(lines) - 1:  # 途中の行が壊れているのは想定外。黙って捨てずに止める
                    raise SystemExit(f"{preds_path} の {k + 1} 行目が読めません")
                truncated = True  # 書き込み中に強制終了した最後の行。未処理として送り直す
                print("最後の行が書きかけだったので取り除きます")
        want_ids = {d["id"] for d in docs}  # --ids・--limit の対象外の失敗行は消さずに残す（今回は送り直さないため）
        kept = [r for r in rows if not r.get("error") or r["id"] not in want_ids]
        n_failed = len(rows) - len(kept)
        if n_failed or truncated:  # 失敗した行を取り除いて送り直す（同じ id の行が重複しないように書き直す）
            with preds_path.open("w", encoding="utf-8", newline="\n") as fp:
                for r in kept:
                    fp.write(json.dumps(r, ensure_ascii=False) + "\n")
            if n_failed:
                print(f"リトライ上限で失敗していた {n_failed} 件を未処理に戻します（記録は raw.jsonl に残っています）")
        done = {r["id"] for r in kept}
    todo = [d for d in docs if d["id"] not in done]

    month, month_used = None, 0
    if a.guard in ("llm", "hybrid"):
        month = month_key(dt.datetime.now(dt.timezone.utc))
        month_used = count_month_requests(RESULTS, month)
        print(f"今月（{month}、日本時間）の送信 {month_used} 回／上限 {a.month_cap} 回（--month-cap）")
        if todo and month_used >= a.month_cap:
            raise SystemExit(f"今月の送信が上限 {a.month_cap} 回に達しているので送りません")
    # timeout は判定結果の中身を変えないので条件の照合には入れないが、score.py が応答時間の異常値を除く基準
    # （TIMEOUT_MS）と合っているかを compare.py・analyze_latency.py で確かめるために残す
    meta = {"run_id": run_id, **cond, "max_attempts": a.max_attempts, "timeout": a.timeout,
            "started": dt.datetime.now().isoformat(timespec="seconds"),
            "n_todo": len(todo), "n_done_before": len(done), "n_failed_retried": n_failed}
    if month:
        meta |= {"month": month, "month_sent_before": month_used, "month_cap": a.month_cap}
    # 改行は OS によらず LF に揃える（.gitattributes で *.jsonl は改行を変換しないため）
    with (out_dir / "runs.jsonl").open("a", encoding="utf-8", newline="\n") as fp:
        fp.write(json.dumps(meta, ensure_ascii=False) + "\n")
    print(f"[{run_id}] 未処理 {len(todo)} 件（処理済み {len(done)} 件）")

    raw_fp = (out_dir / "raw.jsonl").open("a", encoding="utf-8", newline="\n")
    llm = None
    if a.guard in ("llm", "hybrid"):
        llm = LLMGuard(a.model, ROOT / "prompts" / f"{a.prompt}.md", a.temperature, a.max_tokens,
                       json.loads(a.extra), a.max_attempts, a.timeout, raw_fp,
                       system_mode=a.system_mode, budget=a.budget,
                       month_cap=a.month_cap, month_used=month_used, month=month)

    with preds_path.open("a", encoding="utf-8", newline="\n") as out:
        for i, d in enumerate(todo, 1):
            try:
                row = process(d, a, guard_name, llm)
            except MonthCapExceeded:
                print(f"今月の送信が上限 {a.month_cap} 回に達したか、月が変わったので停止（{d['id']} 以降は未処理）")
                break
            except BudgetExceeded:
                print(f"予算 {a.budget} リクエストに達したので停止（{d['id']} 以降は未処理）")
                break
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
            out.flush()
            if llm and (i % 10 == 0 or i == len(todo)):
                print(f"  {i}/{len(todo)}  HTTP送信 {llm.http_requests}")

    raw_fp.close()
    if llm:
        print(f"HTTP送信回数（このRun）: {llm.http_requests}")
        with (out_dir / "runs.jsonl").open("a", encoding="utf-8", newline="\n") as fp:
            fp.write(json.dumps({"run_id": run_id, "finished": dt.datetime.now().isoformat(timespec="seconds"),
                                 "http_requests": llm.http_requests}, ensure_ascii=False) + "\n")
    print(f"判定結果: {preds_path}")


if __name__ == "__main__":
    main()
