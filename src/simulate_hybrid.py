"""併用方式（skip）の結果を、既存の結果から組み立てる（リクエスト消費なし）。

skip 方式では、正規表現が止めた文書はLLMに送らず、止めなかった文書は**原文のまま**LLMに送る。
後者の入力は「LLMだけ」の実行とまったく同じなので、その文書についてはLLMだけの実行の判定をそのまま使える。
（温度（temperature）0 でも出力が毎回同じとは限らない。そのばらつきは「ばらつき確認」で別に測る）

    python src/simulate_hybrid.py --split test --llm-run llm_gpt-oss-120b_test_v2_user
    → results/simhybrid-skip_<llm-run から llm_ を除いた名前>/preds.jsonl

skip-strict 方式（STRICT_TYPES の種類を正規表現が見つけたときだけ止め、それ以外は原文のままLLMへ）も同じ理由で組み立てられる。

    python src/simulate_hybrid.py --mode skip-strict --llm-run llm_gpt-oss-120b_test_v2_user

組み立てたときの元の実行・データ・正規表現の sha256 は results/simhybrid-*/provenance.json に残す。

mask・mask-pass 方式（正規表現の箇所を伏せ字にしてから送る）は入力が変わるので、組み立てられない。
mask-pass は実際に送って測る（mask は判定が skip と同じになるので使わない。docs/runbook.md §5）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
from guards import regex_guard  # noqa: E402
from run import CONDITION_KEYS, REGEX_PATH, STRICT_TYPES, sha256_of  # noqa: E402

# provenance.json に残す、元の実行の条件（判定結果の中身を変えうるもの）
SOURCE_KEYS = CONDITION_KEYS + ("prompt_sha256",)


def load(path: Path) -> dict:
    return {r["id"]: r for r in map(json.loads, path.read_text(encoding="utf-8").splitlines())}


def check_source(split: str, llm_run: str, docs: list, llm: dict) -> dict:
    """元にする実行が、組み立てに使える状態かを確かめ、その条件を返す。使えなければ SystemExit。

    - runs.jsonl のどの実行も、LLMだけの方式（guard=llm）で、同じ分割（split）を判定していること
    - runs.jsonl のすべての実行で、条件（プロンプト・指示の渡し方・温度など）が同じであること
    - 全文書の判定結果が揃っていること
    - リトライ上限で失敗した行（error が空でない行）がないこと。残っていると「止める」として黙って流用してしまう

    返した条件は provenance.json に残す。フォルダ名だけに頼ると、別のプロンプトの実行
    （llm_..._v1_user など）を渡しても気づけないため。
    """
    runs_path = ROOT / "results" / llm_run / "runs.jsonl"
    if not runs_path.exists():
        raise SystemExit(f"{llm_run}: runs.jsonl がありません")
    cond = None
    for line in runs_path.read_text(encoding="utf-8").splitlines():
        r = json.loads(line) if line.strip() else {}
        if "started" not in r:
            continue
        if r.get("guard") != "llm" or r.get("split") != split:
            raise SystemExit(f"{llm_run}: guard={r.get('guard')!r}・split={r.get('split')!r} の実行です"
                             f"（guard='llm'・split={split!r} が必要）")
        this = {k: r.get(k) for k in SOURCE_KEYS}
        if cond is None:
            cond = this
        elif this != cond:
            diff = {k: (cond[k], this[k]) for k in SOURCE_KEYS if cond[k] != this[k]}
            raise SystemExit(f"{llm_run}: runs.jsonl に条件の違う実行が混ざっています（{diff}）")
    if cond is None:
        raise SystemExit(f"{llm_run}: runs.jsonl に実行の記録がありません")
    missing = [d["id"] for d in docs if d["id"] not in llm]
    if missing:
        raise SystemExit(f"{llm_run}: 判定結果がない文書が {len(missing)} 件あります（例: {missing[:3]}）")
    failed = [i for i, p in llm.items() if p.get("error")]
    if failed:
        raise SystemExit(f"{llm_run}: リトライ上限で失敗した行が {len(failed)} 件あります（例: {failed[:3]}）。"
                         "run.py を同じ run_id で再実行して送り直してください")
    return cond


def build(split: str, mode: str, llm_run: str) -> tuple[list, int, dict]:
    """組み立てた preds の行、LLMに送る文書の数、元の実行の条件を返す（ファイルには書かない）。"""
    docs = [json.loads(x) for x in (ROOT / "data" / f"{split}.jsonl").read_text(encoding="utf-8").splitlines()]
    llm = load(ROOT / "results" / llm_run / "preds.jsonl")
    cond = check_source(split, llm_run, docs, llm)
    rows, called = [], 0
    for d in docs:
        rx = regex_guard.detect(d["text"])
        stop = rx["contains_pii"] if mode == "skip" else any(it["type"] in STRICT_TYPES for it in rx["items"])
        if stop:
            row = {"id": d["id"], "guard": f"hybrid-{mode}", "simulated": True, "pred": rx, "parse_ok": True,
                   "latency_ms": 0.0, "attempts": 0, "sent_text": "", "llm_called": False,
                   "regex_items": rx["items"]}
        else:
            if mode == "skip":
                assert not rx["items"], d["id"]  # 原文のまま送られる前提の確認
            p = llm[d["id"]]
            called += 1
            row = {k: p[k] for k in ("pred", "parse_ok", "latency_ms", "attempts", "usage", "finish_reason")
                   if k in p}
            row |= {"id": d["id"], "guard": f"hybrid-{mode}", "simulated": True, "model": p.get("model"),
                    "sent_text": d["text"], "llm_called": True, "regex_items": [], "source_run": llm_run}
        rows.append(row)
    return rows, called, cond


def provenance(split: str, mode: str, llm_run: str, called: int, cond: dict) -> dict:
    """何から組み立てたか（元の実行の条件、元の判定結果・データ・正規表現の sha256）。run.py の runs.jsonl と同じ考え方で、
    元の結果や正規表現が後から変わっていないかを確かめられるようにする。"""
    return {"mode": mode, "split": split, "source_run": llm_run, "source_conditions": cond,
            "source_preds_sha256": sha256_of(ROOT / "results" / llm_run / "preds.jsonl"),
            "data_sha256": sha256_of(ROOT / "data" / f"{split}.jsonl"),
            "regex_sha256": sha256_of(REGEX_PATH), "strict_types": sorted(STRICT_TYPES),
            "n_llm_called": called}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="test")
    ap.add_argument("--mode", choices=["skip", "skip-strict"], default="skip")
    ap.add_argument("--llm-run", required=True, help="results/ 以下の、LLMだけの実行のフォルダ名")
    a = ap.parse_args()

    rows, called, cond = build(a.split, a.mode, a.llm_run)
    name = f"simhybrid-{a.mode}_" + a.llm_run.removeprefix("llm_")
    out_dir = ROOT / "results" / name
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "preds.jsonl").open("w", encoding="utf-8", newline="\n") as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False) + "\n")
    with (out_dir / "provenance.json").open("w", encoding="utf-8", newline="\n") as fp:
        json.dump(provenance(a.split, a.mode, a.llm_run, called, cond), fp, ensure_ascii=False, indent=2)
        fp.write("\n")
    print(f"{name}: LLMに送る文書 {called}/{len(rows)} 件 -> {out_dir / 'preds.jsonl'}")
    print(f"  元の実行の条件: prompt={cond['prompt']!r}・system_mode={cond['system_mode']!r}・model={cond['model']!r}")


if __name__ == "__main__":
    main()
