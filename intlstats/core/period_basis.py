"""
期の定義（period basis）の宣言＝その系列の値が「いつの値か」（期中の合計・平均・率か、期末の残高か）。

同じ期の表記（"2024"）でも、期末残高・期中の合計／平均・特定日の値は別物＝lookup_panel は混在を警告し、lookup_statistic は
系列ごとに期の定義を返す。宣言は dataset 単位（同じ dataset に性格の違う指標が混ざるものだけ measure の規則で分ける）。
★ **原典の表題・注記で確かめられないものは宣言しない**（未宣言＝判定に使わず period_basis_undeclared に名前を出す）。
推測で「揃っている」と言わない＝fail-closed と同じ規律。例：債務残高の時点・人口の推計時点（国で違い得る）・企業数・失業率。
新しい dataset を足したら、ここで宣言するか UNDECLARED_DATASETS に理由つきで載せる（`test_core` が漏れを検知する）。
"""
from __future__ import annotations

from typing import Optional

# 期の種類：flow＝期中（期間の合計・平均・率）／end＝期末残高
_LABEL = {
    ("flow", "a"): "暦年（期中）", ("flow", "fy"): "年度（期中）", ("flow", "q"): "四半期（期中）", ("flow", "m"): "月（期中）",
    ("end", "a"): "暦年末", ("end", "fy"): "年度末", ("end", "q"): "四半期末", ("end", "m"): "月末",
}

# dataset → 期の種類（全 measure 共通）
_BY_DATASET = {
    "pdb": "flow", "stan": "flow", "earnings": "flow",
    "us_budget": "flow",   # 米国 OMB の歴史表＝会計年度の中の支出・予算権限（年度の始まりは系列の notes）
}
# 宣言しない dataset（理由）
UNDECLARED_DATASETS = {
    "fm": "IMF Fiscal Monitor の債務残高の時点（暦年末／会計年度末）は国で違い得る",
    # 政府の研究開発予算（GBARD）は予算の数字＝年の区切り（暦年か、各国の予算年度か）を原典で国ごとに確かめていない
    "gbard": "GBARD の年の区切り（暦年か各国の予算年度か）を原典で確かめていない",
    "msti": "GBARD に基づく割合＝年の区切りを原典で確かめていない",
    "gbard_eu": "GBARD に基づく割合＝年の区切りを原典で確かめていない",
}
_MEASURE_RULE_DATASETS = ("weo", "wdi", "sdbs", "us", "eu")


def _by_measure(dataset: str, measure: str, freq: str) -> Optional[str]:
    """同じ dataset に性格の違う指標が混ざるもの＝measure で決める（返り値 None＝未宣言）。"""
    if dataset == "weo":
        return None if measure in ("gov_debt_gdp", "population") else "flow"  # 債務残高の時点・人口の推計時点は国で違い得る
    if dataset == "wdi":
        return None if measure == "population" else "flow"  # 年央推計
    if dataset == "sdbs":
        return None if measure == "enterprises" else "flow"
    if dataset in ("us", "eu"):
        return None if measure == "unemployment_rate" else "flow"
    return None


def basis_of(dataset: str, measure: str, freq: str) -> Optional[str]:
    """期の種類（flow／end）。未宣言は None。"""
    if dataset in _BY_DATASET:
        return _BY_DATASET[dataset]
    if dataset in _MEASURE_RULE_DATASETS:
        return _by_measure(dataset, measure, freq)
    return None


def label_of(dataset: str, measure: str, freq: str) -> Optional[str]:
    """期の定義の表示名（例『暦年（期中）』）。未宣言・周期と組み合わない宣言は None。"""
    b = basis_of(dataset, measure, freq)
    return _LABEL.get((b, freq)) if b else None


def is_covered(dataset: str) -> bool:
    """宣言の対象として扱われている dataset か（宣言済み・measure 規則・理由つき未宣言のいずれか）。"""
    return dataset in _BY_DATASET or dataset in _MEASURE_RULE_DATASETS or dataset in UNDECLARED_DATASETS
