"""
値ストア（参照層）。`intlstats/data/values/<series_id>.jsonl`（1行＝1値）。

型と読み書きは共有ライブラリ `polyarchy_values.values`。本モジュールは海外統計DB の置き場（`VALUES_DIR`）を載せた入口。
**地域の既定値は無い**（空）＝国を省いた参照は、どの国の値にも当たらない（聞かれていない国の値を返さない）。

- value は公表どおりの**文字列**（換算・丸めなし）。
- lookup は (period, region) 完全一致のみ。無ければ None。
"""
from __future__ import annotations

from pathlib import Path
from typing import Iterable

from polyarchy_values.values import ValueRecord  # noqa: F401（再公開＝取込が使う）
from polyarchy_values.values import ValueStore as _ValueStore
from polyarchy_values.values import write_values as _write_values

from intlstats.core.paths import VALUES_DIR

DEFAULT_REGION = ""   # 既定の国は無い


def write_values(series_id: str, records: Iterable[ValueRecord]) -> int:
    """系列の値ファイルを丸ごと書き換える（最新 vintage のみ保持）。"""
    return _write_values(VALUES_DIR, series_id, records)


class ValueStore(_ValueStore):
    def __init__(self, base: Path = VALUES_DIR):
        super().__init__(base, default_region=DEFAULT_REGION)
