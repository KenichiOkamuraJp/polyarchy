"""
海外政策文書DB の設定（調整値は本ファイルだけ・env で上書き可）。

env 名はほかのサービスと衝突しない名前にする（箱では deploy.env が全ユニット共通＝FOREIGN_ を付ける）。
手元の Qdrant は政策主張DB（qdrant-dev）・審議会議事録DB（qdrant-delib）と分ける（評価前のコレクションを混ぜない）。

部品は 2026-12-06 に手元の実測（M0）で比べて決めた（docs/海外政策文書DB_開発計画.md §10.1）：
- 埋め込み＝多言語（multilingual-e5-base）。日本語の検索語でも英語・独語の文書に当たるようにする。
- リランカー＝政策主張DB・審議会議事録DB と同じもの（題名つきの断片では英語の問にも効いた）。
- BM25 の語の分け方＝空白と小文字化（日本語の分かち書きは英独語に合わない）。
- 形と数＝ほかの文書検索と同じ（意味検索 50＋BM25 50 → RRF → 上位 30 を並べ替え → 既定 5 件・上限 20）。
"""
import os

from foreign.core.paths import DATA_DIR

QDRANT_URL = os.getenv("FOREIGN_QDRANT_URL", "http://localhost:6350")
COLLECTION = os.getenv("FOREIGN_COLLECTION", "foreign_v1")
CORPUS = "foreign"
VOCAB_DIR = DATA_DIR / "bm25"

# モデルは共有ライブラリの登録のキー（版の固定は polyarchy_retrieval.models の 1 箇所）
EMBEDDING = os.getenv("FOREIGN_EMBEDDING", "multilingual_e5_base_pfx")
RERANKER = os.getenv("FOREIGN_RERANKER", "jp_reranker_xsmall_v1")
DENSE_DIM = 768  # multilingual-e5-base
BM25_TOKENIZER = "simple"  # 索引の語彙にも同じ名前が刻まれる（違う分け方で引くと共有ライブラリが止める）

# 検索の幅（ベクトル・BM25 の候補数 → RRF → リランカーに渡す候補 → 返す件数）
HYBRID_KV = int(os.getenv("FOREIGN_HYBRID_KV", "50"))
HYBRID_KB = int(os.getenv("FOREIGN_HYBRID_KB", "50"))
POOL_K = int(os.getenv("FOREIGN_POOL_K", "30"))
TOP_K = 5
TOP_K_MAX = 20
FILTER_WIDEN = 5
QDRANT_EXACT = os.getenv("FOREIGN_QDRANT_EXACT", "1").lower() not in ("0", "false", "no", "")

# 断片の大きさ（字）。PDF は頁をまたがない・HTML は段落を順に詰める（foreign/ingest/build.py）
MAX_CHARS = 1200
MIN_CHARS = 20

DEFAULT_LAYERS = ("公開",)

# 絞り込み用の索引（payload index）。layer は共有ライブラリが必須にしている。
KEYWORD_FIELDS = ("country", "intl_org", "org", "layer", "doc_kind", "lang", "policy_tags", "doc_id")
INTEGER_FIELDS = ("date_int",)
