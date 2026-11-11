"""テンプレート単位の不確かさ（リクエスト消費なし）。

test の400件は、70個のテンプレートから作っている（難しいセット（hard）は14、紛らわしいセット（hardneg）は5）。同じテンプレートの文書は書き方がほぼ同じなので、
結果が連動する。文書を独立とみなす Wilson の区間（compare.py）は、そのぶん狭く出る。ここでは次の2つを出す。

- テンプレート単位の区間：テンプレートを単位に復元抽出するブートストラップ（クラスター・ブートストラップ）の
  95%区間（2.5〜97.5パーセンタイル）。誤りが0件のときは、何度抽出し直しても0になるので区間を作れない（「−」）
- 誤りが出たテンプレート：見逃し（誤検知）が1件でも出たテンプレートの数 / テンプレートの数と、その Wilson 95%区間。
  「このデータと同じ作り方でテンプレートを増やしたとき、誤りが出るテンプレートの割合」の目安。誤りが0件のときの上限は、これで読む。
  テンプレートは実際の書き方から無作為に選んだものではなく、作った本人が設計したものなので、実際の未知の書き方に対する上限ではない。
  また、数えているのは「誤りが1件でも出たテンプレートの割合」で、文書単位の見逃し率ではない

あわせて、どれかの実行で誤りが出たテンプレートについて、テンプレート別の件数の表を出す
（LLMだけの実行と正規表現。BREAKDOWN_EXCLUDE の実行は除く）。

    python src/analyze_template_ci.py --split test --md results/template_ci_test.md
"""
from __future__ import annotations

import argparse
import random
import re
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from score import blocked_items, index_preds, load_jsonl, residual_dataset, wilson  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
# 表に出すセット名（略さず日本語で書く。並び順はコード名のまま）
SET_NAMES = {"easy": "易しい", "hard": "難しい", "neg": "個人情報なし", "hardneg": "紛らわしい", "gray": "グレー"}
# テンプレート別の表から外す実行。プロンプトの例を写すだけで判定になっておらず（README）、全テンプレートで見逃すので表が読めなくなる
BREAKDOWN_EXCLUDE = ("Qwen3-0.6B",)
N_BOOT = 10_000
SEED = 0


def template_errors(dataset: list, preds: list) -> dict:
    """{"miss": {template: [誤り, 件数]}, "false_alarm": {...}}。グレーは除く（主に見る指標と同じ）。"""
    by_id = index_preds(preds)
    out = {"miss": defaultdict(lambda: [0, 0]), "false_alarm": defaultdict(lambda: [0, 0])}
    for d in dataset:
        if d["gray"]:
            continue
        blocked, _ = blocked_items(by_id[d["id"]])
        kind, err = ("miss", not blocked) if d["contains_pii"] else ("false_alarm", blocked)
        out[kind][d["template"]][0] += err
        out[kind][d["template"]][1] += 1
    return {k: dict(v) for k, v in out.items()}


def cluster_bootstrap(groups: list, n_boot: int = N_BOOT, seed: int = SEED) -> tuple:
    """groups = [(誤り, 件数), ...]（1テンプレート1要素）。テンプレートを復元抽出して率の95%区間を返す。"""
    if not groups or sum(e for e, _ in groups) == 0:
        return float("nan"), float("nan")
    rng = random.Random(seed)
    rates = []
    for _ in range(n_boot):
        sample = rng.choices(groups, k=len(groups))
        rates.append(sum(e for e, _ in sample) / sum(n for _, n in sample))
    rates.sort()
    return rates[int(n_boot * 0.025)], rates[min(n_boot - 1, int(n_boot * 0.975))]


def summarize(groups: dict) -> dict:
    g = list(groups.values())
    k, n = sum(e for e, _ in g), sum(n for _, n in g)
    t_err, t_n = sum(e > 0 for e, _ in g), len(g)
    return {"k": k, "n": n, "doc_ci": wilson(k, n), "boot_ci": cluster_bootstrap(g),
            "t_err": t_err, "t_n": t_n, "t_ci": wilson(t_err, t_n)}


def fmt_ci(ci) -> str:
    return "−" if ci[0] != ci[0] else f"{ci[0] * 100:.1f}〜{ci[1] * 100:.1f}%"


