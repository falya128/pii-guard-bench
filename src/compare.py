"""複数の実行結果を1つの表にまとめる（見逃しと誤検知・併用の効果・速さの比較用）。

    python src/compare.py --split test            # results/*_test* をすべて
    python src/compare.py --split test --md out.md

mask-pass（伏せ字にして通す）の実行は、伏せ字で消えなかった個人情報を正解として採点する（score.py --residual と同じ）。
「LLMに渡った箇所」だけは元の正解に対して数える（伏せ字の外に一部でも残った箇所を「渡った」とする）。run 名の末尾に [残り] と付ける。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import TIMEOUT_MS, evaluate, evaluate_residual, load_jsonl, timeout_mismatch  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def pct(x):
    return "n/a" if x != x else f"{x * 100:.1f}%"


def pct_ci(x, ci):
    """「1.0%（0.3〜3.6）」の形。括弧内は Wilson の95%信頼区間。"""
    if x != x:
        return "n/a"
    return f"{x * 100:.1f}%（{ci[0] * 100:.1f}〜{ci[1] * 100:.1f}）"


NOTES = [
    "",
    "- 見逃し・誤検知の括弧内は Wilson の95%信頼区間（文書単位）。グレーは{n_gray}件しかないので、グレーを止めた割合の差はさらに不確か",
    "- 中央値ms・95パーセンタイルms はLLMを呼んだ文書だけの応答時間（併用方式で正規表現が止めた文書は除く。regex の行は正規表現の処理時間）。"
    "120秒（タイムアウト）を超えた異常値は除く（analyze_latency.py と同じ）",
    "- LLMに渡った箇所は、伏せ字の外に一部でも残った箇所を数える（一部だけ伏せ字になった箇所も「渡った」とする）。"
    "グレーの文書の箇所は数えない（分母は個人情報を含む文書の箇所だけ）",
    "- HTTP は preds に残った試行回数の合計。実際の送信回数は各 run の runs.jsonl を正とする",
]
SPLIT_NOTES = {  # 分割ごとの注記（数字はその分割の結果から確認したもの）
    "test": ["- preview-Qwen3-0.6B-cpu は、プロンプトの「個人情報がない場合の例」をそのまま返した応答が400件中398件ある"
             "（プロンプトの例を写しただけで、検出性能を表す数字ではない）"],
    "dev": ["- preview-Qwen3-0.6B-cpu（guard_v1）は、プロンプトの例にある「090-1234-5678」をそのまま返した応答が50件中43件ある"
            "（誤検知率の高さは例を写したことによる）"],
    "ablation_domain_unregistered": [
        "- 元にした test の同じ文書（`orig_id`）での結果は、gpt-oss-120b が見逃し 0/20・誤検知 0/8、llm-jp が見逃し 13/20・誤検知 1/8。"
        "ドメインを差し替えても llm-jp の見逃しは減らず（13/20 → 13/20）、「example.* だから見逃す」という仮説は支持されない"],
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--md", help="Markdownの表を書き出すパス")
    a = ap.parse_args()
    dataset = load_jsonl(ROOT / "data" / f"{a.split}.jsonl")
    n = len(dataset)

    rows = []
    for d in sorted((ROOT / "results").glob(f"*_{a.split}*")):
        if not re.search(rf"_{re.escape(a.split)}(?:_|$)", d.name):  # 「_dev」で「_devX」などを拾わない
            continue
        preds_path = d / "preds.jsonl"
        if not preds_path.exists():
            continue
        preds = load_jsonl(preds_path)
        if len({p["id"] for p in preds}) < n:
            print(f"skip {d.name}: {len(preds)}/{n} 件のみ", file=sys.stderr)
            continue
        n_err = sum(bool(p.get("error")) for p in preds)
        if n_err:  # リトライ上限で失敗した行は「止める」として採点され、見逃し率を下げて見せる
            print(f"warning {d.name}: リトライ上限で失敗した行が {n_err} 件あります（「止める」扱いで採点。"
                  "同じ run_id で run.py を再実行すると送り直せます）", file=sys.stderr)
        bad_timeout = timeout_mismatch(d)
        if bad_timeout:  # 応答時間の異常値を除く基準（TIMEOUT_MS）と、実行のタイムアウトが食い違う
            print(f"warning {d.name}: --timeout {bad_timeout} 秒の実行があります。応答時間の異常値は "
                  f"{TIMEOUT_MS // 1000} 秒を基準に除いているので、中央値ms・95パーセンタイルms の扱いがずれます", file=sys.stderr)
        name = d.name
        if d.name.startswith("hybrid-mask-pass"):
            r = evaluate_residual(dataset, preds)
            name += " [残り]"
        else:
            r = evaluate(dataset, preds)
        mt = r["miss_rate_by_tag"]
        ft = r["false_alarm_rate_by_tag"]
        lat = r["latency_ms"]
        rows.append([
            name,
            pct_ci(r["miss_rate"], r["miss_rate_ci95"]),
            pct(mt.get("set:easy", float("nan"))), pct(mt.get("set:hard", float("nan"))),
            pct_ci(r["false_alarm_rate"], r["false_alarm_rate_ci95"]),
            pct(ft.get("set:neg", float("nan"))), pct(ft.get("set:hardneg", float("nan"))),
            pct(r["gray_block_rate"]), pct(r["span_recall_all"]), pct(r["span_precision"]),
            str(r["parse_fail"]), str(r["http_requests"]),
            f"{r['spans_sent_to_llm']}/{r['spans_total']}",
            "-" if lat["median"] is None else f"{lat['median']:.0f}",
            "-" if lat["p95"] is None else f"{lat['p95']:.0f}",
        ])
    head = ["run", "見逃し", "易しい", "難しい", "誤検知", "個人情報なし", "紛らわしい", "グレーを止めた割合", "箇所の再現率", "箇所の適合率",
            "判定不能", "HTTP", "LLMに渡った箇所", "中央値ms", "95パーセンタイルms"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    lines += ["| " + " | ".join(r) + " |" for r in rows]
    n_gray = sum(bool(d.get("gray")) for d in dataset)
    notes = [x.replace("{n_gray}", str(n_gray)) for x in NOTES]
    if n_gray == 0:  # グレーのない分割（ドメイン差し替えなど）では、グレーの注記を出さない
        notes = [x.replace("グレーは0件しかないので、グレーを止めた割合の差はさらに不確か", "グレーの文書はない") for x in notes]
    lines += notes + SPLIT_NOTES.get(a.split, [])
    text = "\n".join(lines)
    print(text)
    if a.md:
        Path(a.md).write_text(text + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
