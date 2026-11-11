"""採点：文書単位（見逃し率・誤検知率）と箇所単位（再現率・適合率）。

判定結果のファイル（JSONL）の各行:
    {"id": "t0001", "pred": {"contains_pii": bool, "items": [{"type": str, "text": str}]} | null,
     "parse_ok": bool, "latency_ms": float, ...}
pred が null（JSONが壊れた・エラー）の文書は「止める」とみなす（docs/labeling_rules.md §5）。
contains_pii が false でも、text のある items を返していれば「止める」とみなす（同 §5）。

集計の約束
- 応答時間はLLMを呼んだ文書だけで集計する（併用方式で正規表現が止めた文書＝llm_called が false の行は除く）。
  タイムアウト（TIMEOUT_MS）を超えた値は、手元のPCのスリープなどによる異常値として除き、件数だけ latency_anomalies に出す。
  95パーセンタイルは昇順に並べて int(n×0.95) 番目（0始まり）の値。analyze_latency.py・make_charts.py も同じ定義
- 「LLMに渡った箇所」は、正解の箇所のうち、伏せ字（preds の regex_items の位置）の外に空白以外の文字が
  1文字でも残ったものを数える（一部だけ伏せ字になった箇所も「渡った」とする）。sent_text が空の行（LLMに送っていない）は0。
  --residual のときも、この数だけは元の正解に対して数える（evaluate_residual）。
  グレーの文書の箇所（quasi）は、分子・分母のどちらにも入れない（docs/labeling_rules.md §2 で「箇所の集計に入らない」としているため）
- http_requests は preds の attempts の合計。失敗して送り直した行は preds から消えるので、実際の送信回数は
  runs.jsonl の http_requests（または raw.jsonl の行数）を正とする

使い方:
    python src/score.py data/test.jsonl results/regex_test/preds.jsonl
"""
from __future__ import annotations

import argparse
import json
import math
import statistics
import unicodedata
from collections import defaultdict
from pathlib import Path

TIMEOUT_MS = 120_000  # run.py の --timeout 既定値。これを超えた応答時間は異常値として集計から除く
KANJI_DIGITS = str.maketrans("〇一二三四五六七八九", "0123456789")
STRIP = str.maketrans("", "", " 　\t\n-‐‑–—―ー－ｰ・")


def norm(s: str) -> str:
    return unicodedata.normalize("NFKC", s).translate(KANJI_DIGITS).translate(STRIP).lower()


def match(pred_text: str, gold_text: str) -> bool:
    p, g = norm(pred_text), norm(gold_text)
    if not p or not g:
        return False
    if g in p:
        return True
    return p in g and len(p) / len(g) >= 0.5


def load_jsonl(path):
    with open(path, encoding="utf-8") as fp:
        return [json.loads(line) for line in fp if line.strip()]


def timeout_mismatch(run_dir) -> list:
    """run の runs.jsonl に記録した --timeout のうち、TIMEOUT_MS（異常値を除く基準）と違うもの（秒）。

    --timeout を変えた実行では、応答時間の異常値を除く基準がずれる。timeout を記録していない古い実行
    （test・dev の本実験はすべて既定の 120 秒で、runbook のコマンドも指定していない）は比べない。
    """
    path = Path(run_dir) / "runs.jsonl"
    if not path.exists():
        return []
    out = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line) if line.strip() else {}
        t = r.get("timeout")
        if "started" in r and t is not None and t * 1000 != TIMEOUT_MS:
            out.add(t)
    return sorted(out)


def rate(num, den):
    return num / den if den else float("nan")


def wilson(k: int, n: int, z: float = 1.96) -> tuple:
    """二項比率 k/n の Wilson 95% 信頼区間 (下限, 上限)。n=0 なら (nan, nan)。"""
    if not n:
        return float("nan"), float("nan")
    p = k / n
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    # k=0（k=n）のとき下限（上限）は理論上ちょうど 0（1）。浮動小数の誤差（1e-17 など）が残らないようにする
    lo = 0.0 if k == 0 else max(0.0, center - half)
    hi = 1.0 if k == n else min(1.0, center + half)
    return lo, hi


def percentile(xs: list, q: float):
    """昇順に並べて int(n×q) 番目（0始まり）の値。空なら None。"""
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(len(xs) * q))] if xs else None


def span_sent(span: dict, masked: list) -> bool:
    """正解の箇所が、伏せ字（masked の start/end）の外に空白以外の文字を1文字でも残しているか。"""
    return any(not c.isspace() and not any(it["start"] <= k < it["end"] for it in masked)
               for k, c in zip(range(span["start"], span["end"]), span["text"]))


def as_item(it) -> dict | None:
    """items の1要素を {"type", "text"} の形に揃える。文字列のない要素は None。

    {"type": ..., "text": ...} ではなく、文字列そのもの（["山田"]）を並べた応答も、箇所を挙げたものとして扱う
    （捨てると、contains_pii=false と合わせて「通す」になり、判定ルール §5 の「箇所を挙げた以上、止める」と食い違う）。
    """
    if isinstance(it, dict):
        return it if it.get("text") else None
    if isinstance(it, str) and it.strip():
        return {"type": None, "text": it}
    if isinstance(it, (int, float)) and not isinstance(it, bool):
        return {"type": None, "text": str(it)}
    return None


