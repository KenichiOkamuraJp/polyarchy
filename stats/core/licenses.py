"""
再配布・商用利用条件の表（docs/再配布条件.md・原文確認 2026-08-18）。core の関心事＝値を返すときに license として付く。

- grade：◎＝出典明示で商用可／○＝可だが条件あり／△＝商用は要相談（Series.license の契約は core.registry）。
- 系列への割当は **取得経路** で決める（org より accessor.type が優先：総務省・財務省でも e-Stat 経由なら e-Stat 規約）。
"""
from __future__ import annotations

from stats.core.registry import Series

PDL = {"grade": "◎", "terms": "公共データ利用規約（第1.0版・PDL1.0）", "url": "https://www.digital.go.jp/resources/open_data/public_data_license_v1.0",
       "note": "商用可・CC BY 4.0 互換。出典明示。数値データは著作権の対象外。編集・加工した場合はその旨を記載"}
LICENSES = {
    "estat": {"grade": "◎", "terms": "e-Stat 利用規約＋API 利用規約", "url": "https://www.e-stat.go.jp/terms-of-use",
              "note": "商用可・CC BY 4.0 互換。出典「政府統計の総合窓口(e-Stat)」。API 利用サービス公開時はクレジット文（サービスの内容は国によって保証されたものではありません）を表示。appId は譲渡禁止"},
    "cao": {**PDL, "url": "https://www.cao.go.jp/notice/rule.html"},
    "mof": {**PDL, "url": "https://www.mof.go.jp/about_mof/notice/index.html"},
    "soumu": {**PDL, "url": "https://www.soumu.go.jp/menu_kyotsuu/policy/tyosaku.html"},
    "boj": {"grade": "△", "terms": "日本銀行ウェブサイト 著作権・免責事項", "url": "https://www.boj.or.jp/about/copyright.htm",
            "note": "転載・複製は出所明記で可。商用目的の転載・複製は事前に情報サービス局へ相談。無断改変不可"},
    "ipss": {"grade": "◎", "terms": "社人研 サイトのご利用にあたって（著作権・リンク許可）＝公共データ利用規約（第1.0版・PDL1.0）準拠", "url": "https://www.ipss.go.jp/site-ad/",
             "note": "「権利表記の記載がない限り『公共データ利用規約（第1.0版）』（PDL1.0）に準拠した利用条件の下で、利用することができます」＝CC BY 4.0 互換・商用可。出典例「出典：『日本の将来推計人口（令和5年推計）』（国立社会保障・人口問題研究所）（URL）」。編集・加工した場合はその旨を別記"},
    "meti": {**PDL, "url": "https://www.meti.go.jp/main/rules.html",
             "note": "経済産業省 ウェブサイト利用規約＝PDL1.0 準拠・商用可・出典明示。中小企業庁（chusho.meti.go.jp）は同ドメイン配下＝同規約の適用と判断（2026-08-22・庁の規約ページは bot 拒否で原文未確認＝要確認）。白書の表の数値は著作権の対象外・原資料は厚生労働省「雇用保険事業年報」"},
    "keidanren": {"grade": "△", "terms": "経団連 著作権について", "url": "https://www.keidanren.or.jp/about.html",
                  "note": "著作権法の範囲内で引用・転載。商用目的は事前相談。→ stats は値を保持しない（status=guide＝発見層で原典の読み方だけ案内・値は利用側が PDF を読む）"},
}


def license_for(s: Series) -> dict:
    """系列の license（取得経路で決める：e-Stat 経由＝e-Stat 規約／経団連 PDF＝経団連／それ以外＝調査主体）。未知の org は {}。"""
    t = s.accessor.get("type", "")
    if t in ("estat", "estat_file", "maikin_csv", "estat_catalog_xlsx"):  # ファイル提供（file-download・カタログ経由）も e-Stat 規約
        return LICENSES["estat"]
    if t == "pdf_table":
        return LICENSES["keidanren"]
    return LICENSES.get(s.org, {})
