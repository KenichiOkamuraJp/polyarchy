"""
海外統計DB の系列の定義を、登録簿 `intlstats/data/registry/series.jsonl`（と共有の表 `series_shared.json`）に書き出す。

- 定義はここ（コード）が正で、jsonl は生成物（両方 git で追跡）。変更はここを直して再生成する。
- 系列は 2026-12-05 に統計参照DB から移した（系列 ID・取得元の指定・表題は変えていない＝値のファイルはそのまま使う）。
  変えたのは部門（`sector`＝国内で対応する統計と同じ部門に付け直した・`SECTOR_OF`）と、国内の系列に触れる注記の言い回し
  （「統計参照DB の系列 …」と、どのサービスのものかを添える＝ここで引けない ID を引けるかのように案内しない）。
- 地域は国（ISO 3166-1 の 3 文字）だけ。**取得元に実在するコードだけ**を系列ごとに並べる。集計の地域（OECD・EA20・EU27）は入れない。
- 系列の `notes` に、その dataset の全系列に共通の語を書かない（発見層で全系列が当たる）＝共通の説明は `core/dataset_notes.py`。

実行（リポジトリ root）：  python -m intlstats.ingest.seed_registry
"""
from __future__ import annotations

import argparse
import dataclasses
from pathlib import Path

from polyarchy_common.taxonomy import TAGS

from intlstats.core.dim_vocab import SDBS_ACTIVITY, SDBS_SIZE, STAN_ACTIVITY
from intlstats.core.licenses import license_for
from intlstats.core.paths import REGISTRY_PATH
from intlstats.core.registry import Registry, Series

# 分野タグは polyarchy_common.taxonomy.TAGS（英字キー→表示語・21 分類）を**キーで参照**（文字列の複製を作らない＝taxonomy の規約）。
TAG_MACRO = TAGS["macro"]
TAG_FISCAL = TAGS["tax_fiscal"]
TAG_FIN = TAGS["finance"]
TAG_IND = TAGS["industry"]
TAG_LABOR = TAGS["labor"]
TAG_POP = TAGS["children_pop"]
TAG_TRADE = TAGS["trade"]
TAG_SME = TAGS["sme"]
TAG_INNOV = TAGS["innovation"]

# 部門（sector）＝統計参照DB と同じ語彙で、**国内で対応する統計と同じ部門**を付ける（2026-12-05 の決定＝開発計画 §10.9-2）。
# dataset の既定と、measure ごとの例外。ここに無い dataset の系列は登録できない（_s が KeyError＝部門を付け忘れない）。
SECTOR_OF_DATASET = {
    "weo": "マクロ",        # 国内の対応＝国民経済計算（GDP・成長率）。物価・失業率・経常収支・財政・人口は下の例外
    "fm": "財政",           # 国内の対応＝財政統計・国の財務書類
    "pdb": "マクロ",        # 生産性・成長会計＝国内の対応は国民経済計算の経済活動別・需給ギャップ／潜在成長率
    "earnings": "家計・労働",  # 平均賃金＝国内の対応は毎月勤労統計
    "sdbs": "企業",         # 構造的企業統計＝国内の対応は法人企業統計
    "stan": "マクロ",        # 業種別の付加価値・雇用＝国内の対応は国民経済計算の経済活動別（付表 2・3）
    "wdi": "マクロ",        # GDP の換算行列。人口・出生率・株式時価総額は下の例外
    "us": "物価・金融",      # 米国 CPI。失業率は下の例外
    "eu": "物価・金融",      # HICP。失業率は下の例外
    # B56 段 3（2026-12-06）：宇宙の予算＝国内の対応は宇宙関係予算（統計参照DB の系列 cao.spacebud＝財政）
    "gbard": "財政",        # OECD 政府の研究開発予算（目的別）
    "msti": "財政",         # OECD 主要科学技術指標（民生の研究開発予算に占める割合）
    "gbard_eu": "財政",     # Eurostat 政府の研究開発予算（対 GDP 比・全体に占める割合）
    "us_budget": "財政",    # 米国 OMB の予算教書の歴史表
}
SECTOR_OF_MEASURE = {
    ("weo", "inflation"): "物価・金融", ("weo", "unemployment_rate"): "家計・労働", ("weo", "current_account_gdp"): "対外・国際",
    ("weo", "gov_debt_gdp"): "財政", ("weo", "gov_balance_gdp"): "財政", ("weo", "population"): "人口",
    ("wdi", "population"): "人口", ("wdi", "fertility_rate"): "人口", ("wdi", "market_cap_gdp"): "物価・金融",
    ("us", "unemployment_rate"): "家計・労働", ("eu", "unemployment_rate"): "家計・労働",
}


def sector_of(dataset: str, measure: str) -> str:
    return SECTOR_OF_MEASURE.get((dataset, measure)) or SECTOR_OF_DATASET[dataset]


def _s(**kw) -> Series:
    kw.setdefault("lang", "ja")
    kw["sector"] = sector_of(kw["dataset"], kw["measure"])
    return Series(**kw)


# 国別系列の地域集合（ISO3）。**取得元に実在するコードだけ**を並べる（2026-08-18 に各 API を実測して確定）。
# 集計値（OECD・EA20・EU27_2020）は ISO3 ではないので入れない（region=国コードの不変条件を崩さないため）。
OECD_MEMBERS = ("AUS", "AUT", "BEL", "CAN", "CHE", "CHL", "COL", "CRI", "CZE", "DEU", "DNK", "ESP", "EST", "FIN",
                "FRA", "GBR", "GRC", "HUN", "IRL", "ISL", "ISR", "ITA", "JPN", "KOR", "LTU", "LUX", "LVA", "MEX",
                "NLD", "NOR", "NZL", "POL", "PRT", "SVK", "SVN", "SWE", "TUR", "USA")          # OECD 加盟38か国
NON_OECD_MAJOR = ("ARG", "BRA", "CHN", "IDN", "IND", "RUS", "SAU", "ZAF")                      # 主要非加盟8か国
CTY_WORLD = tuple(sorted(OECD_MEMBERS + NON_OECD_MAJOR))                 # IMF WEO・世銀 WDI（ともに全世界を収録）
CTY_OECD_PDB = tuple(sorted(OECD_MEMBERS + ("BGR", "HRV", "ROU")))       # OECD 生産性DB（非加盟のEU3か国を収録・中国はなし）
CTY_OECD_WAGE = OECD_MEMBERS                                             # OECD 平均賃金（加盟国のみ）
INTL_NOTE = ("国際比較用（定義・集計方法は各機関のもの）。日本の国内分析は総務省・内閣府等の国内統計系列を使い、"
             "本系列と混ぜない（同じ指標名でも一致しないことがある）。")


def _intl(series_id, title, org, org_name, unit, dataset, measure, tags, accessor, stat_name, url,
          notes="", first_period="", region_codes=CTY_WORLD, kind="observation", edition=""):
    return _s(series_id=series_id, title=title, org=org, org_name=org_name, source_url=url, unit=unit,
              granularity="暦年", freq="a", dataset=dataset, measure=measure, region_level="cty", region_codes=tuple(region_codes),
              kind=kind, edition=edition, stat_name=stat_name, policy_tags=tuple(tags), accessor=accessor,
              first_period=first_period, notes=(notes + " " if notes else "") + INTL_NOTE, status="registered")


