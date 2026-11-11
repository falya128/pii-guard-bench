"""2つの実行の、同じ文書どうしの比較（リクエスト消費なし）。

どの実行も同じ test 400件を判定しているので、2つの実行の差は「片方だけが誤った文書」で比べられる。
信頼区間が重なるかどうかで比べるより、こちらのほうが検出力が高い（同じ文書の難しさが打ち消し合うため）。

- 文書単位：McNemar の正確検定（両側）。片方だけが誤った文書の数 b・c について、b+c 件中 b 件が二項分布 B(b+c, 1/2) に
  従うかを調べる。文書を独立とみなすので、同じテンプレートの文書が連動するぶん p 値は小さく出る（README の限界2）
- テンプレート単位：符号検定（両側）。テンプレートごとに誤りの件数を比べ、A のほうが多いテンプレートと B のほうが多い
  テンプレートの数で同じ検定をする。テンプレートを単位にするので、連動の影響を受けにくい（その代わり検出力は低い）

見逃し（個人情報を含む文書）と誤検知（個人情報を含まない文書）を別々に出す。グレーは除く（主に見る指標と同じ）。
多重比較は、表ごと（見逃し・誤検知 × 文書・テンプレート）に Holm 法で補正した p 値もあわせて出す。

    python src/analyze_paired.py --split test --md results/paired_test.md
"""
from __future__ import annotations

import argparse
import math
import sys
from collections import defaultdict
from itertools import combinations
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import blocked_items, index_preds, load_jsonl  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# 比べる実行。Qwen3-0.6B はプロンプトの例を写すだけで判定になっていない（README）ので除く
RUNS = ["llm_gpt-oss-120b_{s}_v2_user", "llm_preview-gemma-4-31B-it_{s}_v2_user",
        "llm_preview-Qwen3.6-35B-A3B_{s}_v2_user", "llm_llm-jp_{s}_v2_user",
        "llm_preview-Phi-4-mini-instruct-cpu_{s}_v2_user", "regex_{s}"]
# 同じモデルで条件だけを変えた比較（guard_v1・reasoning_effort=low）。両方の結果があるときだけ、別の表に出す（Holm はこの表の中で補正）。
# mask-pass は正解が変わる（伏せ字で消えなかった個人情報）ので、ここでは比べない
CONDITION_PAIRS = [
    ("llm_gpt-oss-120b_{s}_v2_user", "llm_gpt-oss-120b_{s}_v1_user"),            # runbook §10：プロンプトだけ v1 に
    ("llm_gpt-oss-120b_{s}_v2_user", "llm_gpt-oss-120b_{s}_v2_user_effortlow"),  # runbook §7：reasoning_effort=low
]


def sign_test(b: int, c: int) -> float:
    """b+c 回中 b 回の、二項分布 B(b+c, 1/2) の両側 p 値（正確検定）。b=c=0 なら 1。"""
    n, k = b + c, min(b, c)
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def errors(dataset: list, preds: list) -> dict:
    """id → (種類, 誤ったか)。種類は miss（個人情報を含む文書）か false_alarm（含まない文書）。グレーは除く。"""
    by_id = index_preds(preds)
    out = {}
    for d in dataset:
        if d["gray"]:
            continue
        blocked, _ = blocked_items(by_id[d["id"]])
        out[d["id"]] = ("miss", not blocked) if d["contains_pii"] else ("false_alarm", blocked)
    return out


def holm(ps: list) -> list:
    """Holm 法で補正した p 値（入力と同じ順）。小さい順に (m-i) 倍し、単調になるよう累積最大をとる。"""
    m = len(ps)
    out, running = [0.0] * m, 0.0
    for i, k in enumerate(sorted(range(m), key=lambda j: ps[j])):
        running = max(running, min(1.0, (m - i) * ps[k]))
        out[k] = running
    return out


def compare(dataset: list, ea: dict, eb: dict, kind: str) -> dict:
    tmpl = {d["id"]: d["template"] for d in dataset}
    b = c = 0
    per_t = defaultdict(lambda: [0, 0])
    for i, (k, err_a) in ea.items():
        if k != kind:
            continue
        err_b = eb[i][1]
        b += err_a and not err_b
        c += err_b and not err_a
        per_t[tmpl[i]][0] += err_a
        per_t[tmpl[i]][1] += err_b
    tb = sum(x > y for x, y in per_t.values())
    tc = sum(y > x for x, y in per_t.values())
    return {"a_err": sum(e for k, e in ea.values() if k == kind), "b_err": sum(e for k, e in eb.values() if k == kind),
            "only_a": b, "only_b": c, "p_doc": sign_test(b, c),
            "t_a_more": tb, "t_b_more": tc, "p_template": sign_test(tb, tc)}


