"""
政策文書の収集スクリプト（Phase 4）。

系統ごとにアダプタを持ち、インデックスページを解析して PDF を
data/pdfs/<org>/ に規則名で保存し、data/catalog.csv にメタデータ行を追記する。
カタログ列は Phase4_収集_メタデータ設計.md §2.2 に準拠。

使い方:
    python -m recommendations.ingest.collect keidanren --years 2026 --limit 6      # 経団連スパイク・少数
    python -m recommendations.ingest.collect keidanren --years 2026 2025           # 経団連 本番収集
    python -m recommendations.ingest.collect keidanren_legacy --years 1996 --limit 3  # 旧サイト（1990〜2012-04）スパイク
    python -m recommendations.ingest.collect keidanren_legacy                      # 旧サイト 全量（B19 遡及拡充）
    python -m recommendations.ingest.collect rengo                                 # 連合 teigen 全収集（年指定不要）
    python -m recommendations.ingest.collect nissho                                # 日商 政策提言アーカイブ全収集（年指定不要）
    python -m recommendations.ingest.collect --check-ua                            # 取得の UA を表示するだけ（取得しない・連絡先が無ければ 1）

方針:
  - 直PDF（index が *.pdf）→ そのまま取得。
  - HTML詳細（*.html）→ 詳細ページから *_honbun.pdf（本文）を優先取得。
    honbun が無く概要/別紙(*_gaiyo/*_besshi)しか無い、または PDF が無い場合は
    本文がHTMLのみ → ダウンロードせず status='html_only' で記録（欠落を可視化）。
"""
from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import time
import unicodedata
from datetime import date as _date
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from recommendations.core.config import PDF_DIR, DATA_DIR

CATALOG = DATA_DIR / "catalog.csv"
# 取得の UA に載せる発行体向けの連絡先（2026-10-30）＝環境変数 CRAWLER_CONTACT（メールアドレスか URL）。コードに連絡先を書かない
# （複製した導入団体の箱が上流の運営者の連絡先を名乗らないように）。手元は recommendations/.env（git 外・config の load_dotenv が読む）、
# 箱は SSM crawler_contact → /etc/polyarchy/crawler.env（bootstrap）→ 更新チェック。空なら連絡先なしの UA＝発行体への窓口の明示
# （再配布条件 §5）が欠ける＝警告を出す。形が想定外（空白・記号）の値は使わない。
CONTACT_RE = re.compile(r"[A-Za-z0-9._%+@:/-]+")


def crawler_contact() -> str:
    c = os.getenv("CRAWLER_CONTACT", "").strip()
    if c and not CONTACT_RE.fullmatch(c):
        print("⚠ CRAWLER_CONTACT の形が想定外（メールアドレスか URL・空白なし）＝UA に載せない", file=sys.stderr)
        return ""
    return c


def user_agent() -> str:
    c = crawler_contact()
    return f"Mozilla/5.0 (policy-RAG research; contact: {c})" if c else "Mozilla/5.0 (policy-RAG research)"


UA = {"User-Agent": user_agent()}
SLEEP_S = 1.5  # サーバ負荷に配慮したリクエスト間隔

CATALOG_COLUMNS = [
    "file_name", "doc_id", "org", "org_type", "title", "date", "date_int",
    "doc_type", "field_tags", "layer", "source_url", "retrieved_at", "status",
    # 分野タグ・文書性格（2026-08-15 付与＝LLM 判定・Sonnet 5 採用。新規収集行は空＝未判定）
    "policy_tags", "doc_nature",
]


# ホストごとの取得の作法の例外（2026-11-14）。経済産業省（www.meti.go.jp）は UA の文字列で弾き（この名乗りに 403）、
# 続けて取ると AWS WAF の JS チャレンジ（HTTP 202・x-amzn-waf-action ヘッダ・本文なし）を返す＝ブラウザの名乗りで、
# 前の要求から interval 秒あけて取る。チャレンジは解かない＝WafChallenge を投げ、そのホストへはこの実行の間は送らない
# （時間をおいて --skip-existing で続きから）。ほかのホストは既定（この名乗り・SLEEP_S）。
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
HOST_RULES = {"www.meti.go.jp": {"browser_ua": True, "interval": 120.0}}
_host_last: dict[str, float] = {}
_waf_hosts: set[str] = set()


class WafChallenge(RuntimeError):
    """取得元が人の確認（JS チャレンジ）を返した＝解かない。"""


def _get(url: str) -> requests.Response:
    host = urlparse(url).hostname or ""
    rule = HOST_RULES.get(host)
    if host in _waf_hosts:
        raise WafChallenge(f"{host} はこの実行でチャレンジを返した＝送らない（時間をおいて --skip-existing で続きから）: {url}")
    if rule:  # 前の要求からの間隔（取った後に毎回寝ない＝新着の確認が 1 本だけ取るときに待たない）
        wait = rule["interval"] - (time.monotonic() - _host_last.get(host, -1e9))
        if wait > 0:
            time.sleep(wait)
    r = requests.get(url, timeout=30, headers={"User-Agent": BROWSER_UA} if rule and rule["browser_ua"] else UA)
    if rule:
        _host_last[host] = time.monotonic()
    if r.status_code == 202 or r.headers.get("x-amzn-waf-action"):
        _waf_hosts.add(host)
        raise WafChallenge(f"WAF のチャレンジ（HTTP {r.status_code}）＝解かない・時間をおいて --skip-existing で続きから: {url}")
    r.raise_for_status()
    r.encoding = "utf-8"  # 経団連は宣言ISO-8859-1だが実体UTF-8
    if not rule:
        time.sleep(SLEEP_S)
    return r


def _doc_type_hint(title: str) -> str:
    """タイトルからの緩い doc_type 推定（要人手レビュー）。

    先頭の「資料」系キーワードは多声/転載・調査文書の検出（B4 帰属事故対策）：
    公開質問状・政党比較＝他者（政党）の声の転載、アンケート結果＝会員調査の集計。
    いずれも団体自身の提言ではないため 提言 より先に判定する。
    """
    for kw, t in [("公開質問状", "資料"), ("質問状", "資料"), ("政策比較", "資料"),
                  ("アンケート結果", "資料"), ("アンケート調査結果", "資料"),
                  ("意識調査", "資料"),
                  ("要望", "要望"), ("意見", "意見"), ("コメント", "意見"),
                  ("談話", "談話"), ("答申", "答申"), ("報告書", "報告書"),
                  ("レポート", "報告書"), ("提言", "提言"),
                  ("状況", "資料"), ("集計", "資料"), ("戦略", "提言")]:
        if kw in title:
            return t
    return "提言"  # 既定（経団連 policy の大半）


HTML_THIN_CHARS = 200  # これ未満は本文抽出失敗とみなす（status=html_thin）


def _main_node(soup: BeautifulSoup):
    """本文コンテナ（main/article/#main/#contents）を返す。無ければ body/全体。"""
    return (soup.find("main") or soup.find("article")
            or soup.find(id="main") or soup.find(id="contents")
            or soup.body or soup)


def extract_article_text(html: str) -> str:
    """記事HTMLから本文テキストを抽出する（判断B の主機構・全系統共通）。

    script/style/nav/header/footer/aside/form を除去し、main/article 等の本文コンテナを
    優先して get_text。空行を畳む。系統横断で使えるよう汎用実装（抽出品質は要点検）。
    """
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript"]):
        t.decompose()
    lines = [ln.strip() for ln in _main_node(soup).get_text("\n").splitlines()]
    return "\n".join(ln for ln in lines if ln)


# ------------------------------------------------------ 共通骨格：取得→保存→catalog 行
#
# 5 団体アダプタの同一骨格（PDF 解決→HTML 本文抽出→HTML_THIN_CHARS 判定→skip_existing→
# catalog 行組み立て）を 1 本にまとめたもの（所見 2026-08-19 段 4）。各アダプタは
# index 関数＋正規化（entry → fetch_and_record の引数）だけを持つ。
#
# status の意味（catalog.csv の status 列＝従来どおり）:
#   ok         PDF を保存した／skip_existing で既存 PDF を使った
#   html_text  PDF が無く HTML 本文を .txt に保存した／既存 .txt を使った
#   html_thin  HTML 本文が HTML_THIN_CHARS 未満＝抽出失敗とみなし保存しない
#   html_only  PDF も HTML 本文抽出も無い（政府系＝本文 PDF が見つからない）
#   error      PDF 解決・ダウンロード・HTML 抽出のいずれかで例外
# 索引に入るのは本文のある ok・html_text だけ（ingest.INGEST_OK_STATUS から「カタログ未登録」を除いたもの＝ここで
# llama_index を読まないための写し・test_common が突き合わせる）。それ以外の行の分野タグは題名だけで判定したもの。
INDEXED_STATUS = ("ok", "html_text")

ORG_TYPE = {"keidanren": "経済団体", "rengo": "労働団体", "nissho": "経済団体",
            "gov": "政府", "doyukai": "経済団体"}


def catalog_row(file_name: str, org: str, title: str, date: str, doc_type: str,
                field_tags: str, source_url: str, status: str, today: str) -> dict:
    """catalog.csv の 1 行（列は CATALOG_COLUMNS の先頭 13 列。policy_tags/doc_nature は後工程）。"""
    return {
        "file_name": file_name, "doc_id": file_name.rsplit(".", 1)[0],
        "org": org, "org_type": ORG_TYPE[org],
        "title": title, "date": date,
        "date_int": int(date.replace("-", "")) if date else "",
        "doc_type": doc_type, "field_tags": field_tags, "layer": "公開",
        "source_url": source_url, "retrieved_at": today,
        "status": status,
    }


def fetch_and_record(entry: dict, org: str, out_dir: Path, today: str,
                     skip_existing: bool = False) -> dict:
    """1 エントリを取得・保存して catalog 行を返す（ネットワークは PDF DL と html_text 呼び出しのみ）。

    entry（各アダプタが正規化した dict）:
      base        ファイル名 stem（例 keidanren_2026_037）
      title/date  表示タイトル・ISO 日付（空可）
      doc_type    文書種別（省略時は _doc_type_hint(title)）
      field_tags  分野タグ（省略時は空）
      page_url    詳細/一覧ページの URL（PDF 無しのときの source_url・html_only の記録先）
      pdf_url     本文 PDF の URL（None＝PDF 無し）
      html_text   PDF 無しのときの本文。str（取得済）または callable()→(text, title|None)。
                  None なら HTML 本文抽出をしない＝status html_only（政府系）
      thin_chars  html_thin 判定のしきい値（省略時 HTML_THIN_CHARS。旧経団連は短文提言が実在）
      resolve_error  True なら解決段階で例外済＝status error（取得しない）
      error_ext   resolve_error 時の file_name 拡張子（既定 ".pdf"）
      source_url  "pdf_first"（既定：pdf_url or page_url）／"page_first"（page_url or pdf_url）
      log_date    True なら取得ログに [date] を添える
    """
    base, title, date = entry["base"], entry["title"], entry.get("date", "")
    field_tags = entry.get("field_tags", "")
    page_url, pdf_url = entry.get("page_url"), entry.get("pdf_url")
    html_text = entry.get("html_text")
    dlog = f" [{date}]" if entry.get("log_date") else ""
    status = "ok"
    reused = False  # skip_existing で既存ファイルを使った＝今回は取得していない

    if entry.get("resolve_error"):
        status = "error"
        file_name = base + entry.get("error_ext", ".pdf")
    elif pdf_url:  # PDF 本文あり
        file_name = base + ".pdf"
        dest = out_dir / file_name
        if skip_existing and dest.exists():
            print(f"  = skip既存 {file_name}")
            reused = True
        else:
            try:
                dest.write_bytes(_get(pdf_url).content)
                print(f"  ✓ {file_name}{dlog}  ← {pdf_url}")
            except Exception as ex:
                print(f"  ! DL失敗 {pdf_url}: {ex}", file=sys.stderr)
                status = "error"
    elif html_text is None:  # PDF 無し・HTML 本文抽出もしない（政府系）
        file_name = base + ".pdf"
        status = "html_only"
        print(f"  – html_only(本文PDF無し): {title[:34]} ({page_url})")
    else:  # PDF 無し → HTML 本文をテキスト抽出（判断B の主機構）
        file_name = base + ".txt"
        dest = out_dir / file_name
        if skip_existing and dest.exists():
            print(f"  = skip既存 {file_name}")
            status = "html_text"
            reused = True
        else:
            try:
                if callable(html_text):
                    text, t2 = html_text()
                    if t2:
                        title = t2
                else:
                    text = html_text
                if len(text) < entry.get("thin_chars", HTML_THIN_CHARS):
                    status = "html_thin"
                    print(f"  – html_thin({len(text)}字): {title[:34]} ({page_url})")
                else:
                    dest.write_text(text, encoding="utf-8")
                    status = "html_text"
                    print(f"  ✎ {file_name} ({len(text)}字)  ← {page_url}")
            except Exception as ex:
                print(f"  ! HTML抽出失敗 {page_url}: {ex}", file=sys.stderr)
                status = "error"

    if entry.get("source_url") == "page_first":
        source_url = page_url or pdf_url
    else:
        source_url = pdf_url or page_url
    # doc_type は最終タイトルで推定（連合は HTML の h1 でタイトルが置き換わることがある）
    doc_type = entry.get("doc_type") or _doc_type_hint(title)
    row = catalog_row(file_name, org, title, date, doc_type, field_tags, source_url, status, today)
    if reused:
        row["_reused"] = True  # write_catalog が既存行の取得時の記録を残す印（CSV には書かない）
    return row


