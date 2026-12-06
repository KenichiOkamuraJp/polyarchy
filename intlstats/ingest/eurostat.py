"""
Eurostat 配信 API（statistics/1.0・JSON-stat 2.0）からの取込（2026-08-29・2026-12-05 に統計参照DB から移した）。
2026-12-06（B56 段 3）：値を原文の文字列のまま読む・状態の印を残す・年次の表を扱う・EU 加盟 27 か国の国コード。

- 取得元＝https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/<dataset>?format=JSON&lang=en&…（キー不要）。
- 国は Eurostat の 2 文字のコード（DE/FR/IT/ES…・ギリシャは EL）で問い合わせ、**ISO3（DEU/FRA/ITA/ESP…）に写して region に刻む**
  （国際系列の作法＝ISO3 のみ。EA20/EU27 等の集計値は ISO3 でないため収録しない＝WEO と同じ判断）。系列の国の一覧に無い国は採らない
  （Eurostat の利用条件＝EU・EFTA・加盟候補国以外の国のデータは商用の再利用ができない＝原典にあっても採らない）。
- JSON-stat の展開＝id/size の次元順で線形 index を復元（geo×time 以外の次元はクエリで 1 値に固定する）。
- **値は原文の文字列のまま**（JSON の数値を数として読まない＝`4.10` を `4.1` にしない）。小数 1 桁の表（HICP・失業率）は、
  数として読んでも同じ字になる（2026-12-06 に全 3,361 値で確かめた）＝読み方を変えても既存の値は変わらない。
- **状態の印（p=暫定値・e=推計値・d=定義が異なる・b=系列断層…）を値の status に残す**（2026-12-06 までは捨てていた）。
  1 つのセルに複数の印が付くと文字が並ぶ（`bd`）＝1 文字ずつ意味を付けて「／」でつなぐ。知らない文字は文字のまま残す。
- 期は系列の周期で決まる＝月次は `YYYY-MM`、年次は `YYYY`（周期と合わない期は採らない）。
- **実測（2026-08-29）**：prc_hicp_manr（HICP 前年比）は 2025-12 で止まっている・une_rt_m（失業率）は 2026-06/07 まで現行＝
  提供の鮮度がデータセットで違う（notes に明記・埋めない）。
- accessor: {"type": "eurostat_api", "dataset": "prc_hicp_manr", "params": {"coicop": "CP00", "unit": "RCH_A"}, "geo": ["DE","FR","IT","ES"]}
  値の accessor には、表・国・期に加えて、固定した次元（params）も刻む＝原典の同じセルに戻れる。

実行（リポジトリ root）：
    python -m intlstats.ingest.eurostat --all
"""
from __future__ import annotations

import json
import sys
import urllib.parse
import urllib.request
from typing import Optional

from polyarchy_common.logsetup import configure_quiet_logging, get_logger

from intlstats.core.registry import Series
from intlstats.core.values import ValueRecord
from intlstats.ingest._base import USER_AGENT, SourceError, cache_path, finish, is_numeric, run_cli, today

configure_quiet_logging()
log = get_logger("polyarchy.intlstats.ingest.eurostat")
API = "https://ec.europa.eu/eurostat/api/dissemination/statistics/1.0/data/"
TYPES = ("eurostat_api",)
# Eurostat の国コード → ISO 3166-1 の 3 文字（EU 加盟 27 か国。ギリシャは EL）。ここに無い国・集計は採らない
ISO2TO3 = {"AT": "AUT", "BE": "BEL", "BG": "BGR", "HR": "HRV", "CY": "CYP", "CZ": "CZE", "DK": "DNK", "EE": "EST", "FI": "FIN",
           "FR": "FRA", "DE": "DEU", "EL": "GRC", "HU": "HUN", "IE": "IRL", "IT": "ITA", "LV": "LVA", "LT": "LTU", "LU": "LUX",
           "MT": "MLT", "NL": "NLD", "PL": "POL", "PT": "PRT", "RO": "ROU", "SK": "SVK", "SI": "SVN", "ES": "ESP", "SE": "SWE"}
# 状態の印（Eurostat の flags）＝1 文字ごとの意味。原典の表の extension.status.label で実在を確かめたものと、公開の凡例の主なもの
FLAG_LABEL = {"b": "b=系列断層", "d": "d=定義が異なる", "e": "e=推計値", "p": "p=暫定値", "c": "c=秘匿", "f": "f=予測値",
              "n": "n=有意でない", "s": "s=Eurostat による推計", "u": "u=信頼性が低い", "z": "z=該当なし"}
_PERIOD_LEN = {"m": 7, "a": 4}   # 周期 → 期の表記の長さ（YYYY-MM／YYYY）


