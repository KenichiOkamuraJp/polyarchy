#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
# データリリース（ローカルで実行）＝品質ゲート全 PASS のときだけ S3 へ配布しマニフェストを書く。
#
#   使い方: bash deploy/scripts/release.sh <staging|prod>
#
# 工程（一気通貫＝手順を飛ばす余地を作らない・運用設計 §2.4／RUNBOOK §5）:
#   ⓪ 配る前の確認（release_preflight.sh）＝qdrant のマウント元・AWS プロファイル・コレクション名・調整値の混入・
#      ロックとの一致・BM25 語彙と索引・コードの範囲の未コミット（測るもの＝配るもの を機械で確かめる）
#   ① 品質ゲート実行（一覧と基準はルート README「品質の担保」＝本数をここに写さない。companies・deliberations・intlstats・foreign は env の
#      ENABLE_<サービス>_APP=true のときだけ〔deliberations・foreign は束の書き出しも〕。qdrant-dev〔と審議会DB の qdrant-delib・海外政策文書DB の qdrant-foreign〕起動が前提）
#   ② 全 PASS を機械判定（アンカーは ALL 行の数値と基準値・それ以外は各ゲートの終了コード。1つでも FAIL なら upload せず終了＝箱には何も起きない）
#   ③ qdrant-dev の中から読み取りの権限を揃えて止め、upload_to_s3.sh（上る元が全部読めることを確かめてからデータ転送。転送失敗でもマニフェストは書かれない）
#   ④ リリースマニフェスト release/data.json を最後に書く（→ 箱の polyarchy-dataapply.timer が
#      15 分以内に検知して自動適用＝コード tar の再展開も含む・smoke FAIL なら自動切り戻し・人手の箱操作ゼロ・全て記録経路）
#
# 合否の物差し（アンカー・正典＝ルート README「品質の担保」。改定時は env で上書き）:
#   REQUIRE_HIT5（既定 85.8）・REQUIRE_MRR（既定 0.702）＝非劣化条件（>=）。改定の経緯は README「品質の担保」から辿る（ここに写さない）。
# ═══════════════════════════════════════════════════════════════════════════
set -euo pipefail
ENV_NAME="${1:?使い方: bash release.sh <staging|prod>}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
ENV_FILE="$SCRIPT_DIR/../env/${ENV_NAME}.env"
[[ -f "$ENV_FILE" ]] || { echo "ERROR: $ENV_FILE が無い" >&2; exit 1; }
# shellcheck disable=SC1090
source "$ENV_FILE"
REQUIRE_HIT5="${REQUIRE_HIT5:-85.8}"
REQUIRE_MRR="${REQUIRE_MRR:-0.702}"
GATE_LOG="$(mktemp -t polyarchy-release-gates.XXXXXX)"
cd "$REPO_DIR"

fail() { echo "❌ リリース中止: $*（ログ: ${GATE_LOG}）" >&2; exit 1; }
say()  { echo "── $*"; }

# ★Linux の Docker（WSL2 の Docker Engine を含む）では、qdrant-dev（root で動く）が書いたファイルはホストでも root の持ち物で、
#   payload index の values_to_points.bin は 0600＝作業用のユーザーが読めず上りが止まる（2026-10-30・導入団体の初めての増分取込）。
#   Mac の Docker は持ち主がホストのユーザーに見える＝同じ 0600 でも読める（ここで何をしても害はない）。コンテナの中（root）から
#   読み取りの権限だけを足す（持ち主・書き込みは変えない）。取込の直後は Qdrant の最適化がゲートの間にもファイルを足し得る＝
#   配る前の確認の前と、止める直前の 2 回。揃えられなくても止めない＝読めるかは配る前の確認と upload_to_s3.sh が見る（fail-closed）。
qdrant_readable() {
  docker exec qdrant-dev sh -c 'find /qdrant/storage -type f ! -perm -o=r -exec chmod a+r {} + ; find /qdrant/storage -type d ! -perm -o=rx -exec chmod a+rx {} +' \
    || echo "  ★qdrant-dev の中で読み取りの権限を揃えられなかった（読めないものが残れば上る前の確認が止める）" >&2
}

