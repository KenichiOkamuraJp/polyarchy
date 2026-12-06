"""
freshness＝取得元に新しいデータが出たかの**存否確認**（読み取りのみ・値は取り込まない）。

枠（状態ファイルの読み書き・取込待ちの持ち越し・行の形・表示と終了コード）は共有ライブラリ `polyarchy_values.freshness`。
本モジュールが持つのは**取得元ごとの探り方**（build_probes・run_probe）。2026-12-05 に統計参照DB から移した（探り方は変えていない）。

- IMF DataMapper／世銀／OECD＝取得元の最新の年を収録の最終期と直接比べる（状態ファイルの差分ではない＝取込待ちは今の比較で決まる）。
  日本の値で見る（どの系列にも日本が入っている＝1 回の問い合わせで足りる）。
- 米 BLS／Eurostat＝最新の月を前回の確認（`intlstats/data/cache/freshness.json`・git 外）と比べる。
- **国によって年の範囲が違う年次の表・改定のある表は、年の比較では気づけない**（2026-12-06・B56 段 3）＝系列の accessor の `probe` で
  探り方を選ぶ。どれも前回の確認と比べる：
  - OECD `probe=digest`（政府の研究開発予算）＝取込と同じ URL を取り、取込が採る行（国・値・状態の印）の指紋を比べる。
    「日本の最新の年」と「収録の全部の国の最大の年」を比べる既定の探り方だと、先に次の年を持つ国があるとき日本の新しい年に気づけず、
    暫定値の確定にも気づけない。
  - Eurostat `probe=updated`＝表の更新日時（JSON-stat の `updated`）を比べる（年次の表は、値の無い次の年の列が先に立つ）。
  - 米国 OMB の歴史表＝一覧のページにある Excel の URL（版ごとにファイル名が変わる）を比べる。
- 判定は保守的：分からないものは changed=None で正直に返す。失敗は status=error で数える（note の文言で判定しない）。
- ★ OECD SDMX は 1 時間 60 ダウンロードの制限（解除手段なし）＝OECD の確認は dataset ごとに 1 本だけ（`probe=digest` は URL ごとに 1 本）。
  BLS は日次 25 リクエストの枠（キー不要）＝dataset 単位で 1 回。

実行（リポジトリ root・月次目安）：
    python -m intlstats.ops.freshness            # 日本語サマリ（--json で機械可読）
    python -m intlstats.ops.freshness --only weo
終了コード：0=変化なし／1=更新あり（取込待ちを含む）／2=probe 失敗あり（更新ありが混在すれば 1 を優先）。
次の一手＝`python -m intlstats.ops.refresh`（更新ありだけ再取込 → ゲート → 人が差分を確かめてコミット）。
"""
import csv
import hashlib
import io
import json
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Optional

from polyarchy_common.logsetup import configure_quiet_logging, get_logger
from polyarchy_values import freshness as _frame

from intlstats.core.paths import CACHE_DIR
from intlstats.core.registry import Registry, default_registry
from intlstats.core.values import ValueStore
from intlstats.ingest._base import USER_AGENT as UA

configure_quiet_logging()
log = get_logger("polyarchy.intlstats.ops")

STATE_PATH = CACHE_DIR / "freshness.json"
TIMEOUT = 60
# 収録と取得元を直接比べる型（状態ファイルの差分ではない）＝取込待ちは今の比較だけで決める
STATELESS_KINDS = ("imf", "wb", "oecd")
# 自動の更新確認・再取込（intlstats.ops.refresh）から理由つきで外す accessor.type。ここに無い registered の type は、
# refresh.TYPE_TO_MODULE と build_probes の両方に配線する（test_core が網羅を検査する＝取得元を足して配線を忘れると落ちる）。
EXCLUDED_TYPES: dict[str, str] = {}
REFERENCE_COUNTRY = "JPN"   # 取得元の最新の年を見る国（どの系列にも入っている国＝問い合わせを 1 回にする）


def get_json(url: str) -> Optional[dict]:
    return _frame.get_json(url, ua=UA, timeout=TIMEOUT, log=log)


# ── probe の組み立て（dataset → 確認する対象）───────────────────────────────
# 方針：確認対象の URL は各取込モジュールの定数から組む（複製しない）。

