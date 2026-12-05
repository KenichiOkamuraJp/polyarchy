"""
dims（系列 ID の `<業種>[-<規模>]` の部分）の語彙＝表示名と原表の順。発見層のファミリーカード（families）と登録簿の定義が使う。

- OECD SDBS（構造的企業統計）＝活動 × 従業者数の階級。
- OECD STAN（業種別）＝ISIC Rev.4 の活動。日本の値は JSNA 付表 2 と突き合わせて対応を確かめてある（`test_core` が、統計参照DB の
  値のファイルをデータとして読んで検査する＝ソースは読まない）。
- 語彙に無い dataset・slug は slug をそのまま返す。dims に語彙を足したら `dim_order` にも原表の順を足す（`test_core` が検査）。
"""
from __future__ import annotations

# ---------------------------------------------------------------- OECD SDBS：(slug, コード, 表示名)
SDBS_ACTIVITY = [  # (slug, ACTIVITY コード, 表示名)
    ("bizecon_exfin", "BTNXK", "企業部門（B–N・金融保険業を除く）"),
    ("total", "_T", "全活動"),
    ("mfg", "C", "製造業"),
]
SDBS_SIZE = [  # (slug, SIZE_CLASS コード, 表示名)＝従業者数階級
    ("allsize", "_T", "全規模"), ("emp1_9", "S1T9", "従業者 1〜9 人"), ("emp10_19", "S10T19", "従業者 10〜19 人"),
    ("emp20_49", "S20T49", "従業者 20〜49 人"), ("emp50_249", "S50T249", "従業者 50〜249 人"), ("emp250plus", "S_GE250", "従業者 250 人以上"),
]

# ---------------------------------------------------------------- OECD STAN（ISIC Rev.4）：(slug, ACTIVITY コード, 表示名, JSNA 付表 2 との対応)
# 対応の「identity」＝日本の STAN 値が JSNA 付表 2 の値と全年で一致（2026-08-23 実測・OECD の日本の原典は JSNA）。slug は統計参照DB の sna_activity と同じ語。
# 「sum」＝JSNA の 1 分類が STAN の複数セクションの和と一致。「estimate」＝STAN の日本値が OECD 推計（OBS_STATUS=E・SUT/SBS 法）で JSNA と一致しない。
STAN_ACTIVITY = [
    ("total_activities", "_T", "全活動", "identity"),
    ("agri_forestry_fishery", "A", "農林水産業", "identity"),
    ("mining", "B", "鉱業", "identity"),
    ("mfg", "C", "製造業", "identity"),
    ("mfg_food", "C10T12", "食料品・飲料・たばこ", "identity"),
    ("mfg_textile_apparel_leather", "C13T15", "繊維・衣服・皮革", "estimate（JSNA 繊維製品と不一致）"),
    ("mfg_wood_paper_printing", "C16T18", "木材・紙・印刷", "estimate（JSNA はパルプ・紙とその他に分かれる）"),
    ("mfg_petroleum_coal", "C19", "石油・石炭製品", "identity"),
    ("mfg_chemical", "C20_21", "化学・医薬品", "identity"),
    ("mfg_rubber_plastic_nonmetal", "C22_23", "ゴム・プラスチック・窯業土石", "estimate"),
    ("mfg_ceramics", "C23", "窯業・土石製品", "identity"),
    ("mfg_primary_metal", "C24", "一次金属", "identity"),
    ("mfg_metal_products", "C25", "金属製品", "identity"),
    ("mfg_electronic_optical", "C26", "電子部品・コンピュータ・情報通信機器", "sum（JSNA 電子部品・デバイス＋情報・通信機器）"),
    ("mfg_electrical", "C27", "電気機械", "identity"),
    ("mfg_machinery", "C28", "はん用・生産用・業務用機械", "identity"),
    ("mfg_transport_equipment", "C29_30", "輸送用機械", "identity"),
    ("mfg_furniture_other_repair", "C31T33", "家具・その他・修理", "estimate"),
    ("electricity_gas", "D", "電気・ガス・熱供給", "sum の片割れ（JSNA 電気・ガス・水道・廃棄物処理＝D＋E）"),
    ("water_waste", "E", "水道・廃棄物処理", "sum の片割れ（JSNA 電気・ガス・水道・廃棄物処理＝D＋E）"),
    ("construction", "F", "建設業", "identity"),
    ("wholesale_retail", "G", "卸売・小売業", "identity"),
    ("transport_postal", "H", "運輸・郵便業", "identity"),
    ("accommodation_food", "I", "宿泊・飲食サービス業", "identity"),
    ("ict", "J", "情報通信業", "identity"),
    ("finance_insurance", "K", "金融・保険業", "identity"),
    ("realestate", "L", "不動産業", "identity"),
    ("professional", "M", "専門・科学技術サービス", "sum の片割れ（JSNA 専門・科学技術、業務支援＝M＋N）"),
    ("admin_support", "N", "業務支援サービス", "sum の片割れ（JSNA 専門・科学技術、業務支援＝M＋N）"),
    ("public_admin", "O", "公務", "identity"),
    ("education", "P", "教育", "identity"),
    ("health_social", "Q", "保健衛生・社会事業", "identity"),
    ("arts_entertainment", "R", "芸術・娯楽", "内訳（JSNA その他のサービス＝R＋S＋T＋U）"),
    ("other_service_activities", "S", "その他のサービス活動", "内訳（同上）"),
    ("households", "T", "家計の雇用活動", "内訳（同上・日本は 0）"),
    ("other_services", "RTU", "その他のサービス（R〜U）", "identity"),
]
_STAN_LABEL = {slug: name for slug, _c, name, _m in STAN_ACTIVITY}
_STAN_ORDER = {slug: i for i, (slug, *_r) in enumerate(STAN_ACTIVITY)}
_SDBS_IND = {slug: name for slug, _c, name in SDBS_ACTIVITY}
_SDBS_SIZE = {slug: name for slug, _c, name in SDBS_SIZE}
_SDBS_ORDER = {slug: i for i, (slug, *_r) in enumerate(SDBS_ACTIVITY)}
_SDBS_SIZE_ORDER = {slug: i for i, (slug, *_r) in enumerate(SDBS_SIZE)}


def dim_label(position: str, slug: str, dataset: str = "") -> str:
    """dims トークンの表示名（position＝industry／size）。dataset で語彙を切り替える。語彙に無ければ slug をそのまま返す。"""
    if dataset == "sdbs":
        return (_SDBS_IND if position == "industry" else _SDBS_SIZE).get(slug, slug)
    if dataset == "stan":
        return _STAN_LABEL.get(slug, slug)
    return slug


def dim_order(position: str, dataset: str = "") -> dict[str, int]:
    """ファミリーカードの並び（原典の表の順）。"""
    if dataset == "sdbs":
        return _SDBS_ORDER if position == "industry" else _SDBS_SIZE_ORDER
    if dataset == "stan":
        return _STAN_ORDER if position == "industry" else {}
    return {}
