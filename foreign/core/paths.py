"""置き場（原本・中間物・評価）。原本と中間物は git 外。"""
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PKG_DIR / "data"
RAW_DIR = DATA_DIR / "raw"             # 原本（PDF・HTML）＝<文書の id>/<ファイル名>
CACHE_DIR = DATA_DIR / "cache"         # 抽出・断片化の中間物
MANIFEST = RAW_DIR / "manifest.jsonl"  # 原本の目録（1 行 1 文書：取得元の URL・大きさ・sha256・取得日）
UNITS = CACHE_DIR / "units.jsonl"      # 検索の単位（断片）
DOCUMENTS = CACHE_DIR / "documents.jsonl"  # 文書ごとの抽出の結果（頁数・字数・断片の数・言語の確認）
EVAL_DIR = PKG_DIR / "eval"
QUERY_LOG = DATA_DIR / "query_log" / "queries.jsonl"  # 捕捉ログ（30 日で削除＝箱の timer・S3 ライフサイクル）
