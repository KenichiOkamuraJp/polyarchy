"""
運用ダッシュボード（静的 HTML 1 枚・毎時生成 → S3 ops/dashboard/）。

設計＝docs/運用設計.md §1.3（2026-09-03 追加）・閲覧設計＝docs/導入団体側_監査ガイド.md §4。
目的＝**運用時に箱のシェルへ入らずに状態が見える**こと：導入団体側の担当者が自分の ReadOnly アカウントで
S3 コンソールから開くだけで、稼働・鮮度・バージョン・利用の現況を確認できる。

載せるもの（すべて数字・状態のみ＝検索語・文書名・個人を含まない＝usage_report と同じ約束）：
  ① 稼働：systemd ユニットの状態・/healthz 応答・ディスク使用率・メモリ（サービスごとの現在と起動からの最大・箱全体）・
           捕捉ログの S3 同期（サービスごとの最終成功＝fuelsync が ops/dashboard/fuelsync/ に残す）
  ② バージョン：コード版（VERSION＝upload 時に git describe を刻印）・検索構成・データ規模
  ③ 鮮度：recommendations 団体別 last_ingested・stats freshness・QE edition
  ④ 利用：直近 4 週の集計（ops/usage/weekly.jsonl＝usage_report が恒久蓄積している数字のみ）

実行（リポジトリ root）：
    python -m polyarchy_common.ops_dashboard                # ops/dashboard/index.html を生成
箱では polyarchy-dashboard.timer（毎時）が生成し S3 ops/dashboard/index.html へ保存する。
"""
from __future__ import annotations

import argparse
import html
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

from polyarchy_common.capture import load_records
from polyarchy_common.logsetup import configure_quiet_logging, get_logger
from polyarchy_common.usage_report import (INTL_FRESHNESS_RUN, companies_enabled, deliberations_enabled, foreign_enabled,
                                           freshness_summary, healthz_targets, intlstats_enabled, pct, probe_healthz)

configure_quiet_logging()
log = get_logger("polyarchy.ops_dashboard")

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "ops" / "dashboard"
HTML_PATH = OUT_DIR / "index.html"
WEEKLY_PATH = ROOT / "ops" / "usage" / "weekly.jsonl"
VERSION_PATH = ROOT / "VERSION"
SERIES_PATH = ROOT / "stats" / "data" / "registry" / "series.jsonl"
QE_EDITION_PATH = ROOT / "stats" / "data" / "registry" / "qe_edition.json"
UPDATE_CHECK_PATH = ROOT / "recommendations" / "data" / "cache" / "update_check.json"
FRESHNESS_RUN_PATH = ROOT / "stats" / "data" / "cache" / "freshness_last_run.json"
APPLIED_RELEASE_PATH = ROOT / "ops" / "dashboard" / "applied_data_release.json"
COMPANIES_REGISTRY_PATH = ROOT / "companies" / "data" / "store" / "companies.json"
DELIB_BUNDLE_PATH = ROOT / "deliberations" / "data" / "bundle" / "deliberations_v1" / "bundle.json"
FOREIGN_BUNDLE_PATH = ROOT / "foreign" / "data" / "bundle" / "foreign_v1" / "bundle.json"
FUELSYNC_DIR = ROOT / "ops" / "dashboard" / "fuelsync"  # deploy/bootstrap/fuelsync.sh が書く（2026-10-01）
CGROUP_ROOT = Path("/sys/fs/cgroup")
MEMINFO_PATH = Path("/proc/meminfo")
MEMORY_UNITS = ("polyarchy-mcp", "polyarchy-stats", "qdrant")  # ＋ opt-in のサービス（有効な箱のみ＝optional_units）
FUELSYNC_SERVICES = ("recommendations", "stats", "companies", "deliberations", "intlstats", "foreign")
INTL_SERIES_PATH = ROOT / "intlstats" / "data" / "registry" / "series.jsonl"   # 海外統計DB の登録簿（行数だけ読む）
DELIB_UNITS = ("polyarchy-deliberations", "qdrant-deliberations")  # 審議会DB は MCP と専用 Qdrant の 2 つ
FOREIGN_UNITS = ("polyarchy-foreign", "qdrant-foreign")            # 海外政策文書DB も MCP と専用 Qdrant の 2 つ
UNITS = ("qdrant", "polyarchy-mcp", "polyarchy-stats", "cloudflared",
         "polyarchy-health.timer", "polyarchy-fuelsync.timer",
         "polyarchy-logprune.timer", "polyarchy-usagereport.timer", "polyarchy-dashboard.timer",
         "polyarchy-updatecheck.timer", "polyarchy-dataapply.timer", "polyarchy-edgeprobe.timer",
         "polyarchy-topuser.timer")   # timer を足したらここにも（test_common が bootstrap の enable と突き合わせる）
