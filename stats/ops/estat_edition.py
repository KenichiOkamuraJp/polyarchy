"""
estat_edition＝年版ごとに表の番号（statsDataId）が変わる e-Stat の統計の、新しい年版の発見と切り替え（B61・2026-12-20）。

社会保障費用統計は年版ごとに新しい表が立ち、古い表は更新されない＝収録中の表の最新の年度を見るだけでは、新しい年版に気づけない
（令和6年度版を 5 か月見落とした）。e-Stat の表の一覧（getStatsList）から、**年・元号・数字を除いた表題と統計名が同じで、版が新しい表**を探す。

- **発見**（newer）＝e-Stat から取る全 dataset が対象（freshness から呼ばれる）。版＝統計名に書かれた年の最大（令和6年度→2024・
  2025年基準→2025）。統計名に年が無い表は、同じ番号のまま更新される表＝対象外。ほかの dataset に登録済みの表は数えない。
- **切り替え**（ensure_latest）＝MANAGED の dataset だけ（refresh から呼ばれる）。番号の正は `data/registry/edition_<dataset>.json`（seed が読む）。
  候補が 1 つに決まり、使っている分類のコードと名前が新旧で同じときだけ書き換える。違えば EditionError＝人が原典を見る（黙って選ばない）。
  取り込んだ後、過去の値の改定は exact_match が落ちて知らせる（評価問の期待値は自動で直さない）。
- 表題そのものが書き換わった年版は見つけられない。

実行（リポジトリ root）：  python -m stats.ops.estat_edition        # 発見だけ（書き換えない）。新しい年版があれば exit 1
切り替えは定型更新（`python -m stats.ops.refresh`）がやる。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Callable, Iterable, Optional

from polyarchy_common.logsetup import configure_quiet_logging, get_logger

from stats.core.paths import REGISTRY_DIR
from stats.core.registry import Registry, default_registry
from stats.ingest._base import SourceError, today

configure_quiet_logging()
log = get_logger("polyarchy.stats.ops")

# 自動で切り替える dataset（seed が edition_<dataset>.json を読む）
MANAGED = (("ipss", "shaho"), ("ipss", "shaho_fin"))

_ERA = {"令和": 2018, "平成": 1988, "昭和": 1925}
_ERA_RE = re.compile(r"(令和|平成|昭和)(元|\d{1,2})年")
_YEAR_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})年")
_RANGE_RE = re.compile(r"(?<!\d)((?:19|20)\d{2})~(?:19|20)\d{2}")


class EditionError(SourceError):
    """新しい年版はあるが、自動では切り替えられない（候補が 1 つに決まらない・表の形が違う）。"""


# ── 純関数 ───────────────────────────────────────────────────────────────────

def _nfkc(s: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def title_of(table: dict) -> str:
    t = table.get("TITLE", "")
    return str(t.get("$", "")) if isinstance(t, dict) else str(t)


def edition_of(text: str) -> int:
    """統計名に書かれた年の最大（西暦）。無ければ 0。"""
    s = _nfkc(text)
    years = [_ERA[e] + (1 if n == "元" else int(n)) for e, n in _ERA_RE.findall(s)] + [int(y) for y in _YEAR_RE.findall(s)]
    return max(years, default=0)


def shape_of(table: dict) -> tuple:
    """年版をまたいで同じ表かを見る鍵＝統計名と表題から年・元号・数字を除いたもの＋表題の期間の始まり
    （「1950～1963年度」と「1964～2024年度」は別の表・終わりの年は年版で動くので見ない）。"""
    def strip(s: str) -> str:
        return re.sub(r"\d+", "#", _ERA_RE.sub("#年", _nfkc(s)))
    title = title_of(table)
    return strip(table.get("STATISTICS_NAME", "")), strip(title), tuple(_RANGE_RE.findall(_nfkc(title)))


def newer(held: Iterable[dict], tables: Iterable[dict], registered: Iterable[str]) -> list[dict]:
    """収録中の表 held（dataset の全部）より版が新しく、形が同じ表。dataset が持つ最も新しい版と比べる。ほかで登録済みの表は除く。"""
    held, registered = list(held), set(registered)
    cur = max((edition_of(t.get("STATISTICS_NAME", "")) for t in held), default=0)
    if not cur:
        return []
    shapes = {shape_of(t) for t in held if edition_of(t.get("STATISTICS_NAME", ""))}
    hits = {t["@id"]: t for t in tables
            if edition_of(t.get("STATISTICS_NAME", "")) > cur and shape_of(t) in shapes and t["@id"] not in registered}
    return sorted(hits.values(), key=lambda t: (edition_of(t["STATISTICS_NAME"]), t["@id"]))


def same_codes(old: dict, new: dict, accessors: Iterable[dict]) -> list[str]:
    """使っている分類（cdTab・cdCat01 等）のコードの名前が新旧の表で同じか。違うものの一覧（空なら同じ）。old/new＝{軸: {コード: 名前}}。"""
    bad = set()
    for a in accessors:
        for k, code in a.items():
            if k.startswith("cd") and k != "cdTime":
                axis = k[2:3].lower() + k[3:]
                o, n = old.get(axis, {}).get(code), new.get(axis, {}).get(code)
                if o is None or _nfkc(o) != _nfkc(n or ""):
                    bad.add(f"{k}={code}（{o} → {n}）")
    return sorted(bad)


# ── e-Stat への問い合わせ ────────────────────────────────────────────────────

def _list(x) -> list:
    return x if isinstance(x, list) else [x]


def _call(endpoint: str, params: dict) -> dict:
    from stats.ingest.estat import _get, load_app_id
    return _get(endpoint, params, load_app_id())


def meta(sid: str) -> dict:
    return _call("getMetaInfo", {"statsDataId": sid})["GET_META_INFO"]["METADATA_INF"]


def tables_of(stats_code: str) -> list[dict]:
    """政府統計コードの全表。一覧が途中で切れていたらエラー（見落としを「無い」にしない）。"""
    d = _call("getStatsList", {"statsCode": stats_code, "limit": 100000})["GET_STATS_LIST"]["DATALIST_INF"]
    if (d.get("RESULT_INF") or {}).get("NEXT_KEY"):
        raise SourceError(f"e-Stat の表の一覧が途中で切れている（statsCode={stats_code}）")
    return _list(d["TABLE_INF"])


def axes(m: dict) -> dict:
    return {o["@id"]: {c["@code"]: c["@name"] for c in _list(o["CLASS"])} for o in _list(m["CLASS_INF"]["CLASS_OBJ"])}


def ids_of(accessor: dict) -> set[str]:
    """accessor が指す表の番号（複数の表を束ねる系列は全部）。"""
    return {str(x["statsDataId"]) for x in [accessor, *(accessor.get("parts") or [])] if x.get("statsDataId")}


def registered_ids(registry: Registry) -> set[str]:
    return {i for s in registry.series.values() if s.accessor.get("type") == "estat" and s.status == "registered" for i in ids_of(s.accessor)}


def find_newer(held: list[dict], registered: Iterable[str], tables: Callable[[str], list[dict]] = tables_of) -> list[dict]:
    """収録中の表の TABLE_INF から、新しい年版の表を e-Stat で探す。統計名に年が無い dataset は問い合わせない。"""
    held = [t for t in held if edition_of(t.get("STATISTICS_NAME", ""))]
    codes = {t["STAT_NAME"]["@code"] for t in held}
    return newer(held, [t for c in sorted(codes) for t in tables(c)], registered)


# ── 切り替え（MANAGED だけ）──────────────────────────────────────────────────

def path_of(dataset: str) -> Path:
    return REGISTRY_DIR / f"edition_{dataset}.json"


def current(dataset: str) -> dict:
    return json.loads(path_of(dataset).read_text(encoding="utf-8"))


def ensure_latest(org: str, dataset: str) -> Optional[dict]:
    """新しい年版があれば edition_<dataset>.json を書き換える（登録簿の作り直しは呼び出し側）。返り値＝書いた中身か None。"""
    registry = default_registry()
    series = [s for s in registry.series.values() if (s.org, s.dataset) == (org, dataset) and s.status == "registered" and not s.is_derived]
    sid = current(dataset)["statsDataId"]
    if {i for s in series for i in ids_of(s.accessor)} != {sid}:
        raise EditionError(f"{dataset}: 登録簿の表の番号が edition_{dataset}.json と違う（seed_registry を流す）")
    old = meta(sid)
    hits = find_newer([old["TABLE_INF"]], registered_ids(registry))
    if not hits:
        return None
    top = edition_of(hits[-1]["STATISTICS_NAME"])
    latest = [t for t in hits if edition_of(t["STATISTICS_NAME"]) == top]
    if len(latest) != 1:
        raise EditionError(f"{dataset}: 新しい年版（{top}）の候補が {len(latest)} 表＝1 つに決まらない: {[(t['@id'], title_of(t)) for t in latest]}")
    new_id = latest[0]["@id"]
    bad = same_codes(axes(old), axes(meta(new_id)), [s.accessor for s in series])
    if bad:
        raise EditionError(f"{dataset}: 新しい年版 {new_id} は分類の中身が違う＝原典を見て取込を直す: {bad[:5]}")
    doc = {"statsDataId": new_id, "edition": top, "statistics_name": latest[0]["STATISTICS_NAME"], "applied_at": today()}
    path_of(dataset).write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log.info("%s の年版を更新: %s → %s（%s）", dataset, sid, new_id, doc["statistics_name"])
    return doc


def main(argv=None) -> int:
    argparse.ArgumentParser(description="e-Stat の年版ごとの表の、新しい年版の発見（書き換えない）").parse_args(argv)
    registry = default_registry()
    held: dict[str, set[str]] = {}
    for s in registry.series.values():
        if s.accessor.get("type") == "estat" and s.status == "registered":
            held.setdefault(f"{s.org}:{s.dataset}", set()).update(ids_of(s.accessor))
    found = False
    for key, ids in sorted(held.items()):
        hits = find_newer([meta(i)["TABLE_INF"] for i in sorted(ids)], registered_ids(registry))
        found = found or bool(hits)
        print(f"{key}: " + ("・".join(f"新しい年版 {t['@id']}（{t['STATISTICS_NAME']}）" for t in hits) or "新しい年版なし"))
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
