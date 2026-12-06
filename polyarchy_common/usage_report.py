"""
週次利用レポート（段 1＝ローカル生成・静的 HTML 1 枚）。

設計＝docs/運用設計.md §4.2。管理 Web アプリは作らない＝ログから静的レポートを生成する。
入力＝各サービス（recommendations / stats / companies）の捕捉ログ JSONL（ローカル＋ `--s3-bucket` 指定時は箱の保護コピーを
ミラーしてマージ）＋ stats freshness の状態＋ /healthz 応答（best-effort）。
出力＝
  ① `ops/usage/weekly.jsonl` … 週次 1 行の集計（**数字のみ＝検索語・個人を含まない**）。
     生ログは 30 日で消えるが、この集計は恒久蓄積できる（プライバシーポリシー整合）。
     既存行とのマージ規則：同じ週は再計算で置換。ただし新計算の total が既存より小さいときは
     既存を残す（ログの 30 日削除で古い週が痩せて見えるのを防ぐ）。
  ② `ops/usage/usage_report.html` … 静的 HTML 1 枚（git 外・①から何度でも再生成できる）。

★検索語（query 文字列）・ヒット文書名は集計 JSON にも HTML にも**載せない**。数だけを数える。
★利用者ハッシュも載せない。利用者の見え方（サービスごとの利用者数・新規と継続・偏り・一覧だけで終わった人数・2026-10-12）は
  人数と件数だけを残す。運営者自身の利用を除いた数字は、除くハッシュを env `USAGE_OPERATOR_HASHES`（カンマ区切り）で渡した
  ときだけ作る（箱＝SSM usage_operator_hashes → /etc/polyarchy/usage.env。値はリポジトリに書かない）。
  例外の 1 つ＝companies の横断検索で使えなかった入力は、サーバ側の固定の語（項目・未収録の目録のキー）を件数のラベルに使う
  （利用者が書いた語ではない＝companies が捕捉ログの unavailable_vocab に絞って書く・docs/第1c便_計画.md §2-6）。

実行（リポジトリ root・週次目安）：
    python -m polyarchy_common.usage_report                       # ローカルのログのみ
    BUCKET=... python -m polyarchy_common.usage_report --s3-bucket $BUCKET --profile polyarchy-staging
段 2（箱の週次 timer＋Access 内配信）は A1 と同時（残タスク B2a）。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import subprocess
import sys
import urllib.request
import statistics
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Iterable, Optional

from polyarchy_common.capture import load_records
from polyarchy_common.httplog import CLIENT_LABELS
from polyarchy_common.logsetup import configure_quiet_logging, get_logger

configure_quiet_logging()
log = get_logger("polyarchy.usage_report")

ROOT = Path(__file__).resolve().parents[1]
LOG_DIRS = {"recommendations": ROOT / "recommendations" / "data" / "query_log",
            "stats": ROOT / "stats" / "data" / "query_log",
            "companies": ROOT / "companies" / "data" / "query_log",
            "deliberations": ROOT / "deliberations" / "data" / "query_log",
            "intlstats": ROOT / "intlstats" / "data" / "query_log",
            "foreign": ROOT / "foreign" / "data" / "query_log"}
# 箱の保護コピー（polyarchy-fuelsync.service が sync する先）→ ローカルミラー（query_log/ 配下＝git 外）
S3_PREFIXES = {"recommendations": "data/query_log", "stats": "data/stats/query_log", "companies": "data/companies/query_log",
               "deliberations": "data/deliberations/query_log", "intlstats": "data/intlstats/query_log",
               "foreign": "data/foreign/query_log"}
OUT_DIR = ROOT / "ops" / "usage"
WEEKLY_PATH = OUT_DIR / "weekly.jsonl"
HTML_PATH = OUT_DIR / "usage_report.html"
FRESHNESS_STATE = ROOT / "stats" / "data" / "cache" / "freshness.json"
# 海外統計DB の鮮度確認の直近の結果（有効な箱だけ・日次の更新チェックが書く）。状態ファイルではなく結果を読む＝国際機関の最新年は
# 収録と直接比べる型で、状態ファイルに確認の時刻を残さない（状態から数えると dataset の数が少なく出る）。
INTL_FRESHNESS_RUN = ROOT / "intlstats" / "data" / "cache" / "freshness_last_run.json"
HEALTHZ_DEFAULT = ("http://localhost:8765/healthz", "http://localhost:8766/healthz")
HEALTHZ_COMPANIES = "http://localhost:8767/healthz"
HEALTHZ_DELIBERATIONS = "http://localhost:8768/healthz"
HEALTHZ_INTLSTATS = "http://localhost:8769/healthz"
HEALTHZ_FOREIGN = "http://localhost:8770/healthz"
LOW_HIT = 3   # recommendations の低ヒット閾値（coverage_warning と同じ count<3）
# 捕捉レコードの tool の既知の値（サービスごと）。ここに無い tool は unknown_tools に数える＝ツールが増えたときの
# 数え漏れを黙らせない（2026-10-09＝stats の lookup_panel と companies の found=false が集計から漏れていた）。
# recommendations は tool を持たない（source の mcp／mcp_sweep／mcp_list_orgs で区別＝recommendations/docs/共通契約.md）。
# 引数の無い一覧のツールは問いではない＝回数を別に数え（recommendations_list・stats_catalog・companies_list・deliberations_list・
# intlstats_list・foreign_list）、
# 0 件率・低ヒット率の母数に入れない。
KNOWN_TOOLS = {
    "stats": {"find_statistics", "lookup_statistic", "lookup_panel", "list_datasets", "list_sources"},
    "companies": {"find_company", "list_items", "lookup_company_facts", "lookup_segments", "lookup_regions",
                  "list_metrics", "screen_companies", "screen_trend"},
    "deliberations": {"search_deliberations", "list_meeting"},
    "intlstats": {"find_statistics", "lookup_statistic", "lookup_panel", "list_datasets", "list_sources"},
    "foreign": {"search_foreign_policy_docs", "list_foreign_orgs"},
}
SERVICES = tuple(LOG_DIRS)   # 表示の並び（LOG_DIRS に書いた順）
# 新規＝直前 3 週（21 日）に現れていない利用者。生ログは 30 日で消える＝月曜に前の週を数えるとき、遡れるのは 3 週まで。
NEW_LOOKBACK_DAYS = 21


def is_list_call(svc: str, rec: dict) -> bool:
    """引数の無い一覧のツール（問いではない）。一覧だけで終わった利用は、欲しい情報が収録に無かった手がかり。"""
    if svc == "recommendations":
        return rec.get("source") == "mcp_list_orgs"
    return str(rec.get("tool", "")) in {"stats": ("list_datasets", "list_sources", "list_orgs"),
                                       "companies": ("list_items", "list_metrics"),
                                       "deliberations": ("list_meeting",),
                                       "intlstats": ("list_datasets", "list_sources"),
                                       "foreign": ("list_foreign_orgs",)}.get(svc, ())


# ── 収集 ────────────────────────────────────────────────────────────────────

def s3_mirror(bucket: str, profile: str = "", region: str = "ap-northeast-1") -> None:
    """箱の捕捉ログ保護コピーを query_log/s3_mirror/ へ同期（aws CLI・失敗しても続行）。"""
    for svc, prefix in S3_PREFIXES.items():
        dst = LOG_DIRS[svc] / "s3_mirror"
        cmd = ["aws", "s3", "sync", f"s3://{bucket}/{prefix}", str(dst), "--region", region]
        if profile:
            cmd += ["--profile", profile]
        try:
            rc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if rc.returncode != 0:
                log.warning("S3 ミラー失敗（%s）: %s", svc, rc.stderr.strip()[:200])
        except Exception as e:  # noqa: BLE001
            log.warning("S3 ミラー失敗（%s）: %s", svc, e)


def collect_records() -> list[tuple[str, dict]]:
    """両サービスの捕捉ログ（*.jsonl・s3_mirror 含む）を読み、完全一致の重複を除いて返す。"""
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, dict]] = []
    for svc, d in LOG_DIRS.items():
        if not d.exists():
            continue
        for f in sorted(d.rglob("*.jsonl")):
            for rec in load_records(f):
                key = (svc, json.dumps(rec, sort_keys=True, ensure_ascii=False))
                if key in seen:
                    continue
                seen.add(key)
                out.append((svc, rec))
    return out


# ── 集計（数字のみ＝検索語・文書名・個人を残さない）─────────────────────────

def week_key(ts: str) -> Optional[tuple[str, str]]:
    """ISO 週（'2026-W34'）とその月曜日の日付を返す。ts 不正は None。"""
    try:
        d = datetime.fromisoformat(ts).date()
    except Exception:  # noqa: BLE001
        return None
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}", date.fromisocalendar(y, w, 1).isoformat()


def _people_view(calls: list[tuple], seen_before: Optional[set]) -> dict:
    """1 週分の (利用者, サービス, 一覧か, 日付, 経路) から、人数と件数だけの集計を作る（利用者ハッシュは返さない）。
    `seen_before`＝直前 3 週に現れた利用者（遡る分のログが無ければ None＝新規は数えない）。
    経路別（clients）＝経路の付いた記録だけ（2026-10-12 から記録）・記録のあるラベルだけを載せる。"""
    per_user = Counter(c[0] for c in calls)
    clients = {}
    for label in CLIENT_LABELS:
        mine = [c[0] for c in calls if c[4] == label]
        if mine:
            clients[label] = {"calls": len(mine), "users": len(set(mine))}
    services = {}
    for svc in SERVICES:
        mine = [(c[0], c[2]) for c in calls if c[1] == svc]
        us = {u for u, _ in mine}
        services[svc] = {"calls": len(mine), "users": len(us),
                         "list_only_users": sum(1 for u in us if all(is_list for u2, is_list in mine if u2 == u))}
    return {"calls": len(calls), "users": len(per_user),
            "users_new": None if seen_before is None else sum(1 for u in per_user if u not in seen_before),
            "user_calls_max": max(per_user.values(), default=0),
            "user_calls_median": float(statistics.median(per_user.values())) if per_user else 0.0,
            "clients": clients, "services": services}


def aggregate(records: Iterable[tuple[str, dict]], operator_hashes: Iterable[str] = ()) -> list[dict]:
    """週ごとの集計行（週昇順）。値は件数のみ＝率は表示側で計算する。`operator_hashes`＝運営者自身の利用者ハッシュ
    （あれば、除いた数字 `people_ext` も作る。既存の数字は運営者を含んだまま＝過去の行と比べられる）。"""
    operator = {h for h in operator_hashes if h}
    weeks: dict[str, dict] = {}
    users: dict[str, set] = {}
    calls: dict[str, list] = {}     # 週 → [(利用者, サービス, 一覧か, 日付)]（利用者ハッシュのある記録だけ）
    oldest: Optional[date] = None   # 入力にある最も古い記録の日付＝新規を数えられる週の判定に使う
    for svc, rec in records:
        wk = week_key(str(rec.get("ts", "")))
        if wk is None:
            continue
        key, monday = wk
        day = datetime.fromisoformat(str(rec["ts"])).date()
        oldest = day if oldest is None or day < oldest else oldest
        if rec.get("user_hash"):
            client = rec.get("client") if rec.get("client") in CLIENT_LABELS else None
            calls.setdefault(key, []).append((rec["user_hash"], svc, is_list_call(svc, rec), day, client))
        w = weeks.setdefault(key, {
            "week": key, "week_start": monday, "total": 0, "recommendations": 0, "stats": 0,
            "by_source": Counter(), "users": 0,
            "recommendations_zero": 0, "recommendations_low": 0, "recommendations_orgs_filter": 0, "recommendations_period_filter": 0,
            "recommendations_list": 0, "companies_list": 0,
            "stats_find": 0, "stats_find_zero": 0, "stats_find_filtered": 0,
            "stats_lookup": 0, "stats_found_true": 0, "stats_found_false": 0,
            "stats_nf_reasons": Counter(), "stats_catalog": 0, "stats_panel": 0, "stats_panel_found_false": 0,
            "companies": 0, "companies_screen": 0, "companies_trend": 0, "companies_unavailable": Counter(),
            "companies_found_false": 0, "companies_nf_reasons": Counter(),
            "deliberations": 0, "deliberations_zero": 0, "deliberations_list": 0,
            "intlstats": 0, "intlstats_find": 0, "intlstats_find_zero": 0, "intlstats_lookup": 0,
            "intlstats_found_false": 0, "intlstats_nf_reasons": Counter(), "intlstats_list": 0,
            "foreign": 0, "foreign_zero": 0, "foreign_list": 0,
            "unknown_tools": Counter(),
        })
        w["total"] += 1
        w[svc] += 1
        w["by_source"][str(rec.get("source") or "unknown")] += 1
        if rec.get("user_hash"):
            users.setdefault(key, set()).add(rec["user_hash"])
        if svc in KNOWN_TOOLS and str(rec.get("tool", "")) not in KNOWN_TOOLS[svc]:
            w["unknown_tools"][f"{svc}:{rec.get('tool')}"] += 1
        if svc == "recommendations" and rec.get("source") == "mcp_list_orgs":
            w["recommendations_list"] += 1   # 一覧の呼び出し＝検索の 0 件・低ヒット・絞り込みには数えない
        elif svc == "recommendations":
            n = rec.get("result_count")
            if isinstance(n, int):
                if n == 0:
                    w["recommendations_zero"] += 1
                if n < LOW_HIT:
                    w["recommendations_low"] += 1
            if rec.get("orgs"):
                w["recommendations_orgs_filter"] += 1
            if rec.get("since") is not None or rec.get("until") is not None:
                w["recommendations_period_filter"] += 1
        elif svc == "deliberations":  # 審議会議事録DB（捕捉＝tool・引数・hits）
            if rec.get("tool") == "list_meeting":
                w["deliberations_list"] += 1
            elif rec.get("hits") == 0:
                w["deliberations_zero"] += 1
        elif svc == "foreign":  # 海外政策文書DB（捕捉＝tool・引数・hits。審議会議事録DB と同じ形）
            if rec.get("tool") == "list_foreign_orgs":
                w["foreign_list"] += 1
            elif rec.get("hits") == 0:
                w["foreign_zero"] += 1
        elif svc == "companies":
            if rec.get("tool") == "screen_companies":
                w["companies_screen"] += 1
            elif rec.get("tool") == "screen_trend":  # 時系列の横断検索（第 1e 便）
                w["companies_trend"] += 1
            elif rec.get("tool") in ("list_items", "list_metrics"):
                w["companies_list"] += 1
            # 参照層の found=false＝取込・語彙の改善候補（ツール別・理由別。companies の捕捉は found/reason を全ツールで持つ）
            if rec.get("found") is False:
                w["companies_found_false"] += 1
                w["companies_nf_reasons"][f"{rec.get('tool')}:{rec.get('reason') or 'unknown'}"] += 1
            # 横断検索で使えなかった入力＝サーバ側の固定の語（項目・未収録の目録のキー）だけ（companies が書き込み時に絞った欄＝
            # 利用者が書いた語は入らない）。「level:キー」の件数＝取込の改善候補の一次情報
            for u in rec.get("unavailable_vocab") or []:
                w["companies_unavailable"][f"{u.get('level')}:{u.get('term')}"] += 1
        elif svc == "intlstats":  # 海外統計DB（捕捉の形は統計参照DB と同じ＝tool・found・reason。数える欄は別＝国内の率の母数を変えない）
            tool = str(rec.get("tool", ""))
            if tool == "find_statistics":
                w["intlstats_find"] += 1
                if rec.get("result_count") == 0 and not rec.get("family_count"):
                    w["intlstats_find_zero"] += 1
            elif tool in ("lookup_statistic", "lookup_panel"):
                w["intlstats_lookup"] += 1
                if rec.get("found") is False:   # 理由の内訳＝収録の改善候補の一次情報（パネルは「panel:」を付ける）
                    w["intlstats_found_false"] += 1
                    w["intlstats_nf_reasons"][("panel:" if tool == "lookup_panel" else "") + str(rec.get("reason") or "unknown")] += 1
            elif tool in ("list_datasets", "list_sources"):
                w["intlstats_list"] += 1
        else:  # stats
            tool = str(rec.get("tool", ""))
            if tool == "find_statistics":
                w["stats_find"] += 1
                # ファミリーカードに畳まれて series 行が 0 の検索は 0 件ではない（family_count は 2026-09-15 から記録）
                if rec.get("result_count") == 0 and not rec.get("family_count"):
                    w["stats_find_zero"] += 1
                if any(rec.get(k) for k in ("tags", "org", "sector", "kind", "freq", "dataset")):
                    w["stats_find_filtered"] += 1
            elif tool == "lookup_statistic":
                w["stats_lookup"] += 1
                if rec.get("found") is True:
                    w["stats_found_true"] += 1
                elif rec.get("found") is False:
                    w["stats_found_false"] += 1
                    w["stats_nf_reasons"][str(rec.get("reason") or "unknown")] += 1
            elif tool == "lookup_panel":
                # パネル（複数系列×期間）は単一の lookup と分けて数える＝lookup の found=false 率の母数を変えない。
                # 見つからなかった理由は同じ内訳に「panel:」を付けて足す（拡充候補の一次情報は 1 か所で見る）
                w["stats_panel"] += 1
                if rec.get("found") is False:
                    w["stats_panel_found_false"] += 1
                    w["stats_nf_reasons"][f"panel:{rec.get('reason') or 'unknown'}"] += 1
            elif tool in ("list_datasets", "list_sources", "list_orgs"):
                w["stats_catalog"] += 1
    rows = []
    everyone = [c for cs in calls.values() for c in cs]
    for key in sorted(weeks):
        w = weeks[key]
        w["users"] = len(users.get(key, ()))
        start = date.fromisoformat(w["week_start"])
        since = start - timedelta(days=NEW_LOOKBACK_DAYS)
        complete = oldest is not None and oldest <= since   # 遡る 3 週分のログが残っている週だけ新規を数える
        mine = calls.get(key, [])
        before = {c[0] for c in everyone if since <= c[3] < start} if complete else None
        w["people"] = _people_view(mine, before)
        w["people_ext"] = (_people_view([c for c in mine if c[0] not in operator],
                                        None if before is None else before - operator) if operator else None)
        w["by_source"] = dict(sorted(w["by_source"].items()))
        w["stats_nf_reasons"] = dict(sorted(w["stats_nf_reasons"].items()))
        w["companies_unavailable"] = dict(w["companies_unavailable"].most_common())
        w["companies_nf_reasons"] = dict(w["companies_nf_reasons"].most_common())
        w["intlstats_nf_reasons"] = dict(sorted(w["intlstats_nf_reasons"].items()))
        w["unknown_tools"] = dict(sorted(w["unknown_tools"].items()))
        rows.append(w)
    return rows


def merge_weekly(existing: list[dict], fresh: list[dict]) -> list[dict]:
    """恒久蓄積とのマージ。同じ週は再計算で置換（ただし痩せた再計算＝ログ削除起因は既存優先）。"""
    by_week = {r["week"]: r for r in existing if r.get("week")}
    for r in fresh:
        old = by_week.get(r["week"])
        if old and old.get("total", 0) > r["total"]:
            continue   # 生ログの 30 日削除で部分的に消えた週＝過去の集計の方が完全
        if old:
            # 利用者の集計のうち、後の再計算では作れないものは前の値を残す＝新規（遡る 3 週分のログが消えた後は数えられない）・
            # 運営者を除いた数字（除くハッシュを渡さない実行＝手元の再生成で消さない）。
            if r.get("people_ext") is None and old.get("people_ext") is not None:
                r = {**r, "people_ext": old["people_ext"]}
            for k in ("people", "people_ext"):
                new, prev = r.get(k), old.get(k)
                if new and prev and new.get("users_new") is None and prev.get("users_new") is not None:
                    r = {**r, k: {**new, "users_new": prev["users_new"]}}
        by_week[r["week"]] = r
    return [by_week[k] for k in sorted(by_week)]


# ── 現況（freshness / healthz）────────────────────────────────────────────────

def freshness_run_summary(path: Path) -> dict:
    """更新チェックが保存した `freshness --json` の直近の結果から「いつ・いくつ確認したか」だけを読む（無ければ空）。"""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        return {"datasets": len(doc.get("rows", [])), "last_checked": doc.get("checked_at", "")}
    except Exception:  # noqa: BLE001
        return {}


def freshness_summary() -> dict:
    """stats freshness の状態ファイルから「いつ・いくつ確認したか」だけを読む（無ければ空）。"""
    try:
        state = json.loads(FRESHNESS_STATE.read_text())
        checked = [v.get("checked_at", "") for v in state.values() if isinstance(v, dict)]
        return {"datasets": len(state), "last_checked": max(checked) if checked else ""}
    except Exception:  # noqa: BLE001
        return {}


def companies_enabled() -> bool:
    """companies は opt-in（deploy.env の ENABLE_COMPANIES_APP＝health_metric.sh と同じ判定）。"""
    return os.environ.get("ENABLE_COMPANIES_APP", "false") == "true"


def deliberations_enabled() -> bool:
    """deliberations（審議会議事録DB）も opt-in（deploy.env の ENABLE_DELIBERATIONS_APP＝health_metric.sh と同じ判定）。"""
    return os.environ.get("ENABLE_DELIBERATIONS_APP", "false") == "true"


def intlstats_enabled() -> bool:
    """intlstats（海外統計DB）も opt-in（deploy.env の ENABLE_INTLSTATS_APP＝health_metric.sh と同じ判定）。"""
    return os.environ.get("ENABLE_INTLSTATS_APP", "false") == "true"


def foreign_enabled() -> bool:
    """foreign（海外政策文書DB）も opt-in（deploy.env の ENABLE_FOREIGN_APP＝health_metric.sh と同じ判定）。"""
    return os.environ.get("ENABLE_FOREIGN_APP", "false") == "true"


def healthz_targets() -> tuple[str, ...]:
    """既定の healthz 一覧。opt-in のサービスは有効にした箱だけ足す（無効の箱で「応答なし」と出さない）。"""
    return (HEALTHZ_DEFAULT + ((HEALTHZ_COMPANIES,) if companies_enabled() else ())
            + ((HEALTHZ_DELIBERATIONS,) if deliberations_enabled() else ())
            + ((HEALTHZ_INTLSTATS,) if intlstats_enabled() else ())
            + ((HEALTHZ_FOREIGN,) if foreign_enabled() else ()))


def probe_healthz(urls: Iterable[str]) -> list[dict]:
    """GET /healthz（timeout 2 秒・best-effort）。応答なしは ok=None。"""
    out = []
    for u in urls:
        row = {"url": u, "ok": None, "service": ""}
        try:
            with urllib.request.urlopen(u, timeout=2) as r:
                body = json.loads(r.read().decode("utf-8"))
                row.update(ok=bool(body.get("ok")), service=str(body.get("service", "")))
        except Exception:  # noqa: BLE001
            pass
        out.append(row)
    return out


# ── HTML（静的 1 枚・外部アセットなし）──────────────────────────────────────

def pct(n: int, d: int) -> str:
    return f"{100 * n / d:.0f}%" if d else "—"


def _num(x) -> str:
    return "—" if x is None else f"{x:g}"


def people_cells(v: Optional[dict], *, detail: bool) -> str:
    """利用者の集計 1 つ分のセル（人数と件数だけ）。`detail`＝偏りと一覧だけの列も出す。集計の無い行は「—」。"""
    # サービスを足す前の週の行には、そのサービスの欄が無い＝0 と読む
    by = lambda k: "・".join(str(v["services"].get(s_, {}).get(k, 0)) for s_ in SERVICES) if v else "—"   # noqa: E731
    if not v:
        return "<td>—</td>" * (7 if detail else 5)
    cl = v.get("clients") or {}
    via = "・".join(str(cl.get(label, {}).get("users", 0)) for label in CLIENT_LABELS) if cl else "—"   # 経路の記録が無い週は「—」
    if detail:
        return (f"<td>{v['users']}</td><td>{_num(v['users_new'])}</td><td>{by('users')}</td><td>{_num(v['user_calls_median'])}</td>"
                f"<td>{html.escape(pct(v['user_calls_max'], v['calls']))}</td><td>{by('list_only_users')}</td><td>{via}</td>")
    return f"<td>{v['calls']}</td><td>{v['users']}</td><td>{_num(v['users_new'])}</td><td>{by('users')}</td><td>{via}</td>"


def people_table(rows: list[dict]) -> str:
    e = html.escape
    order = "・".join(SERVICES)
    parts = [f"""<h2>利用者（人数と件数のみ）</h2><div class="wrap"><table>