# ---------------------------------------------------------------- 第 7 弾 B-3（2026-08-22）：OECD SDBS 構造的企業統計（規模階級別・ISIC Rev.4）
# 要件源＝利用側プロジェクト D-2/D-6（企業数の国際参照点。「社／兆円GDP」に他国の水準を与える）。
# 原典実測（2026-08-22・sdmx.oecd.org）：日本を含む（原典＝経済センサス・2011/2016/2021）。規模区分は**従業者数**＝法人企業統計の資本金区分とは別軸。
# 活動の集計は国により出し方が違う：_T（全活動）は 9 か国のみ、BTNXK（企業部門 B–N・金融保険を除く）は 43 か国（日米独仏英伊を含む）。
# 付加価値は欧州＝VAFC（要素費用）・日米豪等＝VALU（基本価格）で**定義が違う＝別 measure**（混ぜない・換算しない）。
SDBS_DF = "OECD.SDD.TPS,DSD_SDBSBSC_ISIC4@DF_SDBS_ISIC4,1.0"
SDBS_MEASURE = [  # (measure, MEASURE コード, 表示名, 単位, タグ, 注記)
    ("enterprises", "ENTR", "企業数", "社", (TAG_IND, TAG_SME), ""),
    ("persons_employed", "EMPN", "従業者数（persons employed）", "人", (TAG_LABOR, TAG_IND), ""),
    ("value_added_factor_cost", "VAFC", "付加価値（要素費用表示）", "自国通貨（百万）", (TAG_IND,),
     "主に欧州（Eurostat SBS 由来）。日本・米国等は基本価格表示の value_added_basic_prices＝定義が違うので混ぜない。"),
    ("value_added_basic_prices", "VALU", "付加価値（基本価格表示）", "自国通貨（百万）", (TAG_IND,),
     "日本（経済センサス）・米・豪・英等。欧州は要素費用表示の value_added_factor_cost＝定義が違うので混ぜない。"),
]
CTY_SDBS = tuple(sorted(set(OECD_MEMBERS) | {"ALB", "ARM", "BIH", "BGR", "BRA", "CYP", "HRV", "MKD", "MLT", "ROU", "SRB"}))  # 原典に実在する ISO3（2026-08-22 実測）
SDBS_NOTE = ("OECD Structural business statistics（ISIC Rev.4・従業者規模階級別）。各国の事業所・企業統計を OECD が収集（日本＝経済センサス 2011/2016/2021・"
             "米国＝Census SUSB・欧州＝Eurostat SBS）。**規模区分は従業者数**＝法人企業統計（資本金区分）と直接つながらない。"
             "日本の企業数は法人企業統計の母集団法人数（統計参照DB の系列 mof.hojin.population_count）とも定義が違う（個人事業所を含む・事業所ベースの集計）。"
             "国により収録年・活動の集計範囲が違う（値が無い年は found=false）。")


# 取得元に存在しない組合せ（SDMX が 404 NoResultsFound）＝登録しない（unknown_series が正しい応答）。取込で判明したものを列挙（2026-08-22 実測）。
# 要素費用表示の付加価値（VAFC＝主に欧州）は「全活動（_T）」を出す国が無い（_T を出す 9 か国はいずれも基本価格表示 VALU）。
# total-emp10_19 は 404 にはならないが、入っているのはトルコの誤った 0（2000〜2008 年の 9 値・下の SDBS_WITHHELD と同じ理由）だけ＝同じく登録しない（B60）。
SDBS_EMPTY_CELLS = {("value_added_factor_cost", "total", sz) for sz in ("allsize", "emp1_9", "emp10_19", "emp20_49", "emp50_249", "emp250plus")}


# ---------------------------------------------------------------- 段 D-(1)（2026-08-23）：OECD STAN 業種別（付加価値・雇用者報酬・雇用）
# 要件源＝利用側プロジェクト D-4。原典実測（2026-08-23）：STAN 2025 edition・日米独仏英伊韓で 36 活動 × 1994〜2024/25 が揃う。日本の値＝JSNA 付表 2 と一致。
STAN_DF = "OECD.STI.PIE,DSD_STAN@DF_STAN_2025,1.0"
STAN_MEASURE = [  # (measure, MEASURE, PRICE_BASE, UNIT_MEASURE, 表示名, 単位, タグ)
    ("value_added", "B1G", "V", "XDC", "付加価値（総・名目）", "自国通貨（百万）", (TAG_IND, TAG_MACRO)),
    ("compensation_employees", "D1", "V", "XDC", "雇用者報酬（名目）", "自国通貨（百万）", (TAG_LABOR, TAG_IND)),
    ("employment", "EMP", "_Z", "PS", "就業者数", "千人", (TAG_LABOR, TAG_IND)),
    ("employees", "SAL", "_Z", "PS", "雇用者数", "千人", (TAG_LABOR, TAG_IND)),
]
STAN_NOTE = ("OECD STAN（Structural Analysis Database・ISIC Rev.4・2025 年版）。各国の国民経済計算（日本＝JSNA 付表 2）に OECD が SUT・SBS 等で推計を足して埋めた表＝"
             "status が『E=推計値』のセルは OECD 推計（accessor.EST_METHOD に推計法）。自国通貨（百万）・雇用は千人（persons）。"
             "分類の対応（ISIC ↔ JSNA）と分析の定石は list_datasets の stan の analysis_notes。")


def oecd_stan_series() -> list[Series]:
    acts = "+".join(code for _s, code, _n, _m in STAN_ACTIVITY)
    out: list[Series] = []
    for meas, mcode, price, unit_code, mttl, unit, tags in STAN_MEASURE:
        key = f"A..{acts}.{mcode}.{price}.{unit_code}"  # measure ごとに 1 本＝36 活動の系列で共有（ingest は URL をメモ化）
        for slug, acode, aname, mapping in STAN_ACTIVITY:
            out.append(_s(
                series_id=f"oecd.stan.{meas}.{slug}.a.cty",
                title=f"OECD STAN {mttl}（{aname}・国別・暦年）", org="oecd", org_name="OECD",
                source_url="https://data-explorer.oecd.org/", unit=unit, granularity="暦年", freq="a",
                dataset="stan", measure=meas, dims=slug, region_level="cty", region_codes=OECD_MEMBERS,  # STAN は加盟 38 か国（中国・インド等は無い＝実測）
                stat_name="STAN Database for Structural Analysis, 2025 edition", table_id="DF_STAN_2025",
                table_title="STAN industrial analysis (ISIC Rev.4)", policy_tags=tuple(tags), edition="2025 edition",
                accessor={"type": "oecd_sdmx", "dataflow": STAN_DF, "startPeriod": "1970", "key": key,
                          "filter": {"MEASURE": mcode, "ACTIVITY": acode, "PRICE_BASE": price, "UNIT_MEASURE": unit_code}},
                first_period="1970", status="registered",
                notes=f"ISIC {acode}。JSNA 付表 2 との対応＝{mapping}。" + STAN_NOTE + " " + INTL_NOTE))
    return out


