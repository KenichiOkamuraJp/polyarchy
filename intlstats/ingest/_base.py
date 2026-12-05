"""
取込モジュールの共通部品の入口（取得・キャッシュ・数値判定・重複検査・CLI・書き出し尾部）。

実体は共有ライブラリ `polyarchy_values.ingestkit`（取得元に依らない部分＝通信と再試行・キャッシュの置き場・値の判定と重複の検査・
書き出しの尾部・CLI の枠）。本モジュールは海外統計DB の置き場（`intlstats/data/`）・登録簿・値の書き込みを載せた入口＝
取込の各モジュールはここから import する。**取得元ごとの規則（どの API のどの欄を採るか）は各モジュール**に置く。

- `http_get(url)` … UA は curl 相当が既定（IMF は "Mozilla/5.0"・独自名を、OECD は "Python-urllib" を 403 にする＝2026-08 観測）。
  一過性のエラーは指数バックオフで再試行（世銀は 1 系列で国の数だけ投げるため 400/429/5xx が散発）。404 は即送出。
  JS チャレンジ・ログイン・レート制限は突破しない。
- `cache_path(kind, day, name)` … 原本を `intlstats/data/cache/<kind>/<取得日>/<ファイル名>` に置く。
  `accessor.cache` はこのパスの DATA_DIR 相対（評価の照合対象＝変えない）。
- `is_numeric(raw)` … 値として保存してよい文字列（符号・小数・指数表記。桁区切り・"-"・"…"・"x" は不可）。
- `finish(s, recs)` … 0 件はエラー → 同一 (period, region) に別の値があればエラー（黙って上書きしない）→ 書き出し。
- `run_cli(types, ingest_series, description)` … `--series/--all/--dry-run`・終了コード 0/1/2・`合計 N 値／M 系列` の定型。

**地域の既定値は無い**＝重複の検査のメッセージはいつも国を出す。
"""
from __future__ import annotations

from polyarchy_common.logsetup import get_logger
from polyarchy_values.ingestkit import DEFAULT_HEADERS, USER_AGENT, IngestKit, SourceError, is_numeric, today  # noqa: F401（再公開＝取込の各モジュールが使う）

from intlstats.core.paths import CACHE_DIR, DATA_DIR
from intlstats.core.registry import default_registry
from intlstats.core.values import write_values

log = get_logger("polyarchy.intlstats.ingest")

_KIT = IngestKit(cache_dir=CACHE_DIR, data_dir=DATA_DIR, write_values=write_values, default_registry=default_registry, log=log)
http_get = _KIT.http_get        # GET（再試行つき）→ (本文, 公表日)
cache_path = _KIT.cache_path    # 原本の置き場 `intlstats/data/cache/<kind>/<day>[/<subdir>]/<name>`
cache_rel = _KIT.cache_rel      # accessor.cache に刻む DATA_DIR 相対パス
fetch = _KIT.fetch              # 原本を取得してキャッシュ → (キャッシュ先, 公表日)
assert_unique = _KIT.assert_unique
finish = _KIT.finish            # 書き出し尾部：0 件はエラー → 重複検査 → 書き出し → 件数
run_cli = _KIT.run_cli          # `--series/--all/--dry-run` の定型
