"""
再配布・商用利用条件の表（各機関の利用条件の原文を確かめたもの）。値を返すときに license として付く。
根拠（原文の確認の記録）は `intlstats/docs/再配布条件.md`（2026-12-06 に統計参照DB の同名の文書から行を移した）。

- grade：◎＝出典明示で商用可／○＝可だが条件あり／△＝商用は要相談（Series.license の契約は共有ライブラリの登録簿）。
- 系列への割当は調査主体（org）で決める。表に無い機関の系列は登録できない（`test_core` が「登録済みの全系列に license が付く」を見る）。
- 機関を足すときは、利用条件の原文を確かめてから行を足す（推測で ◎ を付けない）。
"""
from __future__ import annotations

from intlstats.core.registry import Series

LICENSES = {
    "imf": {"grade": "○", "terms": "IMF Copyright and Usage — The Use of IMF Data（Effective 2024-10-11）", "url": "https://www.imf.org/en/about/copyright-and-terms#data",
            "note": "統計データ（WEO 含む）は特則：download, extract, copy, create derivative works, publish, distribute, use 可。条件＝出典表記「Source: International Monetary Fund, Database Name, <link>」・改変禁止（加工時は明示）・下流利用者への条件周知・単体販売時は無償入手可能である旨を購入者に通知。商用再利用は copyright@imf.org へ許諾申請。自動化ツールによる一括ダウンロード・LLM 学習利用は明示許可が必要"},
    "oecd": {"grade": "◎", "terms": "OECD Terms and Conditions §3 Data — Permitted Use（Last updated 2024-07-01）", "url": "https://www.oecd.org/en/about/terms-conditions.html",
             "note": "「you can extract from, download, copy, adapt, print, distribute, share and embed Data for any purpose, even for commercial use」。条件＝出典表記（データ付属の引用、無ければ「OECD (year), (dataset name), (data source) DOI or URL (accessed on (date))」）・派生物にも同じ表記義務を継承。第三者所有データは別＝系列ごとに source タブで確認。API はレート制限・停止の裁量あり"},
    "wb": {"grade": "◎", "terms": "World Bank Data Catalog Public Licenses（CC BY 4.0）", "url": "https://datacatalog.worldbank.org/public-licenses",
           "note": "データセットは CC BY 4.0＝商用・再配布可・出典明示。worldbank.org 本体の非商用規約とは別"},
    "bls": {"grade": "◎", "terms": "BLS Website Copyright Information（米連邦政府の著作物＝パブリックドメイン）",
            "url": "https://www.bls.gov/opub/copyright-information.htm",
            "note": "パブリックドメイン＝商用・再配布可。出典は BLS。API 利用規約（https://www.bls.gov/developers/termsOfService.htm）＝取得日を明示し、次の文を明示する：BLS.gov cannot vouch for the data or analyses derived from these data after the data have been retrieved from BLS.gov. 改変した内容を BLS 出典として示さない・BLS ロゴは使用不可（API v1 はキー不要・1 日 25 リクエスト）"},
    "eurostat": {"grade": "◎", "terms": "Eurostat Copyright notice and free re-use of data",
                 "url": "https://ec.europa.eu/eurostat/help/copyright-notice",
                 "note": "統計データは出典明示で商用・非商用とも再利用可（許諾手続き不要）。★商用可は EU 加盟国・EFTA 加盟国・EU 加盟候補国のデータに限る（米国・日本・中国など域外国のデータと、Eurostat 以外が出所と明示されたデータは商用不可）＝本 DB の収録は EU 加盟国のみ。加工した場合はその旨と Eurostat が責任を負わない旨を明示。引用＝Source: データセットの DOI（加工版は datacode のリンク）とアクセス日"},
    "omb": {"grade": "◎", "terms": "The White House Copyright Policy（米連邦政府の著作物＝著作権の保護の対象外）",
            "url": "https://www.whitehouse.gov/copyright/",
            "note": "「Pursuant to federal law, government-produced materials appearing on this site are not copyright protected.」＝商用・再配布可。出典は Office of Management and Budget（Historical Tables・予算教書の版を添える）。サイト上の第三者のコンテンツは別（CC BY 3.0）＝本 DB が持つのは OMB が作成した歴史表の値だけ"},
}


def license_for(s: Series) -> dict:
    """系列の license（調査主体で決める）。未知の org は {}。"""
    return LICENSES.get(s.org, {})