# この表で、値が 0 なら「値が無い」意味になる印（B60・運営者の決定 2026-12-20）＝U（Low reliability）。2026-12-20 の版では U の 41 値が全部 0 で、
# 前後の年と桁が違う（フランスの製造業の企業数 2007 年 233,848 → 2008 年 0 → 2009 年 207,040）。0 でない U の値は印つきで採る
SDBS_ZERO_IS_MISSING = ["U"]
# 取得元の明らかな誤りとして取り込まない値（B60・運営者の決定 2026-12-20）＝[((measure, 活動の一覧, 規模の一覧〔空＝全部〕), 国, 宣言)…]。
# 宣言＝その値・確かめた日・理由・期の範囲（periods。無ければ全部の期＝国の値が全部誤りのときだけ）。理由は利用者に返る＝値を書かない。
# 足すのは、誤りだと原典の中で示せるものだけ（「大きく動いた」は理由にならない）。足す・外すは運営者が決めて test_core の検査も直す。
# 取得元が直すと新しい値は自動で入る＝そのときは宣言を外す
_TUR_0 = ("取得元（OECD）は、この国のこの期間について 10〜19 人の区分だけを 0 と載せ、ほかの規模区分は載せていない。"
          "国の統計書では 2000 年の製造業に 10〜24 人の事業所があるので、本当の 0 ではないと見て取り込んでいない。")
_MLT_0 = ("取得元（OECD）は、この国の製造業の 250 人以上の区分を、この期間だけ補完値の印を付けて 0 と載せている。"
          "その後の年にはこの規模の企業があり、規模区分の和も規模計と合わないので、本当の 0 ではないと見て取り込んでいない。")
SDBS_WITHHELD = [
    (("enterprises", ("bizecon_exfin",), ()), "NZL", {
        "value": "0", "checked": "2026-12-20",
        "reason": ("取得元（OECD）は、この国の事業部門計の企業数を 2000〜2024 年の全部の年・全部の規模で 0 社と載せている。"
                   "同じ表の製造業と全産業計には企業があるので、取得元の誤りと見て取り込んでいない。")}),
    (("enterprises", ("total",), ("allsize",)), "COL", {
        "value": "0", "checked": "2026-12-20", "periods": "2016..2016",
        "reason": ("取得元（OECD）は、この国の全産業・全規模の企業数を 0 社と載せている（この国の値はこの 1 つだけ）。"
                   "国に企業が 1 つも無いことになるので、取得元の誤りと見て取り込んでいない。")}),
    (("enterprises", ("total", "bizecon_exfin", "mfg"), ("emp250plus",)), "JPN", {
        "value": "0", "checked": "2026-12-20", "periods": "2011..2011",
        "reason": ("取得元（OECD）は、日本の 250 人以上の企業数を 2011 年だけ 0 社と載せている。50〜249 人までの区分の和が規模計と一致するので、"
                   "250 人以上の企業は 50〜249 人の区分に含まれていると見られる（OECD の説明は確認できていない）。")}),
    (("enterprises", ("mfg",), ("emp250plus",)), "MLT", {"value": "0", "checked": "2026-12-20", "periods": "2008..2020", "reason": _MLT_0}),
    (("persons_employed", ("mfg",), ("emp250plus",)), "MLT", {"value": "0", "checked": "2026-12-20", "periods": "2008..2020", "reason": _MLT_0}),
    (("value_added_factor_cost", ("mfg",), ("emp250plus",)), "MLT", {"value": "0", "checked": "2026-12-20", "periods": "2008..2020", "reason": _MLT_0}),
    (("enterprises", ("total",), ("emp10_19",)), "TUR", {"value": "0", "checked": "2026-12-20", "periods": "2000..2001", "reason": _TUR_0}),
    (("persons_employed", ("total", "bizecon_exfin", "mfg"), ("emp10_19",)), "TUR", {"value": "0", "checked": "2026-12-20", "periods": "2000..2001", "reason": _TUR_0}),
    (("value_added_factor_cost", ("mfg",), ("emp10_19",)), "TUR", {"value": "0", "checked": "2026-12-20", "periods": "2000..2008", "reason": _TUR_0}),
]
# 値は取得元のまま返すが、区分の中身がほかの年と違う期＝値と一緒に読み方を返す（B60・運営者の決定 2026-12-20）
SDBS_PERIOD_NOTES = [
    (("enterprises", ("total", "bizecon_exfin", "mfg"), ("emp50_249",)), "JPN", {
        "periods": "2011..2011", "checked": "2026-12-20",
        "note": ("日本の 2011 年の 50〜249 人の区分は、250 人以上の企業を含むと見られる（この区分までの和が規模計と一致し、250 人以上は取得元で 0 社。"
                 "OECD の説明は確認できていない）。50 人以上の合計として読み、2016 年・2021 年の同じ区分と並べて増減を読まない。")}),
]


def _sdbs_declared(table: list, meas: str, activity: str, size: str) -> dict:
    """宣言の一覧から、その系列に効くもの（国 → 宣言）を選ぶ。"""
    return {c: d for (m, acts, sizes), c, d in table if m == meas and activity in acts and (not sizes or size in sizes)}


def oecd_sdbs_series() -> list[Series]:
    # 指標ごとに 1 本のキー（活動と規模は "+" で全部並べる）を全系列で共有する＝取得は 4 回（系列ごとだと 66 回＝OECD の 1 時間 60 件を
    # 超えて、取れた系列と取れなかった系列の版が混ざる・B60）。系列の選び分けは filter
    acts = "+".join(sorted({a for _slug, a, _t in SDBS_ACTIVITY}))
    sizes = "+".join(sorted({z for _slug, z, _t in SDBS_SIZE}))
    out: list[Series] = []
    for meas, mcode, mttl, unit, tags, mnote in SDBS_MEASURE:
        for aslug, acode, attl in SDBS_ACTIVITY:
            for sslug, scode, sttl in SDBS_SIZE:
                if (meas, aslug, sslug) in SDBS_EMPTY_CELLS:
                    continue
                out.append(_s(
                    series_id=f"oecd.sdbs.{meas}.{aslug}-{sslug}.a.cty",
                    title=f"OECD 構造的企業統計 {mttl}（{attl}・{sttl}・国別・暦年）", org="oecd", org_name="OECD",
                    source_url="https://data-explorer.oecd.org/", unit=unit, granularity="暦年", freq="a",
                    dataset="sdbs", measure=meas, dims=f"{aslug}-{sslug}", region_level="cty", region_codes=CTY_SDBS,
                    stat_name="Structural business statistics by size class and economic activity (ISIC Rev. 4)", table_id="DF_SDBS_ISIC4",
                    table_title="SDBS Business statistics by size class and economic activity", policy_tags=tuple(tags),
                    accessor={"type": "oecd_sdmx", "dataflow": SDBS_DF, "startPeriod": "2000",
                              "key": f"A..{mcode}.{acts}.{sizes}.",
                              "filter": {"MEASURE": mcode, "ACTIVITY": acode, "SIZE_CLASS": scode},
                              "zero_is_missing": SDBS_ZERO_IS_MISSING,
                              **{k: d for k, t in (("withheld", SDBS_WITHHELD), ("period_notes", SDBS_PERIOD_NOTES))
                                 if (d := _sdbs_declared(t, meas, aslug, sslug))}},
                    first_period="2005", status="registered",
                    notes=(mnote + " " if mnote else "") + SDBS_NOTE + " " + INTL_NOTE))
    return out


