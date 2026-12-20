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
    "activity_scope": ("活動の集計範囲は国で違う：_T（全活動）を出す国は少なく、指標でも違う（企業数は日米英など 8 か国・独仏伊加は無い＝2026-12-20 の版）。国際比較の既定は bizecon_exfin（企業部門 B–N・金融保険業を除く・43 か国＝日米独仏英伊を含む）。"
                       "製造業（mfg）は 44 か国で揃う。**B–N は農林水産（A）・教育（P）・医療福祉（Q）・その他サービス（R・S）を含まない**＝日本の零細化を牽引した業種が対象外"
                       "（法人企業統計の母集団の最大 2 割が落ちる・2026-08-22 利用側の検算）。企業数の国際比較を全産業の話として読まない。"),
    "value_added": ("付加価値は欧州＝value_added_factor_cost（要素費用表示・Eurostat SBS 由来）、日本・米国・英国・豪州等＝value_added_basic_prices（基本価格表示）で**定義が違う**＝"
                    "同じ列に並べない。単位は自国通貨（百万）＝国際比較は為替か PPP（imf.weo・wb.wdi）を利用側で当てる（本サービスは換算しない）。"),
    "enterprises_per_gdp": ("「社／兆円 GDP」の国際参照点＝enterprises.bizecon_exfin-allsize ÷ 名目 GDP（自国通貨・wb.wdi.gdp_lcu 等）。"
                            "日本は経済センサス年（2016・2021）しか無い＝他国も同じ年で揃える。"),
    "suppressed": ("OECD が秘匿の印（Q＝Missing value; suppressed）を付けた国・年は収録していない＝not_published。原典の値の欄には 0 が入っているが、"
                   "0 社・0 人という意味ではない。イスラエルの全産業計の規模別（従業者数・付加価値）は全部の年が秘匿、アイルランドの製造業の規模別は 2018 年が秘匿。"),
    "revisions": ("OECD はこの表を国ごとに作り直すことがあり、収録は最新の版だけ。2026-12-20 に取り込んだ版で、**カナダ**の企業数は水準が前の版より大きく変わり"
                  "（規模計は同じ年で、事業部門計が約 1.4〜1.8 倍・製造業が約 1.2〜1.4 倍。増えたのは主に 1〜9 人の区分で、10〜49 人の区分は減った）、2009 年以前と全産業計が無くなった（系列により 2012 年・2018 年も）＝数え方の範囲が変わったと見られる（OECD の説明は確認できていない）。"
                  "前の版から控えた数字とはつなげない。**ニュージーランド**の従業者数は無くなり、事業部門計の企業数は保留（取得元が全年を 0 社と載せている）。"),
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

