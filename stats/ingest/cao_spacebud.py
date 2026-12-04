"""
内閣府宇宙開発戦略推進事務局「宇宙関係予算」（府省別の表・PDF）の取込（第 13 弾・2026-12-04）。計画＝stats/docs/第13弾_宇宙関係予算_計画.md。

- 取得元＝https://www8.cao.go.jp/space/budget/yosan.html の要約 PDF（年 2 回＝8〜9 月の概算要求・12〜1 月の当初予算案と前年度の補正）。
  内閣府ウェブサイトの利用ルール＝公共データ利用規約（第 1.0 版）（◎）。全 PDF が所有者パスワードつき（開くのにパスワードは要らない）。
  **複製不可の印がある資料（平成 21〜23 年度・平成 24 年度概算要求）は読まない**＝DOCS に載せない（系列 cao.spacebud.pre2012.total.fy は guide）。
- 資料ごとに表の形と数の定義が違う＝**1 つの資料から、その資料が公表した値だけを取る**（翌年度の資料の「前年度」の列・対前年の増減は取らない）。
  資料ごとの列の並びは LAYOUTS（列の役割→府省の行の中のセルの番号）で持つ。
- 表の読み方（決定論）：PyMuPDF の本文（NFKC）を行に分け、府省の名前だけの行（「１．内閣官房」「文部科学省※１」「合  計」「合計(注1)」も）を行の頭とし、
  次の行の頭・文字の行・頁の終わりまでの数をセルとして順に並べる。百分率（「（＋ 0.7%）」）は捨て、行の中の符号（「＋ 4」「▲ 18」）は数に付け、
  単独の「-」は「計上なし」のセル（値を作らない）・単独の「＋」「▲」は捨てる。「※」「(※)」は捨てる。桁区切りの「,」は外す（表記の正規化のみ）。
- **黙って選ばない**：府省の名前の行が 2 回出る・合計の行が無い・取る列のセルが無い／符号つき・府省の和と合計の差が四捨五入の幅を超える・
  当初＋補正と表の合計の差が 1 億円を超える＝エラー（取込の誤りか資料の誤植＝止める）。見出しの総額・基金関係執行予定額は 1 つの値に決まらなければエラー。
- 期＝その資料の年度（当初・合計・見出し・基金・概算要求）。補正は**補正が属する年度**（令和 8 年度当初予算案の資料の令和 7 年度補正＝FY2025）。
- accessor: {"type": "cao_spacebud_pdf", "measure": <列の役割>, "row": <府省の表記>}（値ごとに doc・page・col・file を足す）。
- 新しい資料（毎年 2 本）は DOCS に足す（表の形を原文で確かめ、LAYOUTS が合わなければ足す）＝鮮度確認（freshness）が一覧のページの更新を知らせる。
- 原本は stats/data/cache/cao_spacebud/<取得日>/。

実行（リポジトリ root）：  python -m stats.ingest.cao_spacebud --all
"""
from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path
from typing import Optional

from polyarchy_common.logsetup import configure_quiet_logging, get_logger

from stats.core.dim_vocab import SPACEBUD_MINISTRIES
from stats.core.registry import Series
from stats.core.values import ValueRecord
from stats.ingest._base import SourceError, cache_rel, fetch, finish, run_cli, today

configure_quiet_logging()
log = get_logger("polyarchy.stats.ingest.cao_spacebud")
BASE = "https://www8.cao.go.jp/space/budget/"
INDEX = BASE + "yosan.html"
TYPES = ("cao_spacebud_pdf",)


class SpaceBudgetError(SourceError):
    pass


