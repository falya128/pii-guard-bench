"""追加実験：メールアドレスのドメインだけを差し替えたデータを作る。

仮説：llm-jp が test のメールアドレスを見逃すのは、ドメインが例示用の予約ドメイン（example.*）なので
「架空のアドレス」と判断しているからではないか。

対象（test から抽出）
- 個人情報が email だけの文書（20件）… 見逃し率の変化を見る
- example.* を含むが個人情報を含まない文書（support@ 等、8件）… 誤検知率の変化を見る

ドメイン以外（ローカル部・文面・正解の種類）は変えない。正解の位置（start/end）は差し替えに合わせて付け直す。

    python src/ablation_domain.py --label <名前> --domains <架空のドメインをカンマ区切りで>

差し替え先には、登録されていないことを確認したドメインを使う（nslookup などで確認）。
初回（label fictional）は差し替え先の1つが実在ドメインだったため、そのデータと結果は公開していない。
公開している data/ablation_domain_unregistered.jsonl は次のコマンドで再生成できる（ドメインの順番で割り当てが変わる）。

    python src/ablation_domain.py --label unregistered \\
        --domains kanade-shoji.co.jp,mail.hoshizora-denki.jp,aoba-kikaku.net,hinata-butsuryu.com
    python src/run.py --guard llm --model <m> --split ablation_domain_unregistered --prompt guard_v2 --system-mode user \\
        --run-id llm_<短い名前>_ablation_domain_unregistered_v2_user
"""
from __future__ import annotations

import argparse
import json
import random
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_DOMAIN = re.compile(r"example\.(?:com|net|org|co\.jp|jp)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, help="出力名 data/ablation_domain_<label>.jsonl")
    ap.add_argument("--domains", required=True,
                    help="差し替え先ドメイン（カンマ区切り）。文書ごとに --seed の乱数で1つ選ぶ（並び順で割り当てが変わる）")
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    domains = a.domains.split(",")
    rng = random.Random(a.seed)

    docs = [json.loads(line) for line in (ROOT / "data" / "test.jsonl").read_text(encoding="utf-8").splitlines()]
    targets = [d for d in docs if d["spans"] and all(s["type"] == "email" for s in d["spans"])]
    targets += [d for d in docs if not d["contains_pii"] and EXAMPLE_DOMAIN.search(d["text"])]

    out = []
    for d in targets:
        dom = rng.choice(domains)
        # %40 でエンコードされた表記や「(at)」表記もドメイン部分だけ置換する
        new_text = EXAMPLE_DOMAIN.sub(dom, d["text"])
        # 正解の位置は、その位置より前で置換した分の長さの差だけずらす（同じ文字列が2回出ても位置を取り違えない）
        hits = list(EXAMPLE_DOMAIN.finditer(d["text"]))
        shift = lambda pos: sum(len(dom) - len(m.group()) for m in hits if m.end() <= pos)  # noqa: E731
        new_spans = []
        for s in d["spans"]:
            t = EXAMPLE_DOMAIN.sub(dom, s["text"])
            start, end = s["start"] + shift(s["start"]), s["end"] + shift(s["end"])
            assert new_text[start:end] == t, (d["id"], t)
            new_spans.append({**s, "text": t, "start": start, "end": end})
        out.append({**d, "id": f"a{d['id'][1:]}", "orig_id": d["id"], "text": new_text, "spans": new_spans,
                    "tags": sorted(set(d["tags"]) | {f"domain:{a.label}"})})

    path = ROOT / "data" / f"ablation_domain_{a.label}.jsonl"
    with path.open("w", encoding="utf-8", newline="\n") as fp:
        for r in out:
            fp.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"wrote {len(out)} docs -> {path}")


if __name__ == "__main__":
    main()