def intl_series() -> list[Series]:
    out: list[Series] = []
    # IMF WEO（DataMapper）。予測年は値単位で kind=projection（版年以降）。
    weo_url = "https://www.imf.org/external/datamapper/{ind}@WEO"
    for meas, ind, ttl, unit, tags in [
        ("gdp_real_growth", "NGDP_RPCH", "実質GDP成長率", "％（前年比）", (TAG_MACRO, TAG_TRADE)),
        ("gdp_nominal_usd", "NGDPD", "名目GDP（米ドル）", "10億米ドル", (TAG_MACRO, TAG_TRADE)),
        ("gdp_per_capita_usd", "NGDPDPC", "一人当たり名目GDP（米ドル）", "米ドル", (TAG_MACRO, TAG_TRADE)),
        ("gdp_per_capita_ppp", "PPPPC", "一人当たりGDP（購買力平価・国際ドル）", "国際ドル（PPP）", (TAG_MACRO, TAG_TRADE)),
        ("gdp_ppp", "PPPGDP", "GDP（購買力平価・国際ドル）", "10億国際ドル（PPP）", (TAG_MACRO, TAG_TRADE)),
        ("inflation", "PCPIPCH", "インフレ率（消費者物価・年平均）", "％（前年比）", (TAG_MACRO,)),
        ("unemployment_rate", "LUR", "失業率", "％", (TAG_LABOR, TAG_MACRO)),
        ("current_account_gdp", "BCA_NGDPD", "経常収支 対GDP比", "％", (TAG_TRADE, TAG_MACRO)),
        ("gov_debt_gdp", "GGXWDG_NGDP", "一般政府 債務残高 対GDP比", "％", (TAG_FISCAL, TAG_MACRO)),
        ("gov_balance_gdp", "GGXCNL_NGDP", "一般政府 財政収支（純貸出/純借入）対GDP比", "％", (TAG_FISCAL, TAG_MACRO)),
        ("population", "LP", "人口", "百万人", (TAG_POP,)),
    ]:
        out.append(_intl(f"imf.weo.{meas}.a.cty", f"IMF World Economic Outlook {ttl}（国別・暦年・最新版）", "imf", "IMF",
                         unit, "weo", meas, tags, {"type": "imf_dm", "indicator": ind},
                         "World Economic Outlook（DataMapper）", weo_url.format(ind=ind), first_period="1980",
                         notes="最新版のみ保持（版名は vintage/edition）。版年以降の年は予測値（kind=projection）。版年直前の年も IMF スタッフ推計が混じり得る。"))
    # 第 12 弾 第 1 便（2026-10-02）：一般政府の純債務は WEO の DataMapper に無く Fiscal Monitor 側にだけある（GGXWDN_NGDP は 0 件＝実測）
    out.append(_intl("imf.fm.gov_net_debt_gdp.a.cty", "IMF Fiscal Monitor 一般政府 純債務残高 対GDP比（国別・暦年・最新版）", "imf", "IMF",
                     "％", "fm", "gov_net_debt_gdp", (TAG_FISCAL, TAG_MACRO), {"type": "imf_dm", "indicator": "GGXWDN_G01_GDP_PT"},
                     "Fiscal Monitor（DataMapper）", "https://www.imf.org/external/datamapper/GGXWDN_G01_GDP_PT@FM", first_period="1980",
                     notes="純債務＝総債務−債務性の金融資産（貨幣用金・SDR・現金預金・債務証券・貸出・保険年金・その他の未収金。IMF の定義＝国により各国の会計慣行で定義がずれる）。"
                           "総債務は imf.weo.gov_debt_gdp.a.cty（WEO）＝版も出所も別。値は DataMapper の返す数値のまま（丸めない）。"
                           "最新版のみ保持（版名は vintage）。版年以降の年は予測値（kind=projection）。"))
    # OECD
    pdb = "OECD.SDD.TPS,DSD_PDB@DF_PDB,"
    out.append(_intl("oecd.pdb.labour_productivity_level.a.cty", "OECD 時間当たり労働生産性（GDP/総労働時間・米ドル PPP・当年価格）", "oecd", "OECD",
                     "米ドル/時間（PPP・当年価格）", "pdb", "labour_productivity_level", (TAG_IND, TAG_LABOR),
                     {"type": "oecd_sdmx", "dataflow": pdb, "startPeriod": "1970",
                      "filter": {"MEASURE": "GDPHRS", "UNIT_MEASURE": "USD_PPP_H", "PRICE_BASE": "V", "TRANSFORMATION": "N", "ACTIVITY": "_T"}},
                     "Productivity database", "https://data-explorer.oecd.org/", first_period="1970",
                     notes="OBS_VALUE の全桁を保持（Data Explorer の表示は丸め）。加盟38か国＋非加盟のEU3か国（中国は収録なし）。",
                     region_codes=CTY_OECD_PDB))
    out.append(_intl("oecd.pdb.labour_productivity_growth.a.cty", "OECD 時間当たり労働生産性 伸び率（実質・自国通貨・前年比）", "oecd", "OECD",
                     "％（前年比）", "pdb", "labour_productivity_growth", (TAG_IND, TAG_LABOR),
                     {"type": "oecd_sdmx", "dataflow": pdb, "startPeriod": "1970",
                      "filter": {"MEASURE": "GDPHRS", "UNIT_MEASURE": "XDC_H", "PRICE_BASE": "LR", "TRANSFORMATION": "GY", "ACTIVITY": "_T"}},
                     "Productivity database", "https://data-explorer.oecd.org/", first_period="1971",
                     notes="OBS_VALUE の全桁を保持（Data Explorer の表示は丸め）。加盟38か国＋非加盟のEU3か国（中国は収録なし）。",
                     region_codes=CTY_OECD_PDB))
    # 成長会計（2026-08-23・要件源＝「国別の成長の分解（労働・資本・生産性）」）：同じ dataflow（取得は URL メモ化で 1 本）。
    # **実績成長（GVA 成長率）の寄与分解**であって潜在成長率の分解ではない（日本の潜在は統計参照DB の boj.gap.potential_growth_*）。MFP は残差＝OECD の推計。
    GA_NOTE = ("OECD 生産性 DB の成長会計（全活動）。**実績の GVA 成長（連鎖実質・前年比）の寄与度分解**＝労働投入（時間）＋資本サービス＋MFP ≒ GVA 成長率。"
               "潜在成長率の分解ではない（日本の潜在成長率の寄与分解は統計参照DB の系列 boj.gap.potential_growth_{employment,hours,capital,tfp}.h＝日銀・半期）。"
               "MFP（多要素生産性）は残差で OECD の推計値＝実測ではない。収録は成長会計を OECD が計算している 21 か国（G7 を含む）。")
    for meas, code, ttl, unit, filt, note in [
        ("gva_growth_contrib_hours", "HRSTO_PCCONG", "GVA 成長への労働投入（労働時間）の寄与", "％ポイント",
         {"MEASURE": "HRSTO_PCCONG", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "_Z"}, ""),
        ("gva_growth_contrib_capital", "KSER_PCCONG", "GVA 成長への資本サービスの寄与（全資産）", "％ポイント",
         {"MEASURE": "KSER_PCCONG", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "_T"}, "ICT／非 ICT の内訳は gva_growth_contrib_capital_ict／_nonict。"),
        ("gva_growth_contrib_capital_ict", "KSER_PCCONG", "GVA 成長への資本サービスの寄与（ICT 資産）", "％ポイント",
         {"MEASURE": "KSER_PCCONG", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "ICT"}, ""),
        ("gva_growth_contrib_capital_nonict", "KSER_PCCONG", "GVA 成長への資本サービスの寄与（非 ICT 資産）", "％ポイント",
         {"MEASURE": "KSER_PCCONG", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "NICT"}, ""),
        ("gva_growth_contrib_mfp", "MFP_PCCONG", "GVA 成長への多要素生産性（MFP）の寄与（時間ベース）", "％ポイント",
         {"MEASURE": "MFP_PCCONG", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "_T"}, ""),
        ("mfp_growth", "MFPH", "多要素生産性（MFP・時間ベース）伸び率", "％（前年比）",
         {"MEASURE": "MFPH", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "_T"}, ""),
        ("lp_growth_contrib_capital_deepening", "KSERHRS_PCCONLP", "労働生産性（時間当たり）成長への資本深化の寄与", "％ポイント",
         {"MEASURE": "KSERHRS_PCCONLP", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "_T"}, "労働生産性成長 ≒ 資本深化の寄与＋MFP の寄与（lp_growth_contrib_mfp）。"),
        ("lp_growth_contrib_mfp", "MFP_PCCONLP", "労働生産性（時間当たり）成長への MFP の寄与", "％ポイント",
         {"MEASURE": "MFP_PCCONLP", "ACTIVITY": "_T", "TRANSFORMATION": "GY", "ASSET_CODE": "_T"}, ""),
    ]:
        out.append(_intl(f"oecd.pdb.{meas}.a.cty", f"OECD 成長会計 {ttl}（国別・暦年）", "oecd", "OECD", unit, "pdb", meas,
                         (TAG_MACRO, TAG_IND), {"type": "oecd_sdmx", "dataflow": pdb, "startPeriod": "1970", "filter": filt},
                         "Productivity database", "https://data-explorer.oecd.org/", first_period="1986",
                         notes=(note + " " if note else "") + GA_NOTE, region_codes=CTY_OECD_PDB))
    # 一人当たり／時間当たりの橋渡し（2026-08-23・利用側＝必要条件は「一人当たり」、OECD の生産性は「時間当たり」＝労働時間の趨勢を経由しないと過小評価）
    PW_NOTE = ("一人当たり（就業者 1 人当たり）の伸び ＝ 時間当たりの伸び ＋ 就業者 1 人当たり労働時間の伸び（恒等式）。"
               "OECD の労働時間は**就業者**（自営業を含む）1 人当たり＝JSNA 付表 3 の**雇用者** 1 人当たり（統計参照DB の系列 cao.sna_activity.hours_worked_per_employee）とは母数が違う（日本 2023：OECD 1,610.7 時間／JSNA 雇用者 1,661.5 時間）。")
    for meas, ttl, unit, filt in [
        ("hours_per_worker", "就業者 1 人当たり年間労働時間", "時間／人／年", {"MEASURE": "HRSAV", "UNIT_MEASURE": "H_PS", "TRANSFORMATION": "N", "ACTIVITY": "_T"}),
        ("hours_per_worker_growth", "就業者 1 人当たり年間労働時間 伸び率", "％（前年比）", {"MEASURE": "HRSAV", "UNIT_MEASURE": "H_PS", "TRANSFORMATION": "GY", "ACTIVITY": "_T"}),
        ("gdp_per_worker_growth", "就業者 1 人当たり GDP 伸び率（実質・自国通貨・前年比）", "％（前年比）", {"MEASURE": "GDPEMP", "UNIT_MEASURE": "XDC_PS", "PRICE_BASE": "LR", "TRANSFORMATION": "GY", "ACTIVITY": "_T"}),
        ("gdp_per_worker_level_ppp", "就業者 1 人当たり GDP（米ドル PPP・当年価格）", "米ドル／人（PPP・当年価格）", {"MEASURE": "GDPEMP", "UNIT_MEASURE": "USD_PPP_PS", "PRICE_BASE": "V", "TRANSFORMATION": "N", "ACTIVITY": "_T"}),
    ]:
        out.append(_intl(f"oecd.pdb.{meas}.a.cty", f"OECD {ttl}（国別・暦年）", "oecd", "OECD", unit, "pdb", meas, (TAG_LABOR, TAG_MACRO),
                         {"type": "oecd_sdmx", "dataflow": pdb, "startPeriod": "1970", "filter": filt}, "Productivity database", "https://data-explorer.oecd.org/",
                         first_period="1970", notes=PW_NOTE + " OBS_VALUE の全桁を保持。", region_codes=CTY_OECD_PDB))
    wage = "OECD.ELS.SAE,DSD_EARNINGS@AV_AN_WAGE,"
    out.append(_intl("oecd.earnings.avg_wage_usd_ppp_const.a.cty", "OECD 平均年間賃金（米ドル PPP・実質＝不変価格）", "oecd", "OECD",
                     "米ドル（PPP・不変価格）", "earnings", "avg_wage_usd_ppp_const", (TAG_LABOR,),
                     {"type": "oecd_sdmx", "dataflow": wage, "startPeriod": "1990",
                      "filter": {"MEASURE": "WG", "UNIT_MEASURE": "USD_PPP", "PRICE_BASE": "Q", "AGGREGATION_OPERATION": "MEAN"}},
                     "Average annual wages", "https://data-explorer.oecd.org/", first_period="1990",
                     notes="基準年（BASE_PER）は OECD の版に依存。加盟国のみ（中国は収録なし）。", region_codes=CTY_OECD_WAGE))
    out.append(_intl("oecd.earnings.avg_wage_lcu_current.a.cty", "OECD 平均年間賃金（自国通貨・名目）", "oecd", "OECD",
                     "自国通貨（名目）", "earnings", "avg_wage_lcu_current", (TAG_LABOR,),
                     {"type": "oecd_sdmx", "dataflow": wage, "startPeriod": "1990",
                      "filter": {"MEASURE": "WG", "PRICE_BASE": "V", "AGGREGATION_OPERATION": "MEAN"}},
                     "Average annual wages", "https://data-explorer.oecd.org/", first_period="1990",
                     notes="単位は国ごとの自国通貨（JPY/USD/EUR…）。加盟国のみ（中国は収録なし）。", region_codes=CTY_OECD_WAGE))
    out.extend(oecd_sdbs_series())
    out.extend(oecd_stan_series())
    # 世銀 WDI
    for meas, ind, ttl, unit, tags in [
        ("population", "SP.POP.TOTL", "人口（総数）", "人", (TAG_POP,)),
        ("fertility_rate", "SP.DYN.TFRT.IN", "合計特殊出生率", "人", (TAG_POP,)),
        ("market_cap_gdp", "CM.MKT.LCAP.GD.ZS", "上場国内企業 株式時価総額 対GDP比", "％", (TAG_FIN,)),
        ("gdp_usd", "NY.GDP.MKTP.CD", "GDP（現行米ドル）", "米ドル", (TAG_MACRO, TAG_TRADE)),
    ]:
        out.append(_intl(f"wb.wdi.{meas}.a.cty", f"世界銀行 WDI {ttl}（国別・暦年）", "wb", "世界銀行", unit, "wdi", meas, tags,
                         {"type": "wb_api", "indicator": ind}, "World Development Indicators",
                         f"https://data.worldbank.org/indicator/{ind}", first_period="1960"))
    # 世銀 WDI：GDP 換算行列＝3換算（PPP／米ドル／自国通貨）×2価格（名目=当年価格／実質=不変価格）×総額・一人当たり。
    # 命名は「素＝名目（current）・_real＝実質（constant）」。gdp_usd（NY.GDP.MKTP.CD）が名目USD総額の枡（既存 ID を維持）。
    # 基準年は世銀 API の指標名から確定（2026-08-18 実測）：米ドル不変=2015年・PPP不変=2021年・自国通貨不変は国ごと（世銀は基準年を明示しない）。
    GDP_MATRIX = [
        ("gdp_usd_real", "NY.GDP.MKTP.KD", "GDP（実質・2015年不変価格 米ドル）", "米ドル（2015年不変価格）"),
        ("gdp_ppp", "NY.GDP.MKTP.PP.CD", "GDP（購買力平価・当年価格 国際ドル）", "国際ドル（PPP・当年価格）"),
        ("gdp_ppp_real", "NY.GDP.MKTP.PP.KD", "GDP（購買力平価・実質＝2021年不変価格 国際ドル）", "国際ドル（PPP・2021年不変価格）"),
        ("gdp_lcu", "NY.GDP.MKTP.CN", "GDP（名目・自国通貨）", "自国通貨（名目）"),
        ("gdp_lcu_real", "NY.GDP.MKTP.KN", "GDP（実質・自国通貨 不変価格）", "自国通貨（不変価格）"),
        ("gdp_pc_usd", "NY.GDP.PCAP.CD", "一人当たりGDP（現行米ドル）", "米ドル"),
        ("gdp_pc_usd_real", "NY.GDP.PCAP.KD", "一人当たりGDP（実質・2015年不変価格 米ドル）", "米ドル（2015年不変価格）"),
        ("gdp_pc_ppp", "NY.GDP.PCAP.PP.CD", "一人当たりGDP（購買力平価・当年価格 国際ドル）", "国際ドル（PPP・当年価格）"),
        ("gdp_pc_ppp_real", "NY.GDP.PCAP.PP.KD", "一人当たりGDP（購買力平価・実質＝2021年不変価格 国際ドル）", "国際ドル（PPP・2021年不変価格）"),
        ("gdp_pc_lcu", "NY.GDP.PCAP.CN", "一人当たりGDP（名目・自国通貨）", "自国通貨（名目）"),
        ("gdp_pc_lcu_real", "NY.GDP.PCAP.KN", "一人当たりGDP（実質・自国通貨 不変価格）", "自国通貨（不変価格）"),
    ]
    matrix_note = ("GDP 換算行列（3換算×2価格×総額/一人当たり）の1枡。**換算と価格を混ぜて比較しない**："
                   "水準の国際比較は PPP、時系列の伸びは実質（不変価格）、両方要るなら gdp_ppp_real／gdp_pc_ppp_real。"
                   "名目米ドルは為替変動を、当年価格 PPP はインフレをそのまま拾う。"
                   "自国通貨建ては国をまたいで比較できない（単位が国ごとに異なる＝JPY/USD/EUR…）。"
                   "不変価格の基準年は世銀の版に依存（米ドル=2015年・PPP=2021年・自国通貨は国ごとで API は明示しない）。")
    for meas, ind, ttl, unit in GDP_MATRIX:
        out.append(_intl(f"wb.wdi.{meas}.a.cty", f"世界銀行 WDI {ttl}（国別・暦年）", "wb", "世界銀行", unit, "wdi", meas,
                         (TAG_MACRO, TAG_TRADE), {"type": "wb_api", "indicator": ind}, "World Development Indicators",
                         f"https://data.worldbank.org/indicator/{ind}", first_period="1960", notes=matrix_note))
    return out


