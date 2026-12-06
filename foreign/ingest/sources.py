"""
取得元の目録：発行した主体（Issuer）と文書（Document）。**文書は 1 本ずつ名前で登録する**（一覧のページを辿って
自動で増やさない＝何が入っているかを目録の 1 箇所で言えるように・利用条件を確かめた主体の文書だけが入るように）。

- 国は ISO3。EU・国際機関は国の欄に入れず、機関のコード（`EU` ほか）を別の欄（intl_org）に持つ（開発計画 §8-5）。
- 発行機関・発行日・文書種別・言語・分野タグは、ここに人が書いた値（原本の表紙・発行元のページで確かめたもの）。
  サーバは推定しない。分野タグは共通の 21 分類（polyarchy_common.taxonomy）のキー。
- 利用条件（license）は主体ごと＝根拠は foreign/docs/再配布条件.md（原文を確かめた日つき）。表に無い主体の文書は登録できない。
- 版＝発行した主体のサイトの正本の言語（独語の戦略は独語のまま・非公式の翻訳は入れない＝開発計画 §8-7）。

文書を足すとき＝①主体の利用条件を原文で確かめて 再配布条件.md と ISSUERS に足す ②DOCUMENTS に 1 行 ③評価問
（foreign/eval/anchor_questions.json）と帰属のラベル（attribution_labels.json）を足す ④取込→ゲート。
"""
from dataclasses import dataclass

from polyarchy_common.taxonomy import TAGS

REQUEST_INTERVAL = 1.5   # 秒。同じホストへの要求の間隔（1 秒以上あける）。名乗りは curl のまま（ブラウザを装わない）

DOC_KINDS = ("戦略", "政策枠組み", "行政命令", "法案", "白書", "政策文書")


@dataclass(frozen=True)
class Issuer:
    code: str            # 発行機関のコード（絞り込みの orgs・ヒットの org）
    name: str            # 発行機関の名前（原語の正式名だけ。略称や上位の組織を並べない＝断片の見出しに入り、全断片に同じ語が付く）
    country: str         # ISO3（EU・国際機関は空）
    intl_org: str        # EU・国際機関のコード（国は空）
    license: str         # ◎＝出典を示せば再配布・商用可／○＝可だが条件あり／△＝要確認
    license_terms: str   # 条件の 1 行（返り値に付く）
    terms_url: str       # 利用条件の原文


@dataclass(frozen=True)
class Document:
    doc_id: str
    issuer: str          # ISSUERS のコード
    title: str           # 原語の題名
    date: str            # 発行日 YYYY-MM-DD（原本・発行元のページの日付）
    doc_kind: str        # DOC_KINDS
    lang: str            # ISO 639-1
    source_url: str      # 原本の URL（発行した主体のサイト）
    file: str            # 原本のファイル名（data/raw/<doc_id>/ の下）
    fmt: str             # pdf | eurlex_html
    tags: tuple[str, ...]  # 分野タグのキー（polyarchy_common.taxonomy.TAGS）
    note: str = ""       # 発行の経緯など（一覧に出す・検索の対象ではない）


ISSUERS: tuple[Issuer, ...] = (
    Issuer("us_eop", "Executive Office of the President", "USA", "", "◎",
           "米連邦政府の著作物（著作権の保護なし）。出典を示す。", "https://www.whitehouse.gov/copyright/"),
    Issuer("us_whitehouse", "The White House", "USA", "", "◎",
           "米連邦政府の著作物（著作権の保護なし）。出典を示す。", "https://www.whitehouse.gov/copyright/"),
    Issuer("gb_uksa", "UK Space Agency", "GBR", "", "◎",
           "Open Government Licence v3.0（出典の表示で商用を含め利用可。文書の中の第三者の著作物〔写真など〕は対象外）。",
           "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"),
    Issuer("eu_commission", "European Commission", "", "EU", "◎",
           "EUR-Lex の法的文書は商用を含め再利用可（Decision 2011/833/EU）。出典を示す。",
           "https://eur-lex.europa.eu/content/legal-notice/legal-notice.html"),
    Issuer("de_bundesregierung", "Bundesregierung", "DEU", "", "◎",
           "連邦議会の印刷物＝公的著作物（§5 UrhG・著作権の保護なし）。改変しない（§62）・出典を示す（§63）。",
           "https://www.bundestag.de/services/impressum"),
    Issuer("in_isro", "Indian Space Research Organisation", "IND", "", "○",
           "特別の許可なく複製可。正確に複製する・出典を目立つように示す・誤解を招く文脈や中傷に使わない。",
           "https://www.isro.gov.in/Website_Policy.html"),
)
BY_ISSUER = {i.code: i for i in ISSUERS}

_SPACE = ("innovation", "industry", "security")

