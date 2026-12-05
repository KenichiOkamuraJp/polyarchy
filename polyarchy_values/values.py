"""
値ストア（参照層）。`<置き場>/<series_id>.jsonl`（1行＝1値）。置き場は引数で受ける（各コーパスが決める）。

- value は公表どおりの**文字列**（換算・丸めなし）。
- 1行： {"period","region","value","status","vintage","retrieved_at","accessor":{...具体値},"published_at"?}
- lookup は (period, region) 完全一致のみ。無ければ None。
- 地域の既定値（`default_region`）もコーパスが決める＝行に region が無いとき・引数を省いたときに使う。

メモリの持ち方（2026-12-05）：
- **全系列をなめる入口は値を抱えない**＝値があるか（`has_data`）・期の両端（`period_bounds`）・最後の期（`last_period`）は、
  値ファイルを読んで小さな写し（系列×地域ごとの両端だけ）を残し、値そのものは持たない。目録・調査主体の一覧・検索の行・
  ヘルスチェックのように、値を返さずに多くの系列を見る処理はこの 3 つだけを使う。
- **値を返す入口は系列ごとに抱え、件数に上限がある**（`max_records`）＝`lookup`・`periods`・`all_periods`・`last_retrieved`・
  `count` は系列の値を全部読んで抱える。上限を超えたら、最後に引いたのが最も古い系列から手放す（次に引かれたら読み直す＝
  答えは同じ）。いま引いた 1 系列は、単独で上限を超えていても手放さない。
- 値ファイルはプロセスが動いている間は変わらない前提（取込は別のプロセス・箱はデータの更新のたびにサービスを上げ直す）。
"""
from __future__ import annotations

import json
import threading
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

# 抱えておく値の件数の上限（既定）。1 件は実測で約 1.5 KB＝この上限で約 0.25 GB。小さくすると読み直しが増え、
# 大きくするとメモリが増える（上限なしのとき、全系列を 1 度ずつ引くとメモリは値の全量になる）。
MAX_HELD_RECORDS = 150_000


@dataclass(frozen=True)
class ValueRecord:
    series_id: str
    period: str
    region: str
    value: str
    status: str
    vintage: str
    retrieved_at: str
    accessor: dict
    published_at: str = ""
    kind: str = ""        # 値単位の区別（"projection" のときのみ設定。空＝系列の kind を継承）

    def to_json(self) -> dict:
        d = {"period": self.period, "region": self.region, "value": self.value, "status": self.status,
             "vintage": self.vintage, "retrieved_at": self.retrieved_at, "published_at": self.published_at,
             "accessor": self.accessor}
        if self.kind:
            d["kind"] = self.kind
        return d