def us_eu_monthly_series() -> list[Series]:
    """米 BLS（CPI・失業率）・Eurostat（HICP・失業率）＝月次の指標。"""
    out: list[Series] = []
    # sa＝取得元が季節調整済として公表している系列か（表題・取得元の指定と揃える＝検索結果の seasonal_adjustment の欄に出る）
    for meas, code, ttl, unit, tags, sa, note in (
            ("cpi_u", "CUUR0000SA0", "米国 消費者物価指数（CPI-U・全品目・原数値）", "指数（1982-84年=100）", (TAG_MACRO,), False,
             "原数値（NSA）。前年比は収録しない（BLS API v1 は指数のみ＝計算しない）。"),
            ("cpi_u_sa", "CUSR0000SA0", "米国 消費者物価指数（CPI-U・全品目・季節調整済）", "指数（1982-84年=100）", (TAG_MACRO,), True,
             "季節調整済（SA）。"),
            ("unemployment_rate", "LNS14000000", "米国 失業率（季節調整済）", "％", (TAG_LABOR, TAG_MACRO), True,
             "季節調整済。IMF WEO の年平均失業率（imf.weo.unemployment_rate）とは別系列。")):
        out.append(_s(series_id=f"bls.us.{meas}.m.cty", title=f"{ttl}（月次）",
                    org="bls", org_name="米国労働統計局（BLS）", source_url="https://www.bls.gov/data/",
                    unit=unit, granularity="月次", freq="m", dataset="us",
                    measure=meas, seasonal_adjustment=sa, region_level="cty", region_codes=("USA",),
                    stat_name="BLS Public Data API", table_id=code, table_title="BLS timeseries",
                    policy_tags=tags, first_period="1970-01",
                    accessor={"type": "bls_api", "series": code, "start": 1970},
                    citation_template=f"米国労働統計局（BLS）Public Data API（{code}・{ttl}／" + "{period}）取得 {retrieved_at}",
                    notes=note + " 1970年から収録（原典はさらに遡る＝API 枠の節約で 1970 起点）。region=USA。", status="registered"))
    EURO4 = ("DE", "FR", "IT", "ES")
    for meas, ds_, params, ttl, unit, tags, sa, note in (
            ("hicp_yoy", "prc_hicp_manr", {"coicop": "CP00", "unit": "RCH_A"}, "HICP 総合 前年同月比", "％（前年同月比）", (TAG_MACRO,), False,
             "★実測（2026-08-29）＝Eurostat の提供が 2025-12 で止まっている（原典側の提供状況＝埋めない）。"),
            ("unemployment_rate", "une_rt_m", {"s_adj": "SA", "age": "TOTAL", "sex": "T", "unit": "PC_ACT"},
             "失業率（季節調整済・15〜74歳）", "％（労働力人口比）", (TAG_LABOR, TAG_MACRO), True,
             "季節調整済。2026-06/07 まで現行（実測）。")):
        out.append(_s(series_id=f"eurostat.eu.{meas}.m.cty", title=f"Eurostat {ttl}（独仏伊西・月次）",
                    org="eurostat", org_name="欧州連合統計局（Eurostat）",
                    source_url=f"https://ec.europa.eu/eurostat/databrowser/product/view/{ds_}",
                    unit=unit, granularity="月次", freq="m", dataset="eu",
                    measure=meas, seasonal_adjustment=sa, region_level="cty", region_codes=("DEU", "FRA", "ITA", "ESP"),
                    stat_name=f"Eurostat {ds_}", table_id=ds_, table_title=ttl,
                    policy_tags=tags, first_period="1997-01",
                    accessor={"type": "eurostat_api", "dataset": ds_, "params": params, "geo": list(EURO4)},
                    citation_template=f"Eurostat（{ds_}・{ttl}・国別／" + "{period}）取得 {retrieved_at}",
                    notes=note + " 国別（ISO3）のみ収録＝EA20/EU27 等の集計値は ISO3 でないため収録しない（WEO と同じ判断）。", status="registered"))
    return out