def short(name: str, split: str) -> str:
    return re.sub(rf"^llm_|preview-|_{split}(?:_v2_user)?$", "", name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--md", help="Markdownの表を書き出すパス")
    a = ap.parse_args()
    dataset = load_jsonl(ROOT / "data" / f"{a.split}.jsonl")

    runs = {}
    for d in sorted((ROOT / "results").glob(f"*_{a.split}*")):
        if not re.search(rf"_{re.escape(a.split)}(?:_|$)", d.name) or not (d / "preds.jsonl").exists():
            continue
        preds = load_jsonl(d / "preds.jsonl")
        if len({p["id"] for p in preds}) < len(dataset):
            continue  # compare.py と同じく、全件揃った実行だけ
        data = residual_dataset(dataset, preds) if d.name.startswith("hybrid-mask-pass") else dataset
        runs[d.name] = template_errors(data, preds)

    head = ["run", "見逃し", "文書単位", "テンプレート単位", "見逃しが出たテンプレート",
            "誤検知", "文書単位", "テンプレート単位", "誤検知が出たテンプレート"]
    lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for name, te in runs.items():
        cells = [name]
        for kind in ("miss", "false_alarm"):
            s = summarize(te[kind])
            cells += [f"{s['k']}/{s['n']}", fmt_ci(s["doc_ci"]), fmt_ci(s["boot_ci"]),
                      f"{s['t_err']}/{s['t_n']}（{fmt_ci(s['t_ci'])}）"]
        lines.append("| " + " | ".join(cells) + " |")

    lines += [
        "",
        "- 区間はすべて95%。「文書単位」は文書を独立とみなした Wilson の区間（compare.py と同じ）。"
        f"「テンプレート単位」はテンプレートを単位にしたブートストラップ（{N_BOOT:,}回、乱数の種 {SEED}）。誤りが0件のときは作れない（−）",
        "- 「見逃し（誤検知）が出たテンプレート」は、1件でも誤りが出たテンプレートの数 / テンプレートの数と、その Wilson の区間。"
        "このデータと同じ作り方でテンプレートを増やしたとき、誤りが出るテンプレートの割合の目安。誤りが0件の行は、この区間の上限で読む。"
        "テンプレートは実際の書き方から無作為に選んだものではないので、実際の未知の書き方に対する上限ではない。"
        "誤りが数件しかない行も、ブートストラップの区間は狭く出やすい（誤りの出たテンプレートが抽出から外れると0になる）ので、この列とあわせて読む",
        "- グレーの文書は除く（主に見る指標と同じ）。「伏せ字にして通す」方式（mask-pass）の行（`[残り]`。結果がある場合だけ）は、伏せ字で消えなかった個人情報を正解にして数える",
    ]

    # テンプレート別の内訳（LLMだけの実行と正規表現。どれかで誤りが出たテンプレートだけ）
    main_runs = [n for n in runs if n.startswith(("llm_", "regex_")) and not any(x in n for x in BREAKDOWN_EXCLUDE)]
    sets = {d["template"]: d["set"] for d in dataset}
    for kind, title in (("miss", "見逃し"), ("false_alarm", "誤検知")):
        templates = sorted({t for n in main_runs for t, (e, _) in runs[n][kind].items() if e},
                           key=lambda t: (sets[t], t))
        lines += ["", f"### テンプレート別の{title}（誤り / 件数。どれかの実行で{title}が出たテンプレートだけ）", "",
                  f"{'・'.join(BREAKDOWN_EXCLUDE)} は除く（プロンプトの例を写すだけで、判定になっていないため）。", "",
                  "| セット | テンプレート | " + " | ".join(short(n, a.split) for n in main_runs) + " |",
                  "|" + "---|" * (len(main_runs) + 2)]
        for t in templates:
            cells = [SET_NAMES[sets[t]], f"`{t}`"]
            for n in main_runs:
                e, c = runs[n][kind][t]
                cells.append(f"**{e}**/{c}" if e else f"0/{c}")
            lines.append("| " + " | ".join(cells) + " |")

    text = "\n".join(lines)
    print(text)
    if a.md:
        Path(a.md).write_text(text + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
