"""
取込の共通部品のうち、**取得元に依らないもの**（通信と再試行・原本のキャッシュの置き場・値の判定と重複の検査・書き出しの尾部・CLI の枠）。

どのコーパスの取込でも同じ部分だけを置く。**表の読み方（どの行・どの列を採るか）と取得元ごとの規則は置かない**＝各コーパスの
取込モジュールに残す（「1 行／1 列に確定しなければエラー」の要石は原典に固有）。Excel のセルの読み方もここには無い。

- `http_get(url)` … UA は curl 相当が既定（IMF は "Mozilla/5.0"・独自名を、OECD は "Python-urllib" を 403 にする＝2026-08 観測）。
  一過性のエラーは指数バックオフで再試行（429 は Retry-After か 30 秒以上で待つ）。404 は即送出。JS チャレンジ・ログインは突破しない。
- `is_numeric(raw)` … 値として保存してよい文字列（符号・小数・指数表記。桁区切り・"-"・"…"・"x" は不可）。変換はしない。
- `assert_unique(recs)` … 同一 (period, region) に別の値があればエラー（セル指定が甘い証拠＝黙って上書きしない）。
- `IngestKit` … 置き場（原本のキャッシュ・データの root）・値の書き込み・登録簿は**コーパスが渡す**。
  `fetch`（原本を `<cache>/<kind>/<取得日>/<ファイル名>` に保存し、`Last-Modified` を公表日として返す）・`cache_rel`
  （値の `accessor.cache` に刻む、データの root からの相対パス＝評価の照合対象）・`finish`（0 件はエラー → 重複の検査 → 書き出し）・
  `run_cli`（`--series/--all/--dry-run`・終了コード 0/1/2・`合計 N 値／M 系列` の定型）。

各コーパスは `<corpus>/ingest/_base.py` でキットを 1 つ作り、関数を自分の名前で公開する（取込の各モジュールはそこから import する）。
サービス（`stats/` ほか）は import しない。第三者の依存は無い（標準ライブラリと `polyarchy_common` だけ）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import email.utils
import logging
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Iterable, Optional

from polyarchy_values.values import ValueRecord

USER_AGENT = "curl/8.7.1"
DEFAULT_HEADERS = {"User-Agent": USER_AGENT, "Accept": "*/*"}
_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d+)?|\.\d+)([eE][+-]?\d+)?$")
_LOG = logging.getLogger("polyarchy.values.ingest")


class SourceError(RuntimeError):
    """取得元・セル指定の不備（「該当データがない」とは区別する）。各モジュールの例外はこれを継承する。"""


# ---------------------------------------------------------------- 取得

def http_get(url: str, *, timeout: int = 120, retries: int = 4, headers: Optional[dict] = None,
             log: Optional[logging.Logger] = None) -> tuple[bytes, str]:
    """GET。返り値：(本文, Last-Modified 由来の公表日 'YYYY-MM-DD' か '')。404 は即送出、それ以外は指数バックオフで再試行。"""
    hdrs = DEFAULT_HEADERS if headers is None else headers
    log = log or _LOG
    last: Exception = RuntimeError(url)
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                lm = r.headers.get("Last-Modified", "")
            return body, parse_http_date(lm)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as e:
            last = e
            if isinstance(e, urllib.error.HTTPError) and e.code == 404:
                raise
            if attempt < retries - 1:
                wait = 2 ** attempt * 3
                if isinstance(e, urllib.error.HTTPError) and e.code == 429:  # レート制限（OECD SDMX 等）：Retry-After か 30 秒以上で待つ
                    ra = (e.headers or {}).get("Retry-After", "") if hasattr(e, "headers") else ""
                    wait = max(wait, int(ra) if str(ra).isdigit() else 30 * (attempt + 1))
                log.warning("取得失敗（%s）: %s ＝ %s 秒後に再試行 %d/%d", e, url, wait, attempt + 2, retries)
                time.sleep(wait)
    raise last


def parse_http_date(lm: str) -> str:
    """HTTP の日付（Last-Modified）→ 'YYYY-MM-DD'。読めなければ空。"""
    if not lm:
        return ""
    try:
        return email.utils.parsedate_to_datetime(lm).date().isoformat()
    except (TypeError, ValueError):
        return ""


# ---------------------------------------------------------------- 値の判定・検査

def is_numeric(raw: str) -> bool:
    """値として保存してよい文字列か（符号・小数・指数表記。桁区切り・"-"・"…"・"x"・"--" は不可）。変換はしない。"""
    return bool(_NUM_RE.match((raw or "").strip()))


def assert_unique(recs: Iterable[ValueRecord], *, exc: type[Exception] = SourceError, default_region: str = "") -> None:
    """同一 (period, region) に**異なる**値があればエラー（同値の重複は許す）。黙って上書きしない。
    default_region＝メッセージで地域を省く値（そのコーパスの既定の地域。無ければ空＝いつも地域を出す）。"""
    seen: dict[tuple[str, str], str] = {}
    for r in recs:
        k = (r.period, r.region)
        if k in seen and seen[k] != r.value:
            where = "" if (default_region and r.region == default_region) else "/" + r.region
            raise exc(f"{r.series_id}: {r.period}{where} に複数の値（{seen[k]} / {r.value}）＝アクセサの指定不足")
        seen[k] = r.value


def today() -> str:
    return dt.date.today().isoformat()


# ---------------------------------------------------------------- コーパスごとの置き場を載せたキット

class IngestKit:
    """置き場・値の書き込み・登録簿をコーパスから受け取り、取込の定型（キャッシュ・書き出し・CLI）を提供する。

    cache_dir＝原本の置き場の root／data_dir＝`accessor.cache` の相対の基準／write_values(series_id, records)＝値ファイルの書き換え／
    default_registry()＝登録簿／default_region＝重複の検査のメッセージで省く地域／log＝通信の警告の出し先。
    """

    def __init__(self, *, cache_dir: Path, data_dir: Path, write_values: Callable[[str, list], int],
                 default_registry: Callable[[], object], default_region: str = "", log: Optional[logging.Logger] = None):
        self.cache_dir = cache_dir
        self.data_dir = data_dir
        self._write_values = write_values
        self._default_registry = default_registry
        self.default_region = default_region
        self.log = log or _LOG

    def http_get(self, url: str, *, timeout: int = 120, retries: int = 4, headers: Optional[dict] = None) -> tuple[bytes, str]:
        return http_get(url, timeout=timeout, retries=retries, headers=headers, log=self.log)

    def cache_path(self, kind: str, day: str, name: str, subdir: str = "") -> Path:
        """原本の置き場 `<cache>/<kind>/<day>[/<subdir>]/<name>`（親ディレクトリを作る）。"""
        p = self.cache_dir / kind / day / subdir / name if subdir else self.cache_dir / kind / day / name
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def cache_rel(self, p: Path) -> str:
        """accessor.cache に刻む、データの root からの相対パス。"""
        return str(p.relative_to(self.data_dir))

    def fetch(self, url: str, *, day: str, kind: str, timeout: int = 120, retries: int = 4, skip_if_exists: bool = False,
              name: str = "", subdir: str = "", headers: Optional[dict] = None) -> tuple[Path, str]:
        """原本を取得してキャッシュ。返り値：(キャッシュ先, 公表日=Last-Modified の YYYY-MM-DD か '')。
        skip_if_exists=True で同日キャッシュがあれば取得しない（公表日は '' になる）。"""
        out = self.cache_path(kind, day, name or Path(url).name, subdir)
        if skip_if_exists and out.exists():
            return out, ""
        body, published = self.http_get(url, timeout=timeout, retries=retries, headers=headers)
        out.write_bytes(body)
        return out, published

    def assert_unique(self, recs: Iterable[ValueRecord], *, exc: type[Exception] = SourceError) -> None:
        assert_unique(recs, exc=exc, default_region=self.default_region)

    def finish(self, s, recs: list[ValueRecord], *, dry_run: bool, exc: type[Exception] = SourceError) -> int:
        """書き出し尾部：0 件はエラー → 重複検査 → 書き出し（dry_run なら書かない）→ 件数。"""
        if not recs:
            raise exc(f"{s.series_id}: 値が0件")
        self.assert_unique(recs, exc=exc)
        if not dry_run:
            self._write_values(s.series_id, recs)
        return len(recs)

    def run_cli(self, types: tuple[str, ...], ingest_series: Callable[..., int], description: str,
                argv: Optional[list[str]] = None) -> int:
        """`--series <id>`（複数可）／`--all`（status=registered かつ accessor.type ∈ types）／`--dry-run`。
        終了コード：0＝完了・1＝失敗した系列あり・2＝対象なし／未登録。各系列の件数と `合計 N 値／M 系列` を表示。"""
        ap = argparse.ArgumentParser(description=description)
        ap.add_argument("--series", action="append", default=[], help="series_id（複数可）")
        ap.add_argument("--all", action="store_true", help=f"registered かつ accessor.type ∈ {list(types)} の全系列")
        ap.add_argument("--dry-run", action="store_true", help="取得だけして書かない")
        a = ap.parse_args(argv)
        reg = self._default_registry()
        if a.all:
            targets = [s for s in reg.series.values() if s.status == "registered" and s.accessor.get("type") in types]
        else:
            targets = []
            for sid in a.series:
                s = reg.get(sid)
                if s is None:
                    print(f"未登録: {sid}", file=sys.stderr)
                    return 2
                targets.append(s)
        if not targets:
            print("対象なし（--series か --all）", file=sys.stderr)
            return 2
        total = 0
        failed: list[tuple[str, str]] = []
        for s in targets:
            try:
                n = ingest_series(s, dry_run=a.dry_run)
            except SourceError as e:  # 取得元のエラーは系列ごとに記録して続行（1 セルの「該当データなし」で全体を止めない）
                print(f"{s.series_id}: 失敗 {e}", file=sys.stderr)
                failed.append((s.series_id, str(e)))
                continue
            print(f"{s.series_id}: {n} 値{'（dry-run）' if a.dry_run else ''}")
            total += n
        print(f"合計 {total} 値／{len(targets) - len(failed)} 系列" + (f"（失敗 {len(failed)} 系列）" if failed else ""))
        for sid, msg in failed:
            print(f"  失敗: {sid}: {msg}")
        return 1 if failed else 0
