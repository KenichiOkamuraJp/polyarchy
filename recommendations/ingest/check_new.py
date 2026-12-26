"""
提言の新着チェック（読み取り専用・ダウンロードなし）。

設計＝docs/運用設計.md §1.4（2026-09-03）。5 団体の目次（collect.py の index 関数＝実装を複製しない）を
走査し、catalog.csv に**未収録**の文書を数える。PDF/本文の取得は一切しない＝「新着があるか」だけを毎日知るための
チェック。取込の実行は従来どおり RUNBOOK §5（品質ゲートを通してから）＝本モジュールは検出まで。

catalog に行はあるが取得に失敗したまま（status=error）の文書は、新着とは別に unfetched で数える（B65・2026-12-26＝行があるだけで
収録済みとみなし、取れなかった新しい文書が二度と出てこなかった）。数えるのは当年と前年の文書だけ＝古いリンク切れを毎回出さない。

出力＝recommendations/data/cache/update_check.json（checked_at・団体別の目次件数/新着数/新着例/取れていない数と例）。
ダッシュボード（polyarchy_common.ops_dashboard）が新着数と時刻を表示する。

実行（リポジトリ root）：
    python -m recommendations.ingest.check_new           # 全団体
    python -m recommendations.ingest.check_new --json    # 結果を stdout にも JSON で
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import date, datetime
from pathlib import Path

from polyarchy_common.logsetup import configure_quiet_logging, get_logger

configure_quiet_logging()
log = get_logger("recommendations.check_new")

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "recommendations" / "data" / "catalog.csv"
OUT_PATH = ROOT / "recommendations" / "data" / "cache" / "update_check.json"


def catalog_ids() -> tuple[set[str], set[str]]:
    """(catalog にある doc_id, そのうち取得に失敗したままの当年・前年の文書)。"""
    with open(CATALOG, encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("doc_id")]
    fetched = {r["doc_id"] for r in rows if r.get("status") != "error"}
    since = str(date.today().year - 1)
    unfetched = {r["doc_id"] for r in rows if r.get("status") == "error" and (r.get("date") or "")[:4] >= since}
    return {r["doc_id"] for r in rows}, unfetched - fetched


def _known(ids: set[str], bases: list[str]) -> bool:
    """候補 base のいずれかが catalog に居るか（nissho 複数 PDF の _N サフィックスも一致とみなす）。"""
    for b in bases:
        if b in ids or any(i.startswith(b + "_") for i in ids):
            return True
    return False


ORGS = ("keidanren", "rengo", "nissho", "doyukai", "gov")


def _gov_cands(sources: dict, errors: dict[str, str]) -> list[tuple[list[str], str]]:
    """政府の系統を 1 つずつ。1 系統の失敗（経済産業省の WAF のチャレンジ・ページの改装）でほかの系統の新着を隠さない
    （2026-11-14）。失敗した系統は errors に積む＝呼び出し側が行を「チェック失敗」にする。"""
    cands = []
    for src, fn in sources.items():
        try:
            cands += [([f"gov_{src}_{e['num']}"], e["title"]) for e in fn()]
        except Exception as e:  # noqa: BLE001
            errors[src] = str(e)[:80]
    return cands


def check() -> dict:
    ids, unfetched = catalog_ids()
    result = {"checked_at": datetime.now().isoformat(timespec="seconds"), "orgs": {}}
    # 目次の取得と解析は collect（requests・bs4）。import が落ちたら全団体を「チェック失敗」として書く（B48・2026-10-30＝箱の
    # ロックから bs4 が外れて落ちたとき、結果のファイルが前のまま残り、ダッシュボードが古い「最終チェック」を出し続けた）。
    try:
        from recommendations.ingest.collect import (GOV_SOURCES, doyukai_index,
                                                    keidanren_index, nissho_index,
                                                    rengo_teigen_index)
    except ImportError as e:
        msg = f"import 失敗: {e}"[:200]
        log.warning("新着チェック失敗（全団体）: %s", msg)
        result["import_error"] = msg
        result["orgs"] = {org: {"total_index": 0, "new": 0, "new_samples": [], "unfetched": 0, "unfetched_samples": [], "error": msg}
                          for org in ORGS}
        return result
    # 団体ごとに独立に走らせ、1 団体の失敗（サイト改修等）が他を止めないようにする。
    y = date.today().year
    plans = {
        "keidanren": lambda: [([f"keidanren_{yr}_{e['num']}"], e["title"])
                              for yr in (y, y - 1) for e in keidanren_index(yr)],
        "rengo": lambda: [([f"rengo_{e['num']}", f"rengo_teigen_{e['num']}"], e["title"])
                          for e in rengo_teigen_index()],
        "nissho": lambda: [([f"nissho_{e['year']}_{e['stem']}"], e["title"]) for e in nissho_index()],
        "doyukai": lambda: [([f"doyukai_{e['year']}_{e['stem']}"], e["title"]) for e in doyukai_index()],
        "gov": lambda: _gov_cands(GOV_SOURCES, gov_errors),
    }
    gov_errors: dict[str, str] = {}
    for org, plan in plans.items():
        row = {"total_index": 0, "new": 0, "new_samples": [], "unfetched": 0, "unfetched_samples": [], "error": None}
        try:
            cands = plan()
            row["total_index"] = len(cands)
            # 目次 0 件＝取れていない（2026-10-30・連合のサイトが HTTP 200 でメンテナンスのページを返し、「新着 0」と書いていた）。
            # どの団体も目次が空になることはない＝「無い」ではなく「チェック失敗」にする。
            if not cands:
                raise RuntimeError("目次が 0 件（サイトのメンテナンス・改装の疑い＝取れていない）")
            for bases, title in cands:
                if not _known(ids, bases):
                    row["new"] += 1
                    if len(row["new_samples"]) < 3:
                        row["new_samples"].append(title[:60])
                elif _known(unfetched, bases) and not _known(ids - unfetched, bases):
                    row["unfetched"] += 1
                    if len(row["unfetched_samples"]) < 3:
                        row["unfetched_samples"].append(title[:60])
            if org == "gov" and gov_errors:  # 取れた系統の新着は数えたうえで、行は「チェック失敗」にする
                row["source_errors"] = gov_errors
                raise RuntimeError("目次が取れない系統: " + "・".join(gov_errors))
        except Exception as e:  # noqa: BLE001
            row["error"] = str(e)[:200]
            log.warning("新着チェック失敗（%s）: %s", org, e)
        result["orgs"][org] = row
        log.info("新着チェック %s: 目次 %d 件・新着 %d 件・取れていない %d 件%s", org, row["total_index"], row["new"], row["unfetched"],
                 f"（error: {row['error']}）" if row["error"] else "")
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="提言の新着チェック（読み取り専用・catalog 未収録を数えるだけ）")
    ap.add_argument("--json", action="store_true", help="結果を stdout にも JSON で出す")
    a = ap.parse_args(argv)
    result = check()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    total_new = sum(o["new"] for o in result["orgs"].values())
    errs = [k for k, o in result["orgs"].items() if o["error"]]
    unfetched = [t for o in result["orgs"].values() for t in o["unfetched_samples"]]
    n_unfetched = sum(o["unfetched"] for o in result["orgs"].values())
    print(f"新着チェック: 合計 新着 {total_new} 件"
          + (f"・取れていない {n_unfetched} 件（{'／'.join(unfetched)}）" if n_unfetched else "")
          + (f"・チェック失敗 {','.join(errs)}" if errs else "") + f" → {OUT_PATH}",
          file=sys.stderr)
    if a.json:
        print(json.dumps(result, ensure_ascii=False, indent=1))
    return 1 if result.get("import_error") else 0   # 1 団体のサイトの失敗は 0（best-effort）・import の失敗は 1（更新チェックが ⚠ を出す）


if __name__ == "__main__":
    raise SystemExit(main())
