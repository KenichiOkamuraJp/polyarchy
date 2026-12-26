"""
文字の対応表（ToUnicode）が欠けた PDF に、確かめ済みの対応表を差し込んで読む（B65・2026-12-26）。

画面では読めるのに抽出すると化ける PDF がある（フォントに対応表が付いておらず、字形の番号がそのまま文字として出る）。
`font_maps/<文書>.json` は「フォント名・字形の番号 → 字」の表。推定ではなく、字形の一致で確かめたものだけを置く（作り方は表の method）。

- **表の sha256 と一致する PDF にだけ効く**。ほかの PDF は従来と同じ読み方のまま。発行元がファイルを差し替えれば効かなくなり、
  表紙の日付の照合（collect）が止める＝古い表を別の版に当てない。
- 差し込むのは読むときだけ（表紙の照合＝collect・取込のリーダ＝ingest.pdf_reader）。保存してある PDF（原本）は書き換えない。
- ★読めない字形を U+FFFD に割り当てない：MuPDF はそれを無視して字形の番号を文字として返す＝黙って別の字になる。
  表に無い字形が 1 つでもあれば止める（fail-closed）。
"""
import hashlib
import json
from functools import lru_cache
from pathlib import Path

MAP_DIR = Path(__file__).parent / "font_maps"


@lru_cache(maxsize=None)
def _tables(map_dir: Path) -> dict[str, dict]:
    """sha256 → 表。"""
    rows = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(map_dir.glob("*.json"))]
    return {r["sha256"]: r for r in rows}


def _cmap(chars: dict[int, str]) -> bytes:
    """字形の番号 → 字 の ToUnicode CMap（1 ブロック 100 件まで＝仕様の上限）。"""
    out = ["/CIDInit /ProcSet findresource begin 12 dict begin begincmap /CMapName /R def /CMapType 2 def",
           "1 begincodespacerange <0000> <FFFF> endcodespacerange"]
    items = sorted(chars.items())
    for i in range(0, len(items), 100):
        block = items[i:i + 100]
        out.append(f"{len(block)} beginbfchar")
        out += [f"<{g:04X}> <{c.encode('utf-16-be').hex().upper()}>" for g, c in block]
        out.append("endbfchar")
    return "\n".join([*out, "endcmap end end"]).encode("ascii")


def mapped_pdf(pdf_path: Path, map_dir: Path = MAP_DIR) -> bytes | None:
    """対応表を差し込んだ PDF の中身。表の無い PDF は None（＝そのまま読む）。表と合わなければ例外。"""
    table = _tables(map_dir).get(hashlib.sha256(Path(pdf_path).read_bytes()).hexdigest())
    if table is None:
        return None
    import pymupdf
    fonts = {name: {int(g): c for g, c in m.items()} for name, m in table["fonts"].items()}
    with pymupdf.open(pdf_path) as doc:
        xrefs: dict[str, set[int]] = {}
        for page in doc:
            for f in page.get_fonts():
                xrefs.setdefault(doc.xref_get_key(f[0], "BaseFont")[1].lstrip("/"), set()).add(f[0])
        if missing := sorted(set(fonts) - set(xrefs)):
            raise ValueError(f"対応表のフォントが PDF に無い: {Path(pdf_path).name} {missing}")
        for name, chars in fonts.items():
            stream = doc.get_new_xref()
            doc.update_object(stream, "<<>>")
            doc.update_stream(stream, _cmap(chars))
            for xref in xrefs[name]:
                doc.xref_set_key(xref, "ToUnicode", f"{stream} 0 R")
        data = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_NONE)
    with pymupdf.open("pdf", data) as doc:   # 字の決まらない字形が残っていれば止める
        left = {(s["font"], g) for page in doc for s in page.get_texttrace() for u, g, *_ in s["chars"] if u == 0xFFFD}
    if left:
        raise ValueError(f"対応表に無い字形がある: {Path(pdf_path).name} {sorted(left)[:10]}")
    return data


def open_pdf(pdf_path: Path):
    """PDF を開く（表があれば差し込んだもの）。"""
    import pymupdf
    data = mapped_pdf(pdf_path)
    return pymupdf.open(pdf_path) if data is None else pymupdf.open("pdf", data)
