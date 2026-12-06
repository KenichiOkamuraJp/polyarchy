"""
米国 行政管理予算局（OMB）の予算教書の歴史表（Historical Tables）からの取込（2026-12-06・B56 段 3）。

- 取得元＝一覧のページ https://www.whitehouse.gov/omb/information-resources/budget/historical-tables/ に並ぶ Excel。
  **ファイル名と置き場所は版ごとに変わる**（例 `wp-content/uploads/2026/04/hist03z2_fy2027.xlsx`）＝URL を固定しない。
  一覧のページから、表の番号（Table 3.2 → `hist03z2_fy<版の年度>.xlsx`）に合うリンクを探す。**1 つに決まらなければエラー**
  （無い・複数の版が並ぶ＝どれを採るかを推測しない）。
- 表の読み方＝シートは 1 枚。A 列が行の名前、見出しの行（A 列が `header` の語）の各列が年度。
  **行の名前・見出しの語が 1 つに決まらなければエラー**（表の作りが変わったら止まる）。
- 採る列＝見出しが 4 桁の年度だけ（実績）。`2026 estimate` のような見込みの列と、1976 年の移行四半期 `TQ` は採らない
  （2026-12-05 の決定）。知らない形の見出しはエラー（黙って飛ばさない）。
- 値＝Excel の中の数値は `24070.0` の形で入っている（表の書式は桁区切り・小数なし＝表示は `24,070`）＝**整数の文字列**にして保存する。
  整数でない数が来たらエラー（丸めない）。数でないセル（`N/A`・`..........`・`*`）は値を作らない。
- 期は米国の会計年度＝`FY2024`（1977 年度から前年 10 月〜当年 9 月・1976 年度までは前年 7 月〜当年 6 月＝系列の notes）。地域は USA。
- 版（例 `FY 2027 Budget`）を値の vintage に残す（版ごとに過去の年度の値が改められることがある）。
- 読むのは標準ライブラリだけ（xlsx は zip の中の XML）＝表計算のライブラリに頼らない。
- accessor: {"type": "omb_hist_xlsx", "table": "3.2", "row": "252 Space flight, research, and supporting activities",
             "header": "Function and Subfunction"}

実行（リポジトリ root）：
    python -m intlstats.ingest.omb --all
"""
from __future__ import annotations

import html
import io
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Optional

from polyarchy_common.logsetup import configure_quiet_logging, get_logger

from intlstats.core.registry import Series
from intlstats.core.values import ValueRecord
from intlstats.ingest._base import SourceError, cache_path, cache_rel, finish, http_get, is_numeric, run_cli, today

configure_quiet_logging()
log = get_logger("polyarchy.intlstats.ingest.omb")
INDEX_URL = "https://www.whitehouse.gov/omb/information-resources/budget/historical-tables/"
TYPES = ("omb_hist_xlsx",)
REGION = "USA"
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
_YEAR = re.compile(r"^(\d{4})$")
_SKIP_HEADER = re.compile(r"^(?:TQ|\d{4} estimate)$")       # 採らない列＝移行四半期・見込み
_NO_VALUE = re.compile(r"^(?:N/A|\.{2,}|\*|-+)?$")          # 値を作らないセル（該当なし・ゼロに近い額の印・空）
_INDEX_MEMO: dict = {}   # 1 回の実行の中で、一覧のページを 1 回だけ取る


class OmbError(SourceError):
    pass


def file_stem(table: str) -> str:
    """表の番号 → ファイル名の頭（"3.2" → "hist03z2"）。"""
    m = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", table or "")
    if not m:
        raise OmbError(f"表の番号の形が違う {table!r}（例 3.2）")
    return f"hist{int(m.group(1)):02d}z{int(m.group(2))}"


def find_file(index_html: str, table: str) -> tuple[str, str]:
    """一覧のページの HTML から、その表の Excel の URL と版（"FY 2027 Budget"）を探す。1 つに決まらなければエラー。"""
    stem = file_stem(table)
    urls = sorted({html.unescape(u) for u in re.findall(r'href="([^"]+/' + stem + r'_fy\d{4}\.xlsx)"', index_html)})
    if len(urls) != 1:
        raise OmbError(f"Table {table} の Excel が一覧のページで 1 つに決まらない（{len(urls)} 件 {urls[:3]}）")
    fy = re.search(r"_fy(\d{4})\.xlsx$", urls[0]).group(1)
    return urls[0], f"FY {fy} Budget"


def index_html() -> str:
    if "html" not in _INDEX_MEMO:
        body, _ = http_get(INDEX_URL, timeout=120)
        _INDEX_MEMO["html"] = body.decode("utf-8", errors="replace")
    return _INDEX_MEMO["html"]


def _col_letters(ref: str) -> str:
    return re.match(r"[A-Z]+", ref).group(0)