# shellcheck source=release_preflight.sh
source "$SCRIPT_DIR/release_preflight.sh"
qdrant_readable
preflight || fail "配る前の確認で中止（上の ❌ を直して再実行）"   # COLLECTION_NAME をこのシェルに export する

say "① 品質ゲート（qdrant-dev 起動が前提・全出力→${GATE_LOG}）"
curl -fsS -m 3 http://localhost:6333/collections >/dev/null || fail "qdrant-dev が起動していない（docker start qdrant-dev）"

say "  [1/10] retrieval アンカー（--eval-set both）"
python -m recommendations.eval.eval --retrieval-only --eval-set both >>"$GATE_LOG" 2>&1 || fail "retrieval eval が異常終了"
ALL_LINE="$(grep -E '^ALL[[:space:]]' "$GATE_LOG" | tail -1)"
[[ -n "$ALL_LINE" ]] || fail "retrieval の ALL 行が見つからない"
HIT5="$(echo "$ALL_LINE" | grep -oE '[0-9]+\.[0-9]+%' | head -1 | tr -d '%')"
MRR="$(echo "$ALL_LINE" | grep -oE '0\.[0-9]+' | tail -1)"
python3 -c "import sys; sys.exit(0 if float('$HIT5')>=float('$REQUIRE_HIT5') and float('$MRR')>=float('$REQUIRE_MRR') else 1)" \
  || fail "retrieval アンカー劣化: hit@5 ${HIT5}%（要 ${REQUIRE_HIT5}）/ MRR ${MRR}（要 ${REQUIRE_MRR}）"
echo "      hit@5 ${HIT5}% / MRR ${MRR} ✓"

RETRIEVAL_CFG="$(grep -E '^\[retrieval-only\]' "$GATE_LOG" | tail -1 || true)"   # 測った構成（collection・pool・rerank）＝マニフェストへ（無くても止めない）

# アンカー（上の [1/10]・審議会DB の retrieval）以外の合否は終了コード（出力の文字列を grep しない＝累積ログの別の行に当たって
# FAIL を見逃す・2026-10-09）。アンカーは ALL 行の数値を基準値と比べる（数値の比較は終了コードでは表せない）。
say "  [2/10] filter-eval（全問＋層ゲート PASS で 0）"
python -m recommendations.eval.eval --filter-eval >>"$GATE_LOG" 2>&1 || fail "filter-eval FAIL（フィルタ全問＋層ゲート）"

say "  [3/10] multistage（網羅・集約棄却・答え可能が全問で 0）"
python -m recommendations.eval.multistage_eval >>"$GATE_LOG" 2>&1 || fail "multistage_eval FAIL"

say "  [4/10] recommendations mcp_smoke"
python -m recommendations.eval.mcp_smoke >>"$GATE_LOG" 2>&1 || fail "recommendations mcp_smoke FAIL"

# 同時実行（B45 段 3・2026-10-14）＝箱はツールを同時に動かす（unit の MCP_TOOL_CONCURRENCY）＝同時に流しても 1 本ずつと結果が同じ
say "  [5/10] recommendations 同時実行（同時に流しても 1 本ずつと結果が同じで 0）"
python -m recommendations.eval.concurrency >>"$GATE_LOG" 2>&1 || fail "recommendations 同時実行 FAIL（同時に流すと結果が変わる）"

say "  [6-9/10] stats 4 ゲート（exit code が合否）"
python -m stats.eval.mcp_smoke     >>"$GATE_LOG" 2>&1 || fail "stats mcp_smoke FAIL"
python -m stats.eval.exact_match   >>"$GATE_LOG" 2>&1 || fail "stats exact_match FAIL"
STATS_TEST_STRICT=1 python -m stats.eval.test_core >>"$GATE_LOG" 2>&1 || fail "stats test_core FAIL（STRICT＝値ストア依存の検査のスキップも FAIL）"
python -m stats.eval.find_quality  >>"$GATE_LOG" 2>&1 || fail "stats find_quality FAIL"