def short(name: str, split: str) -> str:
    name = name.removeprefix("llm_").removeprefix("preview-")
    for suffix, label in ((f"_{split}_v2_user_effortlow", "（effort=low）"), (f"_{split}_v1_user", "（guard_v1）"),
                          (f"_{split}_v2_user", ""), (f"_{split}", "")):
        if name.endswith(suffix):
            return name.removesuffix(suffix) + label
    return name


def fmt_p(p: float) -> str:
    return "1" if p >= 0.9995 else f"{p:.3f}" if p >= 0.001 else "<0.001"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--md", help="Markdownの表を書き出すパス")
    a = ap.parse_args()
    dataset = load_jsonl(ROOT / "data" / f"{a.split}.jsonl")
    runs = [r.format(s=a.split) for r in RUNS if (ROOT / "results" / r.format(s=a.split) / "preds.jsonl").exists()]
    errs = {r: errors(dataset, load_jsonl(ROOT / "results" / r / "preds.jsonl")) for r in runs}

    cond_pairs = [(ra.format(s=a.split), rb.format(s=a.split)) for ra, rb in CONDITION_PAIRS]
    cond_pairs = [(ra, rb) for ra, rb in cond_pairs
                  if all((ROOT / "results" / r / "preds.jsonl").exists() for r in (ra, rb))]
    for r in {r for p in cond_pairs for r in p} - errs.keys():
        errs[r] = errors(dataset, load_jsonl(ROOT / "results" / r / "preds.jsonl"))

    def table(pairs: list, kind: str, label: str) -> list:
        out = [f"| A | B | {label} A / B | Aだけ誤り | Bだけ誤り | p（文書） | p（文書・Holm） "
               "| Aが多いテンプレート | Bが多いテンプレート | p（テンプレート） | p（テンプレート・Holm） |",
               "|---|---|---|---|---|---|---|---|---|---|---|"]
        res = [compare(dataset, errs[ra], errs[rb], kind) for ra, rb in pairs]
        h_doc = holm([r["p_doc"] for r in res])
        h_tmp = holm([r["p_template"] for r in res])
        for (ra, rb), r, hd, ht in zip(pairs, res, h_doc, h_tmp):
            out.append(f"| {short(ra, a.split)} | {short(rb, a.split)} | {r['a_err']} / {r['b_err']} | {r['only_a']} | "
                       f"{r['only_b']} | {fmt_p(r['p_doc'])} | {fmt_p(hd)} | {r['t_a_more']} | {r['t_b_more']} | "
                       f"{fmt_p(r['p_template'])} | {fmt_p(ht)} |")
        return out + [""]

    lines = [f"# 同じ文書どうしの比較（{a.split}）", "",
             "A・B の2つの実行で、片方だけが誤った文書（テンプレート）の数を比べる（`src/analyze_paired.py`）。", ""]
    for kind, label in (("miss", "見逃し"), ("false_alarm", "誤検知")):
        lines += [f"## {label}", ""] + table(list(combinations(runs, 2)), kind, label)
    if cond_pairs:
        lines += ["## 同じモデルで条件だけを変えた比較", "",
                  f"Holm は、この節の表ごと（{len(cond_pairs)}組）に補正する。上の表とは別に数える。", ""]
        for kind, label in (("miss", "見逃し"), ("false_alarm", "誤検知")):
            lines += [f"### {label}", ""] + table(cond_pairs, kind, label)
    lines += ["- p（文書）は McNemar の正確検定（両側）。文書を独立とみなすので、同じテンプレートの文書が連動するぶん小さく出る",
              "- p（テンプレート）は、テンプレートごとに誤りの件数を比べた符号検定（両側）。連動の影響を受けにくいが、検出力は低い",
              "- 「Holm」の列は、同じ表の中の比較の数（{n}組）で Holm 法により補正した p 値。差があると言うときは、こちらで読む",
              "- Qwen3-0.6B は判定になっていない（docs/reading_notes.md）ので除いた。グレーは除く",
              "- 上位3モデル（gpt-oss-120b・gemma-4-31B-it・Qwen3.6-35B-A3B）どうしは、片方だけが誤った文書が0〜2件しかなく、"
              "このデータでは差を検出できない（README の限界3）"]
    lines = [x.replace("{n}", str(len(runs) * (len(runs) - 1) // 2)) for x in lines]
    text = "\n".join(lines) + "\n"
    print(text)
    if a.md:
        Path(a.md).write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