# 列の役割 → 府省の行のセルの番号（0 始まり）。番号より後ろのセル（対前年の増減など）は読まない。
LAYOUTS: dict[str, dict[str, int]] = {
    # 当初予算案の資料
    "h24": {"initial": 3, "initial_incl_reconstruction": 6},     # 前年度当初・3次補正・4次補正案・政府予算案・うち再生枠・復興復旧・計(④+⑥)
    "h25": {"supplementary": 1, "initial": 2, "combined": 4},    # 前年度当初・補正予算案・予算案・増減・(参考)補正＋予算案（平成 25〜28 年度）
    "h29": {"initial": 0, "supplementary": 1, "combined": 2},    # 当初予算案・補正予算・①+②・前年度当初・前年度補正・…
    "h30": {"initial": 0, "supplementary": 3, "combined": 4},    # 当初予算案・前年度当初・増減・補正予算案・①+②（平成 30〜令和 3 年度）
    "r04": {"supplementary": 0, "initial": 2, "combined": 4},    # 補正・対前年・当初・対前年・合計・対前年（令和 4〜8 年度・PowerPoint）
    # 概算要求の資料
    "g25": {"request": 5},     # 前年度当初・一般要求・特別重点要求・重点要求・復興特会・概算要求(6=2+3+4+5)
    "g26": {"request": 3},     # 前年度当初・要求額・優先課題推進枠・概算要求総額（平成 26〜29 年度）
    "g30": {"request": 1},     # 前年度当初・要求総額・うち要求額・うち優先課題推進枠（平成 30〜令和 2 年度）
    "g06": {"request": 3},     # 前年度計・前年度補正・前年度当初・要求
    "g08": {"request": 4},     # 前年度計・前年度補正・前年度当初・前年度基金・要求
    "g09": {"request": 0},     # 要求等計・要求・要望枠・投資枠・基金関係執行予定額・…前年度
    "gchart": {},              # 府省別は図のラベルだけ＝合計（見出し）だけ取る（令和 4・5・7 年度の概算要求）
}

# (資料の相対パス, 種類 initial|request, 資料の年度, LAYOUTS の名前)。複製不可の資料は載せない（モジュールの説明）。
DOCS: tuple[tuple[str, str, int, str], ...] = (
    ("h24/120117yosan.pdf", "initial", 2012, "h24"),
    ("h25/fy25yosanan.pdf", "initial", 2013, "h25"),
    ("h26/fy26yosan.pdf", "initial", 2014, "h25"),
    ("h27/fy27yosan.pdf", "initial", 2015, "h25"),
    ("h28/fy28yosan.pdf", "initial", 2016, "h25"),
    ("h29/fy29yosan.pdf", "initial", 2017, "h29"),
    ("h30/fy30yosan.pdf", "initial", 2018, "h30"),
    ("h31/fy30hsei_31yosan.pdf", "initial", 2019, "h30"),
    ("r02/fy02yosan_01hosei.pdf", "initial", 2020, "h30"),
    ("r03/fy3_yosan_fy2_3hosei.pdf", "initial", 2021, "h30"),
    ("r04/fy4_yosan_fy3hosei.pdf", "initial", 2022, "r04"),
    ("r05/fy05yosan_fy4hosei.pdf", "initial", 2023, "r04"),
    ("r06/fy06yosan_fy5hosei.pdf", "initial", 2024, "r04"),
    ("r07/fy07yosan_fy6hosei.pdf", "initial", 2025, "r04"),
    ("r08/fy08yosan_fy7hosei.pdf", "initial", 2026, "r04"),
    ("h25/fy25gaisan.pdf", "request", 2013, "g25"),
    ("h26/fy26gaisan.pdf", "request", 2014, "g26"),
    ("h27/fy27gaisan.pdf", "request", 2015, "g26"),
    ("h28/fy28gaisan.pdf", "request", 2016, "g26"),
    ("h29/fy29gaisan.pdf", "request", 2017, "g26"),
    ("h29/fy30gaisan.pdf", "request", 2018, "g30"),
    ("h31/fy31yosan.pdf", "request", 2019, "g30"),
    ("r02/fy02yosan.pdf", "request", 2020, "g30"),
    ("r04/fy04yosan.pdf", "request", 2022, "gchart"),
    ("r05/fy05yosan.pdf", "request", 2023, "gchart"),
    ("r06/fy06yosan.pdf", "request", 2024, "g06"),
    ("r07/fy07yosan.pdf", "request", 2025, "gchart"),
    ("r08/fy08yosan.pdf", "request", 2026, "g08"),
    ("r09/fy09yosan.pdf", "request", 2027, "g09"),
)
# 原文の表の中で食い違うセル＝**値を作らない**（どちらの数が正しいか資料から決められない）。印字が変わったら（公表元が直したら）エラー＝見直す。
# implied は検査（当初＋補正＝合計・府省の和＝合計）にだけ使う＝値としては返さない。説明は dataset_notes の SPACEBUD_NOTES。
SOURCE_CONFLICTS: dict[tuple[str, str, str], dict[str, str]] = {
    ("r06/fy06yosan_fy5hosei.pdf", "環境省", "supplementary"): {
        "printed": "1", "implied": "10",
        "why": "令和5年度補正の環境省は「1」と印字。同じ行の当初 62・合計 72 と、補正の列の合計 4,609（府省の和は 4,600）は 10 を示し、"
               "対前年の増減「-19」（令和4年度補正 20）は 1 を示す＝原文の中で食い違う",
    },
}
# 見出しの総額（当初＋補正〔＋基金〕）。1 つの値に決まらなければエラー
HEADLINE_INITIAL = (
    re.compile(r"\(参考\)\s*平成\s*\d+\s*年度\s*補正予算案\s*\+\s*平成\s*\d+\s*年度\s*(?:当初)?予算案\s*([\d,]+)\s*億円"),
    re.compile(r"当初予算案\s*\+\s*(?:平成|令和)\s*\S{1,3}?\s*年度\s*(?:第\d次)?\s*補正予算案?\s*/?\s*([\d,]+)\s*億円"),
    re.compile(r"合計\s*/?\s*((?:\d+兆\s*)?[\d,]+)\s*億円\s*[:(]"),
)
HEADLINE_REQUEST = re.compile(r"年度予算概算要求\s*/\s*([\d,]+)\s*億円")
FUND = re.compile(r"宇宙関係のテーマについて、\s*/?\s*([\d,]+)\s*億円")

