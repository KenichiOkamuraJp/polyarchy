"""
取り込み：検索の単位（data/cache/units.jsonl）を Qdrant に入れ、BM25 の sparse 重みと語彙を作る。

    python -m foreign.ingest.qdrant_ingest            # コレクションを作り直して全件
    FOREIGN_COLLECTION=foreign_tmp python -m ...       # 別名のコレクションへ

検索の本文（payload の text＝埋め込み・BM25・リランカーの 3 つが読む）は、文書名・機関・発行日の見出しを先頭に付けた文：
「National Space Strategy (UK Space Agency, 2021-09-27)␤本文」。問は「どの国のどの文書が」を含むことが多く、本文だけ
だと文書名や機関の語が当たらないため（2026-12-06 の実測で、題名つきのほうが英語の問で良かった＝開発計画 §10.4）。
利用者に返すのは見出しの無い本文（payload の body）。
"""
import argparse
import json
import sys
import time

from qdrant_client import QdrantClient, models

from foreign.core import config
from foreign.core.paths import UNITS
from polyarchy_common.logsetup import configure_quiet_logging, get_logger
from polyarchy_common.metadata_core import validate_payload
from polyarchy_retrieval.bm25 import build_sparse_bm25
from polyarchy_retrieval.models import HF_EMBEDDING_MODELS
from polyarchy_retrieval.qdrant import DENSE_NAME, QdrantCorpusStore, ensure_collection

log = get_logger("polyarchy.foreign.ingest")
BATCH = 16


def heading(u: dict) -> str:
    return f"{u['title']} ({u['org_name']}, {u['date']})\n"


def payload(u: dict) -> dict:
    p = {k: v for k, v in u.items() if k not in ("id", "text")}
    p["body"] = u["text"]
    p["text"] = heading(u) + u["text"]
    return p


def main() -> int:
    configure_quiet_logging()
    units = [json.loads(l) for l in UNITS.open(encoding="utf-8")]
    log.info("単位 %d → %s", len(units), config.COLLECTION)
    errs = [(u["id"], e) for u in units for e in validate_payload(payload(u))]
    if errs:
        log.error("共通コアの違反 %d 件: %s", len(errs), errs[:3])
        return 1
    if len({u["id"] for u in units}) != len(units):
        log.error("断片の id が重複している")
        return 1
    qc = QdrantClient(url=config.QDRANT_URL, timeout=300)
    ensure_collection(qc, config.COLLECTION, recreate=True, dense_dim=config.DENSE_DIM,
                      keyword_fields=config.KEYWORD_FIELDS, integer_fields=config.INTEGER_FIELDS)
    embed = HF_EMBEDDING_MODELS[config.EMBEDDING]()
    units.sort(key=lambda u: len(u["text"]))  # 長さの近いもの同士で束ねる（埋め込みの詰め物を減らす）
    t0 = time.time()
    for i in range(0, len(units), BATCH):
        chunk = units[i:i + BATCH]
        pls = [payload(u) for u in chunk]
        vecs = embed.get_text_embedding_batch([p["text"] for p in pls])
        qc.upsert(config.COLLECTION, points=[
            models.PointStruct(id=u["id"], vector={DENSE_NAME: [float(x) for x in v]}, payload=p)
            for u, v, p in zip(chunk, vecs, pls)], wait=True)
        if (i // BATCH) % 10 == 0:
            log.info("  %d/%d（%.0f 秒）", i + len(chunk), len(units), time.time() - t0)
    store = QdrantCorpusStore({config.COLLECTION: config.COLLECTION}, url=config.QDRANT_URL, timeout=300)
    build_sparse_bm25(store, config.COLLECTION, config.VOCAB_DIR / f"{config.COLLECTION}_vocab.json.gz",
                      tokenizer=config.BM25_TOKENIZER)
    n = qc.count(config.COLLECTION, exact=True).count
    log.info("取り込み完了: %s に %d 点（%.0f 秒）", config.COLLECTION, n, time.time() - t0)
    return 0 if n == len(units) else 1


if __name__ == "__main__":
    # 引数は処理の前に解釈する＝--help・知らない引数は使い方を出して止まる（--help でコレクションの作り直しが始まらないように）
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args()
    sys.exit(main())