def build_probes(registry: Registry) -> dict:
    """{dataset_key: {"kind": "imf"|"wb"|"oecd"|"bls"|"eurostat", ...}} を系列から導出。"""
    probes: dict = {}
    for s in registry.series.values():
        if s.is_derived or s.status in ("planned",):
            continue
        key = f"{s.org}:{s.dataset}"
        p = probes.setdefault(key, {"dataset": s.dataset, "org": s.org, "kind": None,
                                    "series": 0, "type": s.accessor.get("type", ""), "guide_only": True})
        p["series"] += 1
        p["guide_only"] = p["guide_only"] and s.status == "guide"
        t = s.accessor.get("type", "")
        a = s.accessor
        if t == "bls_api":
            # BLS API v1＝当年 1 リクエストで最新期を見る（日次 25 リクエスト枠を消費＝dataset 単位で 1 回）
            p["kind"] = "bls"; p.setdefault("codes", set()).add(str(a.get("series", "")))
        elif t == "eurostat_api":
            # dataset ごとに公表の鮮度が違う（HICP は止まり・失業率は現行＝2026-08-29 実測）＝全 dataset を見る。
            # クエリは取込と同じ組み立て（eurostat.API＋定義の params・geo の先頭 1 国）＝URL を複製しない
            p["kind"] = "eurostat"
            p.setdefault("queries", {})[str(a.get("dataset", ""))] = (dict(a.get("params") or {}), (a.get("geo") or ["DE"])[0])
            if a.get("probe") == "updated":
                p.setdefault("by_updated", set()).add(str(a.get("dataset", "")))
        elif t == "imf_dm":
            p["kind"] = "imf"; p.setdefault("indicators", set()).add(str(a.get("indicator", "")))
        elif t == "wb_api":
            p["kind"] = "wb"; p.setdefault("indicators", set()).add(str(a.get("indicator", "")))
        elif t == "oecd_sdmx" and a.get("probe") == "digest":
            p["kind"] = "oecd_digest"; p.setdefault("members", []).append(s)
        elif t == "oecd_sdmx":
            p["kind"] = "oecd"; p.setdefault("flows", set()).add(str(a.get("dataflow", "")))
        elif t == "omb_hist_xlsx":
            p["kind"] = "omb"; p.setdefault("tables", set()).add(str(a.get("table", "")))
        elif t in EXCLUDED_TYPES:
            p["kind"] = p["kind"] or "excluded"; p["excluded_reason"] = EXCLUDED_TYPES[t]
        else:
            p["kind"] = p["kind"] or "unsupported"
    return probes


# ── 各 probe の実行 ──────────────────────────────────────────────────────────