# ---------------------------------------------------------------- B56 段 3（2026-12-06）：宇宙の予算（開発計画 §5）
# 3 つの取得元・4 つの dataset。**定義が違う＝dataset を分け、定義の違いは dataset の説明（core/dataset_notes.py）に書く**
# （系列の notes は系列に固有のことだけ）。日本の宇宙関係予算（統計参照DB の系列 cao.spacebud）とは混ぜない。
# 通貨の換算・GDP 比の計算はしない（取得元が PPP・GDP 比として公表した値を、その名前で取る）。
# 国の一覧は取得元に実在するコードだけ（2026-12-06 に各 API を取り直して確かめた）。台湾・集計の地域（OECD 計・EU27）は入れない。
GBARD_DF = "OECD.STI.STP,DSD_RDS_GOV@DF_GBARD_NABS07,1.0"   # 次元＝REF_AREA.FREQ.MEASURE.SEO.FUNDMODE.TRANSCOORD.UNIT_MEASURE.PRICE_BASE
MSTI_DF = "OECD.STI.STP,DSD_MSTI@DF_MSTI,1.3"               # 次元＝REF_AREA.FREQ.MEASURE.UNIT_MEASURE.PRICE_BASE.TRANSFORMATION
# OECD の状態の印は 3 つの欄＋補助の欄に分かれる（日本は「断層＋定義が異なる」の年がある）＝全部を値の status に残す
OECD_FLAG_COLUMNS = ["OBS_STATUS", "OBS_STATUS_2", "OBS_STATUS_3", "AUX_OBS_STATUS"]
# OECD 加盟 37（コスタリカは表に無い）＋アルゼンチン・ブルガリア・クロアチア・ルーマニア・ロシア。中国・インドは表に無い
CTY_GBARD = tuple(sorted((set(OECD_MEMBERS) - {"CRI"}) | {"ARG", "BGR", "HRV", "ROU", "RUS"}))
# EU 加盟 27 か国（Eurostat の利用条件＝域外の国のデータは商用の再利用ができない＝日本・米国・英国ほかは原典にあるが入れない）
EU27_GEO = {"AT": "AUT", "BE": "BEL", "BG": "BGR", "HR": "HRV", "CY": "CYP", "CZ": "CZE", "DK": "DNK", "EE": "EST", "FI": "FIN",
            "FR": "FRA", "DE": "DEU", "EL": "GRC", "HU": "HUN", "IE": "IRL", "IT": "ITA", "LV": "LVA", "LT": "LTU", "LU": "LUX",
            "MT": "MLT", "NL": "NLD", "PL": "POL", "PT": "PRT", "RO": "ROU", "SK": "SVK", "SI": "SVN", "ES": "ESP", "SE": "SWE"}