say "  [10/10] 共通契約テスト"
python -m polyarchy_common.tests.test_common >>"$GATE_LOG" 2>&1 || fail "polyarchy_common tests FAIL"

# companies（企業情報DB）は opt-in＝env の ENABLE_COMPANIES_APP=true のときだけゲートに入る（使わない導入団体は 10 本のまま）。
# 有効なのに値の置き場が無ければ中止する（黙って省かない＝箱の companies が空になる配布を出さない）。
COMPANIES_GATES="対象外"; COMPANIES_N=0
if [[ "${ENABLE_COMPANIES_APP:-false}" == "true" ]]; then
  [[ -f companies/data/store/companies.json ]] || fail "ENABLE_COMPANIES_APP=true だが companies/data/store が無い（取込 or S3 から復元＝RUNBOOK §3）"
  say "  [11-14/14] companies 4 ゲート（exit code が合否）"
  python -m companies.eval.mcp_smoke    >>"$GATE_LOG" 2>&1 || fail "companies mcp_smoke FAIL"
  python -m companies.eval.exact_match  >>"$GATE_LOG" 2>&1 || fail "companies exact_match FAIL"
  python -m companies.eval.test_core    >>"$GATE_LOG" 2>&1 || fail "companies test_core FAIL"
  python -m companies.eval.find_quality >>"$GATE_LOG" 2>&1 || fail "companies find_quality FAIL"
  COMPANIES_GATES="4/4 PASS"
  COMPANIES_N="$(python3 -c "import json; print(len(json.load(open('companies/data/store/companies.json'))))")"
fi
# deliberations（審議会議事録DB）も opt-in＝env の ENABLE_DELIBERATIONS_APP=true のときだけ 5 ゲート＋束の書き出し。
# 手元の専用 Qdrant（qdrant-delib・:6340）と解析結果（deliberations/data/cache）が前提。アンカーは非劣化（>=）。
DELIB_GATES="対象外"; DELIB_POINTS=0
if [[ "${ENABLE_DELIBERATIONS_APP:-false}" == "true" ]]; then
  DELIB_URL="${DELIB_QDRANT_URL:-http://localhost:6340}"
  curl -fsS -m 3 "$DELIB_URL/collections" >/dev/null || fail "ENABLE_DELIBERATIONS_APP=true だが審議会DB の Qdrant（${DELIB_URL}）が応答しない（docker start qdrant-delib）"
  [[ -f deliberations/data/cache/units.jsonl ]] || fail "ENABLE_DELIBERATIONS_APP=true だが deliberations/data/cache が無い（deliberations/CLAUDE.md の手順で収集・解析・取り込み）"
  DELIB_REQUIRE_HIT5="${DELIB_REQUIRE_HIT5:-91.0}"; DELIB_REQUIRE_MRR="${DELIB_REQUIRE_MRR:-0.811}"
  say "  [+5] deliberations 5 ゲート（アンカー非劣化 hit@5>=${DELIB_REQUIRE_HIT5}・MRR>=${DELIB_REQUIRE_MRR}・帰属・層・スモーク・同時実行）"
  python -m deliberations.eval.retrieval >>"$GATE_LOG" 2>&1 || fail "deliberations retrieval が異常終了"
  D_LINE="$(grep -E '^ALL[[:space:]]' "$GATE_LOG" | tail -1)"
  D_HIT5="$(awk '{print $3}' <<<"$D_LINE" | tr -d '%')"; D_MRR="$(awk '{print $4}' <<<"$D_LINE")"
  python3 -c "import sys; sys.exit(0 if float('$D_HIT5')>=float('$DELIB_REQUIRE_HIT5') and float('$D_MRR')>=float('$DELIB_REQUIRE_MRR') else 1)" \
    || fail "deliberations アンカー劣化（hit@5 ${D_HIT5}%・MRR ${D_MRR}＜基準 ${DELIB_REQUIRE_HIT5}%・${DELIB_REQUIRE_MRR}）"
  python -m deliberations.eval.attribution_gate >>"$GATE_LOG" 2>&1 || fail "deliberations 帰属ゲート FAIL"
  python -m deliberations.eval.layer_gate       >>"$GATE_LOG" 2>&1 || fail "deliberations 層ゲート FAIL"
  python -m deliberations.eval.mcp_smoke        >>"$GATE_LOG" 2>&1 || fail "deliberations mcp_smoke FAIL"
  python -m deliberations.eval.concurrency      >>"$GATE_LOG" 2>&1 || fail "deliberations 同時実行 FAIL（同時に流すと結果が変わる）"
  python -m deliberations.ops.bundle export --url "$DELIB_URL" >>"$GATE_LOG" 2>&1 || fail "deliberations の束の書き出しに失敗"
  DELIB_GATES="5/5 PASS（hit@5 ${D_HIT5}%・MRR ${D_MRR}）"
  DELIB_POINTS="$(python3 -c "import json; print(json.load(open('deliberations/data/bundle/deliberations_v1/bundle.json'))['points'])")"
