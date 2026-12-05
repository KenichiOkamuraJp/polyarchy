"""
海外統計DB の系列の登録簿（発見層のメタデータ＋参照層の取得手段）。

型と検索の仕組みは共有ライブラリ `polyarchy_values.registry`（どのコーパスでも同じ部分）。本モジュールは**海外統計DB の語彙を
載せた入口**＝コーパス ID・部門と機関名・地域の粒度・地域コードの形・dims の表示名と並び・dataset の分析の定石・置き場の既定値。
取込・ops・評価はここから import する
（共有ライブラリの型を直に使うと語彙が抜ける）。統計参照DB（`stats/`）は import しない。

- 収録の範囲＝国際機関・外国政府が定義・公表した統計（日本の公的統計は統計参照DB）。
- **全系列が国の粒度**＝`region_level` は `cty` だけ。系列 ID は `<org>.<dataset>.<measure>[.<dims>].<freq>.cty`。
- **地域の既定値は無い**：`region_codes`（その系列が持つ国の一覧）は系列ごとに必ず書く。国は ISO 3166-1 の 3 文字（大文字）。
  **国ではない集計の地域（例 EU27・OECD 平均）は登録できない**（ISO の 3 文字だけ＝検証で落ちる）。入れるときは「どの集計か」
  （加盟国の顔ぶれが年で変わる）を系列ごとに書く設計が要る＝使う便が来てから（開発計画 §10.9-3・2026-12-05 の決定）。
- 部門（`sector`）は**統計参照DB と同じ語彙**（2026-12-05 の決定）＝同じ名前のツールに同じ引数が通じる。系列には、国内で対応する統計と
  同じ部門を付ける（例 構造的企業統計→企業・財政モニター→財政・消費者物価→物価・金融）。語彙を変えるとツールの説明が変わる。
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

SECTORS = ("マクロ", "企業", "家計・労働", "物価・金融", "財政", "人口", "対外・国際")   # 統計参照DB と同じ語彙（ツールの説明に出る）
REGION_LEVELS = ("cty",)               # 国の粒度だけ
# 調査主体のコード → 表示名。系列を足すときに、その機関をここへ足す（無いコードはコードのまま表示される）。
ORG_NAMES = {
    "imf": "IMF", "oecd": "OECD", "wb": "世界銀行",
    "bls": "米国労働統計局（BLS）", "eurostat": "欧州連合統計局（Eurostat）",
}
_ISO3 = re.compile(r"[A-Z]{3}")
# dataset ごとの「分析の定石」（式・系列 ID・定義＝値は含まない）。目録（list_datasets）に載せて利用側の LLM に届ける。
from intlstats.core.dataset_notes import SDBS_ANALYSIS_NOTES as _SDBS_NOTES, STAN_ANALYSIS_NOTES as _STAN_NOTES  # noqa: E402
DATASET_ANALYSIS_NOTES = {"sdbs": _SDBS_NOTES, "stan": _STAN_NOTES}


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
    DATASET_NOTES = DATASET_ANALYSIS_NOTES
    REBUILD_HINT = "python -m intlstats.ingest.seed_registry で両方を作り直す"
    # dims の語彙で「集計区分」を表す語＝並び順で上位に置く（全体＝0 段、細分ほど後ろ）。total_activities＝STAN の全活動・allsize＝SDBS の全規模
    AGGREGATE_TOKENS = frozenset({"", "all", "total", "allsize", "total_activities"})

    def dim_label(self, position: str, slug: str, dataset: str = "") -> str:
        from intlstats.core.dim_vocab import dim_label
        return dim_label(position, slug, dataset)

    def dim_order(self, position: str, dataset: str = "") -> dict[str, int]:
        from intlstats.core.dim_vocab import dim_order
        return dim_order(position, dataset)

    @classmethod
    def load(cls, path: Path = REGISTRY_PATH) -> "Registry":
        return super().load(path)


def default_registry() -> Registry:
    """既定の登録簿＝ `intlstats/data/registry/series.jsonl`（無ければ空）。"""
    return Registry.load()