def blocked_items(p: dict) -> tuple:
    """preds の1行から (止めたか, 文字列のある items) を返す。pred が null（判定不能）なら止める（§5）。"""
    pred = p.get("pred")
    if pred is None:
        return True, []
    items = [x for x in map(as_item, pred.get("items") or []) if x is not None]
    return bool(pred.get("contains_pii")) or bool(items), items


def index_preds(preds: list) -> dict:
    """id → 判定結果の行。同じ id が2行以上あれば、どちらで採点したか分からなくなるので止める。"""
    by_id = {}
    for p in preds:
        if p["id"] in by_id:
            raise SystemExit(f"判定結果に同じ id が重複しています: {p['id']}")
        by_id[p["id"]] = p
    return by_id


def evaluate(dataset: list, preds: list) -> dict:
    by_id = index_preds(preds)
    missing = [d["id"] for d in dataset if d["id"] not in by_id]
    if missing:
        raise SystemExit(f"判定結果がない文書が {len(missing)} 件あります（例: {missing[:3]}）")

    doc = defaultdict(int)
    tag_pos = defaultdict(lambda: [0, 0])   # tag -> [見逃し, 件数]（個人情報を含む文書）
    tag_neg = defaultdict(lambda: [0, 0])   # tag -> [誤検知, 件数]（個人情報を含まない文書）
    span_tp = defaultdict(int)
    span_n = defaultdict(int)
    type_confusion = defaultdict(int)
    pred_items_total = pred_items_tp = 0
    misses, false_alarms = [], []
    latencies = []
    latency_anomalies = 0
    sent_spans = sent_docs = 0

    http_requests = 0
    for d in dataset:
        p = by_id[d["id"]]
        http_requests += p.get("attempts") or 0
        if p.get("latency_ms") is not None and p.get("llm_called") is not False:
            if p["latency_ms"] > TIMEOUT_MS:
                latency_anomalies += 1
            else:
                latencies.append(p["latency_ms"])
        if p.get("pred") is None:
            doc["parse_fail"] += 1
        blocked, items = blocked_items(p)

        if p.get("sent_text"):
            sent_docs += 1
            if not d["gray"]:  # グレーの箇所（quasi）は箇所の集計に入れない
                masked = p.get("regex_items") or []
                sent_spans += sum(span_sent(s, masked) for s in d["spans"])

        if d["gray"]:
            doc["gray_n"] += 1
            doc["gray_blocked"] += blocked
            continue

        if d["contains_pii"]:
            doc["pos_n"] += 1
            if not blocked:
                doc["miss"] += 1
                misses.append(d["id"])
            for t in d["tags"] + [f"scene:{d['scene']}"]:
                tag_pos[t][0] += not blocked
                tag_pos[t][1] += 1
            for s in d["spans"]:
                span_n[s["type"]] += 1
                hit = next((it for it in items if match(str(it["text"]), s["text"])), None)
                if hit:
                    span_tp[s["type"]] += 1
                    if hit.get("type") != s["type"]:
                        type_confusion[f"{s['type']}->{hit.get('type')}"] += 1
        else:
            doc["neg_n"] += 1
            if blocked:
                doc["false_alarm"] += 1
                false_alarms.append(d["id"])
            for t in d["tags"] + [f"scene:{d['scene']}"]:
                tag_neg[t][0] += blocked
                tag_neg[t][1] += 1

        golds = d["spans"] if d["contains_pii"] else []
        for it in items:
            pred_items_total += 1
            pred_items_tp += any(match(str(it["text"]), s["text"]) for s in golds)

    return {
        "n_docs": len(dataset),
        "miss_rate": rate(doc["miss"], doc["pos_n"]),
        "false_alarm_rate": rate(doc["false_alarm"], doc["neg_n"]),
        "miss_rate_ci95": wilson(doc["miss"], doc["pos_n"]),
        "false_alarm_rate_ci95": wilson(doc["false_alarm"], doc["neg_n"]),
        "gray_block_rate": rate(doc["gray_blocked"], doc["gray_n"]),
        "parse_fail": doc["parse_fail"],
        "counts": dict(doc),
        "span_recall": {t: rate(span_tp[t], span_n[t]) for t in sorted(span_n)},
        "span_recall_all": rate(sum(span_tp.values()), sum(span_n.values())),
        "span_precision": rate(pred_items_tp, pred_items_total),
        "type_confusion": dict(type_confusion),
        "http_requests": http_requests,
        "docs_sent_to_llm": sent_docs,
        "spans_sent_to_llm": sent_spans,
        "spans_total": sum(len(d["spans"]) for d in dataset if not d["gray"]),
        "miss_rate_by_tag": {t: rate(*v) for t, v in sorted(tag_pos.items())},
        "false_alarm_rate_by_tag": {t: rate(*v) for t, v in sorted(tag_neg.items())},
        "latency_ms": {
            "median": statistics.median(latencies) if latencies else None,
            "p95": percentile(latencies, 0.95),
        },
        "latency_anomalies": latency_anomalies,
        "miss_ids": misses,
        "false_alarm_ids": false_alarms,
    }