def _out_dir(org: str) -> Path:
    d = PDF_DIR / org
    d.mkdir(parents=True, exist_ok=True)
    return d


# ---------------------------------------------------------------- 経団連アダプタ

KEIDANREN_BASE = "https://www.keidanren.or.jp"


def keidanren_index(year: int) -> list[dict]:
    """年別インデックスを解析してエントリのリストを返す。"""
    url = f"{KEIDANREN_BASE}/policy/{year}/"
    soup = BeautifulSoup(_get(url).text, "html.parser")
    entries = []
    for li in soup.find_all("li"):
        a = li.find("a", href=True)
        if not a or f"/policy/{year}/" not in a["href"]:
            continue
        num = a["href"].rsplit("/", 1)[-1].split(".")[0]  # "037.pdf"->037, "022.html"->022
        if not num.isdigit():
            continue  # 年アーカイブ/ナビ等の非エントリ（例 /policy/2026/）を除外
        meta = li.find("div", class_="meta")
        t = meta.find("time") if meta else None
        label = meta.find("span", class_="label") if meta else None
        title = " ".join(a.get_text().split())
        entries.append({
            "num": num,  # 例 "037", "022"
            "href": urljoin(KEIDANREN_BASE, a["href"]),
            "is_pdf": a["href"].lower().endswith(".pdf"),
            "date": t["datetime"] if (t and t.has_attr("datetime")) else "",
            "category": label.get_text(strip=True) if label else "",
            "title": title,
        })
    return entries


def keidanren_resolve_pdf(entry: dict) -> str | None:
    """エントリから取得すべき本文PDFのURLを返す。無ければ None（html_only）。"""
    if entry["is_pdf"]:
        return entry["href"]
    # HTML詳細 → 本文PDFを探す（英語版 /en/ は日本語コーパスから除外）
    soup = BeautifulSoup(_get(entry["href"]).text, "html.parser")
    pdfs = [urljoin(entry["href"], a["href"]) for a in soup.find_all("a", href=True)
            if a["href"].lower().endswith(".pdf") and "/en/" not in a["href"].lower()]
    if not pdfs:
        return None  # 日本語PDFが無い（例: B7等の英語のみ文書）= html_only
    honbun = [p for p in pdfs if "_honbun" in p.lower()]
    if honbun:
        return honbun[0]
    # honbun が無く gaiyo/besshi のみ = 本文はHTML → html_only 扱い
    if all(("_gaiyo" in p.lower() or "_besshi" in p.lower()) for p in pdfs):
        return None
    return pdfs[0]  # その他は先頭PDFを本文とみなす


def collect_keidanren(years: list[int] | None, limit: int | None, skip_existing: bool = False) -> list[dict]:
    if not years:
        raise SystemExit("経団連は --years の指定が必須です（例: --years 2026 2025）")
    out_dir = _out_dir("keidanren")
    rows, taken = [], 0
    today = _date.today().isoformat()
    for year in years:
        for e in keidanren_index(year):
            if limit and taken >= limit:
                return rows
            pdf_url, resolve_error = None, False
            try:
                pdf_url = keidanren_resolve_pdf(e)
            except Exception as ex:
                print(f"  ! resolve失敗 {e['href']}: {ex}", file=sys.stderr)
                resolve_error = True
            row = fetch_and_record({
                "base": f"keidanren_{year}_{e['num']}", "title": e["title"], "date": e["date"],
                "field_tags": e["category"], "page_url": e["href"], "pdf_url": pdf_url,
                # PDF 無し → 詳細ページを取り直して本文抽出（従来どおり）
                "html_text": lambda e=e: (extract_article_text(_get(e["href"]).text), None),
                "resolve_error": resolve_error,
            }, "keidanren", out_dir, today, skip_existing)
            if row["status"] == "ok":  # 経団連の limit は従来どおり PDF 取得数で数える
                taken += 1
            rows.append(row)
    return rows


# ---------------------------------------- 経団連 旧サイトアダプタ（B19 遡及拡充）
#
# 旧サイト japanese/policy/ に現存する 1990〜2012-04 の文書を収集する（棚卸し 2026-09-07）。
# 現行 collect_keidanren（policy/YYYY/・2010 年〜）と分けた理由＝索引 3 様式・ISO-2022-JP・
# 複数ページ分割という現行に無い機構が 3 つ入るため。org は "keidanren" のまま（案A＝
# 2002-05-28 統合以前が旧経団連である旨は宣言層で注記し、catalog は分けない）。
#   - 索引様式: 1995〜1999=index{Y}.html（pol 通し番号）／2000〜2001=index{Y}.html
#     （YYYY/NNN）／1990・1991・2002〜2012=総合索引 index.html（YYYY/NNN）。
#   - 文字コード: 全ページ ISO-2022-JP（meta 宣言から検出・現行 _get の UTF-8 決め打ちは不可）。
#   - 日付: 索引のリンク直後「(1995年12月19日)」（全角数字混在・月まで→ -01 補完）。
#     索引に無い場合は本文冒頭から補う。
#   - 本文 4 類型: 単ページ／目次→honbun.html／目次→複数サブページ連結／PDF 直リンク。
#   - 命名: 2000 年以降=keidanren_YYYY_NNN（原番号そのまま）・1995〜1999=keidanren_YYYY_pNNN
#     （pol 番号は年をまたぐ通し番号＝別体系を p で刻印）。
#   - 総合索引は 2010〜2012 も載る（現行収録と同じ YYYY/NNN 番号体系）＝catalog に既収の
#     doc_id はスキップして取りこぼしだけ補完する（gap-fill）。

KEIDANREN_LEGACY_INDEX = f"{KEIDANREN_BASE}/japanese/policy"
KEIDANREN_LEGACY_YEARS = [1990, 1991] + list(range(1995, 2013))
_LEGACY_ZEN2HAN = str.maketrans("０１２３４５６７８９（）", "0123456789()")
_LEGACY_A_RE = re.compile(r'<a\s+[^>]*href="([^"]+)"[^>]*>(.*?)</a>', re.S | re.I)
_LEGACY_MAX_SUBPAGES = 40  # 分割本文の連結上限（実測最大は pol118 の 19）
_LEGACY_THIN_CHARS = 100   # 旧サイトは正味の短文提言が実在（実測 pol123=192 字）＝既定 200 を緩める


def _legacy_get(url: str) -> str:
    """旧ページ取得（meta charset 検出＝ISO-2022-JP。_get の UTF-8 決め打ちの旧サイト版）。"""
    r = requests.get(url, timeout=30, headers=UA)
    r.raise_for_status()
    m = re.search(rb'charset=["\']?([a-zA-Z0-9_-]+)', r.content[:2048])
    r.encoding = m.group(1).decode("ascii") if m else (r.apparent_encoding or "iso-2022-jp")
    time.sleep(SLEEP_S)
    return r.text


def _legacy_date(text: str) -> str:
    """「(1995年12月19日)」等を ISO へ（全角数字対応・日なし→ -01 補完）。無ければ空。"""
    m = re.search(r"(\d{4})年\s*(\d{1,2})月(?:\s*(\d{1,2})日)?",
                  text.translate(_LEGACY_ZEN2HAN))
    if not m:
        return ""
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3) or 1):02d}"


def _legacy_strip(html: str) -> str:
    """アンカー内 HTML/空白を畳んでテキスト化。"""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def keidanren_legacy_index(years: set[int]) -> list[dict]:
    """旧索引を解析してエントリのリストを返す（(year, num) 先勝ちで名寄せ）。

    リンク直後〜次リンクまでのテキストから日付を拾う（索引は手書き HTML で
    リスト構造が年により揺れるため、DOM でなく文書順の正規表現で解析する）。
    コメントアウト行（<!-- -->）は削除済み文書＝除外。
    """
    jobs = [(f"{KEIDANREN_LEGACY_INDEX}/index{y}.html", y)
            for y in sorted(years) if 1995 <= y <= 2001]
    if years - set(range(1995, 2002)):
        jobs.append((f"{KEIDANREN_LEGACY_INDEX}/index.html", None))  # 総合索引
    entries: dict[tuple, dict] = {}
    for url, year_hint in jobs:
        html = re.sub(r"<!--.*?-->", "", _legacy_get(url), flags=re.S)
        anchors = list(_LEGACY_A_RE.finditer(html))
        for i, m in enumerate(anchors):
            href = m.group(1)
            pm = re.search(r"(?:^|/)pol(\d+)", href)
            ym = re.search(r"(?:^|/)(\d{4})/(\d+)(?:/index\.html|\.html|\.pdf|/[\w.]+\.html)$",
                           href)
            if year_hint and year_hint <= 1999:      # pol 通し番号の年
                if not pm:
                    continue
                year, num = year_hint, f"p{pm.group(1)}"
            elif year_hint:                          # 2000/2001 の年別索引
                if not ym or int(ym.group(1)) != year_hint:
                    continue
                year, num = year_hint, ym.group(2)
            else:                                    # 総合索引
                if not ym or int(ym.group(1)) not in years:
                    continue
                year, num = int(ym.group(1)), ym.group(2)
            key = (year, num)
            if key in entries:
                continue  # 再掲リンク（実測＝同一 href の重複のみ）
            tail_end = anchors[i + 1].start() if i + 1 < len(anchors) else m.end() + 200
            title = _legacy_strip(m.group(2))
            # 日付はリンク直後（tail）を優先＝タイトル中の年月（「2002年9月度…調査」等）に
            # 発行日を乗っ取られない（検収 2026-09-07＝退職金調査 5 件が 1 年ズレた）。
            entries[key] = {
                "year": year, "num": num,
                "href": urljoin(url, href),
                "is_pdf": href.lower().endswith(".pdf"),
                "title": title,
                "date": (_legacy_date(_legacy_strip(html[m.end():tail_end]))
                         or _legacy_date(title)),
            }
    return list(entries.values())


def keidanren_legacy_resolve(page_url: str, num: str) -> tuple[str | None, str | None]:
    """エントリページから (本文PDFのURL, HTML本文テキスト) を返す（どちらか一方）。

    本文 PDF は**ホワイトリスト**＝文書番号名（polNNN.pdf／NNN.pdf・末尾 1 英字可）か
    honbun を含む名前だけ（検収 2026-09-07＝gaiyo/shiryo/sanko/table 等の補助 PDF を
    先頭 PDF 規則が本文と誤認した 218+ 件への対策。ブラックリストでは補助名の揺れ
    〔youyaku/kekka/kobetsu/outline…〕を追い切れない）。経団連ドメイン外の PDF は
    コメント対象の原典リンク＝本文でない（公取委・官邸等の死リンク 8 件が error になった）。
    PDF が無ければ本文テキスト＝ディレクトリ型（polNNN/・YYYY/NNN/）は同一ディレクトリの
    サブページを目次順に連結。本文が薄く補助 PDF しか無いページは補助 PDF で代替する。
    """
    html = _legacy_get(page_url)
    soup = BeautifulSoup(html, "html.parser")
    pdfs = [u for u in (urljoin(page_url, a["href"]) for a in soup.find_all("a", href=True)
                        if a["href"].lower().endswith(".pdf"))
            if u.startswith(KEIDANREN_BASE) and "/en/" not in u.lower()]
    n = num.lstrip("p")
    honbun = [p for p in pdfs
              if "honbun" in p.lower()
              or re.fullmatch(rf"(pol)?0*{n}[a-z]?\.pdf", p.rsplit("/", 1)[-1].lower())]
    if honbun:
        return honbun[0], None
    text = extract_article_text(html)
    if re.search(r"/(pol\d+|\d{4}/\d+)/[^/]*$", page_url):  # ディレクトリ型＝分割本文
        subs: list[str] = []
        for a in soup.find_all("a", href=True):
            h = a["href"].split("#")[0]
            if (not h or h.startswith(("http:", "https:", "/", "../", "mailto:"))
                    or not h.endswith(".html") or h == "index.html"):
                continue
            full = urljoin(page_url, h)
            if full != page_url and full not in subs:
                subs.append(full)
        for sub in subs[:_LEGACY_MAX_SUBPAGES]:
            text += "\n\n" + extract_article_text(_legacy_get(sub))
    if len(text) < _LEGACY_THIN_CHARS and pdfs:
        return pdfs[0], None  # 本文ページが空同然＝補助 PDF でも無いよりよい
    return None, text


