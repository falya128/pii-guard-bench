"""図を作る（リクエスト消費なし）。figures/*.png に保存する。図1・図2 は README 用で、図3・図4 はリポジトリに含めない。

    python src/make_charts.py --split test

図は静的な画像なので、値はラベルで直接示す（同じ数字は results/ の表にもある）。
色は「役割」で決める：2系列の比較は青・橙（色覚の違いがあっても見分けやすいとされる組み合わせ）、量の大小は青の単色グラデーション。
"""
from __future__ import annotations

import argparse
import statistics
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib import font_manager  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from score import (TIMEOUT_MS, blocked_items, evaluate, evaluate_residual, index_preds, load_jsonl,  # noqa: E402
                   percentile, wilson)

# 色（参照パレット・ライトモード）
SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK2 = "#52514e"
GRID = "#e4e3df"
BLUE = "#2a78d6"     # 系列1
ORANGE = "#eb6834"   # 系列2
SEQ = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]

GUARDS = [  # (表示名, 結果フォルダ)
    ("正規表現", "regex_{s}"),
    ("gpt-oss-120b", "llm_gpt-oss-120b_{s}_v2_user"),
    ("gemma-4-31B-it", "llm_preview-gemma-4-31B-it_{s}_v2_user"),
    ("Qwen3.6-35B-A3B", "llm_preview-Qwen3.6-35B-A3B_{s}_v2_user"),
    ("llm-jp-3.1-8x13b", "llm_llm-jp_{s}_v2_user"),
    ("Phi-4-mini（CPU）", "llm_preview-Phi-4-mini-instruct-cpu_{s}_v2_user"),
    ("Qwen3-0.6B（CPU）", "llm_preview-Qwen3-0.6B-cpu_{s}_v2_user"),
]
# 図の中には注記を入れない（11/26。図の下の記事の説明文と重なって読みにくいため）。
# 誤差の幅の説明と Qwen3-0.6B の注意（例をそのまま返した応答が398/400件）は、記事と README の説明文に書く。プレビュー版かどうかは、記事と README のモデルの表で示す
TYPE_LABEL = {"name": "氏名", "address": "住所", "phone": "電話", "email": "メール", "birthdate": "生年月日",
              "my_number": "マイナンバー", "bank_account": "口座", "affiliation": "勤務先・学校"}


JP_FONTS = ("Yu Gothic", "Meiryo", "Hiragino Sans", "Noto Sans CJK JP", "IPAexGothic")  # 先に見つかったものを使う


def setup_font():
    installed = {f.name for f in font_manager.fontManager.ttflist}
    family = next((f for f in JP_FONTS if f in installed), None)
    if family:
        plt.rcParams["font.family"] = family
    else:
        print(f"日本語フォント（{'・'.join(JP_FONTS)}）が見つからないので、図の日本語が表示されない", file=sys.stderr)
    plt.rcParams.update({
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE, "savefig.facecolor": SURFACE,
        "text.color": INK, "axes.labelcolor": INK2, "xtick.color": INK2, "ytick.color": INK,
        "axes.edgecolor": GRID, "axes.spines.top": False, "axes.spines.right": False,
        "axes.spines.left": False, "font.size": 11, "axes.titlesize": 13, "axes.titleweight": "bold",
        "axes.titlelocation": "left", "figure.dpi": 150,
    })


def ev(split, folder):
    data = load_jsonl(ROOT / "data" / f"{split}.jsonl")
    return evaluate(data, load_jsonl(ROOT / "results" / folder / "preds.jsonl"))


def xgrid(ax):
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", length=0)


SET_PANELS = [  # (見出し, セット, 色)。全体の率はセットの件数の比で決まるので、セット別に並べる（README）
    ("見逃し 易しい", "easy", BLUE),
    ("見逃し 難しい", "hard", BLUE),
    ("誤検知 個人情報なし", "neg", ORANGE),
    ("誤検知 紛らわしい", "hardneg", ORANGE),
]