<tr><th>週</th><th>利用者</th><th>うち新規</th><th>サービス別の利用者</th><th>1 人あたりの件数（中央値）</th><th>最多の 1 人の割合</th><th>一覧だけで終わった人</th><th>経路別の利用者</th>
<th>除: 件数</th><th>除: 利用者</th><th>除: うち新規</th><th>除: サービス別の利用者</th><th>除: 経路別の利用者</th></tr>"""]
    for r in reversed(rows):
        v = r.get("people")
        left = people_cells(v, detail=True) if v else f"<td>{r.get('users', 0)}</td>" + "<td>—</td>" * 6
        parts.append(f"<tr><td>{e(r['week'])}</td>{left}{people_cells(r.get('people_ext'), detail=False)}</tr>")
    parts.append(f"""</table></div>
<p class="note">利用者＝利用者ハッシュのある記録の人数（ハッシュそのものは載せない）。サービス別・一覧だけの並び＝{e(order)}。
新規＝直前 3 週（{NEW_LOOKBACK_DAYS} 日）に現れていない利用者（生ログは 30 日で消える＝それより前は遡れない。31 日以上空けて戻った人も新規に数える）。
遡る分のログが無い週は「—」。最多の 1 人の割合＝1 人の件数の最大 ÷ 利用者つきの件数（偏りの目安）。
一覧だけで終わった人＝そのサービスで一覧のツールしか呼ばなかった人（欲しい情報が収録に無かった手がかり）。
経路別の利用者の並び＝{e("・".join(CLIENT_LABELS))}（接続元のクライアントの種別＝User-Agent から丸めたラベル。claude＝Claude のコネクタ〔Web・アプリ・claude.ai のコネクタを使う Claude Code〕・
chatgpt＝ChatGPT・other＝それ以外〔サーバを直に登録したクライアント等〕。送る側が名乗る値＝目安。relay＝中継の口〔着いた口で決まる・利用者は会員の印〕。同じ人が 2 つの経路を使えば両方に数える。記録は 2026-10-12 の版から＝それより前の週は「—」）。
除:＝運営者自身の利用を除いた数字（除く利用者ハッシュを渡した実行だけ・渡していなければ「—」）。</p>""")
    return "\n".join(parts)


def render_html(rows: list[dict], fresh: dict, health: list[dict], generated_at: str) -> str:
    e = html.escape
    latest = rows[-1] if rows else None
    head = f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Polyarchy 週次利用レポート</title>
<style>
 body {{ font-family: "Hiragino Sans", "Noto Sans JP", sans-serif; margin: 2rem auto; max-width: 72rem;
        padding: 0 1rem; color: #1a1a1a; background: #fff; }}
 h1 {{ font-size: 1.4rem; }} h2 {{ font-size: 1.1rem; margin-top: 2rem; }}
 table {{ border-collapse: collapse; width: 100%; font-size: .85rem; }}
 th, td {{ border: 1px solid #ccc; padding: .3rem .5rem; text-align: right; white-space: nowrap; }}
 th {{ background: #f0f0f0; }} td:first-child, th:first-child {{ text-align: left; }}
 .note {{ color: #555; font-size: .8rem; }}
 .ok {{ color: #0a7a2f; }} .ng {{ color: #b00020; }}
 .wrap {{ overflow-x: auto; }}
</style></head><body>
<h1>Polyarchy 週次利用レポート</h1>
<p class="note">生成 {e(generated_at)}／入力＝{e("・".join(SERVICES))} の捕捉ログ（ローカル＋箱の保護コピー）。
<b>検索語・ヒット文書名・個人を特定する情報は含まない</b>（数字のみ＝恒久蓄積可・プライバシーポリシー整合）。</p>"""
    parts = [head]
    # 見出しは直近の完了した週（箱の生成は月曜の朝＝始まったばかりの週を見出しにしない）。完了した週が無ければ今週（途中）。
    label = "今週（途中・"
    try:
        today = datetime.fromisoformat(generated_at).date()
        done = [r for r in rows if date.fromisoformat(r["week_start"]) + timedelta(days=7) <= today]
        if done:
            latest, label = done[-1], "直近の完了した週（"
    except Exception:  # noqa: BLE001
        pass
    if latest:
        rec_search = latest['recommendations'] - latest.get('recommendations_list', 0)   # 一覧の呼び出しは率の母数に入れない
        parts.append(f"""<h2>{label}{e(latest['week'])}・{e(latest['week_start'])} 週）</h2>
<p>クエリ {latest['total']} 件（recommendations {latest['recommendations']}・stats {latest['stats']}）／
識別利用者 {latest['users']} 人（user_hash・authless 分は数えない）／
recommendations 0 件率 {e(pct(latest['recommendations_zero'], rec_search))}・低ヒット率(&lt;{LOW_HIT}) {e(pct(latest['recommendations_low'], rec_search))}（母数＝検索 {rec_search} 件）／
一覧の呼び出し recommendations {latest.get('recommendations_list', 0)}・stats {latest.get('stats_catalog', 0)}・companies {latest.get('companies_list', 0)}（引数の無い一覧も含む・2026-10-10〜。一覧だけで先へ進まなかった利用は、欲しい情報が無かった手がかり＝生ログの user_hash と時刻で追う）／
stats lookup found=false {latest['stats_found_false']} 件・パネル {latest.get('stats_panel', 0)} 件のうち found=false {latest.get('stats_panel_found_false', 0)} 件（拡充候補の一次情報）／
companies {latest.get('companies', 0)} 件（横断検索 {latest.get('companies_screen', 0)}・時系列 {latest.get('companies_trend', 0)}）・使えなかった入力
{e("・".join(f"{k} {v}" for k, v in (latest.get('companies_unavailable') or {}).items()) or "—")}（未収録・開示なし＝取込の改善候補／unknown_aggregate:aggregate＝語彙に無い集約を求められた回数）／
companies found=false {latest.get('companies_found_false', 0)} 件（{e("・".join(f"{k} {v}" for k, v in (latest.get('companies_nf_reasons') or {}).items()) or "—")}）／
deliberations {latest.get('deliberations', 0)} 件（回の一覧 {latest.get('deliberations_list', 0)}・検索 0 件 {latest.get('deliberations_zero', 0)}）／
intlstats {latest.get('intlstats', 0)} 件（find {latest.get('intlstats_find', 0)}・うち 0 件 {latest.get('intlstats_find_zero', 0)}／参照 {latest.get('intlstats_lookup', 0)}・うち found=false {latest.get('intlstats_found_false', 0)}＝{e("・".join(f"{k} {v}" for k, v in (latest.get('intlstats_nf_reasons') or {}).items()) or "—")}／一覧 {latest.get('intlstats_list', 0)}）／
foreign {latest.get('foreign', 0)} 件（収録の一覧 {latest.get('foreign_list', 0)}・検索 0 件 {latest.get('foreign_zero', 0)}）／
集計の対象外の tool {e("・".join(f"{k} {v}" for k, v in (latest.get('unknown_tools') or {}).items()) or "—")}（ツールを足したら polyarchy_common/usage_report.py の KNOWN_TOOLS へ）</p>""")
    parts.append("""<h2>週次推移</h2><div class="wrap"><table>
<tr><th>週</th><th>週初</th><th>計</th><th>recommendations</th><th>stats</th><th>companies</th><th>deliberations</th><th>intlstats</th><th>foreign</th><th>source 内訳</th><th>利用者</th>
<th>c: 0件</th><th>c: 低ヒット</th><th>c: orgs指定</th><th>c: 期間指定</th>
<th>s: find</th><th>s: find 0件</th><th>s: find 絞込</th><th>s: lookup</th><th>s: found=false</th><th>s: false 内訳</th><th>s: 目録</th></tr>""")
    for r in reversed(rows):
        src = "・".join(f"{e(k)} {v}" for k, v in r["by_source"].items())
        nf = "・".join(f"{e(k)} {v}" for k, v in r["stats_nf_reasons"].items()) or "—"
        parts.append(
            f"<tr><td>{e(r['week'])}</td><td>{e(r['week_start'])}</td><td>{r['total']}</td>"
            f"<td>{r['recommendations']}</td><td>{r['stats']}</td><td>{r.get('companies', 0)}</td><td>{r.get('deliberations', 0)}</td><td>{r.get('intlstats', 0)}</td><td>{r.get('foreign', 0)}</td>"
            f"<td>{src}</td><td>{r['users']}</td>"
            f"<td>{r['recommendations_zero']}</td><td>{r['recommendations_low']}</td><td>{r['recommendations_orgs_filter']}</td>"
            f"<td>{r['recommendations_period_filter']}</td><td>{r['stats_find']}</td><td>{r['stats_find_zero']}</td>"
            f"<td>{r['stats_find_filtered']}</td><td>{r['stats_lookup']}</td><td>{r['stats_found_false']}</td>"
            f"<td>{nf}</td><td>{r['stats_catalog']}</td></tr>")
    parts.append("</table></div>")
    parts.append(people_table(rows))
    parts.append("<h2>データ鮮度・生き死に（現況）</h2><ul>")
    if fresh:
        parts.append(f"<li>freshness（取得元の存否確認）：{fresh['datasets']} dataset・最終確認 {e(fresh.get('last_checked') or '—')}"
                     "（月次 <code>python -m stats.ops.freshness</code>）</li>")
    else:
        parts.append("<li>freshness：状態ファイルなし（未実行）</li>")
    if intlstats_enabled():
        fi = freshness_run_summary(INTL_FRESHNESS_RUN)
        parts.append(f"<li>intlstats freshness：{fi['datasets']} dataset・最終確認 {e(fi.get('last_checked') or '—')}"
                     "（毎日の更新チェック・手元では <code>python -m intlstats.ops.freshness</code>）</li>" if fi
                     else "<li>intlstats freshness：結果なし（更新チェックが未実行）</li>")
    for h in health:
        if h["ok"] is None:
            parts.append(f'<li>/healthz {e(h["url"])}：<span class="note">応答なし（未起動 or 公開 URL は Access 遮断＝仕様）</span></li>')
        else:
            cls, txt = ("ok", "ok") if h["ok"] else ("ng", "NG")
            parts.append(f'<li>/healthz {e(h["url"])}（{e(h["service"])}）：<span class="{cls}">{txt}</span></li>')
    parts.append("</ul>")
    parts.append('<p class="note">凡例：c:＝recommendations（政策主張DB）・s:＝stats（統計参照DB）。低ヒット＝result_count&lt;3'
                 '（coverage_warning と同じ閾値）。found=false は「収録がない」ことの正直な回答＝収録拡充の優先順位の一次情報。</p>')
    parts.append("</body></html>")
    return "\n".join(parts)


