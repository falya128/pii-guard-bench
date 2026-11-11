"""無償枠でチェックできる人数の試算（リクエスト消費なし）。

1. 無償枠（チャット生成全体で 3,000 リクエスト／月）で、何人分の送信を毎回チェックできるか
2. 1回の判定で使うトークン数（実測）。従量課金の費用は、料金ページの最新の単価にこの数を掛けて見積もる

金額は出さない。課金単位（「最小単位10,000トークン」が月の合計に対してか、1回ごとの切り上げか）が
公開資料で確認できず、桁が変わりうるため。

    python src/estimate_cost.py --split test --md results/cost_test.md
"""
from __future__ import annotations

import argparse
import json
import re
import statistics
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FREE_REQUESTS = 3000
WORKDAYS = 20
SENDS_PER_DAY = (10, 30)  # 1人が1日に生成AIへ送る回数の仮定（少なめ／多め）


def label(run_name: str, split: str) -> str:
    """表のモデル名。llm_gpt-oss-120b_test_v2_user → gpt-oss-120b。
    末尾に条件が付いた実行（..._v2_user_effortlow）は「gpt-oss-120b（effortlow）」として通常の実行と区別する。"""
    m = re.match(rf"llm_(.+?)_{re.escape(split)}_(.+)$", run_name)
    if not m:
        return run_name
    suffix = m.group(2).removeprefix("v2_user").strip("_")
    return f"{m.group(1)}（{suffix}）" if suffix else m.group(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--md")
    a = ap.parse_args()

    out = ["## 無償枠でチェックできる人数（送信のたびにチェックする場合）", "",
           f"| 1人1日の送信回数 | 1人1か月（{WORKDAYS}営業日） | {FREE_REQUESTS:,}回でチェックできる人数 |", "|---|---|---|"]
    for n in SENDS_PER_DAY:
        out.append(f"| {n} | {n * WORKDAYS} | {FREE_REQUESTS / (n * WORKDAYS):.1f} 人 |")
    out += ["", "正規表現で先に止めた分はリクエストを使わない（見つけたら止める併用・種類を絞って止める併用）。ただし、"
            "節約できるのは「正規表現が止めた割合」だけ。test は個人情報を含む文書が約半分を占めるので、個人情報を含む文書の割合が小さい場面では、節約率は test より小さくなる点に注意。", ""]

    out += ["## 1回の判定で使うトークン数（実測）", "",
            "| モデル | 入力 平均 | 入力 中央値 | 出力 平均 | 出力 中央値 | 1人1か月（30回/日）の入力合計 | 同 出力合計 |",
            "|---|---|---|---|---|---|---|"]
    for run in sorted((ROOT / "results").glob(f"llm_*_{a.split}_*")):
        ps = [json.loads(x) for x in (run / "preds.jsonl").read_text(encoding="utf-8").splitlines()]
        us = [p["usage"] for p in ps if p.get("usage")]
        tin = [u["prompt_tokens"] for u in us]
        tout = [u["completion_tokens"] for u in us]
        monthly = SENDS_PER_DAY[1] * WORKDAYS
        out.append(f"| {label(run.name, a.split)} | {statistics.mean(tin):.0f} | {statistics.median(tin):.0f} "
                   f"| {statistics.mean(tout):.0f} | {statistics.median(tout):.0f} "
                   f"| {statistics.mean(tin) * monthly:,.0f} | {statistics.mean(tout) * monthly:,.0f} |")
    out += ["", "- 入力トークンの大半はチェック役へのプロンプトで、文書そのものは短い。長いログを貼る場面では入力が増える",
            "- 費用は、料金ページの最新の単価と課金単位に従って、この表のトークン数から各自で計算する"]
    text = "\n".join(out)
    print(text)
    if a.md:
        Path(a.md).write_text(text + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