def collect_keidanren_legacy(years: list[int] | None, limit: int | None,
                             skip_existing: bool = False) -> list[dict]:
    """経団連 旧サイト（1990〜2012-04）を収集。years 未指定は旧サイト全期間。

    catalog に既収の doc_id（status=ok/html_text）はスキップ＝2010〜2012 は
    取りこぼしの補完だけになり、再走行も増分になる。
    """
    yrs = set(years) if years else set(KEIDANREN_LEGACY_YEARS)
    unknown = yrs - set(KEIDANREN_LEGACY_YEARS)
    if unknown:
        raise SystemExit(f"旧サイトに無い年です: {sorted(unknown)}（対象={KEIDANREN_LEGACY_YEARS}）")
    done = set()
    if CATALOG.exists():
        with CATALOG.open(encoding="utf-8") as f:
            done = {r["doc_id"] for r in csv.DictReader(f)
                    if r["status"] in ("ok", "html_text")}
    out_dir = _out_dir("keidanren")
    rows, taken, skipped = [], 0, 0
    today = _date.today().isoformat()
    for e in sorted(keidanren_legacy_index(yrs), key=lambda x: (x["year"], x["num"])):
        base = f"keidanren_{e['year']}_{e['num']}"
        if base in done:
            skipped += 1
            continue
        if limit and taken >= limit:
            break
        pdf_url, body, resolve_error = None, None, False
        try:
            if e["is_pdf"]:
                pdf_url = e["href"]
            else:
                pdf_url, body = keidanren_legacy_resolve(e["href"], e["num"])
        except Exception as ex:
            print(f"  ! resolve失敗 {e['href']}: {ex}", file=sys.stderr)
            resolve_error = True
        if body and not e["date"]:  # 索引に日付が無い少数例は本文冒頭から補う
            e["date"] = _legacy_date(body[:500])
        row = fetch_and_record({
            "base": base, "title": e["title"], "date": e["date"],
            "page_url": e["href"], "pdf_url": pdf_url, "html_text": body,
            "thin_chars": _LEGACY_THIN_CHARS,
            "resolve_error": resolve_error, "log_date": True,
        }, "keidanren", out_dir, today, skip_existing)
        if row["status"] in ("ok", "html_text"):
            taken += 1
        rows.append(row)
    if skipped:
        print(f"  （catalog 既収のためスキップ: {skipped} 件）")
    return rows


# ------------------------------------------------------------------ 連合アダプタ
#
# 連合(jtuc-rengo)は WordPress のテーマ別サイト。中核は「政策・制度 要求と提言」で、
# 分野別セクション(page-3-2〜30)の本文HTMLが主体・PDFは少数（大半 2020 digest）。
# リコネ結論(§1.7): PDF豊富なのは経団連だけ → 連合は「本文HTML主体＋少数PDF」。
#   - 分野別セクション → extract_article_text で本文を .txt に（status=html_text）。
#     field_tags は一覧の分野ラベル（経済政策/税制改革/…）由来で良質、title はページ h1。
#   - PDF → そのまま取得。日付は URL パス /uploads/YYYY/MM/ 由来（月まで→ -01 補完）。
#   - date/doc_type は弱い（提言本体は版全体で1発行、個別日付なし）→ 要人手レビュー。
#
# ★Phase 11 の知見（2つの日付の落とし穴・catalog は手動訂正済／再収集時は上書き注意）:
#   (1) teigen 節は date="" のまま出る。実体は living「デジタル政策集」で節ごとに更新時点が
#       異なる。全文の最新の権威的確認は 2024-07-19（連合中執確認まで反映済版）＝これを基準に、
#       後日の確定過去事象を明示参照する節のみ その事象月の下限日にスタンプ（ハイブリッド）。
#   (2) digest PDF の URL パス日付は信用不可。連合は /uploads/2020/05/ の**同一URLで2025改訂版に
#       差し替え**ており、パス由来の 2020-05 は実体（本文「第95回中央委員会確認/2025.5.28」）と
#       5年ズレていた。再収集する場合は本文の改訂表記を確認し catalog の date を維持/訂正すること。

RENGO_BASE = "https://www.jtuc-rengo.or.jp"
RENGO_TEIGEN = f"{RENGO_BASE}/activity/seisaku_jitsugen/teigen/"


def _sanitize_stem(name: str) -> str:
    """ファイル名 stem を ASCII 安全化（日本語等は落とす）。空なら 'doc'。"""
    s = re.sub(r"[^A-Za-z0-9_-]+", "", Path(name).stem).strip("_-")
    return s or "doc"


def rengo_teigen_index() -> list[dict]:
    """teigen トップを解析し、分野別セクション(本文HTML)と PDF のエントリを返す。

    - セクションは page-3/page-3-N（Nはセクション番号）。同一Nへの複数リンクは
      文書順の**初出**を採る（初出=正規ナビ＝分野名がクリーン。後続は重複で表記揺れ）。
    - PDF は /uploads/YYYY/MM/ から日付を復元。
    """
    soup = BeautifulSoup(_get(RENGO_TEIGEN).text, "html.parser")
    entries, seen_sec, seen_pdf = [], set(), set()
    for a in soup.find_all("a", href=True):
        href = urljoin(RENGO_TEIGEN, a["href"])
        text = " ".join(a.get_text().split())
        m = re.search(r"/teigen/page-3/page-3-(\d+)/?$", href)
        if m:
            n = int(m.group(1))
            if n in seen_sec or not text:
                continue  # 初出のクリーンな分野ラベルのみ採用
            seen_sec.add(n)
            entries.append({"kind": "html", "num": f"{n:02d}", "href": href,
                            "field": text, "title": text, "date": ""})
        elif href.lower().endswith(".pdf") and href not in seen_pdf:
            seen_pdf.add(href)
            mp = re.search(r"/uploads/(\d{4})/(\d{2})/", href)
            date = f"{mp.group(1)}-{mp.group(2)}-01" if mp else ""
            stem = _sanitize_stem(href.rsplit("/", 1)[-1])
            num = f"{mp.group(1)}{mp.group(2)}_{stem}" if mp else stem
            entries.append({"kind": "pdf", "num": num, "href": href,
                            "field": "", "title": text or Path(href).stem, "date": date})
    return entries


def collect_rengo(years: list[int] | None, limit: int | None,
                  skip_existing: bool = False) -> list[dict]:
    """連合 teigen を収集（years は未使用＝年インデックスを持たないため）。"""
    out_dir = _out_dir("rengo")
    rows, taken = [], 0
    today = _date.today().isoformat()

    def _html(href: str):
        """分野別セクションの本文。h1 があればタイトルに採用する。"""
        soup = BeautifulSoup(_get(href).text, "html.parser")
        h1 = soup.find("h1")
        title = " ".join(h1.get_text().split()) if (h1 and h1.get_text(strip=True)) else None
        return extract_article_text(str(soup)), title

    for e in rengo_teigen_index():
        if limit and taken >= limit:
            break
        is_pdf = e["kind"] == "pdf"
        row = fetch_and_record({
            "base": f"rengo_{'teigen_' if not is_pdf else ''}{e['num']}",
            "title": e["title"], "date": e["date"], "field_tags": e["field"],
            "page_url": e["href"], "pdf_url": e["href"] if is_pdf else None,
            "html_text": (lambda href=e["href"]: _html(href)) if not is_pdf else None,
        }, "rengo", out_dir, today, skip_existing)
        if row["status"] in ("ok", "html_text"):
            taken += 1
        rows.append(row)
    return rows


# ------------------------------------------------------------------ 日商アダプタ
#
# 日商(jcci)の政策提言アーカイブ。一覧は /news/recommendations/index01〜04（news形式・
# `ul.m-news-list` に日付/タイトル/分野タグ）。詳細は /news/recommendations/[indexNN/]YYYY/*.html。
# リコネ結論（初期の「PDF 0」を訂正）: 政策提言の詳細ページは**実際の意見書/要望をPDFで持つ**
# （HTML本文は短い公表要約）→ 日商は経団連型の**PDF主体**。PDFが無いページのみ HTML本文を .txt 化。
#   - URL の時刻部（YYYY/MMDDhhmmss.html）で doc_id を一意化（同日複数提言があるため日付では不足）。
#   - 詳細に複数PDF（本文＋別紙/概要）がある場合は全て取得し _1/_2 で連番（内容を落とさない）。
#   - 日付は一覧の「YYYY年MM月DD日」由来。分野タグはカテゴリページ由来で疎（要人手レビュー）。

JCCI_BASE = "https://www.jcci.or.jp"
JCCI_INDEXES = [f"{JCCI_BASE}/news/recommendations/index{i:02d}/" for i in range(1, 5)]
# 一覧タグのうち「分野」でなく文書種別/汎用ラベルなもの（field_tags から除外）。
_JCCI_GENERIC_TAGS = {"政策提言", "ニュース", "会頭コメント", "日商", "調査・研究"}
# 詳細URL: /news/recommendations/[indexNN/]YYYY/<stem>.html
_JCCI_DETAIL_RE = re.compile(r"/news/recommendations/(?:index\d+/)?(20\d\d)/(\d+)\.html$")


def _quoted_title(text: str) -> str | None:
    """文中の鉤括弧タイトルを返す。外側「」を貪欲に取り（内側『』のネストを保持）、
    無ければ『』。どちらも無ければ None。"""
    m = re.search(r"「(.+)」", text) or re.search(r"『(.+)』", text)
    return m.group(1) if m else None


def nissho_index() -> list[dict]:
    """index01〜04 を横断し、提言詳細ページのエントリを URL で重複排除して返す。

    同一提言が複数のカテゴリページに出るため、初出を基準にマージ（分野タグは汎用でない
    ものを優先採用）。戻り値の各エントリ: url/year/stem/date/title/field。
    """
    byurl: dict[str, dict] = {}
    for idx in JCCI_INDEXES:
        soup = BeautifulSoup(_get(idx).text, "html.parser")
        ul = soup.find("ul", class_="m-news-list")
        if not ul:
            continue
        for li in ul.find_all("li", recursive=False):
            a = li.find("a", href=True)
            if not a:
                continue
            url = urljoin(JCCI_BASE, a["href"])
            m = _JCCI_DETAIL_RE.search(url)
            if not m:
                continue  # 提言アーカイブの詳細ページのみ（news/comment ラッパは除外）
            txt = " ".join(li.get_text().split())
            dm = re.match(r"(20\d\d)年(\d{1,2})月(\d{1,2})日", txt)
            date = f"{dm.group(1)}-{int(dm.group(2)):02d}-{int(dm.group(3)):02d}" if dm else ""
            title = _quoted_title(txt) or txt
            tag_el = li.find(class_="m-news-list__tag")
            tag = tag_el.get_text(strip=True).lstrip("# ").strip() if tag_el else ""

            e = byurl.setdefault(url, {"url": url, "year": m.group(1), "stem": m.group(2),
                                       "date": date, "title": title, "field": ""})
            if not e["date"] and date:
                e["date"] = date
            if tag and tag not in _JCCI_GENERIC_TAGS and not e["field"]:
                e["field"] = tag  # 分野カテゴリを優先採用
    return list(byurl.values())


def nissho_detail(url: str) -> tuple[list[str], str, str]:
    """詳細ページを取得し (本文PDFのURL群, タイトル, HTML本文テキスト) を返す。

    PDF は本文コンテナ内のみ探索（サイト共通ナビの誤検出回避）。タイトルは h1/h2 の
    「」内を優先。本文テキストは PDF が無い場合のフォールバック用。
    """
    soup = BeautifulSoup(_get(url).text, "html.parser")
    node = _main_node(soup)
    pdfs: list[str] = []
    for a in node.find_all("a", href=True):
        if a["href"].lower().endswith(".pdf"):
            pu = urljoin(url, a["href"])
            if pu not in pdfs:
                pdfs.append(pu)
    h = node.find(["h1", "h2"]) or soup.find("title")
    htext = " ".join(h.get_text().split()) if h else ""
    title = _quoted_title(htext) or htext
    body = extract_article_text(str(soup))
    return pdfs, title, body


def collect_nissho(years: list[int] | None, limit: int | None,
                   skip_existing: bool = False) -> list[dict]:
    """日商 政策提言アーカイブを収集（years は未使用＝日付索引ではないため）。"""
    out_dir = _out_dir("nissho")
    rows, taken = [], 0
    today = _date.today().isoformat()
    for e in nissho_index():
        if limit and taken >= limit:
            break
        base = f"nissho_{e['year']}_{e['stem']}"
        common = {"date": e["date"], "field_tags": e["field"], "page_url": e["url"]}
        try:
            pdfs, dtitle, body = nissho_detail(e["url"])
        except Exception as ex:
            print(f"  ! detail失敗 {e['url']}: {ex}", file=sys.stderr)
            rows.append(fetch_and_record({"base": base, "title": e["title"], **common,
                                          "resolve_error": True, "error_ext": ".html"},
                                         "nissho", out_dir, today, skip_existing))
            continue
        title = dtitle or e["title"]

        if pdfs:  # PDF本文あり（複数なら _1/_2 …で全取得）
            got = False
            for i, pu in enumerate(pdfs, 1):
                suffix = f"_{i}" if len(pdfs) > 1 else ""
                row = fetch_and_record({"base": base + suffix, "title": title, **common,
                                        "pdf_url": pu}, "nissho", out_dir, today, skip_existing)
                got = got or row["status"] == "ok"
                rows.append(row)
            if got:
                taken += 1
        else:  # PDF無し → HTML本文をテキスト抽出（detail で取得済）
            row = fetch_and_record({"base": base, "title": title, **common,
                                    "html_text": body}, "nissho", out_dir, today, skip_existing)
            rows.append(row)
            if row["status"] == "html_text":
                taken += 1
    return rows