# ── CLI ──────────────────────────────────────────────────────────────────────

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="週次利用レポート（静的 HTML 1 枚＋集計 JSONL・検索語は載せない）")
    ap.add_argument("--s3-bucket", default="", help="箱の保護コピーをミラーしてマージ（要 aws CLI）")
    ap.add_argument("--profile", default="", help="aws CLI のプロファイル")
    ap.add_argument("--region", default="ap-northeast-1")
    ap.add_argument("--healthz", action="append", default=[], help="/healthz の URL（複数可・既定 localhost:8765/8766）")
    ap.add_argument("--no-health", action="store_true", help="/healthz probe を行わない")
    ap.add_argument("--json", action="store_true", help="週次集計を stdout に JSON で出す")
    a = ap.parse_args(argv)

    if a.s3_bucket:
        s3_mirror(a.s3_bucket, a.profile, a.region)

    records = collect_records()
    operator = [h.strip() for h in os.environ.get("USAGE_OPERATOR_HASHES", "").split(",") if h.strip()]
    fresh_rows = aggregate(records, operator_hashes=operator)
    existing = load_records(WEEKLY_PATH)
    rows = merge_weekly(existing, fresh_rows)

    generated_at = datetime.now().isoformat(timespec="seconds")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with open(WEEKLY_PATH, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    health = [] if a.no_health else probe_healthz(a.healthz or healthz_targets())
    HTML_PATH.write_text(render_html(rows, freshness_summary(), health, generated_at), encoding="utf-8")

    if a.json:
        print(json.dumps({"generated_at": generated_at, "weeks": rows}, ensure_ascii=False, indent=1))
    print(f"週次利用レポート: 生ログ {len(records)} 件 → {len(rows)} 週", file=sys.stderr)
    print(f"  集計 JSONL: {WEEKLY_PATH.relative_to(ROOT)}（恒久蓄積・数字のみ）", file=sys.stderr)
    print(f"  HTML:       {HTML_PATH.relative_to(ROOT)}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
