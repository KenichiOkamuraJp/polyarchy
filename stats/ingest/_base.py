"""
取込モジュールの共通部品（取得・キャッシュ・数値判定・重複検査・表読みの小物・CLI・書き出し尾部）。

**取得元に依らない部分（通信と再試行・キャッシュの置き場・値の判定と重複の検査・書き出しの尾部・CLI の枠）の実体は
共有ライブラリ `polyarchy_values.ingestkit`**（2026-12-05・ほかのコーパスの取込も同じ部品を使う）。本モジュールは統計参照DB の
置き場（`stats/data/`）・登録簿・値の書き込みを載せた入口＝取込の各モジュールは今までどおりここから import する。
**表の読み方そのもの（どの行・どの列を採るか）は共通化しない**＝原典固有で「1 行／1 列に確定しなければエラー」の要石は各モジュールに残す。
Excel のセルの読み方（下の「表読みの小物」）は統計参照DB のもの＝ここに置く。

- `http_get(url)` … UA は curl 相当が既定（取得の作法＝stats/README.md。上書きするのは UA 文字列で弾く pdf_hakusho だけ。IMF は "Mozilla/5.0"・独自名を、OECD は "Python-urllib" を 403 にする＝2026-08 観測）。
  一過性エラーは指数バックオフで再試行（世銀は 1 系列 46 回投げるため 400/429/5xx が散発）。404 は即送出。
- `fetch(url, day=…, kind=…)` … 原本を `stats/data/cache/<kind>/<取得日>/<ファイル名>` に保存し、`Last-Modified` を公表日（YYYY-MM-DD）として返す。
  `accessor.cache` はこのパスの DATA_DIR 相対（exact_match の照合対象＝変えない）。
- `is_numeric(raw)` … 値として保存してよい文字列（符号・小数・指数表記。桁区切り・"-"・"…"・"x" は不可）。
- `assert_unique(recs)` … 同一 (period, region) に別の値があればエラー（セル指定が甘い証拠＝黙って上書きしない）。
- `run_cli(types, ingest_series, description)` … `--series/--all/--dry-run`・終了コード 0/2・`合計 N 値／M 系列` の定型。
"""
from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable, Optional

from polyarchy_common.logsetup import get_logger
from polyarchy_values.ingestkit import DEFAULT_HEADERS, USER_AGENT, IngestKit, SourceError, is_numeric, today  # noqa: F401（再公開＝取込の各モジュールが使う）

from stats.core.paths import CACHE_DIR, DATA_DIR
from stats.core.registry import default_registry
from stats.core.values import ValueRecord, write_values

log = get_logger("polyarchy.stats.ingest")

_WS = re.compile(r"\s+")  # str パターンの \s は全角空白（U+3000）・NBSP（U+00A0）も含む

# 統計参照DB の置き場・登録簿・値の書き込みを載せたキット（実体は共有ライブラリ）。既定の地域 JP は、重複の検査のメッセージで省く。
_KIT = IngestKit(cache_dir=CACHE_DIR, data_dir=DATA_DIR, write_values=write_values, default_registry=default_registry,
                 default_region="JP", log=log)
http_get = _KIT.http_get        # GET（再試行つき）→ (本文, 公表日)
cache_path = _KIT.cache_path    # 原本の置き場 `stats/data/cache/<kind>/<day>[/<subdir>]/<name>`
cache_rel = _KIT.cache_rel      # accessor.cache に刻む DATA_DIR 相対パス
fetch = _KIT.fetch              # 原本を取得してキャッシュ → (キャッシュ先, 公表日)
finish = _KIT.finish            # 書き出し尾部：0 件はエラー → 重複検査 → 書き出し → 件数
run_cli = _KIT.run_cli          # `--series/--all/--dry-run` の定型


def assert_unique(recs: Iterable[ValueRecord], *, exc: type[Exception] = SourceError) -> None:
    """同一 (period, region) に**異なる**値があればエラー（同値の重複は許す）。黙って上書きしない。"""
    _KIT.assert_unique(recs, exc=exc)


# ---------------------------------------------------------------- 表読みの小物（行ラベル・表示書式・列記号）

def _norm(label: object) -> str:
    """行ラベル等の正規化：空白（全角・NBSP・改行含む）を除去。表記ゆれ（'５．　国内総生産'）を吸収する。"""
    return _WS.sub("", str(label or ""))


def _decimals(number_format: str) -> Optional[int]:
    """表示書式から小数桁を取る（'#,##0.0' → 1・'#,##0' → 0）。判別できなければ None。"""
    fmt = (number_format or "").split(";")[0]
    if not fmt or fmt == "General":
        return None
    m = re.search(r"\.([0#]+)", fmt)
    if m:
        return len(m.group(1))
    return 0 if re.search(r"[0#]", fmt) else None


def cell_text(value: object, number_format: str) -> Optional[str]:
    """公表どおりの表示文字列（桁区切りは付けない）＝セルの表示書式の小数桁で四捨五入。数値でない・書式から桁を取れなければ None。"""
    if value is None or isinstance(value, str):
        return None
    if not isinstance(value, (int, float)):
        return None
    nd = _decimals(number_format)
    if nd is None:
        return None
    q = Decimal(1).scaleb(-nd)
    d = Decimal(repr(float(value))).quantize(q, rounding=ROUND_HALF_UP)
    s = format(d, "f")
    return "0" if s in ("-0", "-0.0") else s


def _pick_row(labels: dict[int, str], row_label: str, occurrence: int = 0) -> int:
    """行ラベル辞書（行番号1始まり→正規化済みラベル）から**1行だけ**確定する。xlsx/xls 共通。
    正規化完全一致を優先、無ければ前方一致。0 行・複数行（occurrence 未指定）はエラー＝黙って選ばない。"""
    want = _norm(row_label)
    if not want:
        raise SourceError("accessor.row_label が未設定")
    exact = [r for r, v in labels.items() if v == want]
    hits = exact if len(exact) == 1 else [r for r, v in labels.items() if v.startswith(want)]
    if occurrence:
        if len(hits) < occurrence:
            raise SourceError(f"行ラベル {row_label!r} の出現 {occurrence} 番目が無い（一致 {len(hits)} 行）")
        return hits[occurrence - 1]
    if len(hits) != 1:
        raise SourceError(f"行ラベル {row_label!r} に一致する行が {len(hits)} 行（1行に確定しない・occurrence を指定）: {hits[:5]}")
    return hits[0]


def _col_letter(idx0: int) -> str:
    """0始まりの列番号 → A1 形式の列記号（accessor.cell 用）。"""
    s, n = "", idx0 + 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _col_index(letter: str) -> int:
    """A1 形式の列記号 → 1始まりの列番号（'A'→1・'AA'→27）。"""
    n = 0
    for ch in letter.upper():
        n = n * 26 + (ord(ch) - 64)
    return n