EDGE_PROBE_PATH = ROOT / "ops" / "dashboard" / "edge_probe.json"  # polyarchy_common.edge_probe が書く（2026-10-12）


# ── 収集（全て best-effort＝取れない項目は「—」で載せる） ─────────────────────

def optional_units() -> tuple[str, ...]:
    """opt-in のサービスのユニット（有効にした箱の分だけ＝無効の箱で「inactive」と出さない）。"""
    return ((("polyarchy-companies",) if companies_enabled() else ()) + (DELIB_UNITS if deliberations_enabled() else ())
            + (("polyarchy-intlstats",) if intlstats_enabled() else ()) + (FOREIGN_UNITS if foreign_enabled() else ()))


def unit_states() -> list[tuple[str, str, str]]:
    """systemd ユニットの (名前, 状態, 自動再起動の回数)（systemctl が無い環境＝ローカル Mac では空）。
    自動再起動＝NRestarts（自分で落ちて systemd に上げ直された回数。配布・手作業の再起動は数えない）＝アラーム restarts が
    鳴ったとき、どのユニットかをここで見る（2026-10-12）。タイマーには無い＝「—」。"""
    if not shutil.which("systemctl"):
        return []
    out = []
    units = UNITS + optional_units()
    for u in units:
        try:
            rc = subprocess.run(["systemctl", "is-active", u], capture_output=True, text=True, timeout=5)
            state = rc.stdout.strip() or "unknown"
        except Exception:  # noqa: BLE001
            state = "unknown"
        n = "—"
        if not u.endswith(".timer"):
            try:
                rc = subprocess.run(["systemctl", "show", u, "-p", "NRestarts", "--value"], capture_output=True, text=True, timeout=5)
                n = rc.stdout.strip() if rc.stdout.strip().isdigit() else "—"
            except Exception:  # noqa: BLE001
                pass
        out.append((u, state, n))
    return out


def failed_units() -> list[str] | None:
    """失敗の状態で残っているユニット（定期実行の失敗＝アラーム unit-failed が鳴ったとき、どれかをここで見る・2026-10-12）。
    次の実行が成功すれば消える。systemctl が無い・取れないときは None。"""
    if not shutil.which("systemctl"):
        return None
    try:
        rc = subprocess.run(["systemctl", "list-units", "--state=failed", "--no-legend", "--plain", "polyarchy-*", "qdrant*", "cloudflared*"],
                            capture_output=True, text=True, timeout=5)
        return [line.split()[0] for line in rc.stdout.splitlines() if line.split()]
    except Exception:  # noqa: BLE001
        return None


def disk_usage() -> str:
    try:
        du = shutil.disk_usage("/")
        return f"{100 * du.used / du.total:.0f}%（{du.free // 2**30} GB 空き）"
    except Exception:  # noqa: BLE001
        return "—"


def _gb(n: int) -> str:
    return f"{n / 2**30:.2f} GB"