def run_probe(key: str, p: dict, state: dict) -> dict:
    row = _frame.new_row(p)
    prev = state.get(key, {})
    if p["kind"] == "bls":
        # 当年ウィンドウ 1 リクエストで最新期（BLS API v1・キー不要）。状態との比較で差分を判定。
        from intlstats.ingest.bls import API as BLS_API
        try:
            code = sorted(p.get("codes", {""}))[0]
            year = datetime.now().strftime("%Y")
            req = urllib.request.Request(BLS_API, method="POST",
                                         data=json.dumps({"seriesid": [code], "startyear": year, "endyear": year}).encode(),
                                         headers={"Content-Type": "application/json", "User-Agent": UA})
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                d = json.loads(r.read())
            data = d.get("Results", {}).get("series", [{}])[0].get("data", [])
            latest = max((f"{x['year']}-{x['period'][1:]}" for x in data if x.get("period", "").startswith("M")), default="")
            row["signal"] = f"最新 {latest}（{code}）"
            _frame.note_signal(row, key, state, prev)
        except Exception as e:  # noqa: BLE001
            _frame.fail(row, f"probe 失敗: {e}")
    elif p["kind"] == "eurostat":
        from intlstats.ingest.eurostat import API as EUROSTAT_API
        try:
            sigs = []
            for ds, (params, geo) in sorted(p.get("queries", {}).items()):
                q = [("format", "JSON"), ("lang", "en"), ("lastTimePeriod", "1"), ("geo", geo)] + sorted((k, str(v)) for k, v in params.items())
                d = get_json(EUROSTAT_API + ds + "?" + urllib.parse.urlencode(q))
                if ds in p.get("by_updated", ()):   # 年次の表＝更新日時で見る（値の無い次の年の列が先に立つ＝最新の期では気づけない）
                    sigs.append(f"更新 {d['updated']}（{ds}）")
                    continue
                latest = max(d["dimension"]["time"]["category"]["index"].keys()) if d else ""
                sigs.append(f"最新 {latest}（{ds}）")
            row["signal"] = " / ".join(sigs)
            _frame.note_signal(row, key, state, prev)
        except Exception as e:  # noqa: BLE001
            _frame.fail(row, f"probe 失敗: {e}")
    elif p["kind"] == "imf":
        from intlstats.ingest.intl import IMF_BASE
        years = []
        for ind in sorted(p.get("indicators", set())):
            d = get_json(IMF_BASE + ind)
            try:
                years.append(max(d["values"][ind][REFERENCE_COUNTRY].keys()))
            except Exception:  # noqa: BLE001
                _frame.fail(row, f"IMF 解析失敗（{ind}）")
        if years:
            row["signal"] = f"最新 {max(years)}"  # changed の判定は枠の「収録との比較」で行う
    elif p["kind"] == "wb":
        from intlstats.ingest.intl import WB_BASE
        for ind in sorted(p.get("indicators", set()))[:1]:
            d = get_json(WB_BASE.format(iso3=REFERENCE_COUNTRY, ind=ind).replace("per_page=200", "per_page=1") + "&mrnev=1")
            try:
                row["signal"] = f"最新 {d[1][0]['date']}"
            except Exception:  # noqa: BLE001
                _frame.fail(row, f"世銀 解析失敗（{ind}）")
    elif p["kind"] == "oecd":
        from intlstats.ingest.intl import OECD_BASE
        year = datetime.now().year
        for flow in sorted(p.get("flows", set()))[:1]:
            url = f"{OECD_BASE}{flow}/all?startPeriod={year - 2}&format=csvfilewithlabels"
            try:
                req = urllib.request.Request(url, headers={"User-Agent": UA})
                with urllib.request.urlopen(req, timeout=TIMEOUT * 3) as r:
                    rows_ = list(csv.DictReader(io.StringIO(r.read().decode("utf-8"))))
                periods = ([x.get("TIME_PERIOD", "") for x in rows_ if x.get("REF_AREA") == REFERENCE_COUNTRY]
                           or [x.get("TIME_PERIOD", "") for x in rows_])
                row["signal"] = f"最新 {max(periods)}" if periods else ""
            except Exception as e:  # noqa: BLE001
                _frame.fail(row, f"OECD 解析失敗（{e}）")
    elif p["kind"] == "oecd_digest":
        from intlstats.ingest.intl import oecd_select, oecd_url
        try:
            cells, fetched = [], {}
            for s in p.get("members", []):
                url = oecd_url(s.accessor)
                if url not in fetched:   # 同じ URL を分け合う系列は 1 回だけ取る（1 時間 60 本の枠）
                    req = urllib.request.Request(url, headers={"User-Agent": UA})
                    with urllib.request.urlopen(req, timeout=TIMEOUT * 5) as r:
                        fetched[url] = list(csv.DictReader(io.StringIO(r.read().decode("utf-8"))))
                cells += [(s.series_id, x["REF_AREA"], x["TIME_PERIOD"], x["OBS_VALUE"], status) for x, status in oecd_select(s, fetched[url])]
            if not cells:
                raise ValueError("取込が採る行が 0 件")
            digest = hashlib.sha256(json.dumps(sorted(cells), ensure_ascii=False).encode()).hexdigest()[:12]
            row["signal"] = f"指紋 {digest}（{len(cells)} 値・最新 {max(c[2] for c in cells)}）"
            _frame.note_signal(row, key, state, prev)
        except Exception as e:  # noqa: BLE001
            _frame.fail(row, f"OECD 解析失敗（{e}）")
    elif p["kind"] == "omb":
        from intlstats.ingest import omb
        try:
            page = urllib.request.Request(omb.INDEX_URL, headers={"User-Agent": UA})
            with urllib.request.urlopen(page, timeout=TIMEOUT * 2) as r:
                index = r.read().decode("utf-8", errors="replace")
            found = [omb.find_file(index, t) for t in sorted(p.get("tables", set()))]   # 1 つに決まらなければ失敗（推測しない）
            row["signal"] = f"版 {' / '.join(sorted({ed for _u, ed in found}))}（{'・'.join(u.rsplit('/', 1)[-1] for u, _ed in found)}）"
            _frame.note_signal(row, key, state, prev)
        except Exception as e:  # noqa: BLE001
            _frame.fail(row, f"probe 失敗: {e}")
    elif p["kind"] == "excluded":
        row["note"] = f"自動確認の対象外（{p.get('excluded_reason', '')}）"
        row["status"] = "excluded"
    else:
        _frame.fail(row, "unsupported（手動確認）")
    return row


def check(only: str = "") -> list[dict]:
    """全 dataset を probe して rows を返す（状態の保存込み）。`intlstats.ops.refresh` からも使う。枠は共有ライブラリ。"""
    registry = default_registry()
    store = ValueStore()
    return _frame.check(registry, store, build_probes(registry), run_probe, state_path=STATE_PATH,
                        stateless_kinds=STATELESS_KINDS, only=only)


def main(argv=None) -> int:
    return _frame.main(check, title="=== intlstats freshness（取得元の更新の存否確認）===", argv=argv)


if __name__ == "__main__":
    raise SystemExit(main())
