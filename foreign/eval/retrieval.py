"""
検索のアンカー（開発計画 §4）：固定の問の hit@5・MRR を、問の言語ごとに出す。

    python -m foreign.eval.retrieval                 # 全問
    python -m foreign.eval.retrieval --dump-topk out.json

問は利用者が聞く日本語（ja）と、同じ問を文書の言語に訳したもの（en。独語の文書の問は de も）。**基準は ja と en を
別々に置く**（2026-12-06 運営者の決定＝開発計画 §10.2-5。文書は原語なので、日本語の問は言語をまたぐぶん弱い＝
1 本にまとめると、どちらが動いたのか見えない）。de は 1 問だけ＝参考。

正解の判定＝返った断片が正解の文書で、正解の頁（PDF）にあるか、正解の段落の範囲（HTML）にかかる。
アンカーは回帰を見つけるためのもの（最大化する KPI ではない＝固定の問に合わせた検索側の調整をしない）。
"""
import argparse
import json
import sys

from foreign.core.paths import EVAL_DIR
from foreign.core.search import ForeignSearch

LANGS = ("ja", "en", "de")


def is_hit(q: dict, m: dict) -> bool:
    if m["doc_id"] != q["doc_id"]:
        return False
    if "pages" in q:
        return m.get("page") in q["pages"]
    return any(m.get("para_start", 0) <= hi and lo <= m.get("para_end", -1) for lo, hi in q["paragraphs"])


def where(m: dict) -> str:
    return f"{m['doc_id']}#p{m['page']}" if m.get("page") else f"{m['doc_id']}#para{m['para_start']}-{m['para_end']}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--dump-topk", default=None)
    args = ap.parse_args()
    qs = json.load(open(EVAL_DIR / "anchor_questions.json", encoding="utf-8"))["questions"]
    svc = ForeignSearch()
    by = {lang: {"hit": [], "rr": [], "ranks": [], "miss": []} for lang in LANGS}
    dump = {}
    for q in qs:
        for lang in LANGS:
            if lang not in q:
                continue
            metas = [h.meta for h in svc.search(q[lang], top_k=args.top_k)]
            rank = next((i for i, m in enumerate(metas, 1) if is_hit(q, m)), None)
            b = by[lang]
            b["hit"].append(1.0 if rank else 0.0)
            b["rr"].append(1.0 / rank if rank else 0.0)
            b["ranks"].append(str(rank) if rank else "—")
            dump[f"{q['id']}.{lang}"] = [where(m) for m in metas]
            if not rank:
                b["miss"].append(f"{q['id']}（{lang}）: {q[lang][:44]}")
    m = lambda x: sum(x) / len(x) if x else float("nan")  # noqa: E731
    print(f"[検索のアンカー] {svc.collection}: {svc.count} 点・top_k={args.top_k}")
    print(f"{'問の言語':8}{'n':>4}{'hit@' + str(args.top_k):>9}{'MRR':>8}  順位（問の順）")
    for lang in LANGS:
        b = by[lang]
        if b["hit"]:
            print(f"{lang.upper():8}{len(b['hit']):>4}{m(b['hit']) * 100:>8.1f}%{m(b['rr']):>8.3f}  {' '.join(b['ranks'])}")
    misses = [x for lang in LANGS for x in by[lang]["miss"]]
    if misses:
        print(f"ミス {len(misses)} 問:")
        for x in misses:
            print("  " + x)
    if args.dump_topk:
        json.dump(dump, open(args.dump_topk, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
