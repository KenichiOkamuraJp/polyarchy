"""
refresh＝月次データ更新の 1 コマンド化（半自動・品質関門つき）。

設計＝docs/運用設計.md §2.2。各 ingest は冪等（値ファイルは最新 vintage で丸ごと書換）
なので「該当系列の再取込」がそのまま差分更新になる。流れ：
  1. freshness（存否確認）→「更新あり」の dataset を特定（--dataset で probe を飛ばして直接指定も可）
  2. 該当 dataset の登録系列を ingest モジュール別にまとめて再取込。★前後の値を見張る（`polyarchy_values.revision`・B60）＝
     あった値が消えた・地域の値が全部 0 になった dataset は、取込前の値に戻す（値のファイルは git の外＝5 の差分には出ない）
  3. レジストリ再生成（seed_registry＝last_period 反映）＋品質指標 quality.json（series_quality）
  4. ゲート 3 本（test_core・mcp_smoke・exact_match）
  5. `git diff --stat` を表示して停止＝**人が差分を確認してコミット**（自動コミットしない）

★関門の意味：改定（revision）で evaluation 正例の値が変わると exact_match が落ちる＝**仕様**
  （黙って上書きしない）。落ちたら評価セットの期待値を新 vintage で更新するか、改定を記録して判断する。

実行（リポジトリ root・月次目安）：
    python -m stats.ops.refresh                  # freshness → 更新ありだけ再取込 → ゲート
    python -m stats.ops.refresh --dry-run        # 計画（どの dataset をどのモジュールで）だけ表示
    python -m stats.ops.refresh --dataset cpi2020    # probe を飛ばして指定 dataset（コード名）を再取込
    python -m stats.ops.refresh --dataset cpi2020 --accept-loss cpi2020   # 値の消失・全部 0 を、原典を確かめたうえで採る
    python -m stats.ops.refresh --restore <控えの場所>                     # 取込前の値の控え（cache/values_before/…）に戻す
終了コード：0=更新なし or 全工程成功／1=ゲート失敗（差分は残る＝人が判断）か、値の消失・全部 0 で取込前に戻した dataset あり／2=取込・probe 失敗あり。
"""
import argparse
import importlib
import subprocess
import sys
from pathlib import Path

from polyarchy_common.logsetup import configure_quiet_logging, get_logger
from polyarchy_values import revision

from stats.core.paths import CACHE_DIR, ROOT_DIR, VALUES_DIR
from stats.core.registry import default_registry
from stats.ops import freshness

configure_quiet_logging()
log = get_logger("polyarchy.stats.ops")

# accessor.type → ingest モジュール（stats/ingest/<name>.py）。planned/derived は対象外。
# registered の type はここか freshness.EXCLUDED_TYPES（理由つきの除外）のどちらかに必ず載せる＝test_core が網羅を検査する
# （2026-10-09 まで esri_xlsx_yearsheets の 439 系列が漏れ、SNA 年次推計の更新で同じ dataset の中で版が混ざるところだった）。
TYPE_TO_MODULE = {
    "esri_xlsx": "esri", "esri_xls": "esri", "esri_qe_csv": "esri", "esri_xlsx_yearsheets": "esri",
    "estat": "estat",
    "boj_file": "boj_file", "ipss_xlsx": "boj_file",
    "cao_gap_xlsx": "cao_gap",
    "boj_flat": "boj_flat",
    "boj_mtshtml": "boj_mtshtml",
    "maikin_csv": "maikin", "estat_catalog_xlsx": "shokugyo", "cao_mitoshi_pdf": "cao_mitoshi",
    "cao_spacebud_pdf": "cao_spacebud",
    "mof_csv": "mof",
    "mof_zaisei": "mof_zaisei",
    "mof_zaimu_xlsx": "mof_zaimu",
    "soumu_tokitsu_xlsx": "soumu_tokitsu",
    "cao_infra_xlsx": "cao_infra",
    "soumu_hakusho": "soumu_hakusho",
    "pdf_table": "pdf_shunto",   # 系列指定不可＝ --all で回す（現収録は guide のみ＝実質 no-op）
}
GATES = ("stats.eval.test_core", "stats.eval.mcp_smoke", "stats.eval.exact_match")


BACKUP_DIR = CACHE_DIR / "values_before"     # 取込前の値の控え（git の外・S3 にも上げない）