fi
# intlstats（海外統計DB）も opt-in＝env の ENABLE_INTLSTATS_APP=true のときだけゲートに入る。
# 有効なのに登録簿か値が空なら中止する（黙って省かない＝空のまま箱で有効にする配布を出さない）。
INTL_GATES="対象外"; INTL_SERIES_N=0
if [[ "${ENABLE_INTLSTATS_APP:-false}" == "true" ]]; then
  INTL_SERIES_N="$(awk 'NF && $1 !~ /^#/ {n++} END {print n+0}' intlstats/data/registry/series.jsonl)"
  [[ "$INTL_SERIES_N" -gt 0 ]] && compgen -G "intlstats/data/values/*.jsonl" >/dev/null \
    || fail "ENABLE_INTLSTATS_APP=true だが intlstats の登録簿か値が空（取込 or S3 から復元＝RUNBOOK §3。空のまま有効にしない）"
  say "  [+4] intlstats 4 ゲート（exit code が合否）"
  python -m intlstats.eval.mcp_smoke    >>"$GATE_LOG" 2>&1 || fail "intlstats mcp_smoke FAIL"
  python -m intlstats.eval.exact_match  >>"$GATE_LOG" 2>&1 || fail "intlstats exact_match FAIL"
  INTLSTATS_TEST_STRICT=1 python -m intlstats.eval.test_core >>"$GATE_LOG" 2>&1 || fail "intlstats test_core FAIL（STRICT＝値のファイルに依存する検査のスキップも FAIL。統計参照DB の値も手元に要る）"
  python -m intlstats.eval.find_quality >>"$GATE_LOG" 2>&1 || fail "intlstats find_quality FAIL"
  INTL_GATES="4/4 PASS"
