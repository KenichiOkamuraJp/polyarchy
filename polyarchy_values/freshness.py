"""
鮮度確認（取得元に新しいデータが出たかの**存否確認**）の枠。読み取りのみ・値は取り込まない。

どのコーパスでも同じ部分だけを置く＝状態ファイルの読み書き・取込待ちの持ち越し・結果の行の形・表示と終了コード。
**取得元ごとの探り方（どの URL を見て、何を signal にするか）は置かない**＝各コーパスの `ops/freshness.py` が
`build_probes(registry)`（dataset → 確認する対象）と `run_probe(key, probe, state)`（1 つの確認）を持ち、ここの `check` に渡す。

- 行の形：`dataset`・`org`・`series`・`type`・`changed`（True／False／None＝分からない）・`signal`・`note`・
  `status`（ok／error／config_missing／excluded）・`stored_last`（収録の最終期）・`ingested_at`（値の retrieved_at の最大）・
  `pending_since`（取込待ちの開始日）。失敗の数え方は status で行う（note の文言で判定しない）。
- `changed` は「前回の確認からの差分」＝日次で回すと翌日には消える。取り込まれずに溜まっている分は **pending**（取込待ち）で見る＝
  変化を検知した日を状態に残し、その日以降に取り込まれる（その dataset の値の retrieved_at が追いつく）まで消さない。
  収録と取得元を直接比べる型（`stateless_kinds`）は今の比較がそのまま pending。系列が全部 status=guide の dataset
  （値を持たない）は、再取込するものが無いので pending に数えない。
- 終了コード：0=変化なし／1=更新あり（取込待ちを含む）／2=probe 失敗あり（更新ありが混在すれば 1 を優先）。

probe の辞書に要る欄＝`dataset`・`org`・`series`・`type`・`kind`・`guide_only`（ほかは各コーパスの `run_probe` が使う）。
サービス（`stats/` ほか）は import しない。第三者の依存は無い。
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

TIMEOUT = 60
_LOG = logging.getLogger("polyarchy.values.freshness")


def fail(row: dict, note: str, status: str = "error") -> None:
    """probe の失敗を行に刻む（status で数える＝note の文言は表示用）。"""
    row["note"] = note
    row["status"] = status


def carry_pending(since, changed, ingested_at: str, today: str, stateless: bool = False, guide_only: bool = False):
    """取込待ちの開始日を返す（無ければ None）。since＝前回までの開始日・ingested_at＝その dataset の値の retrieved_at の最大。
    検知の日以降に取り込まれていれば消す（同じ日の取込も取り込み済みとみなす）。guide_only＝値を持たない dataset（取り込むものが無い）。"""
    if guide_only:
        return None
    if stateless and changed is not None:  # probe 失敗（None）の日は前回の状態を持ち越す
        since = (since or today) if changed else None
    elif changed:
        since = since or today
    if since and ingested_at and ingested_at[:10] >= since:
        return None
    return since


# ── 低レベル probe ──────────────────────────────────────────────────────────

def head(url: str, *, ua: str, timeout: int = TIMEOUT) -> dict:
    """HEAD（不可なら Range 付き GET）で Last-Modified/ETag を取る。失敗は {'error': ...}。"""
    for method, rng in (("HEAD", None), ("GET", "bytes=0-0")):
        try:
            req = urllib.request.Request(url, method=method, headers={"User-Agent": ua, **({"Range": rng} if rng else {})})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return {"last_modified": r.headers.get("Last-Modified", ""), "etag": r.headers.get("ETag", ""),
                        "content_length": r.headers.get("Content-Length", "") if method == "HEAD" else "",
                        "status": r.status}
        except Exception as e:  # noqa: BLE001
            err = str(e)
    return {"error": err}


def jst_date(http_date: str) -> str:
    """Last-Modified（HTTP 日付）→ JST の日付（値の retrieved_at と同じ物差し）。読めなければ空。"""
    from email.utils import parsedate_to_datetime
    from zoneinfo import ZoneInfo
    try:
        return parsedate_to_datetime(http_date).astimezone(ZoneInfo("Asia/Tokyo")).date().isoformat()
    except Exception:  # noqa: BLE001
        return ""


def get_json(url: str, *, ua: str, timeout: int = TIMEOUT, log: Optional[logging.Logger] = None) -> Optional[dict]:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": ua})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception as e:  # noqa: BLE001
        (log or _LOG).warning("probe 失敗: %s ＝ %s", url, e)
        return None


def note_signal(row: dict, key: str, state: dict, prev: dict, first_note: str = "初回記録（次回から差分判定）") -> None:
    """signal を前回の状態と比べて changed を決め、状態に残す（前回が無ければ None＝初回の記録）。"""
    row["changed"] = (prev.get("signal") != row["signal"]) if prev.get("signal") else None
    state[key] = {"signal": row["signal"], "checked_at": datetime.now().isoformat(timespec="seconds")}
    if row["changed"] is None:
        row["note"] = first_note


def new_row(p: dict) -> dict:
    """1 つの確認の結果の行（既定は「分からない」）。"""
    return {"dataset": p["dataset"], "org": p["org"], "series": p["series"], "type": p["type"],
            "changed": None, "signal": "", "note": "", "status": "ok"}


def stored_last_period(registry, store, org: str, dataset: str) -> tuple[str, str]:
    """dataset の収録済み最終 period（系列の実データ最大値・粒度混在は文字列 max の目安）と、値の retrieved_at の最大（＝最後に取り込んだ日）。"""
    last, ingested = "", ""
    for s in registry.series.values():
        if s.org != org or s.dataset != dataset or not store.has_data(s.series_id):
            continue
        ps = store.all_periods(s.series_id)
        if ps:
            last = max(last, ps[-1])
        ingested = max(ingested, store.last_retrieved(s.series_id))
    return last, ingested


# ── 枠：全 dataset を確認して行を返す ─────────────────────────────────────────

def check(registry, store, probes: dict, run_probe: Callable[[str, dict, dict], dict], *, state_path: Path,
          stateless_kinds: tuple[str, ...] = (), only: str = "", last_period_cache: Optional[dict] = None) -> list[dict]:
    """全 dataset を probe して rows を返す（状態ファイルの保存込み）。

    probes＝`{dataset_key: {...}}`（各コーパスの build_probes の結果）／run_probe(key, probe, state)＝1 つの確認（行を返す・
    状態を書き換えてよい）／stateless_kinds＝収録と取得元を直接比べる kind（pending は今の比較だけで決める）／
    last_period_cache＝(org, dataset) → 収録の最終期 を書き足す辞書（呼び出し側が後で使うとき）。
    """
    state = {}
    if state_path.exists():
        try:
            state = json.loads(state_path.read_text())
        except Exception:  # noqa: BLE001
            state = {}
    cache = last_period_cache if last_period_cache is not None else {}
    rows = []
    today = datetime.now().date().isoformat()
    for key, p in sorted(probes.items()):
        if only and only not in p["dataset"]:
            continue
        cache[(p["org"], p["dataset"])], ingested = stored_last_period(registry, store, p["org"], p["dataset"])
        since = state.get(key, {}).get("pending_since")
        row = run_probe(key, p, state)
        row["stored_last"] = cache[(p["org"], p["dataset"])]
        # API 系で「取得元の最新 year > 収録の最新 year」なら更新あり（年の文字列比較で足りる範囲のみ）
        if row["changed"] is None and row["signal"].startswith("最新 ") and row["stored_last"]:
            src_year = row["signal"][3:].strip()[:4]
            stored_year = row["stored_last"].removeprefix("FY")[:4]
            if src_year.isdigit() and stored_year.isdigit():
                row["changed"] = src_year > stored_year
        # 取込待ち（日次の差分では翌日に消える分を、取り込まれるまで残す）。probe 失敗の日は前回の状態をそのまま持ち越す
        row["ingested_at"] = ingested
        # 検知の日＝取得元の更新日が分かれば（Last-Modified）その日・無ければ今日（久しぶりの実行で取込済みの変化を待ちにしない）
        src_date = row.pop("source_date", "")
        detected = min(today, src_date or today)
        if since and src_date:
            since = min(since, src_date)
        row["pending_since"] = carry_pending(since, row["changed"], ingested, detected, stateless=p["kind"] in stateless_kinds,
                                             guide_only=p["guide_only"])
        if p["guide_only"] and row["changed"]:
            row["note"] = (row["note"] + " " if row["note"] else "") + "guide だけ（取り込む値は無い）＝原典の読み方の記述の見直しが要るかを見る"
        if row["pending_since"]:
            state.setdefault(key, {})["pending_since"] = row["pending_since"]
        else:
            state.get(key, {}).pop("pending_since", None)
        rows.append(row)

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1))
    return rows


def main(check_fn: Callable[[str], list[dict]], *, title: str, argv=None) -> int:
    """CLI の枠（`--json`・`--only`）。check_fn(only)＝行の一覧／title＝日本語サマリの見出し。"""
    ap = argparse.ArgumentParser(description="取得元の更新の存否確認（読み取りのみ・値は取り込まない）")
    ap.add_argument("--json", action="store_true", help="機械可読 JSON で出力")
    ap.add_argument("--only", default="", help="dataset 名の部分一致で絞る")
    a = ap.parse_args(argv)

    rows = check_fn(a.only)

    changed = [r for r in rows if r["changed"]]
    pending = [r for r in rows if r["pending_since"]]
    errors = [r for r in rows if r["status"] == "error"]
    unconfigured = [r for r in rows if r["status"] == "config_missing"]
    excluded = [r for r in rows if r["status"] == "excluded"]
    if a.json:
        print(json.dumps({"checked_at": datetime.now().isoformat(timespec="seconds"),
                          "changed": len(changed), "pending": len(pending), "errors": len(errors),
                          "config_missing": len(unconfigured), "excluded": len(excluded), "rows": rows}, ensure_ascii=False, indent=1))
    else:
        print(title, file=sys.stderr)
        w = max(len(r["dataset"]) for r in rows) if rows else 10
        for r in rows:
            mark = "更新あり" if r["changed"] else ("取込待ち" if r["pending_since"] else ("—" if r["changed"] is False else "？"))
            wait = f"（{r['pending_since']} に検知・最終取込 {r['ingested_at'] or '-'}）" if r["pending_since"] else ""
            print(f"  [{mark}] {r['dataset']:<{w}} 収録={r['stored_last'] or '-':<9} 取得元={r['signal'] or '-'}{wait} {r['note']}",
                  file=sys.stderr)
        print(f"総合: 更新あり {len(changed)}・取込待ち {len(pending)} dataset・probe 不能 {len(errors)}"
              f"・設定なし {len(unconfigured)}・対象外 {len(excluded)}（詳細は --json）", file=sys.stderr)
    return 1 if (changed or pending) else (2 if errors else 0)
