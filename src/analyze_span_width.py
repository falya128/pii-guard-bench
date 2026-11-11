"""箇所の照合の甘さの確認（リクエスト消費なし）。docs/reading_notes.md「箇所の照合は甘めです」の数字はこの出力。

score.py の照合は、チェック役が正解より広い文字列を返しても一致とする（docs/labeling_rules.md §4）。
一致した箇所のうち、一致した文字列がどれも正解の2倍を超える長さ（正規化後の文字数）だったものを「広い一致」として数える。
グレーと個人情報を含まない文書は対象外（箇所の再現率と同じ範囲）。

    python src/analyze_span_width.py --split test
"""
from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from score import as_item, load_jsonl, match, norm  # noqa: E402


def wide_matches(dataset: list, preds: list) -> tuple:
    """(一致した箇所の数, 広い一致のリスト[(id, 種類, 正解, 返した文字列)])"""
    by_id = {p["id"]: p for p in preds}
    n_hit, wide = 0, []
    for d in dataset:
        if d["gray"] or not d["contains_pii"]:
            continue
        pred = by_id[d["id"]].get("pred") or {}
        items = [str(x["text"]) for x in map(as_item, pred.get("items") or []) if x is not None]
        for s in d["spans"]:
            hits = [t for t in items if match(t, s["text"])]
            if not hits:
                continue
            n_hit += 1
            if all(len(norm(t)) > 2 * len(norm(s["text"])) for t in hits):
                wide.append((d["id"], s["type"], s["text"], hits[0]))
    return n_hit, wide


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--examples", type=int, default=0, help="run ごとに例を何件表示するか")
    a = ap.parse_args()
    dataset = load_jsonl(ROOT / "data" / f"{a.split}.jsonl")
    for run in sorted((ROOT / "results").glob(f"llm_*_{a.split}_*")):
        n_hit, wide = wide_matches(dataset, load_jsonl(run / "preds.jsonl"))
        bank = sum(t == "bank_account" for _, t, _, _ in wide)
        short_name = sum(t == "name" and len(norm(g)) == 1 for _, t, g, _ in wide)
        print(f"{run.name}: 広い一致 {len(wide)}/{n_hit}"
              f"（うち口座番号を銀行名ごと返したもの {bank}、1文字の姓を敬称ごと返したもの {short_name}、"
              f"その他 {len(wide) - bank - short_name}）  種類別 {dict(Counter(t for _, t, _, _ in wide))}")
        for ex in wide[:a.examples]:
            print("   ", ex)


if __name__ == "__main__":
    main()
