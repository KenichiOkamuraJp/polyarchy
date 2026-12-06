"""
帰属の正しさのゲート（開発計画 §4・§7）：索引の全断片の帰属を、人が確かめたラベルと突き合わせる。

    python -m foreign.eval.attribution_gate

判定＝**取り違え 0 件**：
1. 索引にある文書とラベルのある文書が同じ（ラベルの無い文書が索引に入っていない）。
2. 全断片の国・国際機関・発行機関・言語・発行日・文書種別がラベルと同じ。国と国際機関はどちらか一方だけ。
   日本の主体の断片が無い。原本の URL のホストがラベルのホスト（発行した主体のサイト）。利用条件が付いている。
3. ラベルの evidence（発行主体・文書名・日付を示す文字）が、その文書のその頁・段落の断片の本文にある
   ＝断片が別の文書のものと入れ替わっていない。
4. 絞り込み：収録のある国・国際機関・発行機関のそれぞれで絞って検索し、返った断片が全部その値（アンカー問の全部で）。
   国と国際機関を一緒に渡すと、そのどちらかだけが返る。
"""
import json
import re
import sys
from collections import defaultdict
from urllib.parse import urlparse

from foreign.core.paths import EVAL_DIR
from foreign.core.search import ForeignFilter, ForeignSearch

FIELDS = ("country", "intl_org", "org", "lang", "date", "doc_kind")


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def main() -> int:
    labels = {d["doc_id"]: d for d in json.load(open(EVAL_DIR / "attribution_labels.json", encoding="utf-8"))["documents"]}
    anchors = json.load(open(EVAL_DIR / "anchor_questions.json", encoding="utf-8"))["questions"]
    svc = ForeignSearch()
    bad = []
    by_doc = defaultdict(list)
    for m in svc.meta.values():
        by_doc[m["doc_id"]].append(m)
    if set(by_doc) != set(labels):
        bad.append(f"索引とラベルの文書が違う（ラベルなし {sorted(set(by_doc) - set(labels))}・索引に無い {sorted(set(labels) - set(by_doc))}）")
    wrong = 0
    for did, ms in by_doc.items():
        lab = labels.get(did)
        if not lab:
            continue
        for m in ms:
            diffs = [f for f in FIELDS if m.get(f) != lab[f]]
            if bool(m.get("country")) == bool(m.get("intl_org")):
                diffs.append("国と国際機関の両方、またはどちらも無い")
            if m.get("country") == "JPN":
                diffs.append("日本の主体")
            if urlparse(m.get("source_url", "")).hostname != lab["host"]:
                diffs.append("原本のホスト")
            if m.get("license") not in ("◎", "○", "△") or not m.get("license_terms"):
                diffs.append("利用条件")
            if diffs:
                wrong += 1
                if wrong <= 5:
                    bad.append(f"{did}: 帰属がラベルと違う {diffs}")
        for ev in lab["evidence"]:
            if "page" in ev:
                text = " ".join(m["body"] for m in ms if m.get("page") == ev["page"])
            else:
                text = " ".join(m["body"] for m in ms if m.get("para_start", 0) <= ev["para"] <= m.get("para_end", -1))
            if norm(ev["phrase"]) not in norm(text):
                bad.append(f"{did}: 原本の文字「{ev['phrase']}」が {'p' + str(ev['page']) if 'page' in ev else 'para ' + str(ev['para'])} の断片に無い")
    if wrong > 5:
        bad.append(f"…帰属の違う断片は計 {wrong} 件")

    vocab = svc.vocabulary()
    queries = [q["en"] for q in anchors]
    n_filtered = 0
    for arg, key in (("countries", "country"), ("intl_orgs", "intl_org"), ("orgs", "org")):
        for val in vocab[arg]:
            for q in queries:
                hits = svc.search(q, ForeignFilter(**{arg: (val,)}), top_k=5)
                n_filtered += 1
                if not hits:
                    bad.append(f"{arg}={val} で検索が空（収録があるのに）")
                    break
                if leak := [h.meta["doc_id"] for h in hits if h.meta.get(key) != val]:
                    bad.append(f"{arg}={val} の絞り込みに別の主体の断片 {leak}")
                    break
    if vocab["countries"] and vocab["intl_orgs"]:
        c, o = vocab["countries"][0], vocab["intl_orgs"][0]
        hits = svc.search(queries[-1], ForeignFilter(countries=(c,), intl_orgs=(o,)), top_k=20)
        got = {h.meta["country"] or h.meta["intl_org"] for h in hits}
        if not got <= {c, o} or not hits:
            bad.append(f"国と国際機関を一緒に渡した絞り込みが {sorted(got)} を返した（{c}・{o} だけのはず）")
    print(f"[帰属] {svc.collection}: {len(by_doc)} 文書・{svc.count} 断片・ラベル {len(labels)} 文書・"
          f"絞り込みの検索 {n_filtered} 回・取り違え {len(bad)}")
    for b in bad:
        print("  ✗", b)
    print("PASS" if not bad else "FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