# -------------------------------------------------------------------- 政府アダプタ
#
# 政府は単一インデックスが無く府省横断で分散（設計§1.2で最難と判断）。範囲は
# **C（諮問会議・規制改革のとりまとめ/答申）主 ＋ A（財政審の建議）従** に確定済。
# 3サブ系統をそれぞれ「成果文書（提言性の高い本文）」に絞って収集する（生議事録は §1.2 で後回し）:
#   - cefp  経済財政諮問会議: 取りまとめ資料ページの**骨太方針**(経済財政運営と改革の基本方針)。
#           2025は直PDF、2018-2024はHTML詳細→ *_basicpolicies_ja.pdf（本文, 概要/PR資料/英語版は除外）。
#   - kisei 規制改革推進会議: 答申等ページの**裸日付PDF** opinion/YYMMDD.pdf（答申/中間答申本文）。
#           point/main/initiatives/_N（概要・別紙・分割版）は除外。日付は6桁stem=20YYMMDD。
#   - dsgl デジタル社会推進標準ガイドライン DS-920（生成AIの調達・利活用に係るガイドライン・デジタル社会推進会議幹事会決定）:
#           版ごとのお知らせページの本文 PDF（*_guideline_01.pdf）。概要・英語版・見え消し版は採らない。新しい版はページを足す。
#   - juten デジタル社会の実現に向けた重点計画（閣議決定）: 現行と過去資料のページの「本文」PDF（統合版・概要は採らない）。2024 年版から。
#   - seicho 日本成長戦略（閣議決定）と戦略17分野の官民投資ロードマップ（日本成長戦略本部決定）: 内閣官房の一覧ページの
#           pdf/jgsYYYY.pdf・pdf/rmYYYY.pdf（本文）。英語版・概要・参考資料は採らない。日付は直前の「＜…決定（令和…）＞」。
#   - aigl AI事業者ガイドライン（総務省・経済産業省）: 総務省の掲載ページ（Shift_JIS）の本編を全版・別添は最新版だけ。
#           経済産業省の PDF は WAF の JS チャレンジ＝突破しない＝同じ PDF を載せている総務省から取る。日付は版の見出しの
#           「【AI事業者ガイドライン第1.2版（令和8年3月31日 公表）】」。見え消し版・概要・英語版・チェックリスト等は採らない。
#   - zaiseishin 財政制度等審議会: 答申・報告ページの**建議**リンク→詳細ページ先頭PDF(=01.pdf=建議本文)。
#           02+（概要・参考資料）は本文でないので採らない。日付は詳細dir zaiseiaYYYYMMDD 由来。
#   - zeicho 政府税制調査会: 現行サイトは議事録/会議資料のみで答申アーカイブが無い →
#           §1.2「生議事録は後回し・成果文書優先」に従い**今回はスキップ**（後日 議事録路を検討）。
# 全て org=gov / org_type=政府。全PDFはテキスト抽出良好・スキャンPDF無しを収集スパイクで確認済。

CEFP_CABINET = "https://www5.cao.go.jp/keizai-shimon/kaigi/cabinet/cabinet-index.html"
KISEI_REPORT = "https://www8.cao.go.jp/kisei-kaikaku/kisei/publication/p_report.html"
DSGL_PAGES = (  # DS-920 の版ごとのお知らせページ（初版 2025-05-27・第 2.0 版 2026-06-12）
    "https://www.digital.go.jp/news/3579c42d-b11c-4756-b66e-3d3e35175623",
    "https://www.digital.go.jp/news/decb64eb-f26e-41cb-8d37-f3dd173108b8",
)
JUTEN_PAGES = ("https://www.digital.go.jp/policies/priority-policy-program",
               "https://www.digital.go.jp/policies/priority-policy-program-past")
JUTEN_FROM = "20240101"  # 2021〜2023 年版は本文・工程表・別冊を 1 本にまとめた別の型（範囲外）
SEICHO_INDEX = "https://www.cas.go.jp/jp/seisaku/nipponseichosenryaku/index.html"
SEICHO_DOCS = {"jgs": ("日本成長戦略", "閣議決定"),
               "rm": ("戦略17分野における「主要な製品・技術等」の官民投資ロードマップ", "日本成長戦略本部決定")}
AIGL_INDEX = "https://www.soumu.go.jp/main_sosiki/kenkyu/ai_network/02ryutsu20_04000019.html"
ZAISEISHIN_REPORT = ("https://www.mof.go.jp/about_mof/councils/fiscal_system_council/"
                     "sub-of_fiscal_system/report/index.html")


def _wareki_to_iso(text: str) -> str:
    """文中の和暦日付（令和/平成 N年M月D日）を最初の1件だけ ISO(YYYY-MM-DD)へ。無ければ空。"""
    m = re.search(r"(令和|平成)\s*(元|\d+)\s*年\s*(\d+)\s*月\s*(\d+)\s*日", text)
    if not m:
        return ""
    era, y, mo, d = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
    yy = 1 if y == "元" else int(y)
    year = (2018 + yy) if era == "令和" else (1988 + yy)  # R1=2019, H1=1989
    return f"{year}-{mo:02d}-{d:02d}"


def gov_cefp_index() -> list[dict]:
    """CEFP 取りまとめページから骨太方針(経済財政運営と改革の基本方針)エントリを返す。

    タイトルに西暦年を持つものだけ採用（ナビの honebuto-index は年が無く自然に除外）。
    2025は直PDF、他年は HTML詳細（本文PDFは download 時に resolve）。
    日付: 本文テキストの和暦優先→ href の decisionMMDD→年のみ(-06-01)。
    """
    soup = BeautifulSoup(_get(CEFP_CABINET).text, "html.parser")
    entries, seen = [], set()
    for a in soup.find_all("a", href=True):
        txt = " ".join(a.get_text().split())
        my = re.search(r"経済財政運営と改革の基本方針\s?(\d{4})", txt)
        if not my:
            continue
        year = my.group(1)
        if year in seen:
            continue
        seen.add(year)
        href = urljoin(CEFP_CABINET, a["href"])
        iso = _wareki_to_iso(txt)
        if not iso:
            md = re.search(r"decision(\d{2})(\d{2})", href)
            iso = f"{year}-{md.group(1)}-{md.group(2)}" if md else f"{year}-06-01"
        entries.append({
            "source": "cefp", "num": year, "title": txt, "date": iso,
            "doc_type": "方針",
            "pdf_url": href if href.lower().endswith(".pdf") else None,
            "html_url": None if href.lower().endswith(".pdf") else href,
        })
    return entries