US_FY_NOTE = "米国の会計年度（1977 年度から前年 10 月〜当年 9 月＝FY2024 は 2023-10〜2024-09。1976 年度までは前年 7 月〜当年 6 月）。"


def space_budget_series() -> list[Series]:
    """宇宙の予算：OECD GBARD（金額 2）・OECD MSTI（割合 1）・Eurostat（割合 2）・米国 OMB の歴史表（3）。"""
    out: list[Series] = []
    tags = (TAG_INNOV, TAG_FISCAL)
    # ① OECD GBARD の目的「宇宙の探査と利用」（NABS03）。2 系列は同じ URL（1 回の取得）を共有し、filter で単位を分ける
    gbard_key = ".A..NABS03...."
    for meas, unit_code, ttl, unit, note in (
            ("space_lcu_current", "XDC", "自国通貨・当年価格", "自国通貨（百万・当年価格）",
             "単位は国ごとの自国通貨の百万（値ごとの通貨コードは出典の accessor.CURRENCY）＝国をまたいで比べるなら PPP の系列 oecd.gbard.space_usd_ppp_current.a.cty。"),
            ("space_usd_ppp_current", "USD_PPP", "米ドル PPP・当年価格", "百万米ドル（PPP・当年価格）",
             "PPP 換算は OECD が公表した値（本サービスは換算しない）。自国通貨の値は oecd.gbard.space_lcu_current.a.cty。")):
        out.append(_s(
            series_id=f"oecd.gbard.{meas}.a.cty",
            title=f"OECD 政府の研究開発予算（GBARD）宇宙の探査と利用（{ttl}・国別・年次）", org="oecd", org_name="OECD",
            source_url="https://data-explorer.oecd.org/", unit=unit, granularity="年次", freq="a", dataset="gbard", measure=meas,
            region_level="cty", region_codes=CTY_GBARD, stat_name="Government budget allocations for R&D (GBARD)",
            table_id="DF_GBARD_NABS07", table_title="GBARD by socio-economic objective (NABS 2007): Exploration and exploitation of space",
            policy_tags=tags, first_period="1981", status="registered",
            accessor={"type": "oecd_sdmx", "dataflow": GBARD_DF, "startPeriod": "1970", "key": gbard_key,
                      "filter": {"MEASURE": "C", "SEO": "NABS03", "FUNDMODE": "_T", "UNIT_MEASURE": unit_code, "PRICE_BASE": "V"},
                      "flag_columns": OECD_FLAG_COLUMNS, "carry": ["CURRENCY"], "probe": "digest"},
            notes=note + " OBS_VALUE の全桁を保持。" + INTL_NOTE))
    # ①' OECD MSTI の「民生の GBARD に占める宇宙の割合」。金額（USD_PPP）は GBARD の表から取る＝ここでは割合だけ
    out.append(_s(
        series_id="oecd.msti.civil_space_share_civil_gbard.a.cty",
        title="OECD 主要科学技術指標（MSTI）民生の政府研究開発予算（GBARD）に占める宇宙の割合（国別・年次）", org="oecd", org_name="OECD",
        source_url="https://data-explorer.oecd.org/", unit="％（民生の GBARD 比）", granularity="年次", freq="a", dataset="msti",
        measure="civil_space_share_civil_gbard", region_level="cty", region_codes=CTY_GBARD,
        stat_name="Main Science and Technology Indicators (MSTI)", table_id="DF_MSTI",
        table_title="Civil GBARD for Space programmes as a percentage of civil GBARD", policy_tags=tags, first_period="1981", status="registered",
        accessor={"type": "oecd_sdmx", "dataflow": MSTI_DF, "startPeriod": "1970", "key": ".A.C_SPA...",
                  "filter": {"MEASURE": "C_SPA", "UNIT_MEASURE": "PT_GBARD_C"},
                  "flag_columns": OECD_FLAG_COLUMNS, "probe": "digest"},
        notes="分母は民生の GBARD（防衛を除く）＝GBARD 全体を分母にした Eurostat の割合 eurostat.gbard_eu.space_pc_gbard.a.cty とは一致しない。"
              "OBS_VALUE の全桁を保持。" + INTL_NOTE))
    # ② Eurostat の GBARD（gba_nabsfin07）の目的 NABS03：対 GDP 比・GBARD 全体に占める割合。金額は OECD の表から取る＝ここでは取らない
    eu_geo = sorted(EU27_GEO)
    for meas, unit_code, ttl, unit, note in (
            ("space_pc_gdp", "PC_GDP", "対GDP比", "％（対GDP比）", "Eurostat が公表した対 GDP 比（本サービスは GDP 比を計算しない）。"),
            ("space_pc_gbard", "PC_GBA", "GBARD 全体に占める割合", "％（GBARD 全体比）",
             "分母は GBARD 全体（防衛を含む）＝民生の GBARD を分母にした OECD の割合 oecd.msti.civil_space_share_civil_gbard.a.cty とは一致しない。")):
        out.append(_s(
            series_id=f"eurostat.gbard_eu.{meas}.a.cty",
            title=f"Eurostat 政府の研究開発予算（GBARD）宇宙の探査と利用 {ttl}（EU 加盟国・年次）",
            org="eurostat", org_name="欧州連合統計局（Eurostat）",
            source_url="https://ec.europa.eu/eurostat/databrowser/product/view/gba_nabsfin07",
            unit=unit, granularity="年次", freq="a", dataset="gbard_eu", measure=meas, region_level="cty",
            region_codes=tuple(sorted(EU27_GEO.values())), stat_name="Eurostat gba_nabsfin07", table_id="gba_nabsfin07",
            table_title="GBARD by socioeconomic objectives (NABS 2007): Exploration and exploitation of space",
            policy_tags=tags, first_period="2004", status="registered",
            accessor={"type": "eurostat_api", "dataset": "gba_nabsfin07", "params": {"nabs07": "NABS03", "unit": unit_code},
                      "geo": eu_geo, "probe": "updated"},
            citation_template=f"Eurostat（gba_nabsfin07・GBARD 宇宙の探査と利用 {ttl}・国別／" + "{period}）取得 {retrieved_at}",
            notes=note + " 小数 2 桁の表記のまま（末尾の 0 を落とさない）。" + INTL_NOTE))
    # ③ 米国 OMB の予算教書の歴史表（Historical Tables）。Excel は版ごとにファイル名と置き場所が変わる＝一覧のページから見つける
    omb_url = "https://www.whitehouse.gov/omb/information-resources/budget/historical-tables/"
    f252 = "252 Space flight, research, and supporting activities"
    for meas, table, row, header, ttl, first, note in (
            ("space_flight_outlays", "3.2", f252, "Function and Subfunction",
             "小機能 252 宇宙飛行・研究・支援活動の支出（Outlays）", "FY1962",
             "支出（その年度に実際に支払われた額）。予算権限は omb.us_budget.space_flight_budget_authority.fy.cty＝別の数字。"),
            ("space_flight_budget_authority", "5.1", f252, "Function and Subfunction",
             "小機能 252 宇宙飛行・研究・支援活動の予算権限（Budget authority）", "FY1976",
             "予算権限（その年度に新たに債務を負ってよい額）。支出は omb.us_budget.space_flight_outlays.fy.cty＝別の数字。"),
            ("nasa_budget_authority", "5.2", "National Aeronautics and Space Administration", "Department or other unit",
             "NASA（航空宇宙局）の予算権限（Budget authority・機関別）", "FY1976",
             "機関別の予算権限＝機能別の小機能 252（omb.us_budget.space_flight_budget_authority.fy.cty）とは切り口が違い、値は一致しない。")):
        out.append(_s(
            series_id=f"omb.us_budget.{meas}.fy.cty", title=f"米国 OMB 歴史表 {ttl}（米国の会計年度）",
            org="omb", org_name="米国行政管理予算局（OMB）", source_url=omb_url, unit="百万米ドル（名目）",
            granularity="年度（米国の会計年度）", freq="fy", dataset="us_budget", measure=meas, region_level="cty", region_codes=("USA",),
            stat_name="Budget of the United States Government, Historical Tables", table_id=f"Table {table}",
            table_title={"3.2": "Outlays by Function and Subfunction", "5.1": "Budget Authority by Function and Subfunction",
                         "5.2": "Budget Authority by Agency"}[table],
            policy_tags=(TAG_FISCAL, TAG_INNOV), first_period=first, status="registered",
            accessor={"type": "omb_hist_xlsx", "table": table, "row": row, "header": header},
            citation_template=f"米国行政管理予算局（OMB）Historical Tables Table {table}（{ttl}／" + "{period}）取得 {retrieved_at}",
            notes=note + " " + US_FY_NOTE + "実績の年度だけ収録（見込み〔estimate〕の年度と 1976 年の移行四半期〔TQ〕は収録しない）。region=USA。"))
    return out


