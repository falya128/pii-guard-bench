"""ばらつき確認の集計（リクエスト消費なし）。同じ文書への判定（止める／通す）が、実行ごとに入れ替わる割合を出す。

    python src/analyze_variance.py --runs var1_gpt-oss-120b_test_v2_user var2_gpt-oss-120b_test_v2_user var3_gpt-oss-120b_test_v2_user

ばらつきは同じ時期に続けて取った実行どうしで比べる。本実験と後日の実行を比べると、温度0のばらつきに
その間のモデル・サーバーの更新による変化が混ざる（その比較は参考として別に出す。docs/runbook.md §6）。

対象は data/variance_ids.json の100件（誤り群・無作為群を分けて出す）。判定が読めなかった応答は「止める」とみなす。
次の場合は集計せずに止める
- どれかの実行に、対象の文書の判定結果がない（--budget で止まった実行など）。件数の揃わない比較になるため
- リトライ上限で失敗した行（error が空でない行）がある。「止める」として数えると、ばらつきではない入れ替わりに見えるため
- 実行どうしで条件（モデル・プロンプト・指示の渡し方など。runs.jsonl の記録）が違う
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from run import recorded_conditions  # noqa: E402
from score import blocked_items  # noqa: E402


def blocked(p: dict) -> bool:
    """止めたか。採点（score.py）と同じ規則を使う。"""
    return blocked_items(p)[0]


def check_runs(names: list, runs: list, want: list, conds: list) -> None:
    """集計に使えない実行なら SystemExit（判定結果の欠け・リトライ上限で失敗した行・条件の違い）。"""
    for name, ps in zip(names, runs):
        missing = [i for i in want if i not in ps]
        if missing:
            raise SystemExit(f"{name}: 対象の文書の判定結果が {len(missing)} 件ありません（例: {missing[:3]}）。"
                             "同じ run_id で run.py を再実行して、揃えてから集計してください")
        failed = [i for i in want if ps[i].get("error")]
        if failed:
            raise SystemExit(f"{name}: リトライ上限で失敗した行が {len(failed)} 件あります（例: {failed[:3]}）。"
                             "「止める」として数えるとばらつきに見えるので、同じ run_id で run.py を再実行して送り直してください")
    for name, c in zip(names[1:], conds[1:]):
        diff = {k: (conds[0].get(k), c.get(k)) for k in conds[0].keys() | c.keys() if conds[0].get(k) != c.get(k)}
        if diff:
            raise SystemExit(f"{names[0]} と {name} は条件が違います（{diff}）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", required=True, help="比べる実行（同じ時期に続けて取ったもの）")
    a = ap.parse_args()
    ids = json.loads((ROOT / "data" / "variance_ids.json").read_text(encoding="utf-8"))
    gold = {d["id"]: d for d in map(json.loads, (ROOT / "data" / "test.jsonl").read_text(encoding="utf-8").splitlines())}
    runs = []
    for r in a.runs:
        lines = (ROOT / "results" / r / "preds.jsonl").read_text(encoding="utf-8").splitlines()
        runs.append({p["id"]: p for p in map(json.loads, filter(str.strip, lines))})
    check_runs(a.runs, runs, ids["all"], [recorded_conditions(ROOT / "results" / r) for r in a.runs])

    for group in ("error_group", "random_group", "all"):
        target = ids[group]
        flips = [i for i in target if len({blocked(ps[i]) for ps in runs}) > 1]
        print(f"{group}: {len(target)}件中 {len(flips)}件で判定が入れ替わった（{len(flips) / max(1, len(target)):.1%}）")
        for i in flips:
            d = gold[i]
            want = "止める" if d["contains_pii"] else "通す"
            got = " / ".join("止める" if blocked(ps[i]) else "通す" for ps in runs)
            print(f"  {i} 正解={want}{'（グレー）' if d['gray'] else ''}  各回={got}")


if __name__ == "__main__":
    main()