def build_plan(datasets: list[tuple[str, str]]) -> dict[str, list[str]]:
    """更新対象 (org, dataset) → {ingest モジュール: [series_id, …]}（registered のみ・derived 除外）。"""
    registry = default_registry()
    plan: dict[str, list[str]] = {}
    for s in registry.series.values():
        if (s.org, s.dataset) not in datasets or s.status != "registered" or s.is_derived:
            continue
        t = s.accessor.get("type", "")
        mod = TYPE_TO_MODULE.get(t)
        if mod is None:
            if t in freshness.EXCLUDED_TYPES:
                log.info("%s: accessor.type=%s は自動再取込の対象外（%s）", s.series_id, t, freshness.EXCLUDED_TYPES[t])
            else:
                log.warning("%s: accessor.type=%s は自動再取込に非対応＝手動確認", s.series_id, t)
            continue
        plan.setdefault(mod, []).append(s.series_id)
    return plan


def groups_of(plan: dict[str, list[str]]) -> dict[tuple[str, str], list[str]]:
    """更新計画の系列を (org, dataset) にまとめる（見張りは dataset の単位で戻す）。"""
    registry = default_registry()
    out: dict[tuple[str, str], list[str]] = {}
    for sids in plan.values():
        for sid in sids:
            s = registry.series[sid]
            out.setdefault((s.org, s.dataset), []).append(sid)
    return out


def run_ingest(plan: dict[str, list[str]]) -> bool:
    """モジュールごとに再取込（in-process・run_cli の --series 経由）。全成功で True。"""
    ok = True
    for mod, sids in sorted(plan.items()):
        m = importlib.import_module(f"stats.ingest.{mod}")
        argv = ["--all"] if mod == "pdf_shunto" else [x for sid in sids for x in ("--series", sid)]
        print(f"── 再取込: stats.ingest.{mod}（{len(sids)} 系列）", file=sys.stderr)
        rc = m.main(argv)
        if rc != 0:
            log.warning("stats.ingest.%s が失敗（exit=%d）", mod, rc)
            ok = False
    return ok


def regenerate() -> None:
    """値から作るもの（登録簿の last_period・品質指標）を作り直す。"""
    print("── レジストリ再生成（last_period 反映）", file=sys.stderr)
    from stats.ingest.seed_registry import main as seed_main
    seed_main()
    print("── 品質指標の再生成（quality.json＝系列の散らばり・母集団）", file=sys.stderr)
    from stats.ops.series_quality import main as quality_main
    quality_main()