DOCUMENTS: tuple[Document, ...] = (
    Document("us_eo14369", "us_eop", "Executive Order 14369: Ensuring American Space Superiority", "2025-12-23",
             "行政命令", "en", "https://www.govinfo.gov/content/pkg/FR-2025-12-23/pdf/2025-23845.pdf",
             "2025-23845.pdf", "pdf", _SPACE, "2025-12-18 署名・発行日は Federal Register の掲載日"),
    Document("us_eo14335", "us_eop", "Executive Order 14335: Enabling Competition in the Commercial Space Industry",
             "2025-08-19", "行政命令", "en", "https://www.govinfo.gov/content/pkg/FR-2025-08-19/pdf/2025-15822.pdf",
             "2025-15822.pdf", "pdf", ("innovation", "industry", "admin_reform"),
             "2025-08-13 署名・発行日は Federal Register の掲載日"),
    Document("us_spf2021", "us_whitehouse", "United States Space Priorities Framework", "2021-12-01",
             "政策枠組み", "en",
             "https://bidenwhitehouse.archives.gov/wp-content/uploads/2021/12/United-States-Space-Priorities-Framework-_-December-1-2021.pdf",
             "United-States-Space-Priorities-Framework-_-December-1-2021.pdf", "pdf", _SPACE),
    Document("gb_nss", "gb_uksa", "National Space Strategy", "2021-09-27", "戦略", "en",
             "https://assets.publishing.service.gov.uk/media/6196205ce90e07043d677cca/national-space-strategy.pdf",
             "national-space-strategy.pdf", "pdf", _SPACE,
             "英国政府の戦略（GOV.UK の主たる発行機関＝UK Space Agency。ほかに科学・イノベーション・技術省、国防省）"),
    Document("gb_nss_annex", "gb_uksa", "National Space Strategy: technical annex", "2021-09-27", "戦略", "en",
             "https://assets.publishing.service.gov.uk/media/61516e4bd3bf7f718ea064cf/national-space-strategy-technical-annex.pdf",
             "national-space-strategy-technical-annex.pdf", "pdf", ("innovation", "industry"),
             "National Space Strategy の技術附属書"),
    Document("eu_com2025_335", "eu_commission",
             "Proposal for a Regulation on the safety, resilience and sustainability of space activities in the Union "
             "(EU Space Act) COM(2025) 335 final", "2025-06-25", "法案", "en",
             "https://eur-lex.europa.eu/legal-content/EN/TXT/HTML/?uri=CELEX:52025PC0335",
             "celex_52025PC0335_en.html", "eurlex_html", _SPACE, "欧州委員会の提案（CELEX 52025PC0335）"),
    Document("de_bt_20_8550", "de_bundesregierung",
             "Raumfahrtstrategie der Bundesregierung (Deutscher Bundestag Drucksache 20/8550)", "2023-09-28",
             "戦略", "de", "https://dserver.bundestag.de/btd/20/085/2008550.pdf", "2008550.pdf", "pdf", _SPACE,
             "2023-09-27 閣議決定・連邦議会の印刷物（連邦政府による報告）として 2023-09-28 に発行"),
    Document("in_isp2023", "in_isro", "Indian Space Policy - 2023", "2023-04-20", "政策文書", "en",
             "https://www.isro.gov.in/media_isro/pdf/IndianSpacePolicy2023.pdf", "IndianSpacePolicy2023.pdf", "pdf",
             ("innovation", "industry"), "インド政府の宇宙政策（宇宙庁〔Department of Space〕・ISRO のサイトで公表）"),
)
BY_DOC = {d.doc_id: d for d in DOCUMENTS}


def check() -> list[str]:
    """目録の整合（取込の最初と test で見る）。違反の一覧を返す（空＝適合）。"""
    errs = []
    if len(BY_ISSUER) != len(ISSUERS) or len(BY_DOC) != len(DOCUMENTS):
        errs.append("コードの重複")
    for i in ISSUERS:
        if bool(i.country) == bool(i.intl_org):
            errs.append(f"{i.code}: 国（ISO3）か国際機関のコードのどちらか一方だけを持つ")
        if i.country and not (len(i.country) == 3 and i.country.isupper()):
            errs.append(f"{i.code}: 国は ISO3")
        if i.country == "JPN":
            errs.append(f"{i.code}: 日本の主体の文書は入れない（政策主張DB・審議会議事録DB）")
        if i.license not in ("◎", "○", "△") or not i.license_terms or not i.terms_url:
            errs.append(f"{i.code}: 利用条件の欄")
    for d in DOCUMENTS:
        if d.issuer not in BY_ISSUER:
            errs.append(f"{d.doc_id}: 利用条件を確かめていない主体 {d.issuer}")
        if d.doc_kind not in DOC_KINDS:
            errs.append(f"{d.doc_id}: 文書種別 {d.doc_kind}")
        if d.fmt not in ("pdf", "eurlex_html"):
            errs.append(f"{d.doc_id}: 形 {d.fmt}")
        if not d.tags or any(t not in TAGS for t in d.tags):
            errs.append(f"{d.doc_id}: 分野タグ {d.tags}")
        if not (len(d.date) == 10 and d.date[4] == d.date[7] == "-"):
            errs.append(f"{d.doc_id}: 発行日 {d.date}")
        if not (len(d.lang) == 2 and d.lang.islower()):
            errs.append(f"{d.doc_id}: 言語は ISO 639-1")
        if not d.source_url.startswith("https://"):
            errs.append(f"{d.doc_id}: 原本の URL")
    return errs
