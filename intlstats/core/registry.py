"""
海外統計DB の系列の登録簿（発見層のメタデータ＋参照層の取得手段）。

型と検索の仕組みは共有ライブラリ `polyarchy_values.registry`（どのコーパスでも同じ部分）。本モジュールは**海外統計DB の語彙を
載せた入口**＝コーパス ID・機関名・地域の粒度・地域コードの形・置き場の既定値。取込・評価はここから import する
（共有ライブラリの型を直に使うと語彙が抜ける）。統計参照DB（`stats/`）は import しない。

- 収録の範囲＝国際機関・外国政府が定義・公表した統計（日本の公的統計は統計参照DB）。
- **全系列が国の粒度**＝`region_level` は `cty` だけ。系列 ID は `<org>.<dataset>.<measure>[.<dims>].<freq>.cty`。
- **地域の既定値は無い**：`region_codes`（その系列が持つ国の一覧）は系列ごとに必ず書く。国は ISO 3166-1 の 3 文字（大文字）。
  国ではない集計の地域（例 EU27・OECD 平均）の表し方は、移す系列を見て決める（開発計画 §9.9＝決めるまで登録できない）。
- 部門（`sector`）の語彙は未定＝空（系列に `sector` を書くと検証で落ちる）。同上。
- 既定の登録簿は `intlstats/data/registry/series.jsonl`（1 行＝1 系列・`intlstats.ingest.seed_registry` の生成物）。
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from polyarchy_values.registry import KINDS, SHARED_FIELDS, SHARED_HEADER, shared_path  # noqa: F401（再公開＝取込・評価が使う）
from polyarchy_values.registry import Registry as _Registry
from polyarchy_values.registry import Series as _Series

from intlstats.core.paths import REGISTRY_PATH

CORPUS = "intlstats"

SECTORS: tuple[str, ...] = ()          # 未定（開発計画 §9.9）
REGION_LEVELS = ("cty",)               # 国の粒度だけ
# 調査主体のコード → 表示名。系列を足すときに、その機関をここへ足す（無いコードはコードのまま表示される）。
ORG_NAMES = {
    "imf": "IMF", "oecd": "OECD", "wb": "世界銀行",
    "bls": "米国労働統計局（BLS）", "eurostat": "欧州連合統計局（Eurostat）",
}
_ISO3 = re.compile(r"[A-Z]{3}")


@dataclass(frozen=True)
class Series(_Series):
    """統計系列（＝1つの指標×調査主体×粒度×基準）。値は持たない。欄と検証は共有ライブラリ、語彙はここ。"""
    region_level: str = "cty"          # 全系列が国の粒度（欄の位置は共有の型のまま＝既定値だけ宣言し直す）

    CORPUS = CORPUS
    ORG_NAMES = ORG_NAMES
    SECTORS = SECTORS
    REGION_LEVELS = REGION_LEVELS

    def extra_violations(self) -> list[str]:
        errs = []
        if not self.region_codes:
            errs.append("region_codes: 空（国の一覧を系列ごとに書く＝既定の国は無い）")
        errs += [f"region_codes: ISO 3166-1 の 3 文字（大文字）ではない {c!r}" for c in self.region_codes if not _ISO3.fullmatch(c)]
        return errs


class Registry(_Registry):
    """海外統計DB の登録簿。検索・畳み・目録の仕組みは共有ライブラリ、ここは語彙と置き場。"""
    SERIES = Series
    REBUILD_HINT = "python -m intlstats.ingest.seed_registry で両方を作り直す"

    @classmethod
    def load(cls, path: Path = REGISTRY_PATH) -> "Registry":
        return super().load(path)


def default_registry() -> Registry:
    """既定の登録簿＝ `intlstats/data/registry/series.jsonl`（無ければ空）。"""
    return Registry.load()