def gov_kisei_index() -> list[dict]:
    """規制改革 答申等ページから裸日付PDF(答申/中間答申本文)を返す。"""
    soup = BeautifulSoup(_get(KISEI_REPORT).text, "html.parser")
    pat = re.compile(r"/opinion/(\d{6})\.pdf$")
    entries, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = urljoin(KISEI_REPORT, a["href"])
        m = pat.search(href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        stem = m.group(1)  # YYMMDD（西暦下2桁）
        iso = f"20{stem[:2]}-{stem[2:4]}-{stem[4:6]}"
        title = " ".join(a.get_text().split())
        title = re.sub(r"\s*（PDF形式.*$", "", title)  # 「（PDF形式:…KB）」を除去
        entries.append({
            "source": "kisei", "num": stem, "title": title, "date": iso,
            "doc_type": "答申" if "答申" in title else "提言",
            "pdf_url": href, "html_url": None,
        })
    return entries


def gov_zaiseishin_index() -> list[dict]:
    """財政審 答申・報告ページから建議エントリ（詳細dirが西暦8桁=2019年以降）を返す。

    建議本文は詳細ページの先頭PDF(=01.pdf)を download 時に resolve。dir名 zaiseiaYYYYMMDD が
    西暦8桁のものに限定（それ以前は和暦6桁dirで混在・件数はA系目安8で足りるため対象外）。
    """
    soup = BeautifulSoup(_get(ZAISEISHIN_REPORT).text, "html.parser")
    pat = re.compile(r"/report/zaiseia(\d{8})/")
    entries, seen = [], set()
    for a in soup.find_all("a", href=True):
        txt = " ".join(a.get_text().split())
        if "建議" not in txt:
            continue
        href = urljoin(ZAISEISHIN_REPORT, a["href"])
        m = pat.search(href)
        if not m or m.group(1) in seen:
            continue
        seen.add(m.group(1))
        ymd = m.group(1)
        entries.append({
            "source": "zaiseishin", "num": ymd, "title": txt,
            "date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}", "doc_type": "建議",
            "pdf_url": None, "html_url": href,
        })
    return entries


def _inno_body_pdf(soup: BeautifulSoup, page_url: str) -> tuple[str | None, str | None]:
    """イノベーション小委員会の報告のページから (本文 PDF の URL, 題)。通信しない（test_common が決まった HTML で確かめる）。

    本文＝リンクの文字から「（PDF形式：…）」を除いたものが「…中間とりまとめ」か「…中間とりまとめ（本文）」の PDF
    （年版で書き方が違う＝2026 年版は 1 本だけで（本文）が無く、2025 年版は（本文）と（参考資料）が並ぶ・2026-11-14 に確認）。
    ちょうど 1 本のときだけ返す（0 本・2 本以上は None＝html_only で catalog に残る＝気づける・推定で選ばない）。
    題＝<title> から「（METI/経済産業省）」を除いたもの（分科会の名前が年で違う＝ページのとおりに）。読めなければ None。"""
    bodies = set()
    for a in soup.find_all("a", href=True):
        t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", a.get_text()))
        t = re.sub(r"\(PDF形式:[^)]*\)$", "", t)
        if a["href"].lower().endswith(".pdf") and re.search(r"中間とりまとめ(\(本文\))?$", t):
            bodies.add(urljoin(page_url, a["href"]))
    title = " ".join(soup.title.get_text().split()) if soup.title else ""
    title = title[:-len("（METI/経済産業省）")].strip() if title.endswith("（METI/経済産業省）") else ""
    if len(bodies) > 1:
        print(f"  ! 本文らしい PDF が {len(bodies)} 本＝選ばない: {page_url} {sorted(bodies)}", file=sys.stderr)
    return (bodies.pop() if len(bodies) == 1 else None), (title if title.endswith("中間とりまとめ") else None)


def _gov_resolve_pdf(source: str, html_url: str, entry: dict | None = None) -> str | None:
    """HTML詳細ページから本文PDFのURLを返す（source別ロジック）。無ければ None。
    entry を渡すと、ページから読める題で entry["title"] を置き換える系統がある（inno）。"""
    soup = BeautifulSoup(_get(html_url).text, "html.parser")
    if source == "inno":
        pdf, name = _inno_body_pdf(soup, html_url)
        if entry is not None and name:
            entry["title"] = f"{name}（{_reiwa(entry['date'])}）"
        return pdf
    if source == "cefp":
        pdfs = [urljoin(html_url, a["href"]) for a in soup.find_all("a", href=True)
                if a["href"].lower().endswith(".pdf")]
        honbun = [p for p in pdfs if p.lower().endswith("basicpolicies_ja.pdf")]
        if honbun:
            return honbun[0]
        # フォールバック: 日本語で概要/英語でない最初のPDF
        for p in pdfs:
            pl = p.lower()
            if "summary" not in pl and "_en" not in pl and "shiryo" not in pl:
                return p
        return pdfs[0] if pdfs else None
    # zaiseishin: 本文コンテナ内の先頭PDF(=01.pdf=建議本文)
    node = _main_node(soup)
    for a in node.find_all("a", href=True):
        if a["href"].lower().endswith(".pdf"):
            return urljoin(html_url, a["href"])
    return None


# --- AI・デジタル改革の決定文書（B26・2026-10-02 追加＝収録拡充計画_AI・デジタル改革の決定文書.md）
#   - dgk    デジタル行財政改革会議: 一覧ページの「会議決定」節の各項目から「本文」の PDF だけを採る
#            （概要は採らない）。日付は項目の和暦（「（令和８年７月７日デジタル行財政改革会議決定）」）。
#   - aiplan 人工知能基本計画: 内閣府の一覧ページの本文 PDF（aiplan_YYYYMMDD.pdf）だけを採る
#            （概要 aiplan_g_*・英訳 *_eng_*/*_en_* は採らない）。改定前の版も残す。
#            一覧のリンク文字は版を問わず「人工知能基本計画」＝版を見分ける副題は本文 1 頁目から取る。
# 会議体の事務局が移ると一覧ページの URL が変わる＝更新チェックの失敗で気づき、URL を直す。
# source_url は取得時の URL のまま（出典は取得時点の事実＝後から書き換えない）。
# 後継の会議体の決定文書は、同じ形の一覧（見出し＋「本文」リンク＋和暦の決定日）なら
# _kaigi_kettei_index に URL と見出しを渡す索引関数を GOV_SOURCES に足すだけで採れる。

DGK_INDEX = "https://www.cas.go.jp/jp/seisaku/digital_gyozaikaikaku/index.html"
AIPLAN_INDEX = "https://www8.cao.go.jp/cstp/ai/ai_plan/ai_plan.html"

# ファイル名の接尾辞（gov_dgk_<決定年><接尾辞>）。取りまとめは決定年だけ・同じ年の他の決定は文書の種類で区別する。
DGK_SUFFIX = [("データ利活用制度", "data"), ("共通基盤", "kiban"), ("ライフライン", "lifeline"),
              ("取りまとめ", ""), ("とりまとめ", "")]


def _kaigi_kettei_index(page_url: str, heading: str, source: str,
                        suffixes: list[tuple[str, str]]) -> list[dict]:
    """会議の一覧ページの「<heading>」節（直後の ul）から、各項目の「本文」PDF を返す。

    項目＝「<文書名>（概要（PDF…）／本文（PDF…））（令和N年M月D日<会議名>決定）」の形。
    本文リンクが無い項目は採らない（概要だけの決定は本文が別にある＝見落としを出力で示す）。
    接尾辞が決まらない文書名はエラーで止める（ファイル名を推測で作らない）。
    """
    soup = BeautifulSoup(_get(page_url).text, "html.parser")
    h = soup.find(lambda t: t.name in ("h2", "h3", "h4") and t.get_text(strip=True) == heading)
    if h is None:
        raise RuntimeError(f"{page_url}: 見出し「{heading}」が見つからない（一覧ページの移転・改装）")
    ul = h.find_next("ul")
    entries, seen = [], set()
    for li in ul.find_all("li"):
        text = " ".join(li.get_text().split())
        honbun = [a for a in li.find_all("a", href=True)
                  if a.get_text(strip=True).startswith("本文") and a["href"].lower().endswith(".pdf")]
        if not honbun:
            print(f"  – 本文リンク無し（採らない）: {text[:50]}", file=sys.stderr)
            continue
        title = text.split("（", 1)[0].strip()
        iso = _wareki_to_iso(text)
        if not iso:
            raise RuntimeError(f"{page_url}: 決定日（和暦）が読めない: {text[:60]}")
        suffix = next((s for kw, s in suffixes if kw in title), None)
        if suffix is None:
            raise RuntimeError(f"{page_url}: ファイル名の接尾辞が未定義の文書: {title}"
                               f"（{source} の接尾辞の表に足す）")
        num = iso[:4] + suffix
        if num in seen:
            raise RuntimeError(f"{page_url}: ファイル名が重複: gov_{source}_{num}（{title}）")
        seen.add(num)
        entries.append({
            "source": source, "num": num, "title": title, "date": iso, "doc_type": "方針",
            "pdf_url": urljoin(page_url, honbun[0]["href"]), "html_url": None,
        })
    return entries


def gov_dgk_index() -> list[dict]:
    """デジタル行財政改革会議の会議決定（取りまとめ・基本方針・整備計画）の本文 PDF を返す。"""
    return _kaigi_kettei_index(DGK_INDEX, "会議決定", "dgk", DGK_SUFFIX)


def gov_aiplan_index() -> list[dict]:
    """人工知能基本計画の本文 PDF（aiplan_YYYYMMDD.pdf）を全版返す。日付は直前の段落の和暦（無ければ stem）。"""
    soup = BeautifulSoup(_get(AIPLAN_INDEX).text, "html.parser")
    pat = re.compile(r"(?:^|/)aiplan_(\d{8})\.pdf$")
    entries, seen = [], set()
    for a in _main_node(soup).find_all("a", href=True):
        m = pat.search(a["href"])
        if not m or m.group(1) in seen:
            continue
        ymd = m.group(1)
        seen.add(ymd)
        p = a.find_previous("p")
        iso = _wareki_to_iso(p.get_text()) if p else ""
        if not iso:
            iso = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        entries.append({
            "source": "aiplan", "num": ymd, "title": "人工知能基本計画", "date": iso,
            "doc_type": "方針", "pdf_url": urljoin(AIPLAN_INDEX, a["href"]), "html_url": None,
            "title_from_pdf": True,
        })
    return entries


def gov_dsgl_index() -> list[dict]:
    """DS-920（行政の進化と革新のための生成AIの調達・利活用に係るガイドライン）の本文 PDF を版ごとに返す。
    日付は本文 PDF の名前の YYYYMMDD＝表紙の決定日（初版・第 2.0 版で一致を確認）。"""
    pat = re.compile(r"/(\d{8})_resources_standard_guidelines_guideline_01\.pdf$")
    entries, seen = [], set()
    for page in DSGL_PAGES:
        soup = BeautifulSoup(_get(page).text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = urljoin(page, a["href"])
            m = pat.search(href)
            txt = re.sub(r"\s*（PDF.*$", "", " ".join(a.get_text().split()))
            if not m or m.group(1) in seen or not txt.startswith("行政の進化と革新のための生成AIの調達"):
                continue
            ymd = m.group(1)
            seen.add(ymd)
            y, mo, d = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
            entries.append({
                "source": "dsgl", "num": ymd, "title": f"{txt}（DS-920・{y}年{mo}月{d}日 デジタル社会推進会議幹事会決定）",
                "date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}", "doc_type": "方針", "pdf_url": href, "html_url": None,
            })
    return entries


def gov_juten_index() -> list[dict]:
    """デジタル社会の実現に向けた重点計画（閣議決定）の本文 PDF（リンクの文字列が「本文」）を年版ごとに返す。"""
    pat = re.compile(r"/(\d{8})_policies_priority_outline_\d+\.pdf$")
    entries, seen = [], set()
    for page in JUTEN_PAGES:
        soup = BeautifulSoup(_get(page).text, "html.parser")
        for a in soup.find_all("a", href=True):
            href = urljoin(page, a["href"])
            m = pat.search(href)
            txt = " ".join(a.get_text().split())
            if not m or not txt.startswith("本文") or m.group(1) in seen or m.group(1) < JUTEN_FROM:
                continue
            ymd = m.group(1)
            seen.add(ymd)
            y, mo, d = int(ymd[:4]), int(ymd[4:6]), int(ymd[6:8])
            entries.append({
                "source": "juten", "num": ymd, "title": f"デジタル社会の実現に向けた重点計画（令和{y - 2018}年{mo}月{d}日閣議決定）",
                "date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}", "doc_type": "方針", "pdf_url": href, "html_url": None,
            })
    return entries


def gov_seicho_index() -> list[dict]:
    """日本成長戦略（閣議決定）と官民投資ロードマップ（本部決定）の本文 PDF を返す。日付と決定主体は、リンクの前の
    「＜閣議決定（令和８年７月２１日）＞」「＜日本成長戦略本部決定（令和８年７月２１日）＞」から読む。"""
    soup = BeautifulSoup(_get(SEICHO_INDEX).text, "html.parser")
    pat = re.compile(r"/pdf/(jgs|rm)(\d{4})\.pdf$")
    entries, seen = [], set()
    for a in soup.find_all("a", href=True):
        href = urljoin(SEICHO_INDEX, a["href"])
        m = pat.search(href)
        if not m or (m.group(1), m.group(2)) in seen:
            continue
        kind, year = m.group(1), m.group(2)
        title, decided = SEICHO_DOCS[kind]
        prev = a.find_previous(string=re.compile(decided + r"（"))
        iso = _wareki_to_iso(prev.replace(decided, "") if prev else "")
        if not iso or not iso.startswith(year):
            continue  # 決定日が読めない版は採らない（推定しない）
        seen.add((kind, year))
        y, mo, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
        entries.append({
            "source": "seicho", "num": f"{kind}{year}", "date": iso, "doc_type": "方針",
            "title": f"{title}（令和{y - 2018}年{mo}月{d}日{decided}）", "pdf_url": href, "html_url": None,
        })
    return entries


def gov_aigl_index() -> list[dict]:
    """AI事業者ガイドラインの本編（全版）と別添（最新版だけ＝旧版の別添は似た手引きが並ぶため）。"""
    soup = BeautifulSoup(_get(AIGL_INDEX).content.decode("cp932", errors="replace"), "html.parser")
    text = " ".join(soup.get_text(" ").split())
    date_of = {v: _wareki_to_iso(d) for v, d in
               re.findall(r"【AI事業者ガイドライン第([\d.]+)版（(令和[^）]*?日)\s*公表）】", text)}
    found = []
    for a in soup.find_all("a", href=True):
        t = " ".join(a.get_text().split())
        m = re.fullmatch(r"「AI事業者ガイドライン（第([\d.]+)版）」(本編|別添)", t)
        if not m or not a["href"].lower().endswith(".pdf"):
            continue
        ver, part = m.group(1), m.group(2)
        if not date_of.get(ver):
            continue  # 版の公表日が読めないものは採らない（推定しない）
        found.append((ver, part, urljoin(AIGL_INDEX, a["href"])))
    latest = max((tuple(int(x) for x in v.split(".")) for v, p, _ in found if p == "別添"), default=None)
    entries, seen = [], set()
    for ver, part, href in found:
        if part == "別添" and tuple(int(x) for x in ver.split(".")) != latest:
            continue
        key = f"{part}{ver}"
        if key in seen:
            continue
        seen.add(key)
        iso = date_of[ver]
        y, mo, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
        entries.append({
            "source": "aigl", "num": f"{ver.replace('.', '')}{'b' if part == '別添' else ''}_{iso.replace('-', '')}",
            "title": f"AI事業者ガイドライン（第{ver}版）{'別添（付属資料）' if part == '別添' else ''}（令和{y - 2018}年{mo}月{d}日 総務省・経済産業省）",
            "date": iso, "doc_type": "方針", "pdf_url": href, "html_url": None,
        })
    return entries


# --- 科学技術・イノベーションと防衛・デュアルユースの決定文書（2026-11-14 追加＝収録拡充計画_科学技術・イノベーションの
#     決定文書.md）。範囲＝2024 年以降に決まったものと、それより前の決定でも今の版（K Program の第二次ビジョン・SIP の
#     推進費の基本方針・ムーンショット目標の当初の決定）。本文だけ（概要・英訳・参考資料は採らない）。
#   - kihon    第 7 期科学技術・イノベーション基本計画（閣議決定）。日付は掲載ページの閣議案件のリンクの和暦。
#   - togo     統合イノベーション戦略（2024 年版から）。一覧のリンク「統合イノベーション戦略YYYY（YYYY年M月D日閣議決定）」
#              → 年のページの【全体版】。
#   - moonshot ムーンショット目標の決定文書。目標のページのリンク「目標N（決定主体、令和…決定）」＝日付と決定主体はここから。
#              5 年目評価の後の改定（ms_haihuiNNN/ の PDF＝題は「5年目評価について（目標N）」）も入れる＝目標の変遷を追える。
#   - inno     産業構造審議会 イノベーション小委員会の中間とりまとめ（経済産業省＝HOST_RULES）。一覧の「YYYY年M月D日 中間
#              とりまとめ」→ 報告のページの本文 PDF（_inno_body_pdf）。一覧は新着の確認でも取る・報告のページと PDF は取込のときだけ。
#   - kprog・gsc・sip・bridge・aifors  決定日が掲載ページに書かれていない＝PINNED_GOV（表紙で確かめた決定日）。
# 新しい系統の文書は、取った PDF の 1 頁目に決定日が載っていて、それより後の日付が載っていないことを確かめる（_cover_date_ok
# ＝同じ名前のまま改正版に差し替わったら止まる・表を直す合図）。掲載ページからリンクが消えても止まる。

KIHON_PAGE = "https://www8.cao.go.jp/cstp/kihonkeikaku/index7.html"
TOGO_INDEX = "https://www8.cao.go.jp/cstp/tougosenryaku/index.html"
TOGO_FROM = 2024
MOONSHOT_TARGET = "https://www8.cao.go.jp/cstp/moonshot/target.html"
INNO_INDEX = "https://www.meti.go.jp/shingikai/sankoshin/sangyo_gijutsu/innovation/index.html"
INNO_FROM = 2024

# 系統 → [(num, 掲載ページ, PDF のリンク〔ページからの相対〕, 題, 決定日〔表紙の最終改正の日〕, 題の日付の後ろ〔決定主体〕)]。2026-11-14 に掲載ページと表紙で確認。
# GSC のフラッグシップ拠点整備に関する基本計画は表紙が「令和8年9月」で日が無い＝入れない（推定しない）。
PINNED_GOV: dict[str, list[tuple[str, str, str, str, str, str]]] = {
    "kprog": [
        ("vision2_20230828", "https://www8.cao.go.jp/cstp/anzen_anshin/kprogram.html", "siryo1.pdf",
         "経済安全保障重要技術育成プログラム 研究開発ビジョン（第二次）", "2023-08-28", " 経済安全保障推進会議・統合イノベーション戦略推進会議決定"),
        ("vision2_20250307", "https://www8.cao.go.jp/cstp/anzen_anshin/kprogram.html", "2_vision2-kaitei.pdf",
         "経済安全保障重要技術育成プログラム 研究開発ビジョン（第二次）一部改定", "2025-03-07", " 経済安全保障推進会議・統合イノベーション戦略推進会議決定"),
        ("unyo_20220916", "https://www8.cao.go.jp/cstp/anzen_anshin/kprogram.html", "unyo-hyouka.pdf",
         "経済安全保障重要技術育成プログラムの運用・評価指針", "2022-09-16", " 内閣官房・内閣府"),
    ],
    "gsc": [
        ("kihonhoushin_20240829", "https://www8.cao.go.jp/cstp/campus/index.html", "kihonhoushin.pdf",
         "グローバル・スタートアップ・キャンパス構想 基本方針", "2024-08-29", " 統合イノベーション戦略推進会議決定"),
        ("senkou_20250610", "https://www8.cao.go.jp/cstp/campus/index.html", "senkoukatsudou_jisshi.pdf",
         "グローバル・スタートアップ・キャンパス構想 先行的活動に関する実施方針", "2025-06-10", " 内閣官房グローバル・スタートアップ・キャンパス構想推進室長決定"),
        ("unei_20251107", "https://www8.cao.go.jp/cstp/campus/index.html", "management_corporation.pdf",
         "グローバル・スタートアップ・キャンパス構想の運営法人等について", "2025-11-07", " 内閣官房GSC構想推進室長・内閣府科学技術・イノベーション推進事務局長決定"),
        ("security_20260917", "https://www8.cao.go.jp/cstp/campus/index.html", "kenkyu_taiou.pdf",
         "グローバル・スタートアップ・キャンパス（GSC）構想における研究セキュリティ・研究インテグリティ等の対応方針", "2026-09-17", " 内閣官房GSC構想推進室長・内閣府科学技術・イノベーション推進事務局長決定"),
        ("chizai_20260917", "https://www8.cao.go.jp/cstp/campus/index.html", "chizai_matters.pdf",
         "グローバル・スタートアップ・キャンパス（GSC）構想における知財関係の対応方針", "2026-09-17", " 内閣官房GSC構想推進室長・内閣府科学技術・イノベーション推進事務局長決定"),
        ("ipmgmt_20260917", "https://www8.cao.go.jp/cstp/campus/index.html", "chizai_management.pdf",
         "グローバル・スタートアップ・キャンパス（GSC）構想における知的財産マネジメントに係る基本方針", "2026-09-17", " 内閣官房GSC構想推進室長・内閣府科学技術・イノベーション推進事務局長決定"),
    ],
    "sip": [
        ("suishinhi_20221223", "https://www8.cao.go.jp/cstp/gaiyo/sip/overview.html", "sipkihonhoushin.pdf",
         "科学技術イノベーション創造推進費に関する基本方針", "2022-12-23", "改正 総合科学技術・イノベーション会議"),
        ("unyo_20241017", "https://www8.cao.go.jp/cstp/gaiyo/sip/overview.html", "sipshishin.pdf",
         "戦略的イノベーション創造プログラム（SIP）運用指針", "2024-10-17", "改正 ガバニングボード"),
        ("hyouka_20241017", "https://www8.cao.go.jp/cstp/gaiyo/sip/overview.html", "sip_evaluation.pdf",
         "戦略的イノベーション創造プログラム（SIP）評価に関する運用指針", "2024-10-17", "改正 ガバニングボード"),
    ],
    "bridge": [
        ("unyo_20261008", "https://www8.cao.go.jp/cstp/bridge/bridge_gaiyo.html", "../prism/unyoshishin_202610.pdf",
         "研究開発とSociety5.0との橋渡しプログラム（BRIDGE）運用指針", "2026-10-08", "最終改正 ガバニングボード"),
    ],
    "aifors": [
        ("20260331", "https://www.mext.go.jp/b_menu/shingi/chousa/shinkou/077/aifors_strategy.html",
         "/content/20260403-mxt_jyohoka01-000048752_1.pdf", "AI for Scienceの推進に向けた基本的な戦略方針", "2026-03-31", " 文部科学省"),
    ],
}


def _reiwa(iso: str) -> str:
    y, mo, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
    return f"令和{y - 2018}年{mo}月{d}日"


def _cover_dates(text: str) -> list[str]:
    """1 頁目の文字（NFKC・空白を除いたもの）にある日付（和暦・西暦）を ISO で全部。"""
    out = []
    for m in re.finditer(r"(令和|平成)(元|\d+)年(\d+)月(\d+)日", text):
        yy = 1 if m.group(2) == "元" else int(m.group(2))
        out.append(f"{(2018 if m.group(1) == '令和' else 1988) + yy}-{int(m.group(3)):02d}-{int(m.group(4)):02d}")
    out += [f"{y}-{int(mo):02d}-{int(d):02d}" for y, mo, d in re.findall(r"(20\d\d)年(\d+)月(\d+)日", text)]
    return out


def _cover_date_ok(pdf_path: Path, iso: str) -> str | None:
    """PDF の 1 頁目に決定日 iso があり、それより後の日付が無いか。問題があれば理由（無ければ None）。"""
    from recommendations.ingest.font_maps import open_pdf  # 取込側と同じ読み方（対応表の欠けた PDF には表を差し込む）
    with open_pdf(pdf_path) as doc:
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", doc[0].get_text()))
    return _dates_problem(_cover_dates(text), iso)


def _dates_problem(dates: list[str], iso: str) -> str | None:
    """1 頁目の日付の並びに決定日 iso があり、それより後の日付が無いか。問題があれば理由（無ければ None）。"""
    if iso not in dates:
        return f"1 頁目に決定日 {iso} が無い（読めた日付 {sorted(set(dates))}）"
    later = sorted(d for d in set(dates) if d > iso)
    return f"1 頁目に決定日より後の日付 {later}＝改正版に差し替わった疑い" if later else None


def _page_links(page: str) -> dict[str, str]:
    """掲載ページのリンク（絶対 URL → リンクの文字）。"""
    soup = BeautifulSoup(_get(page).text, "html.parser")
    return {urljoin(page, a["href"]): " ".join(a.get_text().split()) for a in soup.find_all("a", href=True)}


def _pinned_index(source: str) -> list[dict]:
    """PINNED_GOV の 1 系統。掲載ページにリンクが無ければ止める（移転・差し替え＝表を直す）。"""
    entries, cache = [], {}
    for num, page, href, title, iso, by in PINNED_GOV[source]:
        if page not in cache:
            cache[page] = _page_links(page)
        links = cache[page]
        pdf_url = urljoin(page, href)
        if pdf_url not in links:
            raise RuntimeError(f"{page} に {pdf_url} へのリンクが無い（移転・改正で差し替え＝PINNED_GOV を直す）")
        entries.append({"source": source, "num": num, "title": f"{title}（{_reiwa(iso)}{by}）", "date": iso,
                        "doc_type": SPACE_DOC_TYPE.get(source, "方針"), "pdf_url": pdf_url, "html_url": None,
                        "cover_date": iso})
    return entries


def gov_kihon_index() -> list[dict]:
    """第 7 期科学技術・イノベーション基本計画の本文。リンクの文字「…基本計画 本文」・日付は閣議案件のリンクの和暦。"""
    links = _page_links(KIHON_PAGE)
    honbun = [u for u, t in links.items() if u.lower().endswith(".pdf") and re.search(r"基本計画\s*本文", t)]
    iso = next((_wareki_to_iso(t) for t in links.values() if "閣議案件" in t and _wareki_to_iso(t)), "")
    if len(honbun) != 1 or not iso:
        raise RuntimeError(f"{KIHON_PAGE}: 本文の PDF（{len(honbun)} 本）か閣議決定の日が読めない（ページの改装）")
    return [{"source": "kihon", "num": "7", "date": iso, "doc_type": "方針",
             "title": f"第7期科学技術・イノベーション基本計画（{_reiwa(iso)}閣議決定）",
             "pdf_url": honbun[0], "html_url": None, "cover_date": iso}]


def gov_togo_index() -> list[dict]:
    """統合イノベーション戦略（TOGO_FROM 年版から）の【全体版】PDF。"""
    entries = []
    for page, t in _page_links(TOGO_INDEX).items():
        m = re.fullmatch(r"統合イノベーション戦略(\d{4})\s*[（(](\d{4})年(\d+)月(\d+)日閣議決定[）)]", t)
        if not m or int(m.group(1)) < TOGO_FROM:
            continue
        iso = f"{m.group(2)}-{int(m.group(3)):02d}-{int(m.group(4)):02d}"
        zentai = [u for u, lt in _page_links(page).items() if u.lower().endswith(".pdf") and "【全体版】" in lt]
        if len(zentai) != 1:
            raise RuntimeError(f"{page}: 【全体版】の PDF が {len(zentai)} 本（1 本でない＝選ばない）")
        entries.append({"source": "togo", "num": m.group(1), "date": iso, "doc_type": "方針",
                        "title": f"統合イノベーション戦略{m.group(1)}（{_reiwa(iso)}閣議決定）",
                        "pdf_url": zentai[0], "html_url": None, "cover_date": iso})
    return entries


def gov_moonshot_index() -> list[dict]:
    """ムーンショット目標の決定文書。リンクの文字「目標８，９（総合科学技術・イノベーション会議、令和3年9月28日決定）」。
    num＝g<目標>_<決定日>（目標の並びは 1-6・8-9）。改定の前の版も残す。"""
    entries, seen = [], set()
    for url, t in _page_links(MOONSHOT_TARGET).items():
        t = unicodedata.normalize("NFKC", t)
        m = re.match(r"目標\s*([\d~～,，]+)\s*\((総合科学技術・イノベーション会議|健康・医療戦略推進本部)、(.+?)決定\)", t)
        if not m or not url.lower().endswith(".pdf"):
            continue
        goals = re.sub(r"[~～,，]", "-", m.group(1))
        iso = _wareki_to_iso(m.group(3))
        if not iso:
            raise RuntimeError(f"{MOONSHOT_TARGET}: 決定日が読めない: {t}")
        num = f"g{goals}_{iso.replace('-', '')}"
        if num in seen:
            continue
        seen.add(num)
        shown = m.group(1).replace("~", "〜").replace("～", "〜")
        title = (f"ムーンショット型研究開発制度5年目評価について（目標{shown}）" if "/ms_haihui" in url
                 else f"ムーンショット型研究開発制度が目指すべき「ムーンショット目標」について（目標{shown}）")
        entries.append({"source": "moonshot", "num": num, "date": iso, "doc_type": "方針",
                        "title": f"{title}（{_reiwa(iso)} {m.group(2)}決定）",
                        "pdf_url": url, "html_url": None, "cover_date": iso, "decided_by": m.group(2)})
    return entries


def gov_inno_index() -> list[dict]:
    """イノベーション小委員会の中間とりまとめ（INNO_FROM 年から）。一覧だけを取る＝本文 PDF と題は取込のときに報告のページから
    （_gov_resolve_pdf → _inno_body_pdf）。題はそれまでの仮。"""
    entries = []
    for page, t in _page_links(INNO_INDEX).items():
        m = re.fullmatch(r"(\d{4})年(\d+)月(\d+)日\s*中間とりまとめ", t)
        if not m or int(m.group(1)) < INNO_FROM:
            continue
        iso = f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
        entries.append({"source": "inno", "num": iso.replace("-", ""), "date": iso, "doc_type": "報告書",
                        "title": f"産業構造審議会 イノベーション小委員会 中間とりまとめ（{_reiwa(iso)}）",
                        "pdf_url": None, "html_url": page, "cover_date": None})
    return entries


def _title_with_subtitle(pdf_path: Path, title: str) -> str:
    """本文 1 頁目の「<title>」の次の行が「～…～」なら副題として足す（版の見分け）。無ければ title のまま。"""
    import fitz  # PyMuPDF（取込側と同じ抽出器）
    with fitz.open(pdf_path) as doc:
        lines = [ln.strip() for ln in doc[0].get_text().splitlines() if ln.strip()]
    for i, ln in enumerate(lines[:-1]):
        if ln == title and lines[i + 1].startswith("～"):
            return f"{title} {lines[i + 1]}"
    return title


# --- 宇宙政策の決定文書（2026-12-04 追加＝収録拡充計画_宇宙政策の決定文書.md）。取得元は内閣府の宇宙政策のページ。本文だけ。
#   系統名に「_」を入れない（qdrant_ingest.issuer_of はファイル名を「_」で切った 2 つ目で系統を引く）。
#   - spaceplan    宇宙基本計画（全版）           keikaku.html の見出し「宇宙基本計画（令和5年6月13日 閣議決定）」→「本文」「和文」
#   - spacekoutei  工程表（今の計画より後の版）     同じページの見出し「工程表（令和7年12月23日 宇宙開発戦略本部決定）」→「本文」
#   - spacejuten   工程表改訂に向けた重点事項（同上） kettei.html の見出し「重点事項（令和8年6月12日 宇宙開発戦略本部決定）」→「本文」
#   - spaceanpo    宇宙安全保障構想               anpo.html の見出し →「本文（PDF…）」（英文・概要は採らない）
#   - spacegijutu  宇宙技術戦略（全版）           gijutu.html の見出し「宇宙技術戦略（令和７年度改訂）（令和8年2月24日 宇宙政策委員会）」→「本文」
#   - spacekikin   宇宙戦略基金 基本方針（全版）    kikin.html のリンクの文字「宇宙戦略基金　基本方針（令和8年2月25日改定）」
#   - spacetansa   国際宇宙探査への参画方針         kettei.html のリンクの文字に題と決定日
#   - spaceminaosi 宇宙活動法の見直しのとりまとめ   小委員会の会議の一覧の回次の無い行（日付が別のセル）＝PINNED_GOV
# 見出しの日付は掲載ページから読み（新しい版が載れば新着に出る）、取った PDF の 1 頁目で照合する（_cover_date_ok）。
SPACE_BASE = "https://www8.cao.go.jp/space/"
SPACE_PLAN_FROM = "2023-06-13"  # 工程表・重点事項は今の宇宙基本計画（この日）より後に決まった版だけ（計画 §1）
# 系統 → (掲載ページ, 見出しの正規表現〔グループ 1＝括弧の中＝日付と決定主体〕, 本文のリンクの文字, 見出しを探す先〔text＝地の文/link＝リンクの文字〕, 題の頭, 日付の下限)
SPACE_SOURCES: dict[str, tuple[str, str, str, str, str, str]] = {
    "spaceplan": ("plan/keikaku.html", r"宇宙基本計画[（(]([^（()）]*?(?:閣議決定|本部決定))[）)]", r"^(本文|和文)[（(]PDF", "text",
                  "宇宙基本計画", ""),
    "spacekoutei": ("plan/keikaku.html", r"工程表[（(]([^（()）]*?本部決定)[）)]", r"^(本文|工程表)[（(]PDF", "text",
                    "宇宙基本計画工程表", SPACE_PLAN_FROM),
    "spacejuten": ("decision/kettei.html", r"重点事項[（(]([^（()）]*?本部決定)[）)]", r"^本文[（(]PDF", "text",
                   "宇宙基本計画工程表改訂に向けた重点事項", SPACE_PLAN_FROM),
    "spaceanpo": ("anpo/anpo.html", r"宇宙安全保障構想[（(]([^（()）]*?本部決定)[）)]", r"^本文[（(]PDF", "text",
                  "宇宙安全保障構想", ""),
    "spacegijutu": ("gijutu/gijutu.html", r"宇宙技術戦略((?:[（(][^（()）]*?改訂[）)])?)[（(]([^（()）]*?宇宙政策委員会)[）)]", r"^本文[（(]PDF",
                    "text", "宇宙技術戦略", ""),
    "spacekikin": ("kikin/kikin.html", r"^宇宙戦略基金\s*基本方針[（(]([^（()）]*?(?:決定|改定))[）)]", "", "link",
                   "宇宙戦略基金 基本方針", ""),
    "spacetansa": ("decision/kettei.html", r"^米国提案による国際宇宙探査への日本の参画方針[（(]([^（()）]*?本部決定)[）)]", "", "link",
                   "米国提案による国際宇宙探査への日本の参画方針", ""),
}
PINNED_GOV["spaceminaosi"] = [
    ("20250325", SPACE_BASE + "comittee/minaosi.html", "31-katsudou_minaosi/k_m-chukan/honbun.pdf",
     "宇宙活動法の見直しの基本的方向性 中間とりまとめ", "2025-03-25", " 宇宙政策委員会 基本政策部会 宇宙活動法の見直しに関する小委員会"),
    ("20251209", SPACE_BASE + "comittee/minaosi.html", "31-katsudou_minaosi/k_m-saisyu/honbun.pdf",
     "宇宙活動法の見直しの基本的方向性 最終とりまとめ", "2025-12-09",
     " 宇宙政策委員会 宇宙活動法の見直しに関する小委員会・宇宙活動法改正ワーキンググループ"),
]
# 掲載ページにあっても採らない版（理由つき・起動のたびに表示）。2009 年版の宇宙基本計画は PDF のフォントの対応表が壊れていて、
# 本文の文字が取れない（74 頁・和文の字が 1%＝文字化け。2026-12-04）＝取り込まない（OCR はしない＝推定で本文を作らない）
SPACE_SKIP = {("spaceplan", "2009-06-02"): "本文の文字が取れない（PDF のフォントの対応表が壊れている）"}
SPACE_DOC_TYPE = {"spaceminaosi": "報告書"}  # 審議会の小委員会のとりまとめ（inno と同じ）。ほかは方針
# 別の文書の日付つきの見出し（「工程表（令和7年12月23日 宇宙開発戦略本部決定）」）＝自分の見出しでなければ、その後のリンクを付けない
SPACE_OTHER_HEAD = r"[（(][^（()）]*?(?:令和|平成)[^（()）]*?(?:決定|改定|委員会)[）)]"


def _jdate(iso: str) -> str:
    """題に書く和暦（平成・令和・元年）。_reiwa は令和だけ（既存の系統の題を変えないため別にした）。"""
    y, mo, d = int(iso[:4]), int(iso[5:7]), int(iso[8:10])
    era, yy = ("令和", y - 2018) if iso >= "2019-05-01" else ("平成", y - 1988)
    return f"{era}{'元' if yy == 1 else yy}年{mo}月{d}日"


def _space_items(page: str) -> list[tuple[str, str, str]]:
    """掲載ページの本文（id=contents）を頭から読み、PDF のリンクごとに (直前の地の文, リンクの文字, 絶対 URL) を返す。
    直前の地の文＝前の PDF のリンクから、このリンクまでの間の地の文（NFKC・空白を 1 つに）。"""
    soup = BeautifulSoup(_get(page).text, "html.parser")
    root = soup.find(id="contents") or soup
    out, buf = [], []
    for node in root.descendants:
        if getattr(node, "name", None) == "a" and node.get("href"):
            url = urljoin(page, node["href"])
            if url.lower().endswith(".pdf"):
                text = " ".join(unicodedata.normalize("NFKC", " ".join(buf)).split())
                out.append((text, " ".join(unicodedata.normalize("NFKC", node.get_text()).split()), url))
                buf = []
        elif isinstance(node, str) and not any(getattr(p, "name", None) == "a" for p in node.parents):
            buf.append(str(node))
    return out


def _space_index(source: str) -> list[dict]:
    """宇宙政策の 1 系統。見出し（地の文）の後の PDF のうち本文のリンクを、見出しごとに 1 本だけ採る（0 本・2 本以上は止める）。
    見出しの無い地の文に題の語だけがある（パンフレット・英文の節）と、その後のリンクはどの見出しにも付けない。"""
    path, head_re, body_re, where, name, since = SPACE_SOURCES[source]
    page = SPACE_BASE + path
    found: dict[str, list[tuple[str, str]]] = {}  # 括弧の中 → [(url, 版の名)]
    current, version = None, ""
    for text, label, url in _space_items(page):
        if where == "link":
            m = re.search(head_re, label)
            if m:
                found.setdefault(m.group(1), []).append((url, ""))
            continue
        ms = list(re.finditer(head_re, text))
        if ms:
            m = ms[-1]
            current, version = (m.group(2), m.group(1)) if source == "spacegijutu" else (m.group(1), "")
            version = version.replace("(", "（").replace(")", "）")
        elif (re.search(SPACE_OTHER_HEAD, text) or name.split("工程表")[0] in text
              or (source == "spacekoutei" and "工程表" in text)):
            current = None  # 別の文書の見出し・題の語はあるが日付の見出しではない（パンフレット・英文・意見募集）
        if current and re.search(body_re, label):
            found.setdefault(current, []).append((url, version))
    entries = []
    for paren, hits in found.items():
        iso = _wareki_to_iso(paren)
        if not iso:
            raise RuntimeError(f"{page}: 見出しの日付が読めない: {paren}")
        if since and iso <= since:
            continue
        if (source, iso) in SPACE_SKIP:
            print(f"  - 採らない gov:{source} {iso}: {SPACE_SKIP[(source, iso)]}")
            continue
        if len({u for u, _ in hits}) != 1:
            raise RuntimeError(f"{page}: 「{paren}」の本文の PDF が {len(hits)} 本（1 本でない＝選ばない）")
        url, version = hits[0]
        decided = re.sub(r"^.*?日\s*", "", paren).strip()  # 「閣議決定」「宇宙開発戦略本部決定」「改定」「宇宙政策委員会」
        entries.append({"source": source, "num": iso.replace("-", ""), "date": iso,
                        "doc_type": SPACE_DOC_TYPE.get(source, "方針"),
                        "title": f"{name}{version}（{_jdate(iso)} {decided}）".replace(" ）", "）"),
                        "pdf_url": url, "html_url": None, "cover_date": iso})
    return sorted(entries, key=lambda e: e["date"])


# --- 安全保障の三文書（2026-12-21 追加＝収録拡充計画_安全保障の三文書.md）。範囲＝内閣官房の掲載ページにある本文の全部
#     （国家安全保障戦略 2013・2022・2026／国家防衛戦略 2022・2026／防衛力整備計画 2022・2026／防衛計画の大綱 2018）。
#   - 掲載ページは改定のたびに URL が変わる（131217anzenhoshou.html・221216anzenhoshou.html・anzenhoshou/261218/index.html・
#     h31boueikeikaku.html）＝起点のページから、同じ形のページへのリンクを辿って全部を見る（前の版のページに新しい版への
#     リンクが足される＝次の改定も新着に出る）。
#   - 本文はリンクの文字「「国家安全保障戦略」（令和８年１２月１８日 国家安全保障会議・閣議決定）（PDF／866KB）」の題と決定日で採る
#     （要点・概要・英文・パンフレットは採らない）。防衛計画の大綱はリンクの文字に日付が無い＝ページの地の文
#     「政府は、平成３０年１２月１８日、国家安全保障会議及び閣議において…防衛計画の大綱を決定」から読む。
#   - 2026 年版の表紙は「令和8(2026)年12月」で日が無い＝決定日は掲載ページから読み、表紙は年月が合い、それより後の日付・年月が
#     無いことを確かめる（cover_month・運営者の決定 2026-12-21）。表紙に日がある版はほかの系統と同じ照合。
ANPO_SEEDS = ("https://www.cas.go.jp/jp/siryou/anzenhoshou/261218/index.html",)
ANPO_PAGE_RE = re.compile(r"^https://www\.cas\.go\.jp/jp/siryou/"
                          r"(?:\d{6}anzenhoshou\.html|anzenhoshou/\d{6}/index\.html|h\d+boueikeikaku\.html)$")
ANPO_MAX_PAGES = 12  # 辿るページの上限（2026-12-21 時点で 4 枚）
ANPO_KINDS = {"国家安全保障戦略": "nss", "国家防衛戦略": "nds", "防衛力整備計画": "dbp", "防衛計画の大綱": "taiko"}
ANPO_LINK = re.compile(r"^「(国家安全保障戦略|国家防衛戦略|防衛力整備計画)」\(((?:令和|平成)(?:元|\d+)年\d+月\d+日)\s*"
                       r"国家安全保障会議・閣議決定\)\(PDF")
ANPO_TAIKO_LINK = re.compile(r"^((?:平成|令和)(?:元|\d+)年度以降に係る防衛計画の大綱)について\(PDF")
ANPO_TAIKO_DATE = re.compile(r"政府は、((?:令和|平成)(?:元|\d+)年\d+月\d+日)、国家安全保障会議及び閣議において[^。]*?防衛計画の大綱を決定")


def _nfkc(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).split())


def gov_anpo_index() -> list[dict]:
    """安全保障の三文書と防衛計画の大綱の本文。掲載ページを辿り、題と決定日の読めるリンクだけを採る（同じ題・日に 2 本は止める）。"""
    todo, seen_pages = list(ANPO_SEEDS), set()
    found: dict[tuple[str, str], tuple[str, str]] = {}  # (種類, 決定日) → (PDF の URL, 題)
    while todo:
        page = todo.pop(0)
        if page in seen_pages:
            continue
        seen_pages.add(page)
        if len(seen_pages) > ANPO_MAX_PAGES:
            raise RuntimeError(f"掲載ページが {ANPO_MAX_PAGES} 枚を超えた（リンクの形が変わった）")
        soup = BeautifulSoup(_get(page).text, "html.parser")
        body = _nfkc(soup.get_text(" "))
        for a in soup.find_all("a", href=True):
            url, label = urljoin(page, a["href"]), _nfkc(a.get_text())
            if ANPO_PAGE_RE.match(url):
                todo.append(url)
                continue
            if not url.lower().endswith(".pdf"):
                continue
            m = ANPO_LINK.match(label)
            if m:
                name, iso = m.group(1), _wareki_to_iso(m.group(2))
            elif (m := ANPO_TAIKO_LINK.match(label)) and (d := ANPO_TAIKO_DATE.search(body)):
                name, iso = m.group(1), _wareki_to_iso(d.group(1))
            else:
                continue
            kind = next(v for k, v in ANPO_KINDS.items() if name.endswith(k))
            hit = found.setdefault((kind, iso), (url, name))
            if hit[0] != url:
                raise RuntimeError(f"{page}: {name}（{iso}）の本文の PDF が 2 本（{hit[0]}・{url}＝選ばない）")
    entries = []
    for (kind, iso), (url, name) in sorted(found.items(), key=lambda kv: kv[0][1]):
        entries.append({"source": "anpo", "num": f"{kind}_{iso.replace('-', '')}", "date": iso, "doc_type": "方針",
                        "title": f"{name}（{_jdate(iso)} 国家安全保障会議・閣議決定）",
                        "pdf_url": url, "html_url": None, "cover_date": iso, "cover_month": True})
    return entries


def _cover_month_ok(pdf_path: Path, iso: str) -> str | None:
    """表紙に日の無い版（「令和8(2026)年12月」）の照合：1 頁目に決定日があればほかの系統と同じ照合。無ければ決定日の年月が
    あり、それより後の年月が無いことを見る。問題があれば理由（無ければ None）。"""
    import fitz  # PyMuPDF（取込側と同じ抽出器）
    with fitz.open(pdf_path) as doc:
        text = re.sub(r"\s+", "", unicodedata.normalize("NFKC", doc[0].get_text()))
    flat = re.sub(r"\(\d{4}\)年", "年", text)  # 「令和8(2026)年」→「令和8年」
    dates = _cover_dates(flat)
    if dates:
        return _dates_problem(dates, iso)
    months = []
    for m in re.finditer(r"(令和|平成)(元|\d+)年(\d+)月", flat):
        yy = 1 if m.group(2) == "元" else int(m.group(2))
        months.append(f"{(2018 if m.group(1) == '令和' else 1988) + yy}-{int(m.group(3)):02d}")
    months += [f"{y}-{int(mo):02d}" for y, mo in re.findall(r"(20\d\d)年(\d+)月", flat)]
    if iso[:7] not in months:
        return f"1 頁目に決定日の年月 {iso[:7]} が無い（読めた年月 {sorted(set(months))}）"
    later = sorted(m for m in set(months) if m > iso[:7])
    return f"1 頁目に決定日より後の年月 {later}＝改正版に差し替わった疑い" if later else None


# 系統を足したら recommendations/ingest/qdrant_ingest.py の ISSUER_OF_GOV_PREFIX にも足す（無いと取り込みが
# 「issuer 判別不能」で止まる＝2026-10-07 に juten・dsgl で踏んだ）。
GOV_SOURCES = {"cefp": gov_cefp_index, "kisei": gov_kisei_index,
               "zaiseishin": gov_zaiseishin_index,
               "dgk": gov_dgk_index, "aiplan": gov_aiplan_index,
               "dsgl": gov_dsgl_index, "juten": gov_juten_index, "seicho": gov_seicho_index, "aigl": gov_aigl_index,
               "kihon": gov_kihon_index, "togo": gov_togo_index, "moonshot": gov_moonshot_index,
               **{src: (lambda s=src: _pinned_index(s)) for src in PINNED_GOV},
               **{src: (lambda s=src: _space_index(s)) for src in SPACE_SOURCES},
               "anpo": gov_anpo_index,
               "inno": gov_inno_index}  # inno（経済産業省）は最後＝チャレンジで止まってもほかの系統は取り終えている


def collect_gov(years: list[int] | None, limit: int | None,
                skip_existing: bool = False, source: str | None = None) -> list[dict]:
    """政府の決定文書（系統＝GOV_SOURCES）を収集。

    source 指定で単一サブ系統のみ（スパイク/テスト用）。years 指定で発行年フィルタ。
    limit はサブ系統ごとの取得上限（横断合計でなく各系統に適用）。
    1 系統の目次が取れない（ページの改装・経済産業省のチャレンジ）ときは、その系統を飛ばして続ける（最後に一覧で示す）。
    """
    out_dir = _out_dir("gov")
    rows = []
    today = _date.today().isoformat()
    yrset = {str(y) for y in years} if years else None
    sources = [source] if source else list(GOV_SOURCES)
    failed: dict[str, str] = {}
    for src in sources:
        print(f"--- gov:{src} ---")
        taken = 0
        try:
            entries = GOV_SOURCES[src]()
        except Exception as ex:  # noqa: BLE001  目次が取れない系統は飛ばす（ほかの系統は続ける）
            print(f"  ! 目次が取れない gov:{src}: {ex}", file=sys.stderr)
            failed[src] = str(ex)[:160]
            continue
        for e in entries:
            if limit and taken >= limit:
                break
            if yrset and e["date"][:4] not in yrset:
                continue
            pdf_url, resolve_error = e["pdf_url"], False
            try:
                if not pdf_url:  # HTML詳細から本文PDFを解決（inno は題も報告のページから）
                    pdf_url = _gov_resolve_pdf(src, e["html_url"], e)
            except Exception as ex:
                print(f"  ! resolve失敗 {e.get('html_url')}: {ex}", file=sys.stderr)
                resolve_error = True
            row = fetch_and_record({
                "base": f"gov_{src}_{e['num']}", "title": e["title"], "date": e["date"],
                "doc_type": e["doc_type"], "page_url": e["html_url"], "pdf_url": pdf_url,
                "html_text": None,  # 政府系は HTML 本文化しない＝本文 PDF 無しは html_only
                "resolve_error": resolve_error, "source_url": "page_first", "log_date": True,
            }, "gov", out_dir, today, skip_existing)
            if e.get("title_from_pdf") and row["status"] == "ok":
                row["title"] = _title_with_subtitle(out_dir / row["file_name"], e["title"])
            if e.get("cover_date") and row["status"] == "ok":
                check = _cover_month_ok if e.get("cover_month") else _cover_date_ok
                problem = check(out_dir / row["file_name"], e["cover_date"])
                if problem:  # 表紙が決定日と合わない＝取り込まない（ファイルは消す＝--skip-existing で使い回さない）
                    print(f"  ! 表紙の照合 {row['file_name']}: {problem}", file=sys.stderr)
                    (out_dir / row["file_name"]).unlink(missing_ok=True)
                    row["status"] = "error"
            if row["status"] == "ok":
                taken += 1
            rows.append(row)
    if failed:
        print("\n★ 目次が取れなかった系統（取り直していない）: " + "・".join(f"{k}（{v}）" for k, v in failed.items()),
              file=sys.stderr)
    return rows


# ---------------------------------------------------------------- 同友会アダプタ
#
# 同友会(doyukai)の提言一覧はJS(Vue)動的描画だが、実体は静的JSON
#   /policyproposals/json/article_list.json（全期間・約950件, title/url/date/tags）
# を描画しているだけ → **playwright 不要**（Phase 4 設計§1.6「要playwright」判断を訂正）。
#   - field_tags は tag_list.json の id→分野名を転記（複数タグは「、」連結。
#     フィルタは部分一致(filters.py)なので連結表現で機能する）。
#   - 詳細ページは静的HTML。本文PDFはアンカーテキスト「本文」を優先
#     （uploads/docs/YYYYMMDD**a**.pdf=本文 / b=概要 の命名慣行）。概要/参考のみ・PDF無しは
#     HTML本文を .txt 化（判断B）。一覧 url が直PDF のエントリはそのまま取得。
#   - 公開提言のみ（layer=公開）。

DOYUKAI_BASE = "https://www.doyukai.or.jp"
DOYUKAI_ARTICLES = f"{DOYUKAI_BASE}/policyproposals/json/article_list.json"
DOYUKAI_TAGS = f"{DOYUKAI_BASE}/policyproposals/json/tag_list.json"


def _strip_outer_quotes(title: str) -> str:
    """全体が『』/「」で囲まれたタイトルの外側括弧を除去（JSON title の表記慣行）。"""
    t = title.strip()
    for op, cl in (("『", "』"), ("「", "」")):
        if t.startswith(op) and t.endswith(cl):
            return t[1:-1]
    return t


def doyukai_index() -> list[dict]:
    """article_list.json を解析してエントリのリストを返す（日付降順のまま）。"""
    arts = _get(DOYUKAI_ARTICLES).json()
    tagmap = {t["id"]: t["name"] for t in _get(DOYUKAI_TAGS).json()}
    entries = []
    for a in arts:
        url = urljoin(DOYUKAI_BASE, a["url"])
        if not url.startswith(DOYUKAI_BASE):
            continue  # 外部リンクは対象外
        date = (a.get("date") or "")[:10]
        stem = _sanitize_stem(url.rsplit("/", 1)[-1])
        entries.append({
            "url": url, "is_pdf": url.lower().endswith(".pdf"),
            "year": a.get("year") or date[:4], "stem": stem, "date": date,
            "title": _strip_outer_quotes(" ".join(a["title"].split())),
            "field": "、".join(tagmap[t] for t in a.get("tags", []) if t in tagmap),
        })
    return entries


def doyukai_resolve_pdf(detail_html: str, page_url: str) -> tuple[str | None, str]:
    """詳細HTMLから (本文PDFのURL, HTML本文テキスト) を返す。PDF無しは (None, 本文)。"""
    soup = BeautifulSoup(detail_html, "html.parser")
    node = _main_node(soup)
    cands = [(" ".join(a.get_text().split()), urljoin(page_url, a["href"]))
             for a in node.find_all("a", href=True)
             if a["href"].lower().endswith(".pdf")]
    body = extract_article_text(detail_html)
    if not cands:
        return None, body
    honbun = [h for t, h in cands if "本文" in t]
    if honbun:
        return honbun[0], body
    # 「本文」表記が無い場合: 概要/参考/別紙でない先頭PDF（全て補助資料なら先頭を本文扱い）
    aux = ("概要", "参考", "別紙", "要約", "記者会見")
    main_pdfs = [h for t, h in cands if not any(k in t for k in aux)]
    return (main_pdfs or [h for _, h in cands])[0], body


def collect_doyukai(years: list[int] | None, limit: int | None,
                    skip_existing: bool = False) -> list[dict]:
    """同友会 公開提言を収集。years で発行年フィルタ（未指定は全期間・約950件）。"""
    out_dir = _out_dir("doyukai")
    rows, taken = [], 0
    today = _date.today().isoformat()
    yrset = {str(y) for y in years} if years else None
    for e in doyukai_index():
        if limit and taken >= limit:
            break
        if yrset and e["year"] not in yrset:
            continue
        pdf_url, body, resolve_error = None, "", False
        try:
            if e["is_pdf"]:
                pdf_url = e["url"]
            else:
                pdf_url, body = doyukai_resolve_pdf(_get(e["url"]).text, e["url"])
        except Exception as ex:
            print(f"  ! resolve失敗 {e['url']}: {ex}", file=sys.stderr)
            resolve_error = True
        row = fetch_and_record({
            "base": f"doyukai_{e['year']}_{e['stem']}", "title": e["title"], "date": e["date"],
            "field_tags": e["field"], "page_url": e["url"], "pdf_url": pdf_url,
            "html_text": body,  # 詳細ページ取得時に抽出済（判断B）
            "resolve_error": resolve_error, "log_date": True,
        }, "doyukai", out_dir, today, skip_existing)
        if row["status"] in ("ok", "html_text"):
            taken += 1
        rows.append(row)
    return rows


ADAPTERS = {"keidanren": collect_keidanren, "keidanren_legacy": collect_keidanren_legacy,
            "rengo": collect_rengo, "nissho": collect_nissho, "gov": collect_gov,
            "doyukai": collect_doyukai}


# 既存ファイルを使った行（今回は取得していない）で既存行の値を残す列＝取込の時点の記述（索引の payload と揃える）。
REUSED_KEEP = ("title", "date", "date_int", "doc_type", "field_tags", "source_url", "retrieved_at")


def write_catalog(rows: list[dict]) -> None:
    """カタログに追記（file_name で重複排除、既存を新規で上書き）。
    ★後工程列（policy_tags/doc_nature）は新規行が空なら既存値を温存する（2026-09-03 修正＝
    --skip-existing の再収集で既存行のタグが消え全再判定になる事故の再発防止）。
    ★既存ファイルを使った行（今回は取得していない）は、既存行の source_url・retrieved_at を残す
    （2026-10-02 修正＝出典は取得時点の事実・retrieved_at は取得日〔coverage の last_ingested の意味論〕。
    一覧ページのリンク先が変わると source_url が決定ページへ、再走査のたびに retrieved_at が当日へ書き換わっていた）。
    ★2026-10-30 に広げた＝既存ファイルを使った行は、記述の列（REUSED_KEEP＝題名・日付・種別・分野も）を既存行のまま残す。
    取込は取込済みの文書を飛ばす＝カタログだけ変えると索引の payload と食い違う（経団連の年別目次が取得済みの 055・056 の
    日付を掲載の更新日らしい 10-13 で出し、date・date_int を上書きした）。直したいときは再取得（--skip-existing なし）と再取込で。
    取得できなかった行（status=error）は retrieved_at を進めない（取得していない＝再試行のたびに当日になっていた）。"""
    existing = {}
    if CATALOG.exists():
        with CATALOG.open(encoding="utf-8") as f:
            for r in csv.DictReader(f):
                existing[r["file_name"]] = r
    for r in rows:
        reused = r.pop("_reused", False)
        old = existing.get(r["file_name"])
        if old:
            # ★本文が無かった行（html_only など）のタグは題名だけの判定＝今回本文が取れて索引に入る行へは持ち越さない
            # （空のまま＝追い判定の既定の対象になり本文で判定し直す・2026-11-14）。取込は catalog のタグを payload に写す。
            title_only = (old.get("status") or "ok") not in INDEXED_STATUS and r.get("status") in INDEXED_STATUS
            for col in ("policy_tags", "doc_nature"):
                if not title_only and not (r.get(col) or "").strip() and (old.get(col) or "").strip():
                    r[col] = old[col]
            keep = REUSED_KEEP if reused else ("retrieved_at",) if r.get("status") == "error" else ()
            for col in keep:
                if (old.get(col) or "").strip():
                    r[col] = old[col]
        existing[r["file_name"]] = r
    CATALOG.parent.mkdir(parents=True, exist_ok=True)
    with CATALOG.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CATALOG_COLUMNS)
        w.writeheader()
        for r in existing.values():
            w.writerow(r)
    print(f"\nカタログ更新: {CATALOG}（全 {len(existing)} 行）")