def service_memory() -> list[tuple[str, str, str, str, str]]:
    """サービスごとの (ユニット, 現在, うちファイルキャッシュ, 起動からの最大, 起動時刻)。現在＝systemd の MemoryCurrent。最大＝cgroup v2 の memory.peak
    （箱の Ubuntu 22.04 の systemd 249 には MemoryPeak が無い＝cgroup のファイルを読む・カーネル 5.19 以降）。取れない値は「—」。
    時系列の横断の重い問（手元で 1 問 最大約 800MB・2026-10-01）の後も、毎時の生成で山が見える。
    ★MemoryCurrent はページキャッシュ（Qdrant が mmap で読んだセグメント等）を含む＝増えても回収できる分がある。
    memory.stat の file を並べて、プロセス自身の分（anon）と分けて読む（2026-10-04・政策主張DB の Qdrant が配布のたびに増えて見えた）。"""
    if not shutil.which("systemctl"):
        return []
    out = []
    for u in MEMORY_UNITS + optional_units():
        try:
            rc = subprocess.run(["systemctl", "show", u, "-p", "ActiveState,MemoryCurrent,ControlGroup,ActiveEnterTimestamp"],
                                capture_output=True, text=True, timeout=5)
            kv = dict(line.split("=", 1) for line in rc.stdout.splitlines() if "=" in line)
        except Exception:  # noqa: BLE001
            kv = {}
        if kv.get("ActiveState") != "active":
            continue
        cur = kv.get("MemoryCurrent", "")
        cur = _gb(int(cur)) if cur.isdigit() and int(cur) < 2**63 else "—"  # 未計測は [not set] か 2^64−1
        peak = file_ = "—"
        cg = kv.get("ControlGroup", "")
        try:
            if cg:
                peak = _gb(int((CGROUP_ROOT / cg.lstrip("/") / "memory.peak").read_text().strip()))
        except Exception:  # noqa: BLE001
            pass
        try:
            if cg:
                st = dict(line.split(" ", 1) for line in (CGROUP_ROOT / cg.lstrip("/") / "memory.stat").read_text().splitlines() if " " in line)
                file_ = _gb(int(st["file"]))
        except Exception:  # noqa: BLE001
            pass
        out.append((u, cur, file_, peak, _jst(kv.get("ActiveEnterTimestamp", "")) or "—"))
    return out


def box_memory() -> str:
    """箱全体の使用量＝MemTotal − MemAvailable（/proc/meminfo）。空きの率はアラーム mem が数える値と同じ向き・同じ切り捨て
    （health_metric.sh の mem_available_percent）＝アラームのメールから来た人が読み替えずに済むように並べる（2026-10-13）。"""
    try:
        m = {k: int(v.split()[0]) * 1024 for k, v in (line.split(":", 1) for line in MEMINFO_PATH.read_text().splitlines() if ":" in line)}
        used, total = m["MemTotal"] - m["MemAvailable"], m["MemTotal"]
        return f"{_gb(used)} ／ {_gb(total)}（使用 {100 * used / total:.0f}%・空き {100 * m['MemAvailable'] // total}%）"
    except Exception:  # noqa: BLE001
        return "—"


