"""個人情報を含む文書の割合を、別の値に置き換えたときの見え方（リクエスト消費なし）。

test は個人情報を含む文書が約半分を占める（README の限界4）。実際の送信での割合は測っておらず、割合が変われば、
同じ見逃し率・誤検知率でも、次の2つの見え方が変わる。

1. 止めた文書のうち、本当に個人情報があった割合（適合率）。誤検知率の小さな差が大きく効く
     π(1−見逃し) / {π(1−見逃し) + (1−π)誤検知}
2. LLMに送る文書の割合（併用方式）。個人情報のない文書は、正規表現が止めない限り全部LLMに送られる
     π × (個人情報を含む文書を送った割合) + (1−π) × (個人情報を含まない文書を送った割合)

仮定（どれもこのデータの外の話なので、目安として読む）
- 個人情報を含む文書は、test と同じ構成（易しい80：難しい100）とする。見逃し率はこの構成に依存する。
  難しいセットは正規表現の弱点を知った上で作ったので（README）、易しいだけ・難しいだけの構成で計算した値も別の表に出す
- 個人情報を含まない文書は、すべて「個人情報なし」セット（neg）の書き方とする。紛らわしい書き方（hardneg）が実際にどれだけあるかは分からない
- 誤検知が0件の行は、誤検知率の Wilson 95% 上限でも計算する（0件でも、本当の率が0とは限らないため）
- グレーは除く

    python src/analyze_prevalence.py --split test --md results/prevalence_test.md
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import blocked_items, index_preds, load_jsonl, wilson  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PREVALENCES = (0.01, 0.05, 0.20)
RUNS = [  # (表示名, 結果フォルダ)。Qwen3-0.6B は判定になっていない（README）ので除く
    ("正規表現", "regex_{s}"),
    ("gpt-oss-120b", "llm_gpt-oss-120b_{s}_v2_user"),
    ("gemma-4-31B-it", "llm_preview-gemma-4-31B-it_{s}_v2_user"),
    ("Qwen3.6-35B-A3B", "llm_preview-Qwen3.6-35B-A3B_{s}_v2_user"),
    ("llm-jp", "llm_llm-jp_{s}_v2_user"),
    ("Phi-4-mini", "llm_preview-Phi-4-mini-instruct-cpu_{s}_v2_user"),
    ("見つけたら止める併用 ＋ gpt-oss-120b", "simhybrid-skip_gpt-oss-120b_{s}_v2_user"),
    ("種類を絞って止める併用 ＋ gpt-oss-120b", "simhybrid-skip-strict_gpt-oss-120b_{s}_v2_user"),
    ("見つけたら止める併用 ＋ gemma-4-31B-it", "simhybrid-skip_preview-gemma-4-31B-it_{s}_v2_user"),
    ("種類を絞って止める併用 ＋ gemma-4-31B-it", "simhybrid-skip-strict_preview-gemma-4-31B-it_{s}_v2_user"),
]


def rates(dataset: list, preds: list) -> dict:
    """見逃し（個人情報を含む文書）・誤検知（個人情報なしセットの文書）と、それぞれの文書をLLMに送った割合。"""
    by_id = index_preds(preds)
    c = {"pos": 0, "miss": 0, "pos_sent": 0, "neg": 0, "fa": 0, "neg_sent": 0,
         "easy": 0, "miss_easy": 0, "hard": 0, "miss_hard": 0}
    for d in dataset:
        if d["gray"] or (not d["contains_pii"] and d["set"] != "neg"):
            continue
        p = by_id[d["id"]]
        blocked, _ = blocked_items(p)
        sent = bool(p.get("sent_text"))
        if d["contains_pii"]:
            c["pos"] += 1
            c["miss"] += not blocked
            c[d["set"]] += 1
            c[f"miss_{d['set']}"] += not blocked
            c["pos_sent"] += sent
        else:
            c["neg"] += 1
            c["fa"] += blocked
            c["neg_sent"] += sent
    return {"miss": c["miss"] / c["pos"], "fa": c["fa"] / c["neg"], "fa_k": c["fa"], "fa_n": c["neg"],
            "miss_easy": c["miss_easy"] / c["easy"], "miss_hard": c["miss_hard"] / c["hard"],
            "fa_hi": wilson(c["fa"], c["neg"])[1],
            "pos_sent": c["pos_sent"] / c["pos"], "neg_sent": c["neg_sent"] / c["neg"]}


def ppv(pi: float, miss: float, fa: float) -> float:
    tp, fp = pi * (1 - miss), (1 - pi) * fa
    return tp / (tp + fp) if tp + fp else float("nan")


def pct(x: float) -> str:
    return "n/a" if x != x else f"{x * 100:.1f}%"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--md", help="Markdownの表を書き出すパス")
    a = ap.parse_args()
    dataset = load_jsonl(ROOT / "data" / f"{a.split}.jsonl")
    rows = []
    for name, f in RUNS:
        path = ROOT / "results" / f.format(s=a.split) / "preds.jsonl"
        if path.exists():
            rows.append((name, rates(dataset, load_jsonl(path))))

    head_pi = [f"π={p * 100:g}%" for p in PREVALENCES]
    lines = [f"# 個人情報を含む文書の割合（π）を変えたときの見え方（{a.split}）", "",
             "test は個人情報を含む文書が約半分を占める。実際の運用での割合は測っていないので、"
             "同じ見逃し率・誤検知率から、割合 π のときの見え方を計算した（`src/analyze_prevalence.py`）。", "",
             "## 止めた文書のうち、本当に個人情報があった割合", "",
             "| 方式 | 見逃し | 誤検知（個人情報なし） | " + " | ".join(head_pi) + " |",
             "|" + "---|" * (3 + len(PREVALENCES))]
    for name, r in rows:
        cells = []
        for pi in PREVALENCES:
            v = pct(ppv(pi, r["miss"], r["fa"]))
            if r["fa_k"] == 0:  # 0件でも本当の率が0とは限らない。上限で計算した値を添える
                v += f"（上限で {pct(ppv(pi, r['miss'], r['fa_hi']))}）"
            cells.append(v)
        lines.append(f"| {name} | {pct(r['miss'])} | {pct(r['fa'])}（{r['fa_k']}/{r['fa_n']}） | " + " | ".join(cells) + " |")

    pi_c = 0.05
    lines += ["", f"## 個人情報を含む文書の構成を変えたとき（π={pi_c * 100:g}%）", "",
              "上の表は、個人情報を含む文書を test と同じ構成（易しい80：難しい100）としている。"
              "難しいセットは正規表現の弱点を知った上で作ったので、易しいだけ・難しいだけの場合も計算した。", "",
              "| 方式 | 見逃し 易しい | 見逃し 難しい | 易しいだけ | test の構成 | 難しいだけ |", "|---|---|---|---|---|---|"]
    for name, r in rows:
        cells = []
        for miss in (r["miss_easy"], r["miss"], r["miss_hard"]):
            v = pct(ppv(pi_c, miss, r["fa"]))
            if r["fa_k"] == 0:
                v += f"（上限で {pct(ppv(pi_c, miss, r['fa_hi']))}）"
            cells.append(v)
        lines.append(f"| {name} | {pct(r['miss_easy'])} | {pct(r['miss_hard'])} | " + " | ".join(cells) + " |")

    lines += ["", "## LLMに送る文書の割合", "",
              "個人情報のない文書は、正規表現が止めない限りLLMに送られる。π が小さいほど、併用方式で減らせる量は小さくなる。", "",
              "| 方式 | 個人情報を含む文書 | 個人情報を含まない文書（個人情報なしセットの率） | " + " | ".join(head_pi) + " |",
              "|" + "---|" * (3 + len(PREVALENCES))]
    for name, r in rows:
        cells = [pct(pi * r["pos_sent"] + (1 - pi) * r["neg_sent"]) for pi in PREVALENCES]
        lines.append(f"| {name} | {pct(r['pos_sent'])} | {pct(r['neg_sent'])} | " + " | ".join(cells) + " |")

    lines += ["",
              "- 見逃しは、個人情報を含む文書（易しい80・難しい100）全体の率。構成が変われば変わる（正規表現は易しい0%・難しい99%）。"
              "易しいだけ・難しいだけの値は「構成を変えたとき」の表",
              "- 誤検知は「個人情報なし」セット（neg）の率。紛らわしいセット（hardneg）の書き方が実際の送信に多ければ、適合率はもっと下がる",
              "- 誤検知が0件の行の括弧内は、誤検知率を Wilson の95%上限に置き換えて計算した値（0件でも本当の率が0とは限らない）",
              "- 個人情報のない文書に含まれる社外秘の内容などは、この検証では数えていない。"
              "「LLMに送る文書の割合」は、個人情報以外のものも含めて外に出る量の目安になる",
              "- グレーは除く"]
    text = "\n".join(lines) + "\n"
    print(text)
    if a.md:
        Path(a.md).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