def write_values(base: Path, series_id: str, records: Iterable[ValueRecord]) -> int:
    """系列の値ファイルを丸ごと書き換える（最新 vintage のみ保持）。"""
    base.mkdir(parents=True, exist_ok=True)
    recs = sorted(records, key=lambda r: (r.region, r.period))
    with (base / f"{series_id}.jsonl").open("w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r.to_json(), ensure_ascii=False) + "\n")
    return len(recs)


class ValueStore:
    def __init__(self, base: Path, default_region: str = "", max_records: int = MAX_HELD_RECORDS):
        self.base = base
        self.default_region = default_region
        self.max_records = max_records
        # 抱えている値：系列 → {(期, 地域): 値}。並びは「最後に引いた順」（先頭が最も古い）
        self._cache: OrderedDict[str, dict[tuple[str, str], ValueRecord]] = OrderedDict()
        self._held = 0
        # 小さな写し（手放さない）：系列 → {地域: (最初の期, 最後の期)}／系列 → 値があるか
        self._bounds: dict[str, dict[str, tuple[str, str]]] = {}
        self._has: dict[str, bool] = {}
        # ツールを動かすスレッドとヘルスチェックが同じ値ストアを使う＝抱える・手放すは 1 つずつ
        self._lock = threading.RLock()

    def _region(self, region: Optional[str]) -> str:
        return self.default_region if region is None else region

    def _rows(self, series_id: str) -> Iterator[dict]:
        """値ファイルの行（空行を除く）。ファイルが無ければ何も出さない。"""
        p = self.base / f"{series_id}.jsonl"
        if not p.exists():
            return
        with p.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    yield json.loads(line)

    def _load(self, series_id: str) -> dict[tuple[str, str], ValueRecord]:
        with self._lock:
            idx = self._cache.get(series_id)
            if idx is not None:
                self._cache.move_to_end(series_id)
                return idx
            idx = {}
            for d in self._rows(series_id):
                r = ValueRecord(series_id=series_id, period=d["period"], region=d.get("region", self.default_region),
                                value=str(d["value"]), status=d.get("status", ""), vintage=d.get("vintage", ""),
                                retrieved_at=d.get("retrieved_at", ""), accessor=d.get("accessor", {}),
                                published_at=d.get("published_at", ""), kind=d.get("kind", ""))
                idx[(r.period, r.region)] = r
            self._cache[series_id] = idx
            self._held += len(idx)
            bounds: dict[str, tuple[str, str]] = {}
            for period, region in idx:
                lo, hi = bounds.get(region, (period, period))
                bounds[region] = (min(lo, period), max(hi, period))
            self._bounds[series_id] = bounds        # 読んだついでに小さな写しも作る（手放した後も読み直さずに答えられる）
            while self._held > self.max_records and len(self._cache) > 1:
                _old, dropped = self._cache.popitem(last=False)
                self._held -= len(dropped)
            return idx

    def _summary(self, series_id: str) -> dict[str, tuple[str, str]]:
        """地域ごとの期の両端（文字列の並びの先頭と末尾＝`periods()` の [0] と [-1]）。値は抱えない。"""
        with self._lock:
            bounds = self._bounds.get(series_id)
            if bounds is None:
                bounds = {}
                for d in self._rows(series_id):
                    region, period = d.get("region", self.default_region), d["period"]
                    lo, hi = bounds.get(region, (period, period))
                    bounds[region] = (min(lo, period), max(hi, period))
                self._bounds[series_id] = bounds
            return bounds

    @property
    def held_records(self) -> int:
        """いま抱えている値の件数（検査・観測用）。"""
        return self._held

    @property
    def held_series(self) -> list[str]:
        """いま値を抱えている系列（最後に引いたのが古い順・検査用）。"""
        with self._lock:
            return [sid for sid, idx in self._cache.items() if idx]

    def has_data(self, series_id: str) -> bool:
        """値が 1 件でもあるか。値は抱えない（値ファイルの最初の 1 行を見るだけ）。"""
        with self._lock:
            if series_id in self._bounds:
                return bool(self._bounds[series_id])
            has = self._has.get(series_id)
            if has is None:
                rows = self._rows(series_id)
                try:
                    has = next(rows, None) is not None
                finally:
                    rows.close()
                self._has[series_id] = has
            return has

    def period_bounds(self, series_id: str, region: Optional[str] = None) -> Optional[tuple[str, str]]:
        """その地域の期の両端＝(`periods()` の先頭, 末尾)。値が無ければ None。値は抱えない。"""
        return self._summary(series_id).get(self._region(region))

    def last_period(self, series_id: str) -> str:
        """全地域を通じた最後の期＝`all_periods()` の末尾（無ければ空）。値は抱えない。"""
        return max((hi for _lo, hi in self._summary(series_id).values()), default="")

    def lookup(self, series_id: str, period: str, region: Optional[str] = None) -> Optional[ValueRecord]:
        return self._load(series_id).get((period, self._region(region)))

    def periods(self, series_id: str, region: Optional[str] = None) -> list[str]:
        region = self._region(region)
        return sorted(p for (p, r) in self._load(series_id) if r == region)

    def all_periods(self, series_id: str) -> list[str]:
        """全地域を通じた期間の一覧（地域粒度が national/pref/cty のどれでも空にならない）。"""
        return sorted({p for (p, _r) in self._load(series_id)})

    def last_retrieved(self, series_id: str) -> str:
        """値の retrieved_at の最大（＝最後に取り込んだ日・無ければ空）。"""
        return max((r.retrieved_at for r in self._load(series_id).values()), default="")

    def count(self, series_id: str) -> int:
        return len(self._load(series_id))
