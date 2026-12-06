"""
層のゲート（開発計画 §4・§7）。

    python -m foreign.eval.layer_gate

1. 索引の全点が公開層（layer≠公開 の点が 0）。
2. 自己試験：一時コレクションに公開の点と、同じ語を含む機密の点を入れ、通常の検索（層の引数なし）に機密が
   出ないこと・層を明示した生のフィルタでは機密が取れること（データは在るのに出ない＝仕組みで遮断）。
   収録の一覧（list_orgs・vocabulary）にも機密の点の文書が出ないこと。
3. 共有ライブラリが layer の無い検索を拒むこと。
"""
import sys
import uuid

from qdrant_client import QdrantClient, models

from foreign.core import config
from foreign.core.search import ForeignFilter, ForeignSearch
from polyarchy_retrieval.qdrant import DENSE_NAME, QdrantCorpusStore, ensure_collection

TMP = "foreign_layertest"
PHRASE = "layergate selftest zetaword"
SECRET_ORG = "zz_secret_org"


def main() -> int:
    qc = QdrantClient(url=config.QDRANT_URL, timeout=120)
    bad = []
    nonpub = qc.count(config.COLLECTION, count_filter=models.Filter(must_not=[
        models.FieldCondition(key="layer", match=models.MatchValue(value="公開"))]), exact=True).count
    if nonpub:
        bad.append(f"公開以外の点が {nonpub} 件")

    src, _ = qc.scroll(config.COLLECTION, limit=6, with_payload=True, with_vectors=[DENSE_NAME])
    ensure_collection(qc, TMP, recreate=True, dense_dim=config.DENSE_DIM,
                      keyword_fields=config.KEYWORD_FIELDS, integer_fields=config.INTEGER_FIELDS)
    pts = []
    for i, p in enumerate(src):
        pl = dict(p.payload)
        layer = "機密" if i < 2 else "公開"
        pl.update(layer=layer, text=f"{PHRASE} ({layer}) " + pl["text"], body=f"{PHRASE} ({layer}) " + pl["body"])
        if layer == "機密":   # 機密の点だけが持つ主体と文書＝一覧に出たら漏れ
            pl.update(org=SECRET_ORG, doc_id=f"secret_{i}")
        pts.append(models.PointStruct(id=str(uuid.uuid4()), vector={DENSE_NAME: p.vector[DENSE_NAME]}, payload=pl))
    qc.upsert(TMP, points=pts, wait=True)
    try:
        s = ForeignSearch(collection=TMP)
        got = s.search(PHRASE, top_k=10)
        leaked = [h for h in got if h.meta["layer"] != "公開"]
        flt = ForeignFilter(layers=("機密",))
        raw = s.searcher.fused_ids(s.embed.get_query_embedding(PHRASE), PHRASE, flt.qdrant(), flt.matches, False)
        if leaked:
            bad.append(f"通常の検索に機密が {len(leaked)} 件")
        if not raw:
            bad.append("自己試験の前提が崩れている（層を明示しても機密が取れない）")
        if SECRET_ORG in s.vocabulary()["orgs"] or any(o["org"] == SECRET_ORG for o in s.list_orgs()):
            bad.append("収録の一覧に機密の点の主体が出た")
        print(f"  自己試験：通常の検索 {len(got)} 件（機密 {len(leaked)}）・機密を明示した生のフィルタ {len(raw)} 件")
        try:
            QdrantCorpusStore({TMP: TMP}, url=config.QDRANT_URL).search_dense(
                TMP, pts[0].vector[DENSE_NAME], models.Filter(must=[]), 3)
            bad.append("layer の無い検索が拒まれなかった")
        except ValueError:
            pass
    finally:
        qc.delete_collection(TMP)

    print(f"[層ゲート] {config.COLLECTION}: 取り違え {len(bad)}")
    for b in bad:
        print("  ✗", b)
    print("PASS" if not bad else "FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