# B56 段 3（2026-12-06）：宇宙の予算（開発計画 §5.2＝定義の違い）。3 つの取得元の数字は範囲が違う＝混ぜない。
GBARD_ANALYSIS_NOTES = {
    "definition": ("GBARD（Government budget allocations for R&D）＝政府の**研究開発の予算**を目的別（NABS 2007）に分けたもの。ここに収録するのは目的"
                   "「宇宙の探査と利用」（NABS03）だけ＝宇宙に関する予算の全部ではない（研究開発でない事業費は入らない。防衛目的の研究開発は目的「防衛」の側に入る）。"),
    "do_not_mix": ("日本の宇宙関係予算（統計参照DB の系列 cao.spacebud＝内閣府の集計）や米国の予算の数字（us_budget＝OMB の機能別・機関別）とは集計の範囲が違う＝"
                   "並べて差や比を取らない。国どうしを比べるなら、この dataset の中（同じ定義）で比べる。"),
    "units": ("space_lcu_current は国ごとの自国通貨（百万）＝値ごとの通貨コードは出典の accessor.CURRENCY。国をまたいで比べるなら space_usd_ppp_current"
              "（OECD が公表した PPP 換算）。どちらも当年価格＝時系列の伸びは物価の分を含む。本サービスは通貨の換算をしない。"),
    "flags": ("値の status に OECD の印が付く（D=定義が異なる・B=系列断層・E=推計値・P=暫定値・K=他区分に含む・S2=内訳が未改定で改定後の合計と合わない）。"
              "日本は全年に D。何がどう違うかは OECD のメタデータに書かれている（本サービスは印だけを返す）。暫定値は確定で変わり得る。"),
    "coverage": ("国によって年の範囲が違う（始まりも終わりも国ごと・途中で止まった国がある）＝国ごとの範囲は値を引いて確かめる。中国・インドは OECD の表に無い＝"
                 "収録なし（近い国・別の取得元の数字で埋めない）。OECD 計・EU27 の集計と台湾は収録していない。欧州宇宙機関（ESA）の予算・インド宇宙省の予算は、"
                 "取得元の利用条件のため収録していない。"),
    "shares": "割合は別の表にある＝msti（民生の GBARD に占める割合）・gbard_eu（GBARD 全体に占める割合と対 GDP 比・EU 加盟国）。分母が違う。",
}
MSTI_ANALYSIS_NOTES = {
    "definition": ("OECD の主要科学技術指標（MSTI）の「民生の宇宙計画の GBARD」が、民生の GBARD（政府の研究開発の予算から防衛を除いたもの）に占める割合。"
                   "Eurostat の割合（gbard_eu の space_pc_gbard＝分母は GBARD 全体）とは分母が違い、一致しない。"),
    "vintage": ("MSTI の表と GBARD の表（dataset gbard）は改定の時期が違う＝直近の年を中心に、この割合のもとになった金額が gbard の金額と食い違う国・年がある"
                "（2026-12-06 に両方の表を突き合わせて確かめた）。この割合と gbard の金額を掛け合わせて総額を逆算しない。"),
    "flags": "値の status に OECD の印（D=定義が異なる・B=系列断層・E=推計値・P=暫定値）。日本は全年に D。",
    "coverage": "国と年の範囲は gbard とほぼ同じだが、国ごとに 1〜数年ずれる。OECD 計・EU27 の集計と台湾は収録していない。中国・インドは表に無い。",
}
GBARD_EU_ANALYSIS_NOTES = {
    "definition": ("Eurostat の GBARD（目的別・NABS 2007）の目的「宇宙の探査と利用」について、Eurostat が公表した 2 つの割合＝対 GDP 比（space_pc_gdp）と、"
                   "GBARD 全体に占める割合（space_pc_gbard）。本サービスは割合を計算しない（公表された値をそのまま返す）。"),
    "coverage": ("EU 加盟 27 か国だけ。原典には日本・米国・英国・韓国などの値もあるが、Eurostat の利用条件（EU・EFTA・加盟候補国以外の国のデータは商用の再利用が"
                 "できない）のため収録していない。EU27・ユーロ圏の集計も収録していない。"),
    "amounts": "金額（百万ユーロ・自国通貨）は収録していない＝金額は gbard（OECD の表）。OECD の割合（msti）は分母が民生の GBARD＝ここの割合とは一致しない。",
    "flags": "値の status に Eurostat の印（p=暫定値・e=推計値・d=定義が異なる・b=系列断層）。",
}
US_BUDGET_ANALYSIS_NOTES = {
    "definition": ("米国 行政管理予算局（OMB）の予算教書の歴史表（Historical Tables）。小機能 252「Space flight, research, and supporting activities」は"
                   "連邦予算の機能別の分類、NASA は機関別の分類＝切り口が違い、値は一致しない。"),
    "outlays_vs_authority": ("支出（Outlays）＝その年度に実際に支払われた額。予算権限（Budget authority）＝その年度に新たに債務を負ってよい額。"
                             "同じ年度でも値が違い、年によっては大きく離れる＝どちらの数字かを必ず添える。"),
    "fiscal_year": ("期は米国の会計年度（FY）。1977 年度からは前年 10 月〜当年 9 月（FY2024＝2023 年 10 月〜2024 年 9 月）、1976 年度までは前年 7 月〜当年 6 月。"
                    "1976 年 7〜9 月の移行四半期（TQ）と、見込み（estimate）の年度は収録していない＝実績だけ。"),
    "do_not_mix": ("名目の百万米ドル（物価の調整なし）。OECD の GBARD（dataset gbard＝研究開発の予算だけ）や、日本の宇宙関係予算"
                   "（統計参照DB の系列 cao.spacebud）とは範囲が違う＝並べて差や比を取らない。"),
    "edition": "予算教書の版ごとに過去の年度の値が改められることがある＝値の vintage に版（例 FY 2027 Budget）を残す。",
}

# dataset → 分析の定石（登録簿が目録に載せる・`test_core` が国内の系列への言及を見る）
ANALYSIS_NOTES = {
    "sdbs": SDBS_ANALYSIS_NOTES, "stan": STAN_ANALYSIS_NOTES,
    "gbard": GBARD_ANALYSIS_NOTES, "msti": MSTI_ANALYSIS_NOTES, "gbard_eu": GBARD_EU_ANALYSIS_NOTES, "us_budget": US_BUDGET_ANALYSIS_NOTES,
}