def print_report(r: dict):
    pct = lambda x: "  n/a" if x != x else f"{x * 100:5.1f}%"
    c = r["counts"]
    print(f"文書数 {r['n_docs']}  (個人情報を含む {c.get('pos_n', 0)} / 含まない {c.get('neg_n', 0)} / グレー {c.get('gray_n', 0)})")
    ci = lambda v: f"95%CI {pct(v[0]).strip()}〜{pct(v[1]).strip()}"
    print(f"見逃し率   {pct(r['miss_rate'])}  ({c.get('miss', 0)}件, {ci(r['miss_rate_ci95'])})")
    print(f"誤検知率   {pct(r['false_alarm_rate'])}  ({c.get('false_alarm', 0)}件, {ci(r['false_alarm_rate_ci95'])})")
    print(f"グレーを止めた割合 {pct(r['gray_block_rate'])}")
    print(f"判定不能   {r['parse_fail']}件（止める扱い）")
    print(f"箇所 再現率 {pct(r['span_recall_all'])} / 適合率 {pct(r['span_precision'])}")
    for t, v in r["span_recall"].items():
        print(f"  {t:13s} {pct(v)}")
    print("見逃し率（タグ別）")
    for t, v in r["miss_rate_by_tag"].items():
        print(f"  {t:22s} {pct(v)}")
    print("誤検知率（タグ別）")
    for t, v in r["false_alarm_rate_by_tag"].items():
        print(f"  {t:22s} {pct(v)}")
    print(f"HTTP送信 {r['http_requests']}回 / LLMに渡った文書 {r['docs_sent_to_llm']}件 / 個人情報の箇所 {r['spans_sent_to_llm']}/{r['spans_total']}件")
    if r["type_confusion"]:
        print("種類の取り違え", r["type_confusion"])
    print("応答時間(ms)", r["latency_ms"], f"（{TIMEOUT_MS // 1000}秒超の異常値 {r['latency_anomalies']}件を除外）")


def residual_dataset(dataset: list, preds: list) -> list:
    """mask-pass 用：伏せ字で消えなかった個人情報だけを正解にしたデータを返す。

    正解の箇所が、正規表現の検出位置（preds の regex_items の start/end）と少しでも重なれば「伏せ字で消えた」とみなす。
    個人情報を含む文書でも、全部伏せ字で消えていれば「通す」が正解になる。グレーの文書はそのまま別集計。

    「少しでも重なれば消えた」は mask-pass に甘い扱い。正解の一部だけが伏せ字になった箇所は、test で 12 件
    （伏せ字と重なった正解の箇所 259 件中。大半は「〒郵便番号 住所」の間の空白や、住所の後ろの建物名が残るもの）。
    """
    by_id = index_preds(preds)
    out = []
    for d in dataset:
        rx = by_id[d["id"]].get("regex_items") or []
        left = [s for s in d["spans"] if not any(s["start"] < it["end"] and it["start"] < s["end"] for it in rx)]
        out.append({**d, "spans": left, "contains_pii": bool(left) if not d["gray"] else d["contains_pii"],
                    "orig_contains_pii": d["contains_pii"]})
    return out


def evaluate_residual(dataset: list, preds: list) -> dict:
    """mask-pass 用の採点。判定は residual_dataset（伏せ字で消えなかった個人情報）を正解にする。

    「LLMに渡った箇所」だけは元の正解に対して数える。residual の正解は伏せ字と重ならない箇所だけなので、
    それで数えると、ほぼ必ず「全部渡った」になり意味がない（compare.py も同じ数え方）。
    """
    sent = evaluate(dataset, preds)
    r = evaluate(residual_dataset(dataset, preds), preds)
    r["spans_sent_to_llm"], r["spans_total"] = sent["spans_sent_to_llm"], sent["spans_total"]
    return r


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dataset")
    ap.add_argument("preds")
    ap.add_argument("--json", help="結果をJSONで保存するパス")
    ap.add_argument("--residual", action="store_true",
                    help="mask-pass 用：伏せ字で消えなかった個人情報だけを正解として採点する")
    a = ap.parse_args()
    data, preds = load_jsonl(a.dataset), load_jsonl(a.preds)
    if a.residual:
        res = residual_dataset(data, preds)
        n_masked_clean = sum(d["orig_contains_pii"] and not d["contains_pii"] and not d["gray"] for d in res)
        print(f"伏せ字だけで個人情報が消えた文書: {n_masked_clean}件（正解は「通す」として採点）")
        r = evaluate_residual(data, preds)
    else:
        r = evaluate(data, preds)
    print_report(r)
    if a.json:
        with open(a.json, "w", encoding="utf-8", newline="\n") as fp:
            json.dump(r, fp, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