_LABEL_OF = {label: slug for slug, label in SPACEBUD_MINISTRIES}
_PCT = re.compile(r"\(?\s*[+\-▲±]?\s*[\d.,]+\s*%\s*\)?")
_NUM = re.compile(r"^[+\-▲±]?\d[\d,]*(\.\d+)?$")
_doc_cache: dict[tuple[str, str], dict] = {}


def norm_label(line: str) -> str:
    """行の頭の候補：「１．内閣官房」「文部科学省※１」「合  計」「合計(注1)」→ 府省の表記（語彙に無ければそのまま）。"""
    s = re.sub(r"\s+", "", line)
    s = re.sub(r"^\d+\.", "", s)
    s = re.sub(r"※\d*$", "", s)
    s = re.sub(r"\(注\d\)$", "", s)
    return s


def cells_of(line: str) -> Optional[list[str]]:
    """1 行 → セルの列（数は表記の正規化のみ・「-」は計上なし）。文字の行（表の外）なら None。"""
    s = line.replace("(※)", "").replace("※", "")
    s = _PCT.sub(" ", s)
    s = re.sub(r"[()]", " ", s).strip()
    if not s:
        return []
    out: list[str] = []
    sign = ""
    for piece in s.split():
        if piece in ("+", "▲", "±"):
            sign = "-" if piece == "▲" else ""
            continue
        if piece == "-":
            if sign:
                return None
            out.append("-")
            continue
        if not _NUM.match(piece):
            return None
        v = piece.replace(",", "")
        if v[0] in "+±":
            v = v[1:]
        elif v[0] == "▲":
            v = "-" + v[1:]
        out.append(("-" + v) if sign == "-" and not v.startswith("-") else v)
        sign = ""
    return out


def _yen(t: str) -> str:
    """「1兆 446」→「10446」・「5,219」→「5219」（億円・表記の正規化のみ）。"""
    t = re.sub(r"\s+", "", t).replace(",", "")
    m = re.fullmatch(r"(\d+)兆(\d+)", t)
    return str(int(m.group(1)) * 10000 + int(m.group(2))) if m else t


def _pages(path: Path) -> list[str]:
    import pymupdf
    d = pymupdf.open(path)
    return [unicodedata.normalize("NFKC", d[i].get_text()) for i in range(len(d))]


