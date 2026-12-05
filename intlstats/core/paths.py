"""
intlstats のデータ置き場（パス決定の唯一の定義）。各モジュールは `Path(__file__)` からの相対計算をせず、ここを参照する。

    intlstats/data/
      registry/series.jsonl    REGISTRY_PATH（seed_registry の生成物・git で追跡）
      values/<series_id>.jsonl VALUES_DIR（値ストア・git 外）
      cache/<kind>/<取得日>/   CACHE_DIR（原本・git 外）
      eval/                    EVAL_DIR（評価セット・git で追跡）
      query_log/queries.jsonl  QUERY_LOG_PATH（捕捉ログ・git 外。env INTLSTATS_QUERY_LOG で上書き）
"""
from __future__ import annotations

import os
from pathlib import Path

INTLSTATS_DIR = Path(__file__).resolve().parents[1]      # intlstats/
ROOT_DIR = INTLSTATS_DIR.parent                            # リポジトリ root
DATA_DIR = INTLSTATS_DIR / "data"
REGISTRY_DIR = DATA_DIR / "registry"
REGISTRY_PATH = REGISTRY_DIR / "series.jsonl"
VALUES_DIR = DATA_DIR / "values"
CACHE_DIR = DATA_DIR / "cache"
EVAL_DIR = DATA_DIR / "eval"
QUERY_LOG_PATH = Path(os.environ.get("INTLSTATS_QUERY_LOG") or (DATA_DIR / "query_log" / "queries.jsonl"))