fi
# foreign（海外政策文書DB）も opt-in＝env の ENABLE_FOREIGN_APP=true のときだけ 5 ゲート＋束の書き出し。
# 手元の専用 Qdrant（qdrant-foreign・:6350）と取り込み済みの索引が前提。アンカーは問の言語ごとに非劣化（>=）＝文書は原語
# （英語・独語）なので、英語の問（EN 行）と日本語の問（JA 行）の基準を別々に持つ（正典＝ルート README「品質の担保」）。
FOREIGN_GATES="対象外"; FOREIGN_POINTS=0
if [[ "${ENABLE_FOREIGN_APP:-false}" == "true" ]]; then
  FOREIGN_URL="${FOREIGN_QDRANT_URL:-http://localhost:6350}"
  curl -fsS -m 3 "$FOREIGN_URL/collections/foreign_v1" >/dev/null || fail "ENABLE_FOREIGN_APP=true だが海外政策文書DB の Qdrant（${FOREIGN_URL}）が応答しないか索引 foreign_v1 が無い（docker start qdrant-foreign・foreign/CLAUDE.md の手順で収集・取り込み）"
  FOREIGN_REQUIRE_EN_HIT5="${FOREIGN_REQUIRE_EN_HIT5:-100.0}"; FOREIGN_REQUIRE_EN_MRR="${FOREIGN_REQUIRE_EN_MRR:-0.938}"
  FOREIGN_REQUIRE_JA_HIT5="${FOREIGN_REQUIRE_JA_HIT5:-75.0}";  FOREIGN_REQUIRE_JA_MRR="${FOREIGN_REQUIRE_JA_MRR:-0.604}"
  say "  [+5] foreign 5 ゲート（アンカー非劣化 EN hit@5>=${FOREIGN_REQUIRE_EN_HIT5}・MRR>=${FOREIGN_REQUIRE_EN_MRR}／JA hit@5>=${FOREIGN_REQUIRE_JA_HIT5}・MRR>=${FOREIGN_REQUIRE_JA_MRR}・帰属・層・スモーク・同時実行）"
  F_OUT="$(mktemp -t polyarchy-release-foreign.XXXXXX)"   # 問の言語の行は自分の出力からだけ読む（累積ログの別の行に当てない）
  python -m foreign.eval.retrieval >"$F_OUT" 2>&1 || { cat "$F_OUT" >>"$GATE_LOG"; fail "foreign retrieval が異常終了"; }
  cat "$F_OUT" >>"$GATE_LOG"
  F_EN="$(grep -E '^EN[[:space:]]' "$F_OUT" | tail -1)"; F_JA="$(grep -E '^JA[[:space:]]' "$F_OUT" | tail -1)"
  [[ -n "$F_EN" && -n "$F_JA" ]] || fail "foreign retrieval の出力に EN／JA の行が無い"
  F_EN_HIT5="$(awk '{print $3}' <<<"$F_EN" | tr -d '%')"; F_EN_MRR="$(awk '{print $4}' <<<"$F_EN")"
  F_JA_HIT5="$(awk '{print $3}' <<<"$F_JA" | tr -d '%')"; F_JA_MRR="$(awk '{print $4}' <<<"$F_JA")"
  python3 -c "import sys; sys.exit(0 if float('$F_EN_HIT5')>=float('$FOREIGN_REQUIRE_EN_HIT5') and float('$F_EN_MRR')>=float('$FOREIGN_REQUIRE_EN_MRR') and float('$F_JA_HIT5')>=float('$FOREIGN_REQUIRE_JA_HIT5') and float('$F_JA_MRR')>=float('$FOREIGN_REQUIRE_JA_MRR') else 1)" \
    || fail "foreign アンカー劣化（EN hit@5 ${F_EN_HIT5}%・MRR ${F_EN_MRR}＜基準 ${FOREIGN_REQUIRE_EN_HIT5}%・${FOREIGN_REQUIRE_EN_MRR}、または JA hit@5 ${F_JA_HIT5}%・MRR ${F_JA_MRR}＜基準 ${FOREIGN_REQUIRE_JA_HIT5}%・${FOREIGN_REQUIRE_JA_MRR}）"
  rm -f "$F_OUT"
  python -m foreign.eval.attribution_gate >>"$GATE_LOG" 2>&1 || fail "foreign 帰属ゲート FAIL"
  python -m foreign.eval.layer_gate       >>"$GATE_LOG" 2>&1 || fail "foreign 層ゲート FAIL"
  python -m foreign.eval.mcp_smoke        >>"$GATE_LOG" 2>&1 || fail "foreign mcp_smoke FAIL"
  python -m foreign.eval.concurrency      >>"$GATE_LOG" 2>&1 || fail "foreign 同時実行 FAIL（同時に流すと結果が変わる）"
  python -m foreign.ops.bundle export --url "$FOREIGN_URL" >>"$GATE_LOG" 2>&1 || fail "foreign の束の書き出しに失敗"
  FOREIGN_GATES="5/5 PASS（EN hit@5 ${F_EN_HIT5}%・MRR ${F_EN_MRR}／JA hit@5 ${F_JA_HIT5}%・MRR ${F_JA_MRR}）"
  FOREIGN_POINTS="$(python3 -c "import json; print(json.load(open('foreign/data/bundle/foreign_v1/bundle.json'))['points'])")"