class EurostatError(SourceError):
    pass


def loads(text: str) -> dict:
    """JSON-stat を読む。**数値は文字列のまま**（値を数として読むと末尾の 0 が落ちる）＝大きさ・番号は unpack が整数に直す。"""
    return json.loads(text, parse_float=str, parse_int=str)


def flag_text(code: str) -> str:
    """状態の印の文字の並び（例 `bd`）→ 表示（`b=系列断層／d=定義が異なる`）。空は空。"""
    return "／".join(FLAG_LABEL.get(ch, ch) for ch in (code or "").strip() if ch.strip())


def unpack(d: dict) -> list[tuple[str, str, str, str]]:
    """JSON-stat 2.0 → [(geo, period, value, 状態の印の文字)…]（純関数・geo/time 以外の次元は 1 値前提＝多値ならエラー）。
    value は読んだときの型のまま返す（`loads` で読めば原文の文字列）。"""
    ids, sizes = d["id"], [int(n) for n in d["size"]]
    for dim, n in zip(ids, sizes):
        if dim not in ("geo", "time") and n != 1:
            raise EurostatError(f"次元 {dim} が {n} 値（クエリで 1 値に固定する）")
    geo_idx = {int(v): k for k, v in d["dimension"]["geo"]["category"]["index"].items()}
    time_idx = {int(v): k for k, v in d["dimension"]["time"]["category"]["index"].items()}
    flags = d.get("status") or {}
    # 線形 index の復元：後ろの次元ほど早く回る（row-major）
    strides: dict[str, int] = {}
    acc = 1
    for dim, n in reversed(list(zip(ids, sizes))):
        strides[dim] = acc
        acc *= n
    out = []
    for k, v in d.get("value", {}).items():
        i = int(k)
        g = geo_idx[(i // strides["geo"]) % len(geo_idx)]
        t = time_idx[(i // strides["time"]) % len(time_idx)]
        out.append((g, t, v, str(flags.get(k, "") or "")))
    return out


def ingest_series(s: Series, *, dry_run: bool = False, day: Optional[str] = None) -> int:
    day = day or today()
    a = s.accessor
    if a.get("type") != "eurostat_api":
        raise ValueError(f"{s.series_id}: accessor.type={a.get('type')} は対象外")
    if s.freq not in _PERIOD_LEN:
        raise ValueError(f"{s.series_id}: 周期 {s.freq} は Eurostat の取込の対象外（月次・年次）")
    ds = str(a["dataset"])
    params = {k: str(v) for k, v in (a.get("params") or {}).items()}
    q = [("format", "JSON"), ("lang", "en")] + sorted(params.items())
    q += [("geo", g) for g in a.get("geo", [])]
    url = API + ds + "?" + urllib.parse.urlencode(q)
    cp = cache_path("eurostat", day, f"{ds}_{s.measure}.json")
    if not cp.exists():
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=180) as r:
            cp.write_bytes(r.read())
    d = loads(cp.read_text(encoding="utf-8"))
    if "error" in d and not d.get("value"):
        raise EurostatError(f"{s.series_id}: API エラー {str(d['error'])[:200]}")
    recs: list[ValueRecord] = []
    for g2, t, v, flag in unpack(d):
        iso3 = ISO2TO3.get(g2)
        if iso3 is None or iso3 not in s.region_codes or v is None:
            continue
        if len(t) != _PERIOD_LEN[s.freq] or (s.freq == "m") != (t[4:5] == "-"):  # 系列の周期と合わない期は採らない
            continue
        if not is_numeric(str(v)):
            raise EurostatError(f"{s.series_id}: 数値でない値 {v!r}（{g2}・{t}）")
        recs.append(ValueRecord(series_id=s.series_id, period=t, region=iso3, value=str(v), status=flag_text(flag),
                                vintage=day, retrieved_at=day,
                                accessor={"type": "eurostat_api", "dataset": ds, "geo": g2, "time": t, **params,
                                          "url": url, "cache": f"cache/eurostat/{day}/{ds}_{s.measure}.json"}))
    if not recs:
        raise EurostatError(f"{s.series_id}: 値が0件（dataset={ds}）")
    periods = [x.period for x in recs]
    log.info("%s: %s → 値 %d（%s〜%s・%d か国）", s.series_id, ds, len(recs), min(periods), max(periods),
             len({x.region for x in recs}))
    return finish(s, recs, dry_run=dry_run, exc=EurostatError)


def main(argv: Optional[list[str]] = None) -> int:
    return run_cli(TYPES, ingest_series, "Eurostat 配信 API 取込（月次・年次の表＝JSON-stat・キー不要）", argv)


if __name__ == "__main__":
    sys.exit(main())