def _jst(s: str) -> str:
    """時刻を JST の ISO にそろえる（2026-10-02＝1 枚の中で JST・systemd の「Thu … UTC」・ISO の UTC が混ざっていた）。
    offset なしの ISO は書いた箱のローカル時刻（箱は UTC）。読めない文字列はそのまま。"""
    if not s or s == "—":
        return s
    try:
        if s.endswith(" UTC"):  # systemctl show の ActiveEnterTimestamp（例＝Thu 2026-10-01 01:35:40 UTC）
            t = datetime.strptime(s.split(" ", 1)[1], "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=ZoneInfo("UTC"))
        else:
            t = datetime.fromisoformat(s)
            t = t if t.tzinfo else t.astimezone()
        return t.astimezone(ZoneInfo("Asia/Tokyo")).isoformat(timespec="seconds")
    except ValueError:
        return s


def fuelsync_status() -> dict:
    """捕捉ログの S3 同期の結果（サービス → {result, last_ok}・last_run）。fuelsync.sh が書く前の箱では空。"""
    def rd(name: str) -> str:
        try:
            return (FUELSYNC_DIR / name).read_text(encoding="utf-8").strip()
        except Exception:  # noqa: BLE001
            return ""
    if not FUELSYNC_DIR.is_dir():
        return {}
    return {"last_run": _jst(rd("last_run")),
            "services": {s: {"result": rd(f"{s}.result") or "—", "last_ok": _jst(rd(f"{s}.last_ok")) or "—"} for s in FUELSYNC_SERVICES}}


def edge_probe_status() -> dict:
    """外からの到達の確認の直近の結果（edge_probe の状態ファイル）。1 回も走っていない箱・ローカルでは空。"""
    try:
        d = json.loads(EDGE_PROBE_PATH.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) and isinstance(d.get("services"), dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def code_version() -> str:
    try:
        return VERSION_PATH.read_text(encoding="utf-8").strip() or "—"
    except Exception:  # noqa: BLE001
        return "—（VERSION 未刻印＝ローカル実行 or 旧 tar）"


def _count_series(path: Path) -> int:
    """登録簿の系列の数。空行・先頭の「# 生成物」行は系列ではない（registry の読み込みと同じ規則）。"""
    with open(path, encoding="utf-8") as f:
        return sum(1 for ln in f if ln.strip() and not ln.lstrip().startswith("#"))


def data_scale() -> dict:
    d = {}
    try:
        d["stats_series"] = _count_series(SERIES_PATH)
    except Exception:  # noqa: BLE001
        pass
    if intlstats_enabled():
        try:
            d["intlstats_series"] = _count_series(INTL_SERIES_PATH)
        except Exception:  # noqa: BLE001
            pass
    try:
        cat = ROOT / "recommendations" / "data" / "catalog.csv"
        d["recommendations_docs"] = max(0, sum(1 for _ in open(cat, encoding="utf-8")) - 1)
    except Exception:  # noqa: BLE001
        pass
    if companies_enabled():
        try:  # mcp_server が n_companies として返す数と同じ（companies.json の社数）
            d["companies"] = len(json.loads(COMPANIES_REGISTRY_PATH.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    if deliberations_enabled():
        try:  # 配布された束の点の数（箱の bootstrap が復元したもの）
            d["deliberations_points"] = json.loads(DELIB_BUNDLE_PATH.read_text(encoding="utf-8"))["points"]
        except Exception:  # noqa: BLE001
            pass
    if foreign_enabled():
        try:  # 配布された束の点の数（箱の bootstrap が復元したもの）
            d["foreign_points"] = json.loads(FOREIGN_BUNDLE_PATH.read_text(encoding="utf-8"))["points"]
        except Exception:  # noqa: BLE001
            pass
    return d


def rec_freshness() -> dict:
    """recommendations 団体別 {org: {last_ingested, latest_doc_date}}（coverage が正）。"""
    try:
        from recommendations.core.coverage import org_freshness
        return org_freshness()
    except Exception as e:  # noqa: BLE001
        log.warning("recommendations 鮮度の取得失敗: %s", e)
        return {}


def qe_edition() -> str:
    try:
        state = json.loads(QE_EDITION_PATH.read_text(encoding="utf-8"))
        return f"{state.get('edition', '—')}（{state.get('label', '')}・適用 {state.get('applied_at', '—')}）"
    except Exception:  # noqa: BLE001
        return "—"


def applied_release() -> dict:
    """箱に適用済みのデータリリース（polyarchy-dataapply が書くマーク。無ければ空）。"""
    try:
        return json.loads(APPLIED_RELEASE_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def update_check_summary() -> dict:
    """提言の新着チェック結果（check_new が書く JSON。無ければ空）。"""
    try:
        d = json.loads(UPDATE_CHECK_PATH.read_text(encoding="utf-8"))
        orgs = d.get("orgs", {})
        return {"checked_at": _jst(d.get("checked_at", "")),
                "new_total": sum(o.get("new", 0) for o in orgs.values()),
                "by_org": {k: o.get("new", 0) for k, o in orgs.items() if o.get("new")},
                "unfetched": {k: o["unfetched"] for k, o in orgs.items() if o.get("unfetched")},
                "errors": [k for k, o in orgs.items() if o.get("error")]}
    except Exception:  # noqa: BLE001
        return {}


def stats_changed_summary(path=None) -> dict:
    """freshness --json の直近実行結果から changed=true の件数（無ければ空）。既定は統計参照DB のもの（海外統計DB は path で）。"""
    try:
        doc = json.loads((path or FRESHNESS_RUN_PATH).read_text(encoding="utf-8"))
        rows = doc.get("rows", []) if isinstance(doc, dict) else doc
        checked_at = doc.get("checked_at", "") if isinstance(doc, dict) else ""
        changed = [r for r in rows if r.get("changed") is True]
        # 取込待ち＝検知した後まだ取り込まれていない（日次の差分の「変化」は翌日に消える＝溜まっている分はこちら）
        pending = sorted((r for r in rows if r.get("pending_since")), key=lambda r: r["pending_since"])
        return {"n": len(rows), "changed": len(changed), "checked_at": checked_at,
                "errors": sorted(str(r.get("dataset", "?")) for r in rows if r.get("status") == "error"),
                "datasets": sorted({str(r.get("dataset", r.get("key", "?"))) for r in changed})[:6],
                "pending": len(pending), "oldest": pending[0]["pending_since"] if pending else "",
                "pending_datasets": [str(r.get("dataset", "?")) for r in pending][:6]}
    except Exception:  # noqa: BLE001
        return {}


def recent_weeks(n: int = 4) -> list[dict]:
    rows = load_records(WEEKLY_PATH)
    return rows[-n:] if rows else []


def _release_cell(e) -> str:
    r = applied_release()
    if not r:
        return "—（自動適用の実績なし＝初回リリース前）"
    smoke = r.get("smoke", "—")
    status = r.get("status") or ("APPLIED" if smoke == "PASS" else "FAILED")
    g = r.get("gates", {})
    head = (f"released {e(str(r.get('released_at', '—')))}・applied {e(str(r.get('applied_at', '—')))}・"
            f"{e(str(r.get('code_version', '—')))}・出荷時 hit@5 {g.get('hit5_pct', '—')}%")
    if status == "APPLIED":
        return f"{head}・<span class=\"ok\">smoke {e(str(smoke))}</span>"
    # 切り戻し（apply_data_update.sh ④）＝このリリースは不採用・serving に旧版を表示（RUNBOOK §5「切り戻し後」）
    sv = r.get("serving") or {}
    rb = r.get("rollback_smoke", "—")
    rb_cls = "ok" if rb == "PASS" else "ng"
    return (f"{head}・<span class=\"ng\">{e(str(status))}（smoke {e(str(smoke))}）</span><br>"
            f"⏪ 旧版で稼働中: {e(str(sv.get('released_at', '—')))}・{e(str(sv.get('code_version', '—')))}・"
            f"<span class=\"{rb_cls}\">切り戻し後 smoke {e(str(rb))}</span>")


# ── HTML（静的 1 枚・外部アセットなし・usage_report と同トーン） ─────────────

def render(generated_at: str, env_name: str) -> str:
    e = html.escape
    units = unit_states()
    health = probe_healthz(healthz_targets())
    scale = data_scale()
    fresh_rec = rec_freshness()
    fresh_stats = freshness_summary()
    weeks = recent_weeks()

    parts = [f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Polyarchy 運用ダッシュボード</title>
<style>
 body {{ font-family: "Hiragino Sans", "Noto Sans JP", sans-serif; margin: 2rem auto; max-width: 64rem;
        padding: 0 1rem; color: #1a1a1a; background: #fff; }}
 h1 {{ font-size: 1.4rem; }} h2 {{ font-size: 1.05rem; margin-top: 1.6rem; }}
 table {{ border-collapse: collapse; font-size: .85rem; }}
 th, td {{ border: 1px solid #ccc; padding: .25rem .6rem; text-align: left; white-space: nowrap; }}
 th {{ background: #f0f0f0; }}
 .ok {{ color: #0a7a2f; font-weight: 600; }} .ng {{ color: #b00020; font-weight: 600; }}
 .note {{ color: #555; font-size: .8rem; }}
 .grid {{ display: flex; gap: 2rem; flex-wrap: wrap; }}
</style></head><body>
<h1>Polyarchy 運用ダッシュボード（{e(env_name)}）</h1>
<p class="note">生成 {e(generated_at)}（毎時自動更新）。数字・状態のみ＝検索語・文書名・個人情報を含まない。
生成元＝<code>polyarchy_common.ops_dashboard</code>（polyarchy-dashboard.timer）。</p>"""]

    # ① 稼働
    parts.append("<h2>① 稼働</h2><div class=\"grid\"><table><tr><th>ユニット</th><th>状態</th><th>自動再起動</th></tr>")
    if units:
        for u, st, n in units:
            cls = "ok" if st == "active" else "ng"
            ncls = " class=\"ng\"" if n.isdigit() and int(n) > 0 else ""
            parts.append(f"<tr><td>{e(u)}</td><td class=\"{cls}\">{e(st)}</td><td{ncls}>{e(n)}</td></tr>")
    else:
        parts.append("<tr><td colspan=3 class=\"note\">systemctl なし（ローカル生成）</td></tr>")
    parts.append("</table><table><tr><th>healthz</th><th>結果</th></tr>")
    for h in health:
        if h["ok"] is None:
            parts.append(f"<tr><td>{e(h['url'])}</td><td class=\"note\">応答なし</td></tr>")
        else:
            cls, txt = ("ok", "ok") if h["ok"] else ("ng", "NG")
            parts.append(f"<tr><td>{e(h['url'])}（{e(h['service'])}）</td><td class=\"{cls}\">{txt}</td></tr>")
    parts.append("</table></div>")
    failed = failed_units()
    if failed is not None:
        cls, txt = ("ng", "・".join(failed)) if failed else ("ok", "なし")
        parts.append(f"<p>失敗したユニット：<span class=\"{cls}\">{e(txt)}</span>"
                     "<span class=\"note\">（定期実行は次の成功で消える。自動再起動＝自分で落ちて上げ直された回数＝配布・手作業の再起動は数えない）</span></p>")
    parts.append(f"<p>ディスク使用率：{e(disk_usage())}／メモリ（箱全体）：{e(box_memory())}"
                 "<span class=\"note\">　アラーム mem は空きの率で数える</span></p>")
    mem = service_memory()
    if mem:
        parts.append("<table><tr><th>メモリ</th><th>現在</th><th>うちファイルキャッシュ</th><th>起動からの最大</th><th>起動</th></tr>")
        for u, cur, file_, peak, since in mem:
            parts.append(f"<tr><td>{e(u)}</td><td>{e(cur)}</td><td>{e(file_)}</td><td>{e(peak)}</td><td>{e(since)}</td></tr>")
        parts.append("</table><p class=\"note\">現在・最大は cgroup の値＝ファイルキャッシュ（Qdrant が mmap で読んだセグメント等・"
                     "メモリが足りなくなれば回収される）を含む。プロセス自身の分は 現在 − ファイルキャッシュ が目安。</p>")
    fs = fuelsync_status()
    if fs:
        parts.append("<table><tr><th>捕捉ログの S3 同期</th><th>結果</th><th>最終成功</th></tr>")
        for svc, v in fs["services"].items():
            cls = "ok" if v["result"] == "ok" else "ng" if v["result"] == "failed" else "note"
            parts.append(f"<tr><td>{e(svc)}</td><td class=\"{cls}\">{e(v['result'])}</td><td>{e(v['last_ok'])}</td></tr>")
        parts.append(f"</table><p class=\"note\">同期は前の実行から 1 時間ごと（時刻は固定でない）・最終実行 {e(fs['last_run'] or '—')}。"
                     "absent＝その箱でサービスが無い。</p>")
    ep = edge_probe_status()
    if ep:
        parts.append("<table><tr><th>外からの確認</th><th>公開ホスト</th><th>結果</th><th>失敗した確認</th></tr>")
        for svc, v in ep["services"].items():
            cls, txt = ("ok", "ok") if v.get("ok") else ("ng", "NG")
            parts.append(f"<tr><td>{e(svc)}</td><td>{e(v.get('host', ''))}</td><td class=\"{cls}\">{txt}</td>"
                         f"<td>{e('・'.join(v.get('failed') or []))}</td></tr>")
        idp = ep.get("idp") or {}
        if idp:
            cls, txt = ("ok", "ok") if idp.get("ok") else ("ng", "NG")
            parts.append(f"<tr><td>IdP</td><td>（発行者）</td><td class=\"{cls}\">{txt}</td><td>{e(idp.get('failed', ''))}</td></tr>")
        parts.append(f"</table><p class=\"note\">箱自身が 5 分ごとに公開 URL を資格情報なしで叩く（/healthz・守るパスの 401・ディスカバリの照合・"
                     f"IdP の公開鍵）・最終確認 {e(_jst(ep.get('ts', '')) or '—')}。失敗の読み方＝RUNBOOK §1「edge」。</p>")

    # ② バージョン
    parts.append(f"""<h2>② バージョン・規模</h2>
<table><tr><th>コード版</th><td>{e(code_version())}</td></tr>
<tr><th>検索構成</th><td>COLLECTION_NAME={e(os.environ.get('COLLECTION_NAME', 'policy_claims_v7'))}／VECTOR_BACKEND=qdrant（固定）</td></tr>
<tr><th>データ版</th><td>{_release_cell(e)}</td></tr>
<tr><th>stats 収録</th><td>{scale.get('stats_series', '—')} 系列</td></tr>
<tr><th>recommendations 収録</th><td>{scale.get('recommendations_docs', '—')} 文書</td></tr>""")
    if companies_enabled():
        parts.append(f"<tr><th>companies 収録</th><td>{scale.get('companies', '—')} 社</td></tr>")
    if deliberations_enabled():
        parts.append(f"<tr><th>deliberations 収録</th><td>{scale.get('deliberations_points', '—')} 単位</td></tr>")
    if intlstats_enabled():
        parts.append(f"<tr><th>intlstats 収録</th><td>{scale.get('intlstats_series', '—')} 系列</td></tr>")
    if foreign_enabled():
        parts.append(f"<tr><th>foreign 収録</th><td>{scale.get('foreign_points', '—')} 断片</td></tr>")
    parts.append("</table>")

    # ③ 鮮度
    parts.append("<h2>③ データ鮮度</h2>")
    if fresh_rec:
        parts.append("<table><tr><th>団体</th><th>最終取込（last_ingested）</th><th>最新文書日付</th></tr>")
        for org in sorted(fresh_rec):
            v = fresh_rec[org]
            parts.append(f"<tr><td>{e(org)}</td><td>{v.get('last_ingested', '—')}</td><td>{v.get('latest_doc_date', '—')}</td></tr>")
        parts.append("</table>")
    if fresh_stats:
        parts.append(f"<p>stats freshness：{fresh_stats['datasets']} dataset・最終確認 {e(_jst(fresh_stats.get('last_checked') or '') or '—')}／"
                     f"QE edition：{e(qe_edition())}</p>")
    uc = update_check_summary()
    if uc:
        by = "・".join(f"{e(k)} {v}" for k, v in uc["by_org"].items()) or "なし"
        err = f"／チェック失敗：{e('・'.join(uc['errors']))}" if uc["errors"] else ""
        if uc["unfetched"]:   # catalog に行はあるが取得に失敗したまま＝検索に出ない（B65）
            err = (f"／取れていない文書 {sum(uc['unfetched'].values())} 件"
                   f"（{'・'.join(f'{e(k)} {v}' for k, v in uc['unfetched'].items())}＝次の update.sh で取り直す）") + err
        parts.append(f"<p><b>提言の新着チェック</b>（毎日・catalog 未収録の目次件数＝取込は RUNBOOK §5 で）："
                     f"<b>新着 {uc['new_total']} 件</b>（{by}）・最終チェック {e(uc['checked_at'])}{err}</p>")
    sc = stats_changed_summary()
    if sc:
        ds = "・".join(e(x) for x in sc["datasets"]) or "—"
        parts.append(f"<p><b>stats 取得元の更新検知</b>（Last-Modified/ETag の変化）："
                     f"<b>変化 {sc['changed']} 件</b>／{sc['n']} 確認（{ds}）</p>")
        if "pending" in sc:  # 旧版の freshness の出力には無い
            pds = "・".join(e(x) for x in sc["pending_datasets"]) or "—"
            oldest = f"・最古 {e(sc['oldest'])} に検知" if sc["oldest"] else ""
            parts.append(f"<p><b>stats 取込待ち</b>（検知した後まだ取り込まれていない＝上の「変化」は日次の差分で翌日には消える）："
                         f"<b>{sc['pending']} 件</b>{oldest}（{pds}）</p>")
    if intlstats_enabled():
        # 海外統計DB の取得元の確認（更新チェックが有効な箱でだけ書く）。国際機関の最新年は収録と直接比べる＝溜まっても消えない
        si = stats_changed_summary(INTL_FRESHNESS_RUN)
        if si:
            ds = "・".join(e(x) for x in si["datasets"]) or "—"
            pds = "・".join(e(x) for x in si["pending_datasets"]) or "—"
            oldest = f"・最古 {e(si['oldest'])} に検知" if si["oldest"] else ""
            err = f"／確認できず：{e('・'.join(si['errors']))}" if si["errors"] else ""
            parts.append(f"<p><b>intlstats 取得元の更新検知</b>：<b>変化 {si['changed']} 件</b>／{si['n']} 確認（{ds}）・"
                         f"<b>取込待ち {si['pending']} 件</b>{oldest}（{pds}）・最終確認 {e(_jst(si['checked_at']) or '—')}{err}</p>")
        else:
            parts.append("<p><b>intlstats 取得元の更新検知</b>：まだ結果が無い（更新チェックの次の実行で出る）</p>")

    # ④ 利用（直近 4 週）
    parts.append("<h2>④ 利用（直近 4 週・詳細は ops/report/usage_report.html）</h2>")
    if weeks:
        parts.append("<table><tr><th>週</th><th>計</th><th>recommendations</th><th>stats</th><th>companies</th><th>deliberations</th><th>intlstats</th><th>foreign</th>"
                     "<th>利用者</th><th>除: 件数</th><th>除: 利用者</th><th>found=false</th><th>0件率(c)</th></tr>")
        for r in reversed(weeks):
            ext = r.get("people_ext") or {}
            parts.append(f"<tr><td>{e(r['week'])}</td><td>{r['total']}</td><td>{r['recommendations']}</td>"
                         f"<td>{r['stats']}</td><td>{r.get('companies', 0)}</td><td>{r.get('deliberations', 0)}</td><td>{r.get('intlstats', 0)}</td><td>{r.get('foreign', 0)}</td>"
                         f"<td>{r['users']}</td><td>{ext.get('calls', '—')}</td><td>{ext.get('users', '—')}</td>"
                         f"<td>{r['stats_found_false']}</td>"
                         f"<td>{e(pct(r['recommendations_zero'], r['recommendations'] - r.get('recommendations_list', 0)))}</td></tr>")
        parts.append("</table><p class=\"note\">除:＝運営者自身の利用を除いた数字（除く利用者ハッシュを渡していなければ「—」）。"
                     "新規と継続・偏り・一覧だけで終わった人は週次レポート。</p>")
    else:
        parts.append("<p class=\"note\">週次集計なし（usage_report 未実行）</p>")

    parts.append('<p class="note">凡例・約束は週次レポートと同じ（数字のみ・30 日で消える生ログの集計）。'
                 '障害対応は deploy/RUNBOOK_OPS.md。</p></body></html>')
    return "\n".join(parts)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="運用ダッシュボード（静的 HTML 1 枚・数字と状態のみ）")
    ap.add_argument("--env", default="", help="表示する環境名（既定＝deploy.env の ENVIRONMENT か local）")
    a = ap.parse_args(argv)
    env_name = a.env or os.environ.get("ENVIRONMENT", "local")
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    # 箱は UTC＝JST で刻む（②の released／applied と揃える。offset なしの UTC を JST と読み違えないように）
    generated_at = datetime.now(ZoneInfo("Asia/Tokyo")).isoformat(timespec="seconds")
    HTML_PATH.write_text(render(generated_at, env_name), encoding="utf-8")
    print(f"運用ダッシュボード: {HTML_PATH.relative_to(ROOT)}（env={env_name}）", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
