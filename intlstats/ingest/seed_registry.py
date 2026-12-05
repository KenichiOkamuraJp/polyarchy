"""
海外統計DB の系列の定義を、登録簿 `intlstats/data/registry/series.jsonl`（と共有の表 `series_shared.json`）に書き出す。

- 定義はここ（コード）が正で、jsonl は生成物（両方 git で追跡）。変更はここを直して再生成する。
- **いまは系列が無い**（空の登録簿）＝新サービスの骨組みだけを先に建てた段（docs/海外統計DB_開発計画.md §9）。
  系列は、統計参照DB の国際比較の系列を移す段（同 §3 の段 2）で `build()` に入る。

実行（リポジトリ root）：  python -m intlstats.ingest.seed_registry
"""
from __future__ import annotations

import argparse
from pathlib import Path

from intlstats.core.paths import REGISTRY_PATH
from intlstats.core.registry import Registry, Series


def build() -> list[Series]:
    """登録する系列の一覧（定義の正）。"""
    return []


def main(path: Path = REGISTRY_PATH) -> list[Series]:
    series = build()
    Registry.write(path, series, command="python -m intlstats.ingest.seed_registry",
                   definition="intlstats/ingest/seed_registry.py")
    print(f"レジストリ書き出し: {path} 系列 {len(series)}")
    return series


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()  # --help・知らない引数は処理の前に使い方を出して止まる
    main()
