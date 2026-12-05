"""
dataset ごとの「分析の定石」（式・系列 ID・定義＝値は含まない）。目録（list_datasets）に `analysis_notes` として載せて利用側の LLM に届ける。

- 国内の統計に触れるときは「統計参照DB の …」と、どのサービスの系列かを添える（このサービスで引けない ID を、引けるかのように案内しない）。
- 系列の `notes` に書くと全系列が検索に当たる共通の説明は、ここに置く（発見層の並びを壊さない）。
"""
from __future__ import annotations

# 第 7 弾 段 B-3（2026-08-22）：OECD SDBS 構造的企業統計。要件源＝利用側プロジェクト D-2／D-6。
SDBS_ANALYSIS_NOTES = {
    "size_axis": ("規模区分は**従業者数**（1〜9／10〜19／20〜49／50〜249／250 人以上）。法人企業統計（統計参照DB の mof.hojin）の資本金区分とは別軸で換算できない。"
                  "日本の値の原典は経済センサス（2011/2016/2021 のみ）＝法人企業統計の母集団法人数（統計参照DB の系列 mof.hojin.population_count）とも定義が違う（個人事業所を含む）。"),
    "activity_scope": ("活動の集計範囲は国で違う：_T（全活動）を出すのは 9 か国のみ（日米英加 等・独仏伊韓豪は無い）。国際比較の既定は bizecon_exfin（企業部門 B–N・金融保険業を除く・43 か国＝日米独仏英伊を含む）。"
                       "製造業（mfg）は 44 か国で揃う。**B–N は農林水産（A）・教育（P）・医療福祉（Q）・その他サービス（R・S）を含まない**＝日本の零細化を牽引した業種が対象外"
                       "（法人企業統計の母集団の最大 2 割が落ちる・2026-08-22 利用側の検算）。企業数の国際比較を全産業の話として読まない。"),
    "value_added": ("付加価値は欧州＝value_added_factor_cost（要素費用表示・Eurostat SBS 由来）、日本・米国・英国・豪州等＝value_added_basic_prices（基本価格表示）で**定義が違う**＝"
                    "同じ列に並べない。単位は自国通貨（百万）＝国際比較は為替か PPP（imf.weo・wb.wdi）を利用側で当てる（本サービスは換算しない）。"),
    "enterprises_per_gdp": ("「社／兆円 GDP」の国際参照点＝enterprises.bizecon_exfin-allsize ÷ 名目 GDP（自国通貨・wb.wdi.gdp_lcu 等）。"
                            "日本は経済センサス年（2016・2021）しか無い＝他国も同じ年で揃える。"),
}

# 段 D-(1)（2026-08-23）：OECD STAN 業種別。要件源＝利用側プロジェクト D-4。
STAN_ANALYSIS_NOTES = {
    "mapping": ("業種分類の対応（ISIC Rev.4 ↔ JSNA 付表 2）は**日本の値の一致で検証済**（OECD の日本の原典は JSNA）：セクション A〜Q・O・P・_T と製造業の "
                "C10T12/C19/C20_21/C23/C24/C25/C27/C28/C29_30 は JSNA と全年一致＝slug は統計参照DB の cao.sna_activity と同じ語。D＋E＝電気・ガス・水道・廃棄物処理、M＋N＝専門・科学技術、業務支援、"
                "C26＝電子部品・デバイス＋情報・通信機器、RTU＝その他のサービス。C13T15・C16T18・C22_23・C31T33 は日本では OECD 推計（status=E）で JSNA と一致しない。"),
    "estimates": ("STAN は各国の国民経済計算に OECD が SUT・SBS 等で推計を足して埋めた表。値の status が『E=推計値』のセルは原典ではなく OECD の推計＝国際比較の脚注に要る。"
                  "accessor.EST_METHOD に推計法（SUT／SBS 等）。"),
    "units": "付加価値・雇用者報酬は自国通貨（百万）＝国際比較は PPP か為替（imf.weo・wb.wdi）を利用側で当てる（本サービスは換算しない）。雇用は千人（persons・FTE や時間ではない）。",
    "coverage": "SNA ベース＝個人企業・政府・非営利を含む全経済（法人企業統計とは母集団が違う）。日本側の同じ定義は統計参照DB の cao.sna_activity（暦年）。",
    "per_worker": "一人当たり付加価値＝value_added ÷ employment（同じ国・同じ活動・同じ年）。国際比較は PPP 換算後に。",
}
