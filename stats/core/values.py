"""
値ストア（参照層）。`stats/data/values/<series_id>.jsonl`（1行＝1値）。設計は docs/参照粒度設計.md §4–§6。

型と読み書きは共有ライブラリ `polyarchy_values.values`（2026-12-05 に切り出し）。本モジュールは統計参照DB の置き場
（`VALUES_DIR`）と地域の既定値（"JP"）を載せた入口。

- value は公表どおりの**文字列**（換算・丸めなし）。
- 1行： {"period","region","value","status","vintage","retrieved_at","accessor":{...具体値},"published_at"?}
- lookup は (period, region) 完全一致のみ。無ければ None。
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from polyarchy_values.values import ValueRecord  # noqa: F401（再公開＝取込が使う）
from polyarchy_values.values import ValueStore as _ValueStore
from polyarchy_values.values import write_values as _write_values

from stats.core.paths import VALUES_DIR

DEFAULT_REGION = "JP"   # 全国


def write_values(series_id: str, records: Iterable[ValueRecord]) -> int:
    """系列の値ファイルを丸ごと書き換える（最新 vintage のみ保持＝設計 §5）。"""
    return _write_values(VALUES_DIR, series_id, records)


class ValueStore(_ValueStore):
    def __init__(self, base: Path = VALUES_DIR):
        super().__init__(base, default_region=DEFAULT_REGION)