# 発見層の別名（俗称・話し言葉）＝ notes に語を足すだけ（値・定義・表題は不変）。series 単位で刻む（dataset 単位だと細分の全部に付く）。
# 足すときは先に評価問（data/eval/find_quality.jsonl）を立てる。
DISCOVERY_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("imf.weo.gov_debt_gdp.a.cty",), "政府債務残高（対GDP比）の国際比較。"),
    (("oecd.earnings.avg_wage_usd_ppp_const.a.cty", "oecd.earnings.avg_wage_lcu_current.a.cty"), "平均賃金の国際比較。"),
    (("oecd.stan.value_added.total_activities.a.cty",), "業種別（経済活動別）付加価値の国際比較。"),
    (("imf.weo.gdp_nominal_usd.a.cty",), "ドル建て（米ドル表示）の名目GDP。"),
    (("imf.weo.gdp_real_growth.a.cty",), "経済成長率の国際比較。"),
    (("oecd.pdb.lp_growth_contrib_capital_deepening.a.cty",), "資本装備率（資本深化）の寄与。"),
    (("oecd.sdbs.value_added_basic_prices.bizecon_exfin-allsize.a.cty",), "従業者規模別の付加価値（規模区分は emp スラグ）。"),
    (("oecd.stan.employment.total_activities.a.cty",), "業種別（経済活動別）雇用の国際比較。"),
    (("eurostat.eu.unemployment_rate.m.cty",), "欧州（独仏伊西）の失業率。"),
    (("eurostat.eu.hicp_yoy.m.cty",), "欧州（独仏伊西）のインフレ率・消費者物価。"),
    (("oecd.gbard.space_lcu_current.a.cty", "oecd.gbard.space_usd_ppp_current.a.cty"), "各国の政府の宇宙予算（研究開発の分）の国際比較。"),
    (("omb.us_budget.space_flight_outlays.fy.cty", "omb.us_budget.space_flight_budget_authority.fy.cty"), "米国の連邦政府の宇宙予算。"),
)


def build() -> list[Series]:
    """登録する系列の一覧（定義の正）。"""
    S: list[Series] = []
    S += us_eu_monthly_series()   # 米 BLS・Eurostat（月次）
    S += intl_series()            # IMF・OECD・世界銀行（暦年）
    S += space_budget_series()    # 宇宙の予算：OECD GBARD・MSTI／Eurostat／米国 OMB（B56 段 3）
    return S


def main(path: Path = REGISTRY_PATH) -> list[Series]:
    series = [dataclasses.replace(x, license=license_for(x)) if not x.license else x for x in build()]
    alias_map = {sid: alias for sids, alias in DISCOVERY_ALIASES for sid in sids}
    used: set = set()
    out_series = []
    for x in series:
        a = alias_map.get(x.series_id)
        if a:
            used.add(x.series_id)
            x = dataclasses.replace(x, notes=(x.notes + ("" if not x.notes or x.notes.endswith("。") else "。") + a))
        out_series.append(x)
    unused = set(alias_map) - used
    if unused:
        raise SystemExit(f"DISCOVERY_ALIASES に存在しない series_id: {sorted(unused)}")
    # 検証（違反・重複があれば例外）と書き出しは共有ライブラリ（登録簿と共有の表を組で書く）
    Registry.write(path, out_series, command="python -m intlstats.ingest.seed_registry",
                   definition="intlstats/ingest/seed_registry.py")
    n_reg = sum(1 for s in out_series if s.status == "registered")
    print(f"レジストリ書き出し: {path} 系列 {len(out_series)}（取込対象 {n_reg}）")
    return out_series


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()  # --help・知らない引数は処理の前に使い方を出して止まる
    main()
