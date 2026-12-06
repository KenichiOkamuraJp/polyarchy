"""
抽出：原本から文字を取り出す（PDF＝頁ごとのブロック・EUR-Lex の HTML＝段落の通し番号と、その段落がある場所の見出し）。

改行の結合や文字の掃除はここではしない（素の抽出を返す）＝断片化の側（build.py）が 1 通りに決めて行う。
PDF の頁は 1 始まり（紙面に印刷された頁番号ではなく、PDF の何枚目か＝原本の URL の #page= と同じ数え方）。
"""
import re
from pathlib import Path


def pdf_pages(path: Path):
    """(頁, その頁の文字のブロックの列)。ブロック＝段落に近い単位（読み順）。画像のブロックは捨てる。"""
    import pymupdf
    with pymupdf.open(path) as doc:
        for i, page in enumerate(doc, 1):
            yield i, [b[4] for b in page.get_text("blocks") if b[6] == 0 and b[4].strip()]


# EUR-Lex の HTML の段落の class → その段落から先の場所の見出し（次の見出しまで続く）
_EURLEX_FIXED = {
    "Logo": "Cover", "Exposdesmotifstitre": "Explanatory Memorandum", "Institutionquiagit": "Preamble",
    "Fichefinanciretitre": "Legislative Financial and Digital Statement", "Formuledadoption": "Enacting terms",
}


def eurlex_paragraphs(path: Path):
    """(段落の通し番号, 文字, 場所の見出し)。見出し＝Explanatory Memorandum／Recital 60／Article 64／Annex IV など。

    場所は段落の class から決める（本文の語から推し量らない）。条の見出し（Titrearticle）と附属書の見出し（Annexetitre）は
    その段落の文字そのもの、前文の項（ManualConsidrant）は先頭の番号。
    """
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(path.read_bytes(), "html.parser")
    for t in soup(["script", "style"]):
        t.decompose()
    n, section = 0, "Cover"
    for el in soup.find_all(["p", "td", "li", "h1", "h2", "h3"]):
        if el.name == "td" and el.find(["p", "table"]):
            continue                      # 入れ子の td は中の p で拾う
        if el.name == "p" and el.find_parent("li"):
            continue
        txt = re.sub(r"\s+", " ", el.get_text(" ", strip=True))
        if not txt:
            continue
        n += 1
        cls = set(el.get("class") or [])
        fixed = next((v for k, v in _EURLEX_FIXED.items() if k in cls), None)
        if fixed and not (fixed == "Cover" and n > 1):
            section = fixed
        elif "Logo" in cls or (txt == "ANNEXES" and any(c.startswith("Typedudocument") for c in cls)):
            section = "Annexes"
        elif "Statut" in cls and n > 10:
            section = "Preamble"          # 説明覚書の後ろの「Proposal for a REGULATION …」から先
        elif "Titrearticle" in cls or "Annexetitre" in cls:
            section = txt
        elif "ManualConsidrant" in cls:
            m = re.match(r"\((\d+)\)", txt)
            section = f"Recital {m.group(1)}" if m else "Recitals"
        yield n, txt, section