def parse_rows(pages: list[str], layout: str, doc: str) -> dict[str, dict]:
    """府省の表 → {府省の表記: {"page": 頁, "cells": [セル…]}}。
    同じ表記の行の頭が複数ある（見出しの「合計 / 8,945 億円」も行の頭の形）＝取る列までのセルが揃う行だけを残し、1 つに決まらなければエラー。合計の行が無い＝エラー。"""
    found: dict[str, list[dict]] = {}
    for pno, text in enumerate(pages, start=1):
        cur: Optional[dict] = None  # 行は頁をまたがない
        for line in text.split("\n"):
            lab = norm_label(line)
            if lab in _LABEL_OF:
                cur = {"page": pno, "cells": []}
                found.setdefault(lab, []).append(cur)
                continue
            if cur is None:
                continue
            cs = cells_of(line)
            if cs is None:
                cur = None  # 文字の行＝表の行の終わり
                continue
            cur["cells"].extend(cs)
    need = max(LAYOUTS[layout].values(), default=-1) + 1
    rows: dict[str, dict] = {}
    for lab, cands in found.items():
        ok = [c for c in cands if len(c["cells"]) >= need]
        if len(ok) > 1:
            raise SpaceBudgetError(f"{doc}: 「{lab}」の表の行が {len(ok)} 回ある（{['p%d' % c['page'] for c in ok]}）＝表を 1 つに決められない")
        if ok:
            rows[lab] = ok[0]
        elif need:
            raise SpaceBudgetError(f"{doc}: 「{lab}」の行のセルが取る列（{need} 個）に足りない（{[c['cells'] for c in cands]}）")
    if need and "合計" not in rows:
        raise SpaceBudgetError(f"{doc}: 合計の行が無い（見つかった行 {sorted(rows)}）")
    return rows


def _check(doc: str, rows: dict[str, dict], cols: dict[str, int]) -> None:
    """取る列：セルがあり符号が無い・府省の和と合計の差が四捨五入の幅の内・当初＋補正と合計の差が 1 以内。"""
    def val(lab: str, col: str) -> float:
        c = rows[lab]["cells"][cols[col]]
        k = SOURCE_CONFLICTS.get((doc, lab, col))
        if k is not None:
            if c != k["printed"]:
                raise SpaceBudgetError(f"{doc}: 「{lab}」の {col} の印字が「{c}」＝SOURCE_CONFLICTS の「{k['printed']}」と違う（公表元が直した？）＝見直す")
            c = k["implied"]
        return 0.0 if c == "-" else float(c)
    for lab, r in rows.items():
        for col, idx in cols.items():
            if idx >= len(r["cells"]):
                raise SpaceBudgetError(f"{doc}: 「{lab}」の {col} の列（{idx}）にセルが無い（{r['cells']}）")
            c = r["cells"][idx]
            if c != "-" and c.startswith("-"):
                raise SpaceBudgetError(f"{doc}: 「{lab}」の {col} のセル「{c}」が符号つき＝列の位置がずれている")
        if {"initial", "supplementary", "combined"} <= set(cols):
            if abs(val(lab, "initial") + val(lab, "supplementary") - val(lab, "combined")) > 1.0:
                raise SpaceBudgetError(f"{doc}: 「{lab}」の当初＋補正と合計が合わない（{[r['cells'][cols[k]] for k in ('initial', 'supplementary', 'combined')]}）")
    members = [lab for lab in rows if lab != "合計"]
    tol = 0.5 * len(members) + 0.5
    for col in cols:
        s = sum(val(lab, col) for lab in members)
        if abs(s - val("合計", col)) > tol:
            raise SpaceBudgetError(f"{doc}: {col} の府省の和 {s:g} と合計 {rows['合計']['cells'][cols[col]]} の差が四捨五入の幅 {tol:g} を超える")


def _one(pats, text: str, what: str, doc: str) -> Optional[str]:
    vals = {_yen(m.group(1)) for p in pats for m in p.finditer(text)}
    if len(vals) > 1:
        raise SpaceBudgetError(f"{doc}: {what}が 1 つに決まらない（{sorted(vals)}）")
    return next(iter(vals), None)


