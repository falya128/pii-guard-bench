"""速さ（送信のたびに挟んでも使えるか）を見るため、LLMだけの実行の応答時間とトークン数を集計する（リクエスト消費なし）。

    python src/analyze_latency.py --split test --md results/latency_test.md

- 応答時間は最後の試行（成功した試行）の値。待ち時間（429 の待機など）は含まない
- タイムアウト（120秒）を超えた値は、手元のPCのスリープや回線断による異常値として集計から除き、件数だけ出す
  （例：Phi-4-mini の t0129 は 2,767秒。直後の t0130 で接続エラーが起きている）
- 出力トークン数で応答時間がどれだけ説明できるか（相関係数）も出す。推論するモデルは出力が長く遅い
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from score import TIMEOUT_MS, percentile as pctl, timeout_mismatch  # noqa: E402  score.py と同じ 95パーセンタイル・異常値の定義


def corr(xs, ys):
    if len(xs) < 3 or statistics.pstdev(xs) == 0 or statistics.pstdev(ys) == 0:
        return float("nan")
    return statistics.correlation(xs, ys)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--md")
    a = ap.parse_args()

    rows = []
    for run in sorted((ROOT / "results").glob(f"llm_*_{a.split}_*")):
        ps = [json.loads(x) for x in (run / "preds.jsonl").read_text(encoding="utf-8").splitlines()]
        if timeout_mismatch(run):
            print(f"warning {run.name}: --timeout {timeout_mismatch(run)} 秒の実行があります"
                  f"（異常値は {TIMEOUT_MS // 1000} 秒を基準に除いています）", file=sys.stderr)
        ok = [p for p in ps if p.get("latency_ms") is not None and p.get("usage")]
        anomalies = [p for p in ok if p["latency_ms"] > TIMEOUT_MS]
        ok = [p for p in ok if p["latency_ms"] <= TIMEOUT_MS]
        if not ok:  # 全件失敗した実行など
            print(f"skip {run.name}: 応答時間を集計できる行がない", file=sys.stderr)
            continue
        lat = [p["latency_ms"] / 1000 for p in ok]
        out_tok = [p["usage"]["completion_tokens"] for p in ok]
        in_tok = [p["usage"]["prompt_tokens"] for p in ok]
        rows.append({
            "run": run.name, "n": len(ok),
            "median_s": statistics.median(lat), "p95_s": pctl(lat, 0.95), "max_s": max(lat),
            "over_1s": sum(x > 1 for x in lat) / len(lat), "over_3s": sum(x > 3 for x in lat) / len(lat),
            "in_tok_median": statistics.median(in_tok), "out_tok_median": statistics.median(out_tok),
            "out_tok_p95": pctl(out_tok, 0.95),
            "corr_out_tok": corr(out_tok, lat), "corr_in_tok": corr(in_tok, lat),
            "retried": sum((p.get("attempts") or 1) > 1 for p in ps), "anomalies": len(anomalies),
        })

    head = ("| run | 件数 | 中央値 秒 | 95パーセンタイル 秒 | 最大 秒 | 1秒超 | 3秒超 | 入力トークン中央値 | 出力トークン中央値 | 出力トークン95パーセンタイル "
            "| 時間と出力長の相関 | 時間と入力長の相関 | 再試行あり | 除外した異常値 |")
    lines = [head, "|" + "---|" * (head.count("|") - 1)]
    for r in rows:
        lines.append(f"| {r['run']} | {r['n']} | {r['median_s']:.2f} | {r['p95_s']:.2f} | {r['max_s']:.1f} "
                     f"| {r['over_1s']:.0%} | {r['over_3s']:.0%} | {r['in_tok_median']:.0f} | {r['out_tok_median']:.0f} "
                     f"| {r['out_tok_p95']:.0f} | {r['corr_out_tok']:.2f} | {r['corr_in_tok']:.2f} | {r['retried']} | {r['anomalies']} |")
    text = "\n".join(lines)
    print(text)
    if a.md:
        Path(a.md).write_text(text + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