def run_gates() -> bool:
    """ゲート 3 本をサブプロセスで実行（stdout/stderr は素通し）。全 PASS で True。"""
    ok = True
    for g in GATES:
        print(f"── ゲート: python -m {g}", file=sys.stderr)
        rc = subprocess.run([sys.executable, "-m", g], cwd=ROOT_DIR).returncode
        if rc != 0:
            log.warning("ゲート %s が失敗（exit=%d）", g, rc)
            ok = False
    return ok


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="月次データ更新の 1 コマンド化（freshness→再取込→ゲート・自動コミットしない）")
    ap.add_argument("--dataset", action="append", default=[],
                    help="dataset 名の部分一致（複数可）。指定時は freshness probe を飛ばして直接更新対象にする")
    ap.add_argument("--only", default="", help="freshness probe を dataset 名の部分一致で絞る")
    ap.add_argument("--dry-run", action="store_true", help="計画（対象 dataset とモジュール）だけ表示して終了")
    ap.add_argument("--no-gates", action="store_true", help="ゲートを飛ばす（原則使わない）")
    ap.add_argument("--accept-loss", action="append", default=[], metavar="DATASET",
                    help="値の消失・全部 0 への置き換えを認める dataset のコード名（完全一致・複数可）。原典を確かめてから、その回だけ付ける")
    ap.add_argument("--restore", default="", metavar="控えの場所", help="取込前の値の控えに戻して終了（取得しない）")
    a = ap.parse_args(argv)

    if a.restore:
        try:
            n = revision.Snapshot.open(Path(a.restore), VALUES_DIR).restore()
        except ValueError as e:
            print(f"戻せない: {e}", file=sys.stderr)
            return 2
        regenerate()
        print(f"控えに戻した: {n} 系列（ゲートは別に回す）", file=sys.stderr)
        return 0

    probe_failed = False
    if a.dataset:
        registry = default_registry()
        all_ds = {(s.org, s.dataset) for s in registry.series.values()}
        targets = sorted({(o, d) for (o, d) in all_ds if any(pat in d for pat in a.dataset)})
        if not targets:
            print(f"該当 dataset なし: {a.dataset}", file=sys.stderr)
            return 2
    else:
        print("── freshness（存否確認）", file=sys.stderr)
        rows = freshness.check(a.only)
        # 取込待ち（前回までに検知して、まだ取り込まれていないもの）も対象＝日次の差分で消えた分を拾う
        targets = sorted({(r["org"], r["dataset"]) for r in rows if r["changed"] or r.get("pending_since")})
        probe_failed = any(r["status"] == "error" for r in rows)
        if probe_failed:
            log.warning("probe 不能の dataset あり＝手動確認（python -m stats.ops.freshness --json）")
        if not targets:
            print("更新なし（取得元に変化なし）", file=sys.stderr)
            return 2 if probe_failed else 0

    tied = {}
    if ("cao", "qe2020") in targets and not a.dry_run:
        # QE は公表回ごとに別 URL＝先に edition を適用しないと再取込しても新しい期が入らない（第 9 弾 段 3）
        from stats.ops import qe_update
        tied = {("cao", "qe2020"): {qe_update.EDITION_PATH: qe_update.EDITION_PATH.read_bytes()}}   # 値を戻すときは公表回も戻す
        if qe_update.ensure_latest():
            print("── QE 公表回を更新（qe_edition.json → レジストリ再生成）", file=sys.stderr)

    # 年版ごとに表の番号が変わる e-Stat の統計＝先に新しい年版へ切り替えないと、再取込しても古い年版のまま（B61）
    from stats.ops import estat_edition
    managed = [t for t in targets if t in estat_edition.MANAGED] if not a.dry_run else []
    switched = []
    for org, ds in managed:
        path = estat_edition.path_of(ds)
        tied[(org, ds)] = {path: path.read_bytes()}   # 値を戻すときは年版も戻す
        try:
            if (doc := estat_edition.ensure_latest(org, ds)):
                switched.append(f"{ds}＝{doc['statsDataId']}（{doc['statistics_name']}）")
        except Exception as e:  # noqa: BLE001 — 切り替えられなければ今の年版のまま続け、失敗として終わる
            log.warning("%s: 年版の確認・切り替えに失敗: %s", ds, e if isinstance(e, estat_edition.EditionError) else type(e).__name__)
            probe_failed = True
    if switched:
        from stats.ingest.seed_registry import main as seed_main
        seed_main()
        print("── e-Stat の年版を更新（レジストリ再生成）: " + "・".join(switched), file=sys.stderr)

    plan = build_plan(targets)
    print("── 更新計画", file=sys.stderr)
    for org, ds in targets:
        print(f"  {org}:{ds}", file=sys.stderr)
    for mod, sids in sorted(plan.items()):
        print(f"  → stats.ingest.{mod}: {len(sids)} 系列", file=sys.stderr)
    if a.dry_run:
        print("（--dry-run のためここまで）", file=sys.stderr)
        return 0
    if not plan:
        print("再取込できる系列なし（非対応 accessor＝手動対応）", file=sys.stderr)
        return 2

    res = revision.guarded_ingest(groups=groups_of(plan), values_dir=VALUES_DIR, backup_root=BACKUP_DIR, run=lambda: run_ingest(plan),
                                  accept_loss=a.accept_loss, tied=tied, say=lambda m: print(m, file=sys.stderr))
    regenerate()

    gates_ok = True if a.no_gates else run_gates()

    print("── 差分（git diff --stat）", file=sys.stderr)
    subprocess.run(["git", "diff", "--stat"], cwd=ROOT_DIR)
    print("★ここで停止＝差分を確認して人がコミットする（自動コミットしない）。", file=sys.stderr)
    print("  exact_match が落ちた場合は改定（revision）の可能性＝評価セットの期待値更新か記録を判断。", file=sys.stderr)
    if not gates_ok or res.blocked:
        return 1
    return 2 if (not res.ok or probe_failed) else 0


if __name__ == "__main__":
    raise SystemExit(main())
