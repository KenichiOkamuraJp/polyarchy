"""
統計系列レジストリ（発見層のメタデータ＋参照層の取得手段）。設計は `docs/参照粒度設計.md`。

型と検索の仕組みは共有ライブラリ `polyarchy_values.registry`（どのコーパスでも同じ部分・2026-12-05 に切り出し）。
本モジュールは**統計参照DB の語彙を載せた入口**＝コーパス ID・部門と機関名・地域の粒度・dims の表示名と並び・
dataset の分析の定石・四半期速報の畳み（variant 軸）・`scope`（jp／intl）・置き場の既定値。取込・ops・評価はここから import する
（共有ライブラリの型を直に使うと語彙が抜ける）。

- 系列メタデータは polyarchy_common.metadata_core の共通コア8欄を必ず持つ（corpus="stats"・layer="公開"）。
- 分野タグは polyarchy_common.taxonomy.POLICY_TAGS の語彙のみ。
- series_id は `<org>.<dataset>.<measure>[.<dims>].<freq>[.<region_level>]`（§1）。
- 値そのものは持たない（`core.values` の値ストア）。派生（仮想）エントリは `components` を持ち値を持たない。
- 既定レジストリは `stats/data/registry/series.jsonl`（1行=1系列）から読む。重複の多い欄（断層・注記・ライセンス等）は
  同じフォルダの `series_shared.json` に 1 回だけ置き、行は番号で参照する（B23・2026-11-01＝読むときに展開・組は sha256 で照合）。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from polyarchy_values.registry import KINDS, SHARED_FIELDS, SHARED_HEADER, shared_path  # noqa: F401（再公開＝取込・評価が使う）
from polyarchy_values.registry import Registry as _Registry
from polyarchy_values.registry import Series as _Series

from stats.core.paths import REGISTRY_PATH

CORPUS = "stats"

SECTORS = ("マクロ", "企業", "家計・労働", "物価・金融", "財政", "人口", "対外・国際")
REGION_LEVELS = ("", "pref", "city", "cty")
ORG_NAMES = {
    "cao": "内閣府", "mof": "財務省", "boj": "日本銀行", "soumu": "総務省", "mhlw": "厚生労働省",
    "meti": "経済産業省", "nta": "国税庁", "ipss": "国立社会保障・人口問題研究所", "jpx": "日本取引所グループ",
    "imf": "IMF", "oecd": "OECD", "wb": "世界銀行", "keidanren": "経団連", "rengo": "連合",
    "bls": "米国労働統計局（BLS）", "eurostat": "欧州連合統計局（Eurostat）",
}
# dataset ごとの「分析の定石」（式・系列 ID・定義＝値は含まない）。目録（list_datasets）に載せて利用者 Claude に届ける。
from stats.core.dataset_notes import (CAO_GAP_NOTES as _CAO_GAP_NOTES, FCS_NOTES as _FCS_NOTES, FOF_NOTES as _FOF_NOTES,  # noqa: E402
                                       CPI2025_NOTES as _CPI25_NOTES, GAP_ANALYSIS_NOTES as _GAP_NOTES, MAIKIN_NOTES as _MAIKIN_NOTES, MITOSHI_NOTES as _MITOSHI_NOTES,
                                       ROUDOU_EMP_NOTES as _REMP_NOTES, SHOKUGYO_NOTES as _SHOKUGYO_NOTES,
                                       SDBS_ANALYSIS_NOTES as _SDBS_NOTES, SHAHO_NOTES as _SHAHO_NOTES,
                                       SNA_ACTIVITY_NOTES as _SNA_ACT_NOTES, SNA_SECTOR_BS_NOTES as _SEC_BS_NOTES,
                                       SNA_SECTOR_NOTES as _SEC_NOTES, STAN_ANALYSIS_NOTES as _STAN_NOTES,
                                       SNA_GG_BS_NOTES as _GG_BS_NOTES, SNA_GG_NOTES as _GG_NOTES, TOKITSU_NOTES as _TOKITSU_NOTES,
                                       INFRA_STOCK_NOTES as _INFRA_NOTES, SPACEBUD_NOTES as _SPACEBUD_NOTES)
from stats.core.hojin_vocab import HOJIN_ANALYSIS_NOTES as _HOJIN_NOTES  # noqa: E402
DATASET_ANALYSIS_NOTES = {"hojin": _HOJIN_NOTES, "sna_activity": _SNA_ACT_NOTES, "sdbs": _SDBS_NOTES, "stan": _STAN_NOTES,
                          "gap": _GAP_NOTES, "cao_gap": _CAO_GAP_NOTES, "sna_sector": _SEC_NOTES, "sna_sector_bs": _SEC_BS_NOTES,
                          "fof": _FOF_NOTES, "sna_fcs": _FCS_NOTES, "roudou_emp": _REMP_NOTES, "shaho": _SHAHO_NOTES,
                          "maikin": _MAIKIN_NOTES, "cpi2025": _CPI25_NOTES, "shokugyo": _SHOKUGYO_NOTES, "mitoshi": _MITOSHI_NOTES,
                          "sna_gg_bs": _GG_BS_NOTES, "sna_gg": _GG_NOTES, "tokitsu": _TOKITSU_NOTES,
                          "infra_stock": _INFRA_NOTES, "infra_stock_pref": _INFRA_NOTES, "spacebud": _SPACEBUD_NOTES}


@dataclass(frozen=True)
class Series(_Series):
    """統計系列（＝1つの指標×調査主体×粒度×基準）。値は持たない。欄と検証は共有ライブラリ、語彙はここ。"""
    region_codes: tuple[str, ...] = ("JP",)   # 既定は全国（欄の位置は共有の型のまま＝既定値だけ宣言し直す）

    CORPUS = CORPUS
    ORG_NAMES = ORG_NAMES
    SECTORS = SECTORS
    REGION_LEVELS = REGION_LEVELS
    DERIVED = ("scope",)

    @property
    def scope(self) -> str:
        """収録の範囲＝`jp`（日本の統計・全国／都道府県）か `intl`（国際比較＝国別 ISO3・IMF/OECD/世銀）。
        2026-08-23：国際比較は明示的に求められたときだけ要る、という利用側の実態に合わせ、発見層で分けられるようにした。"""
        return "intl" if self.region_level == "cty" else "jp"


class Registry(_Registry):
    """統計参照DB の登録簿。検索・畳み・目録の仕組みは共有ライブラリ、ここは語彙と統計参照DB だけの軸。"""
    SERIES = Series
    DATASET_NOTES = DATASET_ANALYSIS_NOTES
    EXTRA_FACETS = ("scope",)   # scope は jp|intl の完全一致フィルタ
    REBUILD_HINT = "python -m stats.ingest.seed_registry で両方を作り直す"
    # dims の語彙で「集計区分」を表す語＝並び順で上位に置く（業種・規模とも全体＝0 段、細分ほど後ろ）。
    AGGREGATE_TOKENS = frozenset({"", "allexfin", "allsize", "all", "total", "total_activities"})  # total_activities＝STAN・sna_activity の全活動（2026-08-23）
    # 畳み軸の宣言（第 9 弾・2026-08-29）：dataset ごとに増殖軸が違う＝hojin 等は dims（共有の汎用畳み）・
    # qe2020 は measure（{item}×{variant} の直積）・cao_gap は freq（同一指標の q/a/fy）。
    VARIANT_DATASETS = ("qe2020",)
    FREQ_DATASETS = ("cao_gap",)

    def dim_label(self, position: str, slug: str, dataset: str = "") -> str:
        from stats.core.dim_vocab import dim_label
        return dim_label(position, slug, dataset)

    def dim_order(self, position: str, dataset: str = "") -> dict[str, int]:
        from stats.core.dim_vocab import dim_order
        return dim_order(position, dataset)

    def _match_extra(self, s: Series, extra: dict) -> bool:
        scope = extra.get("scope")
        return not scope or s.scope == scope

    def _rank_extra(self, s: Series) -> tuple:
        # scope＝jp（日本の統計）が intl（国際比較・国別）より先（2026-08-23：国際比較は明示的に求められたときだけ要る。
        # scope=intl で絞れば逆に国際だけ）
        return (s.scope == "intl",)

    def _collapse_extra(self, hits: list[Series], collapsed: set[str], families: list[dict]) -> None:
        # variant 軸（qe2020）：同一 (variant, dims, freq) の需要項目群を畳む。GDP は行に残す（全体系列に相当）。
        from stats.core.dim_vocab import split_measure_variant
        vgroups: dict[tuple[str, str, str, str], list[tuple[str, Series]]] = {}
        for s in hits:
            if s.dataset not in self.VARIANT_DATASETS or s.series_id in collapsed:
                continue
            item, variant = split_measure_variant(s.measure)
            if item is None:
                continue
            vgroups.setdefault((s.dataset, variant, s.dims, s.freq), []).append((item, s))
        for vkey, vmembers in vgroups.items():
            nonrep = [(i, s) for i, s in vmembers if i != "gdp"]
            if len(nonrep) < 2:
                continue
            collapsed.update(s.series_id for _i, s in nonrep)
            families.append(self._variant_card(vkey, vmembers, nonrep))

    def _variant_card(self, key: tuple[str, str, str, str], members: list[tuple[str, "Series"]],
                      nonrep: list[tuple[str, "Series"]]) -> dict:
        from stats.core.dim_vocab import qe_item_label, qe_item_order, qe_variant_label
        dataset, variant, _dims, _freq = key
        m0 = nonrep[0][1]
        items = [{"slug": i, "label": qe_item_label(i), "first_period": s.first_period}
                 for i, s in sorted(nonrep, key=lambda x: qe_item_order(x[0]))]
        pattern = m0.series_id.replace(f".{m0.measure}.", ".{item}_" + variant + ".", 1)
        kept_gdp = any(i == "gdp" for i, _s in members)
        example = pattern.replace("{item}", items[0]["slug"])
        return {
            "kind": "series_family", "axis": "variant", "dataset": dataset, "org": m0.org,
            "variant": variant, "label": qe_variant_label(variant), "freq": m0.freq, "unit": m0.unit,
            "stat_name": m0.stat_name, "id_pattern": pattern, "series_count": len(nonrep), "items": items,
            "applied_filter": (f"family collapse(variant): {qe_variant_label(variant)} の需要項目 {len(nonrep)} 系列 → 1 ファミリー"
                               + ("（GDP は series 行に残す）" if kept_gdp else "")),
            "usage_hint": ("値は id_pattern の {item} に items の slug を埋めた series_id で lookup_statistic を呼ぶ"
                           f"（例 {example}）。複数まとめては lookup_panel に series_ids を列挙。first_period より前は値なし（found=false）。"),
        }

    def _catalog_row(self, org: str, ds: str, ss: list[Series]) -> dict:
        row = super()._catalog_row(org, ds, ss)
        out = {}
        for k, v in row.items():
            out[k] = v
            if k == "region_level":
                out["scope"] = ss[0].scope  # jp＝日本の統計／intl＝国際比較（国別）
        return out

    @classmethod
    def load(cls, path: Path = REGISTRY_PATH) -> "Registry":
        return super().load(path)


def default_registry() -> Registry:
    """既定レジストリ＝ `stats/data/registry/series.jsonl`（無ければ空）。"""
    return Registry.load()