def read_sheet(data: bytes) -> tuple[str, dict[int, dict[str, str]]]:
    """xlsx（zip の中の XML）→ (シート名, {行番号: {列の文字: セルの文字列}})。シートが 1 枚でなければエラー。
    数値のセルは XML に書かれた文字列のまま返す（数として読まない）。"""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        sheets = wb.findall("m:sheets/m:sheet", _NS)
        if len(sheets) != 1:
            raise OmbError(f"シートが 1 枚ではない（{[s.get('name') for s in sheets]}）")
        rid = sheets[0].get(f"{{{_NS['r']}}}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next((r.get("Target") for r in rels.findall("p:Relationship", _NS) if r.get("Id") == rid), None)
        if not target:
            raise OmbError("シートの XML の場所が分からない")
        shared: list[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        sheet = ET.fromstring(z.read("xl/" + target.lstrip("/").removeprefix("xl/")))
    rows: dict[int, dict[str, str]] = {}
    for row in sheet.findall("m:sheetData/m:row", _NS):
        cells: dict[str, str] = {}
        for c in row.findall("m:c", _NS):
            t, v = c.get("t", "n"), c.find("m:v", _NS)
            if t == "s" and v is not None:
                text = shared[int(v.text)]
            elif t == "inlineStr":
                text = "".join(x.text or "" for x in c.iter(f"{{{_NS['m']}}}t"))
            else:
                text = v.text if v is not None and v.text is not None else ""
            if text != "":
                cells[_col_letters(c.get("r"))] = text
        if cells:
            rows[int(row.get("r"))] = cells
    return sheets[0].get("name"), rows


def integer_text(raw: str, where: str) -> Optional[str]:
    """セルの文字列 → 保存する値。数でなければ None（値を作らない）。整数でない数はエラー（丸めない）。"""
    t = raw.strip()
    if _NO_VALUE.match(t):
        return None
    if not is_numeric(t):
        raise OmbError(f"{where}: 数でも「値なし」の印でもないセル {raw!r}")
    m = re.fullmatch(r"(-?\d+)(?:\.0+)?", t)
    if not m:
        raise OmbError(f"{where}: 整数でない値 {raw!r}（表の書式は小数なし＝丸めずに止まる）")
    return m.group(1)


def extract(rows: dict[int, dict[str, str]], *, header: str, row_label: str, where: str) -> list[tuple[str, str, str]]:
    """表から [(年度 "FY2024", 値, セル番地 "BM26")…] を取り出す（実績の年度だけ）。見出し・行が 1 つに決まらなければエラー。"""
    heads = [n for n, cells in rows.items() if cells.get("A", "").strip() == header]
    if len(heads) != 1:
        raise OmbError(f"{where}: 見出しの行（A 列が {header!r}）が 1 つに決まらない（{len(heads)} 行）")
    hits = [n for n, cells in rows.items() if cells.get("A", "").strip() == row_label]
    if len(hits) != 1:
        raise OmbError(f"{where}: 行 {row_label!r} が 1 つに決まらない（{len(hits)} 行）")
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for col, head in rows[heads[0]].items():
        if col == "A":
            continue
        h = head.strip()
        m = _YEAR.match(h)
        if not m:
            if _SKIP_HEADER.match(h):
                continue
            raise OmbError(f"{where}: 知らない形の見出し {head!r}（{col} 列）")
        if h in seen:
            raise OmbError(f"{where}: 年度 {h} の列が複数ある")
        seen.add(h)
        v = integer_text(rows[hits[0]].get(col, ""), f"{where} {col}{hits[0]}")
        if v is not None:
            out.append((f"FY{h}", v, f"{col}{hits[0]}"))
    return out


def ingest_series(s: Series, *, dry_run: bool = False, day: Optional[str] = None) -> int:
    day = day or today()
    a = s.accessor
    if a.get("type") != "omb_hist_xlsx":
        raise ValueError(f"{s.series_id}: accessor.type={a.get('type')} は対象外")
    table = str(a["table"])
    url, edition = find_file(index_html(), table)
    name = Path(url).name
    cp = cache_path("omb", day, name)
    if not cp.exists():
        body, _ = http_get(url, timeout=180)
        cp.write_bytes(body)
    sheet, rows = read_sheet(cp.read_bytes())
    cells = extract(rows, header=str(a["header"]), row_label=str(a["row"]), where=f"{s.series_id}（Table {table}）")
    recs = [ValueRecord(series_id=s.series_id, period=period, region=REGION, value=value, status="",
                        vintage=edition, retrieved_at=day,
                        accessor={"type": "omb_hist_xlsx", "table": table, "row": str(a["row"]), "sheet": sheet, "cell": cell,
                                  "file": name, "url": url, "cache": cache_rel(cp)})
            for period, value, cell in cells]
    if not recs:
        raise OmbError(f"{s.series_id}: 値が0件（Table {table}）")
    log.info("%s: Table %s（%s）→ 値 %d（%s〜%s）", s.series_id, table, edition, len(recs), recs[0].period, recs[-1].period)
    return finish(s, recs, dry_run=dry_run, exc=OmbError)


def main(argv: Optional[list[str]] = None) -> int:
    return run_cli(TYPES, ingest_series, "米国 OMB の歴史表（Historical Tables）の取込（Excel・一覧のページから版を見つける）", argv)


if __name__ == "__main__":
    sys.exit(main())