def set_errors(split, folder) -> dict:
    """セット → (誤り, 件数)。見逃し（個人情報を含む文書）か誤検知（含まない文書）を、score.py と同じ規則で数える。グレーは除く。"""
    data = load_jsonl(ROOT / "data" / f"{split}.jsonl")
    by_id = index_preds(load_jsonl(ROOT / "results" / folder / "preds.jsonl"))
    out = {}
    for d in data:
        if d["gray"]:
            continue
        blocked, _ = blocked_items(by_id[d["id"]])
        k, n = out.get(d["set"], (0, 0))
        out[d["set"]] = (k + (blocked != d["contains_pii"]), n + 1)
    return out


def fig_rq1(split, out):
    rows = [(name, set_errors(split, f.format(s=split))) for name, f in GUARDS]
    fig, axes = plt.subplots(1, len(SET_PANELS), figsize=(11, 4.3), sharey=True)
    for ax, (title, key, color) in zip(axes, SET_PANELS):
        n = rows[0][1][key][1]
        for i, (name, errs) in enumerate(rows):
            y = len(rows) - 1 - i
            k, m = errs[key]
            v = k / m * 100
            lo, hi = (x * 100 for x in wilson(k, m))
            ax.barh(y, v, height=0.6, color=color)
            ax.plot([lo, hi], [y, y], color=INK2, linewidth=1)  # Wilson の95%区間（文書単位）
            ax.text(max(v, hi) + 2, y, f"{v:.1f}%", va="center", fontsize=8.5, color=INK2)
        ax.set_xlim(0, 125)
        ax.set_xticks([0, 50, 100], ["0%", "50%", "100%"])
        xgrid(ax)
        ax.set_title(f"{title}（{n}件）", fontsize=10.5)
    axes[0].set_yticks(range(len(rows)), [n for n, _ in reversed(rows)])
    fig.suptitle("チェック役ごとの見逃しと誤検知（400件、セット別。低いほど良い）", x=0.01, ha="left", fontweight="bold")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def fig_types(split, out):
    rows = [(name, ev(split, f.format(s=split))) for name, f in GUARDS]
    types = [t for t in TYPE_LABEL if t in rows[0][1]["span_recall"]]
    m = [[r["span_recall"].get(t, float("nan")) for t in types] for _, r in rows]
    fig, ax = plt.subplots(figsize=(8.4, 4.4))
    from matplotlib.colors import ListedColormap, BoundaryNorm
    cmap = ListedColormap(SEQ)
    norm = BoundaryNorm([0, .15, .3, .45, .6, .75, .9, 1.0001], cmap.N)
    ax.imshow(m, cmap=cmap, norm=norm, aspect="auto")
    for i, row in enumerate(m):
        for j, v in enumerate(row):
            ax.text(j, i, f"{v * 100:.0f}", ha="center", va="center", fontsize=9,
                    color="white" if v >= .6 else INK)
    ax.set_xticks(range(len(types)), [TYPE_LABEL[t] for t in types])
    ax.set_yticks(range(len(rows)), [n for n, _ in rows])
    ax.xaxis.tick_top()
    ax.tick_params(length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_xticks([x - .5 for x in range(1, len(types))], minor=True)
    ax.set_yticks([y - .5 for y in range(1, len(rows))], minor=True)
    ax.grid(which="minor", color=SURFACE, linewidth=2)
    ax.tick_params(which="minor", length=0)
    ax.set_title("個人情報の種類ごとの再現率（%、箇所単位）", pad=28)
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def fig_hybrid(split, out):
    models = [("gpt-oss-120b", "gpt-oss-120b", BLUE), ("llm-jp-3.1-8x13b", "llm-jp", ORANGE)]
    configs = [("LLMだけ", "llm_{m}_{s}_v2_user"), ("種類を絞って止める併用", "simhybrid-skip-strict_{m}_{s}_v2_user"),
               ("見つけたら止める併用", "simhybrid-skip_{m}_{s}_v2_user"), ("正規表現だけ", "regex_{s}")]
    # mask-pass の test は、2モデルとも結果があるときだけ足す。判定は伏せ字で消えなかった個人情報で採点する
    # （compare.py の [残り] の行と同じ。LLMに渡った箇所だけは元の正解で数える）
    mask = ("伏せ字にして通す", "hybrid-mask-pass_{m}_{s}_v2m_user")
    has_mask = all((ROOT / "results" / mask[1].format(m=key, s=split) / "preds.jsonl").exists() for _, key, _ in models)
    if has_mask:
        configs.insert(3, mask)
    data = load_jsonl(ROOT / "data" / f"{split}.jsonl")
    res = {(c, key): (evaluate_residual(data, load_jsonl(ROOT / "results" / f.format(m=key, s=split) / "preds.jsonl"))
                      if f == mask[1] else ev(split, f.format(m=key, s=split)))
           for c, f in configs for _, key, _ in models}
    n_spans = next(iter(res.values()))["spans_total"]
    n_docs = next(iter(res.values()))["n_docs"]
    # 1行の見出しにも空の2行目を付け、2行の見出しと1行目の高さをそろえる
    metrics = [("見逃し率\n ", lambda r: r["miss_rate"]), ("誤検知率\n ", lambda r: r["false_alarm_rate"]),
               (f"LLMに渡った個人情報\n（全{n_spans}箇所に対する割合）", lambda r: r["spans_sent_to_llm"] / r["spans_total"]),
               (f"LLMに送った文書\n（全{n_docs}件に対する割合）", lambda r: r["docs_sent_to_llm"] / r["n_docs"])]
    fig, axes = plt.subplots(1, 4, figsize=(12.5, 3.4 + 0.5 * has_mask), sharey=True)
    h = 0.36
    for ax, (title, fn) in zip(axes, metrics):
        for i, (c, _) in enumerate(configs):
            y = len(configs) - 1 - i
            for k, (label, key, color) in enumerate(models):
                dy = (h / 2 + 0.02) * (1 if k == 0 else -1)
                v = fn(res[(c, key)]) * 100
                ax.barh(y + dy, v, height=h, color=color, label=label if i == 0 else None)
                ax.text(v + 2, y + dy, f"{v:.0f}%", va="center", fontsize=8.5, color=INK2)
        ax.set_xlim(0, 118)
        ax.set_xticks([0, 50, 100], ["0%", "50%", "100%"])
        xgrid(ax)
        ax.set_title(title, fontsize=11)
    axes[0].set_yticks(range(len(configs)), [c for c, _ in reversed(configs)])
    fig.legend(*axes[0].get_legend_handles_labels(), loc="upper right", ncol=2, frameon=False, fontsize=9)
    fig.suptitle("正規表現とLLMの組み合わせ方による違い（400件）", x=0.01, ha="left", fontweight="bold")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def fig_latency(split, out):
    rows = []
    for name, f in GUARDS[1:]:
        ps = load_jsonl(ROOT / "results" / f.format(s=split) / "preds.jsonl")
        lat = sorted(p["latency_ms"] / 1000 for p in ps if p.get("latency_ms") is not None and p["latency_ms"] <= TIMEOUT_MS)
        rows.append((name, statistics.median(lat), percentile(lat, 0.95)))  # score.py と同じ定義
    rows.sort(key=lambda r: r[1])
    fig, ax = plt.subplots(figsize=(8, 3.8))
    for i, (name, med, p95) in enumerate(rows):
        y = len(rows) - 1 - i
        ax.plot([med, p95], [y, y], color=BLUE, linewidth=2, alpha=.45, solid_capstyle="round")
        ax.plot(med, y, "o", color=BLUE, markersize=8, markeredgecolor=SURFACE, markeredgewidth=2)
        ax.plot(p95, y, "|", color=BLUE, markersize=12, markeredgewidth=2)
        ax.text(p95 + .25, y, f"中央値 {med:.1f}秒 / 95パーセンタイル {p95:.1f}秒", va="center", fontsize=8.5, color=INK2)
    ax.set_yticks(range(len(rows)), [r[0] for r in reversed(rows)])
    ax.set_xlim(0, 16)
    ax.set_xlabel("1件の判定にかかった時間（秒）")
    xgrid(ax)
    ax.set_title("応答時間（●中央値、｜95パーセンタイル）")
    fig.tight_layout()
    fig.savefig(out)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    a = ap.parse_args()
    setup_font()
    outdir = ROOT / "figures"
    outdir.mkdir(exist_ok=True)
    for name, fn in (("fig1_rq1_miss_false_alarm", fig_rq1), ("fig2_recall_by_type", fig_types),
                     ("fig3_hybrid", fig_hybrid), ("fig4_latency", fig_latency)):
        path = outdir / f"{name}.png"
        fn(a.split, path)
        print(path)


if __name__ == "__main__":
    main()
