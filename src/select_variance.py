"""ばらつき確認の対象100件を選ぶ（リクエスト消費なし）。

温度（temperature）0 でも同じ入力に同じ判定が返るとは限らない。同じ文書を繰り返し送り、判定が入れ替わる割合を測る。

- 誤り群（最大50件）：本実験で gpt-oss-120b または llm-jp が誤った文書（見逃し・誤検知）。入れ替わりが起きやすいと考えられる
- 無作為群（残り）：test 全体からセット別の件数比で無作為に選ぶ（seed 固定）。全体の入れ替わり率の目安

誤り群は入れ替わりやすい文書に偏っているので、2群の結果は分けて報告する。

    python src/select_variance.py   → data/variance_ids.json
    python src/run.py --guard llm --model gpt-oss-120b --split test --prompt guard_v2 --system-mode user \\
        --ids $(python -c "import json;print(','.join(json.load(open('data/variance_ids.json'))['all']))") \\
        --run-id var1_gpt-oss-120b_test_v2_user    # var1〜var3 を同じ時期に続けて取る（docs/runbook.md §6）
"""
from __future__ import annotations

import json
import random
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from score import evaluate, load_jsonl  # noqa: E402

TOTAL, ERR_MAX, SEED = 100, 50, 11
RUNS = ["llm_gpt-oss-120b_test_v2_user", "llm_llm-jp_test_v2_user"]


def main():
    data = load_jsonl(ROOT / "data" / "test.jsonl")
    errs = []
    for run in RUNS:
        r = evaluate(data, load_jsonl(ROOT / "results" / run / "preds.jsonl"))
        errs.append(r["miss_ids"] + r["false_alarm_ids"])
    rng = random.Random(SEED)
    must = errs[0]  # gpt-oss の誤りは件数が少ないので全部入れる
    if len(must) > ERR_MAX:  # 全部入れると誤り群の上限を超える（選び方を決め直す必要がある）
        raise SystemExit(f"{RUNS[0]} の誤りが {len(must)} 件あり、誤り群の上限 {ERR_MAX} 件を超えます")
    rest = [i for i in errs[1] if i not in must]
    err = must + rng.sample(rest, min(len(rest), ERR_MAX - len(must)))
    err_set = set(err)

    by_set = {}
    for d in data:
        if d["id"] in err_set:
            continue
        s = next(t for t in d["tags"] if t.startswith("set:"))
        by_set.setdefault(s, []).append(d["id"])
    n_rand = TOTAL - len(err)
    pool = sum(len(v) for v in by_set.values())
    # セットごとの件数は最大剰余法で決める（合計がちょうど n_rand になる。四捨五入して後で切り詰めると、
    # 名前順で後ろのセットだけが削られて偏るため）。data/variance_ids.json の選定では四捨五入でも合計が
    # ちょうど 50 で、配分は同じ
    quota = {s: n_rand * len(ids) / pool for s, ids in by_set.items()}
    alloc = {s: int(q) for s, q in quota.items()}
    for s in sorted(quota, key=lambda s: (alloc[s] - quota[s], s))[:n_rand - sum(alloc.values())]:
        alloc[s] += 1
    rand = []
    for s, ids in sorted(by_set.items()):
        rand += rng.sample(ids, alloc[s])

    sets = {d["id"]: next(t for t in d["tags"] if t.startswith("set:")) for d in data}
    out = {"seed": SEED, "source_runs": RUNS, "error_group": sorted(err), "random_group": sorted(rand),
           "all": sorted(err + rand)}
    (ROOT / "data" / "variance_ids.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8",
                                                       newline="\n")
    print(f"誤り群 {len(err)}件 {dict(Counter(sets[i] for i in err))}")
    print(f"無作為群 {len(rand)}件 {dict(Counter(sets[i] for i in rand))}")


if __name__ == "__main__":
    main()