fi
echo "② 全ゲート PASS ✅"

say "③ 配布（qdrant-dev 停止 → upload → 再開）"
# バケット名＝環境変数 BUCKET があれば優先（tfstate を持たない運用者用＝RUNBOOK_OPS §5）。無ければ terraform output。
BUCKET_NAME="${BUCKET:-}"
if [[ -z "$BUCKET_NAME" ]]; then
  BUCKET_NAME="$(cd "$SCRIPT_DIR/../terraform" && AWS_PROFILE="$AWS_PROFILE" terraform output -raw s3_bucket 2>/dev/null)" \
    || BUCKET_NAME=""
fi
[[ -n "$BUCKET_NAME" ]] || fail "S3 バケット名を取得できない（環境変数 BUCKET を指定するか、terraform の state を用意する）"
qdrant_readable
docker stop qdrant-dev >/dev/null
UPLOAD_OK=0
BUCKET="$BUCKET_NAME" PROFILE="$AWS_PROFILE" REGION="$AWS_REGION" bash "$SCRIPT_DIR/upload_to_s3.sh" && UPLOAD_OK=1
docker start qdrant-dev >/dev/null
[[ "$UPLOAD_OK" == 1 ]] || fail "upload_to_s3.sh 失敗（マニフェストは書かない＝箱は動かない）"

say "④ リリースマニフェスト（これが箱の自動適用トリガ）"
GITV="$(git -C "$REPO_DIR" describe --tags --always 2>/dev/null || echo unknown)"   # tar＝HEAD（コードの未コミットは配る前の確認で止まる）＝VERSION と同じ刻み
SERIES_N="$(awk 'NF && $1 !~ /^#/ {n++} END {print n+0}' stats/data/registry/series.jsonl)"   # 空行と「# 生成物」の行は系列ではない＝ダッシュボード（ops_dashboard.data_scale）と同じ規則（2026-10-18・test_common が突き合わせる）
DOCS_N="$(($(wc -l < recommendations/data/catalog.csv | tr -d ' ') - 1))"
MANIFEST="$(mktemp -t polyarchy-release.XXXXXX.json)"
RETRIEVAL_CFG="$RETRIEVAL_CFG" python3 - "$MANIFEST" <<PYEOF
import json, os, sys, datetime
json.dump({
  "released_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
  "code_version": "$GITV",
  "gates": {"hit5_pct": float("$HIT5"), "mrr": float("$MRR"),
             "filter": "PASS", "multistage": "PASS", "smoke": "PASS", "concurrency": "PASS",
             "stats": "4/4 PASS", "common": "PASS", "companies": "$COMPANIES_GATES", "deliberations": "$DELIB_GATES", "intlstats": "$INTL_GATES",
             "foreign": "$FOREIGN_GATES"},
  "scale": {"stats_series": int("$SERIES_N"), "recommendations_docs": int("$DOCS_N"), "companies": int("$COMPANIES_N"),
            "deliberations_points": int("$DELIB_POINTS"), "intlstats_series": int("$INTL_SERIES_N"),
            "foreign_points": int("$FOREIGN_POINTS")},
  "measured": {"retrieval": os.environ.get("RETRIEVAL_CFG", ""), "collection": "$COLLECTION_NAME", "lock": "match",
               "qdrant_mount": "recommendations/data/qdrant（配布するフォルダの・照合済み）"},
  "released_by": "release.sh（配る前の確認とゲート全 PASS 時のみ本ファイルが書かれる）",
}, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
PYEOF
aws s3 cp "$MANIFEST" "s3://$BUCKET_NAME/release/data.json" --profile "$AWS_PROFILE" --region "$AWS_REGION" \
  --content-type "application/json; charset=utf-8"
echo "✅ リリース完了: release/data.json（${GITV}・hit@5 ${HIT5}%）＝箱が 15 分以内に自動適用 → ダッシュボードで版一致を確認"