def main(argv=None) -> int:
    # 警告は引数の検査より前に出す（引数なしの実行でも連絡先の有無が分かる・B48）。
    if not crawler_contact():
        print("⚠ CRAWLER_CONTACT 未設定＝取得の UA に連絡先が載らない（recommendations/.env に書く）", file=sys.stderr)
    ap = argparse.ArgumentParser()
    ap.add_argument("org", nargs="?", choices=list(ADAPTERS))
    ap.add_argument("--check-ua", action="store_true",
                    help="取得の UA を表示して終わる（取得しない）。連絡先が無ければ終了コード 1")
    ap.add_argument("--years", type=int, nargs="+", default=None,
                    help="対象年（経団連は必須。連合は年インデックス無しのため未使用）")
    ap.add_argument("--limit", type=int, default=None, help="取得PDF数の上限（スパイク用）")
    ap.add_argument("--skip-existing", action="store_true", help="既存ファイルは再取得しない")
    ap.add_argument("--source", choices=list(GOV_SOURCES), default=None,
                    help="政府のサブ系統を1つに限定（一覧は GOV_SOURCES）")
    args = ap.parse_args(argv)
    if args.check_ua:
        print(UA["User-Agent"])
        return 0 if crawler_contact() else 1
    if args.org is None:
        ap.error("org を指定する（取得せずに UA だけ確かめるなら --check-ua）")

    print(f"収集: {args.org}  years={args.years}  limit={args.limit}  "
          f"source={args.source}  skip_existing={args.skip_existing}")
    kwargs = {"source": args.source} if args.org == "gov" else {}
    rows = ADAPTERS[args.org](args.years, args.limit, args.skip_existing, **kwargs)
    write_catalog(rows)
    from collections import Counter
    tally = Counter(r["status"] for r in rows)
    print(f"結果: {dict(tally)}  総エントリ={len(rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