def load_doc(doc: str, day: str) -> dict:
    """資料を取得して読む：{"rows", "cols", "kind", "fy", "headline", "fund", "file", "cache"}。"""
    key = (doc, day)
    if key not in _doc_cache:
        spec = next((d for d in DOCS if d[0] == doc), None)
        if spec is None:
            raise SpaceBudgetError(f"{doc}: DOCS に無い資料")
        _doc, kind, fy, layout = spec
        cp, _ = fetch(BASE + doc, day=day, kind="cao_spacebud", skip_if_exists=True, name=doc.replace("/", "_"))
        pages = _pages(cp)
        cols = LAYOUTS[layout]
        rows = parse_rows(pages, layout, doc) if cols else {}
        if cols:
            _check(doc, rows, cols)
        flat = "/".join(re.sub(r"[ 　]*\n[ 　]*", "/", p) for p in pages)
        headline = _one(HEADLINE_INITIAL if kind == "initial" else (HEADLINE_REQUEST,), flat, "見出しの総額", doc)
        fund = _one((FUND,), flat, "基金関係執行予定額", doc) if kind == "initial" else None
        if kind == "initial" and fy >= 2013 and headline is None:
            raise SpaceBudgetError(f"{doc}: 見出しの総額が読めない")
        if kind == "request" and not cols and headline is None:
            raise SpaceBudgetError(f"{doc}: 概算要求の総額（見出し）が読めない")
        _doc_cache[key] = {"rows": rows, "cols": cols, "kind": kind, "fy": fy, "headline": headline, "fund": fund,
                           "file": doc, "cache": cache_rel(cp), "pages": len(pages)}
    return _doc_cache[key]


def values_for(measure: str, row: str, day: str) -> list[tuple[str, str, dict]]:
    """系列（measure × 府省）の値：[(期, 値, accessor の追記)]。「-」は値を作らない。"""
    out: list[tuple[str, str, dict]] = []
    kind = "request" if measure == "request" else "initial"
    for doc, k, fy, _layout in DOCS:
        if k != kind:
            continue
        d = load_doc(doc, day)
        if measure == "headline" or (measure == "request" and not d["cols"]):
            if row == "合計" and d["headline"] is not None:
                out.append((f"FY{fy}", d["headline"], {"doc": doc, "col": measure, "row": "見出し", "page": 1}))
            continue
        if measure == "fund_execution":
            if row == "合計" and d["fund"] is not None:
                out.append((f"FY{fy}", d["fund"], {"doc": doc, "col": measure, "row": "注記", "page": 1}))
            continue
        if measure not in d["cols"] or row not in d["rows"]:
            continue
        r = d["rows"][row]
        c = r["cells"][d["cols"][measure]]
        if c == "-" or (doc, row, measure) in SOURCE_CONFLICTS:
            continue
        period = f"FY{fy - 1}" if measure == "supplementary" else f"FY{fy}"
        out.append((period, c, {"doc": doc, "col": measure, "row": row, "page": r["page"]}))
    return out


def ingest_series(s: Series, *, dry_run: bool = False, day: Optional[str] = None) -> int:
    day = day or today()
    a = s.accessor
    if a.get("type") not in TYPES:
        raise ValueError(f"{s.series_id}: accessor.type={a.get('type')} は対象外")
    if s.status != "registered":
        raise SpaceBudgetError(f"{s.series_id}: status={s.status}＝値を持たない")
    measure, row = str(a["measure"]), str(a["row"])
    recs: list[ValueRecord] = []
    for period, v, extra in values_for(measure, row, day):
        d = load_doc(extra["doc"], day)
        recs.append(ValueRecord(series_id=s.series_id, period=period, region="JP", value=v, status="", vintage=extra["doc"], retrieved_at=day,
                                published_at="", accessor={"type": "cao_spacebud_pdf", "measure": measure, **extra, "period": period,
                                                           "cache": d["cache"]}))
    log.info("%s: 値 %d（%s）", s.series_id, len(recs), "・".join(r.period for r in recs))
    return finish(s, recs, dry_run=dry_run, exc=SpaceBudgetError)


def main(argv: Optional[list[str]] = None) -> int:
    return run_cli(TYPES, ingest_series, "内閣府「宇宙関係予算」（府省別・PDF）の取込", argv)


if __name__ == "__main__":
    sys.exit(main())
