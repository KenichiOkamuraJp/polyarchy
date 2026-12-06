#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
# Cloudflare 入口ガード（MCP エンドポイントの IP 許可リスト ＋ レート制限）
#
#   bash cloudflare-guard.sh status              現在のルールと設定値を表示（読み取りのみ）
#   bash cloudflare-guard.sh plan  [strict|connector]   apply が書く内容を表示（読み取りのみ＝何も書かない）
#   bash cloudflare-guard.sh apply [strict|connector]   ルールを適用（既定 connector）
#   ★現行方針（2026-08-28〜）：IP 許可は廃止＝IP_ALLOWLIST の既定は off（秘密パス＋レート制限のみ適用）。
#     strict/connector のモード・許可IPの説明は IP_ALLOWLIST=on を明示した場合にだけ意味を持つ（歴史的経緯）。
#   ★prod で使うときは既定値が staging 固定な点に注意＝ZONE_NAME・MCP_HOST・SSM_PATH_PARAM・
#     AWS_PROFILE_CF・RL_HOSTS・SERVICE を必ず上書きする（例は deploy/PROD_MIGRATION.md §2.4）。
#   ★レート制限は Free プラン1本＝description は polyarchy-mcp-ratelimit 固定で全サービス共有
#     （SERVICE=stats remove ではレート制限は消えない＝消すのは mcp 側の remove か手動）。
#     apply はこの 1 本を**作り直す**＝載せるホストは RL_HOSTS（カンマ区切り）。RL_HOSTS を省いたときは
#     「既存ルールの式にあるホスト ∪ MCP_HOST」を自動で引き継ぐ（2026-09-22〜。それ以前は MCP_HOST だけに
#     置き換わり、新サービスで apply すると既存ホストがレート制限から外れる事故があった＝staging 実測）。
#     ホストを外したいときだけ RL_HOSTS を明示する。apply 後は status でレート制限の式を確認する。
#   ★WAF カスタムルールは Free プランで 5 本まで＝パスの規則は全サービスで 1 本（description は polyarchy-paths 固定・
#     2026-12-06〜・残タスク B37）。式は、ホストごとの節 `(http.host eq "<ホスト>" and not …)` を or でつないだもの＝節の中身は
#     サービスごとに 1 本だったときの式と同じ。apply はサービス単位のまま＝「既存の式の節 ∪ MCP_HOST の節」に作り直す
#     （レート制限の RL_HOSTS と同じ持ち方。ほかのホストの節は Cloudflare にある式から引き継ぐ＝ほかのサービスの SSM は読まない）。
#     サービスごとに 1 本だった旧い規則（polyarchy-<SERVICE>-secret-path）が残っていれば、最初の apply が全部を 1 本へまとめる。
#     IP_ALLOWLIST=on の規則はサービスごとに 1 本のまま（既定は作らない）。5 本を超える・式が 4096 文字を超えるときは書く前に止まる。
#   ★パスの規則は SSM の値で決まる（2026-10-10〜）：
#     秘密パス（`/mcp-<乱数>`）  … そのパスで始まるもの以外をエッジで遮断（従来どおり）。
#     値として `/mcp`           … 秘密パスなしで公開する構成＝`/mcp`（と `/mcp/`）以外をエッジで遮断（無関係なパスを箱に届かせない）。
#     値が無い・取得できない     … 規則を作らない（「`/mcp` 以外は遮断」を作ると、秘密パスで動いている箱の正規の要求が全部止まるため）。
#     どの規則も /.well-known/・/cdn-cgi/・/healthz を除外する。
#     ★秘密パスを外す・付けるときは「箱が新しいパスで待ち受けてから apply」＝先に apply すると、箱が切り替わるまで全部 403 になる。
#   bash cloudflare-guard.sh remove              本スクリプトが作ったルールだけ削除（パスの規則は MCP_HOST の節だけ外す＝
#                                                SERVICE と MCP_HOST を対象のサービスに合わせる）
#   bash cloudflare-guard.sh test                この端末から到達できるか確認
#
# ★モードの違い（重要・Anthropic 公式仕様に基づく）
#   Claude の「カスタムコネクタ」(claude.ai / Claude Desktop) は、利用者PCからではなく
#   **Anthropic のサーバ**から MCP サーバへ接続する。したがって送信元IPは組織IPではなく
#   Anthropic のレンジ(160.79.104.0/21)になる。
#     connector … 組織IP ＋ Anthropic レンジを許可（claude.ai/Desktop で使える）
#     strict    … 組織IPのみ許可（Claude Code など端末から直接叩く場合のみ疎通）
#   → 利用者がカスタムコネクタで使うなら connector が必須。ただし connector は
#     「Claude 経由なら第三者も到達しうる」ため、組織限定にはならない点を必ず共有すること。
#
# 認証：Cloudflare API トークンを CF_API_TOKEN で渡す（このスクリプトは値を保存も表示もしない）。
#   作成場所 https://dash.cloudflare.com/profile/api-tokens
#   必要権限 Zone → Zone:Read ＋ Zone → WAF:Edit（対象ゾーン＝ZONE_NAME）
#   例) export CF_API_TOKEN=xxxx   /  or  macOS Keychain（下記 CF_TOKEN_KEYCHAIN_ITEM）
# ═══════════════════════════════════════════════════════════════════════════
set -euo pipefail

# ── 設定（環境変数で上書き可）─────────────────────────────────────────────────
# 既定＝staging の現行（2026-09-02 ドメイン移行後）。prod は ZONE_NAME/MCP_HOST/SSM_PATH_PARAM/AWS_PROFILE_CF/RL_HOSTS を必ず上書き（PROD_MIGRATION §2.4）。
ZONE_NAME="${ZONE_NAME:-polyarchy.net}"
MCP_HOST="${MCP_HOST:-recommendations.polyarchy.net}"
# サービス識別子（B6 案 B：ホストごとに別プロセス）。ルールの description を "polyarchy-<SERVICE>-…" にして
# サービス単位で入れ替える＝stats 用に適用しても recommendations(mcp) のルールを消さない。
#   recommendations: 既定（SERVICE=mcp・MCP_HOST=mcp.…・SSM mcp_http_path）
#   stats : SERVICE=stats MCP_HOST=stats.… SSM_PATH_PARAM=/polyarchy/<env>/stats_http_path bash cloudflare-guard.sh apply
#   companies（完全形・実走 2026-09-22）:
#     SERVICE=companies MCP_HOST=companies.<domain> SSM_PATH_PARAM=/polyarchy/<env>/companies_http_path \
#     RL_HOSTS=recommendations.<domain>,stats.<domain>,companies.<domain> IP_ALLOWLIST=off \
#     bash cloudflare-guard.sh apply && bash cloudflare-guard.sh status   # 式に既存ホストが残っていること
#   deliberations（companies と同じ形・RL_HOSTS に既存の全ホストを並べる）:
#     SERVICE=deliberations MCP_HOST=deliberations.<domain> SSM_PATH_PARAM=/polyarchy/<env>/deliberations_http_path \
#     RL_HOSTS=recommendations.<domain>,stats.<domain>,companies.<domain>,deliberations.<domain> IP_ALLOWLIST=off \
#     bash cloudflare-guard.sh apply && bash cloudflare-guard.sh status
#   intlstats（同じ形・RL_HOSTS に既存の全ホストを並べる）:
#     SERVICE=intlstats MCP_HOST=intlstats.<domain> SSM_PATH_PARAM=/polyarchy/<env>/intlstats_http_path \
#     RL_HOSTS=recommendations.<domain>,stats.<domain>,companies.<domain>,deliberations.<domain>,intlstats.<domain> IP_ALLOWLIST=off \
#     bash cloudflare-guard.sh apply && bash cloudflare-guard.sh status
#   foreign（同じ形・RL_HOSTS に既存の全ホストを並べる）:
#     SERVICE=foreign MCP_HOST=foreign.<domain> SSM_PATH_PARAM=/polyarchy/<env>/foreign_http_path \
#     RL_HOSTS=recommendations.<domain>,stats.<domain>,companies.<domain>,deliberations.<domain>,intlstats.<domain>,foreign.<domain> IP_ALLOWLIST=off \
#     bash cloudflare-guard.sh apply && bash cloudflare-guard.sh status
SERVICE="${SERVICE:-mcp}"
# レート制限ルールは Free プランで1本のため単一ルールに全ホストを載せる（RL_HOSTS＝カンマ区切り）。
# 空＝apply 時に「既存ルールの式にあるホスト ∪ MCP_HOST」を引き継ぐ（rl_hosts_effective）。
RL_HOSTS="${RL_HOSTS:-}"
ORG_IPS="${ORG_IPS:-}"                               # 導入団体の固定 IP（IP_ALLOWLIST=on のときだけ使う・既定は空）
ANTHROPIC_IPS="${ANTHROPIC_IPS:-160.79.104.0/21}"    # Anthropic outbound（MCP ツール呼び出し元）
EXTRA_IPS="${EXTRA_IPS:-}"                           # 任意：自分の作業IP等を足す場合
RATE_PER_MIN="${RATE_PER_MIN:-1200}"                 # 目安 600〜1200/分（anti-flood）
CF_TOKEN_KEYCHAIN_ITEM="${CF_TOKEN_KEYCHAIN_ITEM:-cloudflare-api-token}"   # WAF:Edit を持つ旧トークン（cf-lib.sh 参照）

TAG="polyarchy-${SERVICE}"  # ルール識別子（LOG_TAG とは別）                            # 本スクリプト管理ルールの目印（description 接頭辞・サービス単位）
# 秘密パスの取得元（SSM・単一の真実）。AWS_PROFILE/REGION は環境変数で切替（prod は別プロファイル）。
SSM_PATH_PARAM="${SSM_PATH_PARAM:-/polyarchy/staging/mcp_http_path}"
AWS_PROFILE_CF="${AWS_PROFILE_CF:-polyarchy-staging}"
AWS_REGION_CF="${AWS_REGION_CF:-ap-northeast-1}"

# 共通（log/warn/die・トークン取得・cf）は cf-lib.sh（guard は WAF:Edit のある旧トークンが既定）。
LOG_TAG=cf
# shellcheck disable=SC1091
source "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/cf-lib.sh"
get_token() { cf_get_token; }
API="$CF_API"

# 秘密パスを SSM から取得（無ければ空＝既定 /mcp 扱い）。MCP_PATH env で上書き可。
load_mcp_path() {
  if [[ -n "${MCP_PATH:-}" ]]; then return; fi
  MCP_PATH="$(aws ssm get-parameter --with-decryption --name "$SSM_PATH_PARAM" \
      --profile "$AWS_PROFILE_CF" --region "$AWS_REGION_CF" \
      --query 'Parameter.Value' --output text 2>/dev/null || true)"
  # 末尾を必ず成功で終える（`[[ ]] && ...` が偽だと戻り値1になり set -e で静かに落ちるため）。
  [[ "$MCP_PATH" == "None" ]] && MCP_PATH="" || true
  return 0
}

# 「正しいパス以外を遮断」の式を stdout に（MCP_HOST・MCP_PATH から。規則を作らないときは何も出さない）。
# ★除外 3 つ（2026-08-28 実測で追加）：
#   /.well-known/ … OAuth ディスカバリ（AS metadata/PRM）。WAF は Access より先に評価されるため、
#     ここを塞ぐと Claude のコネクタ登録（Anthropic サーバからの取得）が失敗する（Managed OAuth の前提）。
#   /cdn-cgi/    … Cloudflare 内部＝Access のログイン/コールバック（ブラウザが app ホスト経由で
#     認証 Cookie を張る）。塞ぐと OTP ログインが「Sorry, you have been blocked」で死ぬ（実測）。
#   /healthz     … 外形監視用（運用設計 §1.1。WAF から除外＝認証不要で 200が、
#     Bypass ポリシーを足す将来に備えて WAF では通す）。
path_rule_expr() {
  local keep match
  [[ -n "${MCP_PATH:-}" ]] || return 0
  if [[ "$MCP_PATH" == "/mcp" ]]; then
    # 秘密パスなしで公開する構成＝完全一致（前方一致にすると /mcpx・旧い秘密パス /mcp-… が箱まで届く）。/mcp/ は箱が /mcp へ転送する。
    match="http.request.uri.path in {\"/mcp\" \"/mcp/\"}"
  else
    match="starts_with(http.request.uri.path, \"${MCP_PATH}\")"
  fi
  keep="not starts_with(http.request.uri.path, \"/.well-known/\") and not starts_with(http.request.uri.path, \"/cdn-cgi/\") and not http.request.uri.path eq \"/healthz\""
  printf '(http.host eq "%s" and not %s and %s)' "$MCP_HOST" "$match" "$keep"
}

# パスの規則は全サービスで 1 本（B37・2026-12-06）＝Free プランのカスタムルールは 5 本まで。
PATH_RULE_DESC="polyarchy-paths"
CUSTOM_RULES_MAX_FREE=5      # Free プランのカスタムルールの上限
RULE_EXPR_MAX_CHARS=4096     # 1 本の式の長さの上限

# 現行のカスタムルールと、対象ホストの新しい節から、新しいカスタムルールを stdout に（純粋な計算＝通信しない・test_common が固定）。
#   $1=現行のルール(JSON array)  $2=対象ホスト  $3=そのホストの新しい節（path_rule_expr の出力。空＝そのホストの節を外す）
#   - パスの規則＝まとめた 1 本（polyarchy-paths）と、サービスごとに 1 本だった旧い規則（polyarchy-<SERVICE>-secret-path）。
#     その式を節に分け、対象ホストの節を入れ替え（無ければ末尾に足す）、全部を 1 本にして末尾に置く。ほかの規則は触らない。
#   - 節の形（`(http.host eq "<ホスト>" and …)`）で読めない式があれば失敗する（黙って落とすと、そのホストの防御が消える）。
path_rules_merged() {
  jq -n --argjson now "$1" --arg host "$2" --arg clause "$3" --arg desc "$PATH_RULE_DESC" '
    def clauses: gsub("\\) or \\(http\\.host eq \""; ")\n(http.host eq \"") | split("\n");
    def host_of: (capture("^\\(http\\.host eq \"(?<h>[^\"]+)\" and .*\\)$") | .h) // null;
    def is_path_rule: (.description // "") as $d | ($d == $desc or ($d | test("^polyarchy-.+-secret-path$")));
    [ $now[] | select(is_path_rule) | .expression | clauses[] ] as $old
    | [ $old[] | select(host_of == null) ] as $bad
    | if ($bad | length) > 0 then error("節として読めない式: " + ($bad | join(" / "))) else . end
    | if $clause != "" and ($clause | host_of) != $host then error("新しい節のホストが対象と違う: " + $clause) else . end
    | (reduce $old[] as $c ([]; ($c | host_of) as $h | if any(.[]; host_of == $h) then . else . + [$c] end)) as $uniq
    | (if $clause == "" then [ $uniq[] | select(host_of != $host) ]
       elif any($uniq[]; host_of == $host) then [ $uniq[] | if host_of == $host then $clause else . end ]
       else $uniq + [$clause] end) as $new
    | [ $now[] | select(is_path_rule | not) ]
      + (if ($new | length) > 0
         then [{action: "block", expression: ($new | join(" or ")), description: $desc, enabled: true}] else [] end)'
}

# 書く前の確認＝上限を超える内容を Cloudflare に送らない（超えたときの API の動きに頼らない）。
check_custom_rules() { # $1=rules(JSON array)
  local n len
  n="$(printf '%s' "$1" | jq 'length')"
  len="$(printf '%s' "$1" | jq '[.[] | .expression | length] | max // 0')"
  [[ "$len" -le "$RULE_EXPR_MAX_CHARS" ]] \
    || die "式が長すぎる（${len} 文字・上限 ${RULE_EXPR_MAX_CHARS}）＝書いていない。ホストの数が多い＝規則を分ける手当てが要る"
  [[ "${ZONE_PLAN:-free}" != "free" || "$n" -le "$CUSTOM_RULES_MAX_FREE" ]] \
    || die "カスタムルールが ${n} 本になる（Free プランは ${CUSTOM_RULES_MAX_FREE} 本まで）＝書いていない。status で規則を確かめる"
  return 0
}

# ルールの一覧を読みやすく（ホストごとの節を 1 行ずつ）。status と plan が使う。
show_rules() { # stdin=rules(JSON array)
  jq -r '.[] | "  [\(.action)] \(.description // "(no desc)")"
      + (if .ratelimit then "  \(.ratelimit.requests_per_period)req/\(.ratelimit.period)s" else "" end)
      + ((.expression | gsub("\\) or \\(http\\.host eq \""; ")\n(http.host eq \"") | split("\n")) as $c
         | (if ($c | length) > 1 then "  （節 \($c | length) つ・or でつなぐ）" else "" end)
           + "\n" + ($c | map("      " + .) | join("\n")))' 2>/dev/null || echo "  （なし）"
}

cf_ok() { # stdin=response → success なら 0。失敗時はエラーを表示。
  local resp; resp="$(cat)"
  if [[ "$(printf '%s' "$resp" | jq -r '.success' 2>/dev/null)" == "true" ]]; then
    printf '%s' "$resp"; return 0
  fi
  printf '%s' "$resp" | jq -r '.errors[]? | "  API error \(.code): \(.message)"' >&2 2>/dev/null || printf '%s\n' "$resp" >&2
  return 1
}

# ── ゾーン情報 ───────────────────────────────────────────────────────────────
# ZONE_ID を環境変数で渡せば Zone:Read 権限が無くても動く（WAF:Edit だけで完結）。
# ゾーンIDは Cloudflare ダッシュボードで対象ドメインを開いた右下「Zone ID」からコピーできる。
zone_info() {
  if [[ -n "${ZONE_ID:-}" ]]; then
    ZONE_PLAN="${ZONE_PLAN:-free}"   # 取得できない場合は free 相当（10秒窓＝全プランで有効）で安全側に
    log "ZONE_ID を環境変数から使用（ゾーン照会をスキップ）"
    return
  fi
  local r; r="$(cf GET "/zones?name=${ZONE_NAME}" | cf_ok)" \
    || die "ゾーン照会に失敗。トークンに Zone:Read が無い場合は ZONE_ID=... を指定して再実行してください。"
  ZONE_ID="$(printf '%s' "$r" | jq -r '.result[0].id // empty')"
  ZONE_PLAN="$(printf '%s' "$r" | jq -r '.result[0].plan.legacy_id // .result[0].plan.name // "unknown"')"
  [[ -n "$ZONE_ID" ]] || die "ゾーン ${ZONE_NAME} が見つからない（トークンのゾーン範囲を確認）"
}

# 無料プランはレート制限が「10秒窓・10秒ブロック・1ルール」に制限されるため窓を合わせる。
rate_params() {
  if [[ "$ZONE_PLAN" == "free" ]]; then
    RL_PERIOD=10; RL_REQS=$(( RATE_PER_MIN / 6 )); RL_TIMEOUT=10
  else
    RL_PERIOD=60; RL_REQS="$RATE_PER_MIN";        RL_TIMEOUT=60
  fi
}

allow_list() { # 許可IPを Cloudflare 式の集合表記に（スペース区切り）
  # ORG_IPS を空にして運用することも可能（コネクタ経由なら組織IPは使われないため）。
  # 前後の空白を落として `ip.src in { ... }` が常に妥当な式になるようにする。
  local ips="$ORG_IPS"
  [[ "$MODE" == "connector" ]] && ips="$ips $ANTHROPIC_IPS"
  [[ -n "$EXTRA_IPS" ]] && ips="$ips $EXTRA_IPS"
  ips="$(echo "$ips" | tr ',' ' ' | tr -s ' ' | sed 's/^ *//; s/ *$//')"
  [[ -n "$ips" ]] || die "許可IPが空。ORG_IPS か ANTHROPIC_IPS のいずれかは必要。"
  printf '%s' "$ips"
}

# ── 現在の phase entrypoint ルールを取得（無ければ空配列）─────────────────────
rl_hosts_effective() { # $1=現行の http_ratelimit ルール(JSON array) → 載せるホスト（カンマ区切り・重複なし）
  # RL_HOSTS 明示＝そのまま。未指定＝既存の polyarchy-mcp-ratelimit の式から (http.host eq "…") を拾い、MCP_HOST と和集合。
  if [[ -n "$RL_HOSTS" ]]; then printf '%s' "$RL_HOSTS"; return; fi
  { printf '%s' "$1" | jq -r '.[] | select(.description=="polyarchy-mcp-ratelimit") | .expression' 2>/dev/null \
      | grep -o 'http\.host eq "[^"]*"' | sed 's/.*"\(.*\)"/\1/'; printf '%s\n' "$MCP_HOST"; } \
    | sed '/^$/d' | awk '!seen[$0]++' | paste -sd',' -
}

get_rules() { # $1=phase
  local r
  r="$(cf GET "/zones/${ZONE_ID}/rulesets/phases/$1/entrypoint" 2>/dev/null)" || true
  if [[ "$(printf '%s' "$r" | jq -r '.success' 2>/dev/null)" == "true" ]]; then
    printf '%s' "$r" | jq '.result.rules // []'
  else
    printf '[]'   # 未作成のフェーズ＝ルール無し
  fi
}

put_rules() { # $1=phase  $2=rules(JSON array)
  if [[ "${DRY_RUN:-}" == "1" ]]; then   # plan＝書く内容を見せるだけ
    echo "── plan：$1 に書く内容（書いていない）──"
    printf '%s' "$2" | show_rules
    return 0
  fi
  local body; body="$(jq -n --argjson rules "$2" '{rules:$rules}')"
  cf PUT "/zones/${ZONE_ID}/rulesets/phases/$1/entrypoint" "$body" | cf_ok >/dev/null \
    || die "$1 の更新に失敗"
}

# ── サブコマンド ─────────────────────────────────────────────────────────────
cmd_status() {
  zone_info; rate_params
  log "zone=${ZONE_NAME} (${ZONE_ID}) plan=${ZONE_PLAN}"
  log "対象ホスト=${MCP_HOST}"
  echo "── WAF カスタムルール（http_request_firewall_custom）──"
  get_rules http_request_firewall_custom | show_rules
  echo "── レート制限（http_ratelimit）──"
  get_rules http_ratelimit | show_rules
  echo "── この端末のグローバルIP ──"
  echo "  $(curl -sS -m 10 https://api.ipify.org 2>/dev/null || echo '取得失敗')"
}

cmd_apply() {
  MODE="${1:-connector}"
  [[ "$MODE" == "strict" || "$MODE" == "connector" ]] || die "モードは strict か connector"
  zone_info; rate_params; load_mcp_path
  # 許可IP・モードの説明は IP_ALLOWLIST=on のときだけ出す（off＝既定では IP の規則を作らない＝出すと作られたと読める・2026-10-10）。
  local ips=""
  if [[ "${IP_ALLOWLIST:-off}" == "off" ]]; then
    log "zone=${ZONE_NAME} plan=${ZONE_PLAN}"
  else
    ips="$(allow_list)"
    log "zone=${ZONE_NAME} plan=${ZONE_PLAN} mode=${MODE}"
    log "許可IP: ${ips}"
    if [[ "$MODE" == "connector" ]]; then
      warn "connector モード＝Anthropic レンジを許可。claude.ai/Desktop のコネクタで疎通する一方、"
      warn "  「Claude 経由なら第三者も到達しうる」点は導入団体へ必ず共有すること（組織限定にはならない）。"
    else
      warn "strict モード＝組織IPのみ。claude.ai/Desktop のカスタムコネクタは**繋がらない**"
      warn "  （Anthropic 経由のため）。Claude Code 等の直接接続のみ疎通する。"
    fi
  fi
  log "レート制限: ${RL_REQS} req / ${RL_PERIOD}s（≒ ${RATE_PER_MIN}/分）"

  # ① WAF カスタムルール（許可IP以外を block ／ 秘密パス以外を block）
  # ★IP_ALLOWLIST=off で IP 許可ルールを作らない（既存の同名ルールも除去される）。
  #   経緯：OAuth のディスカバリ取得や Access ログインは Anthropic の公表レンジ外から来るため、
  #   IP 方式は OAuth 化したサービスと両立しない（2026-08-28 stats で実測・mcp は 2026-08-27 に同結論）。
  local expr_ip rules_now rules_new add_rules
  if [[ "${IP_ALLOWLIST:-off}" == "off" ]]; then   # ★既定 off（IP 方式は 2026-08-27/28 廃止・on は明示時のみ）
    warn "IP_ALLOWLIST=off＝IP 許可ルールは作らない（防御は OAuth/秘密パス/レート制限）"
    add_rules='[]'
  else
    expr_ip="(http.host eq \"${MCP_HOST}\" and not ip.src in {${ips}})"
    add_rules="$(jq -n --arg expr "$expr_ip" --arg tag "$TAG" \
        '[{action:"block", expression:$expr, description:($tag + "-ip-allowlist"), enabled:true}]')"
  fi

  # パスの規則（SSM 由来）＝エッジで「正しいパス以外」を遮断＝origin に届かせない。式と除外 3 つは path_rule_expr。
  local expr_path path_rule="なし"
  expr_path="$(path_rule_expr)"
  if [[ -n "$expr_path" ]]; then
    if [[ "$MCP_PATH" == "/mcp" ]]; then
      path_rule="/mcp 以外を遮断"
      log "パス: /mcp（秘密パスなしで公開する構成）＝エッジで /mcp 以外を遮断。入口の防御はログインとレート制限"
    else
      path_rule="秘密パス以外を遮断"
      log "秘密パス: 設定あり（エッジで正しいパス以外を遮断・値は表示しない）"
    fi
  else
    warn "パスの値が無い（SSM に未設定か取得に失敗）＝${MCP_HOST} のパスの節を作らない（既存の節は外れる）。"
    warn "  秘密パスを使うなら SSM に設定して再適用。秘密パスなしで公開するなら SSM に値として /mcp を入れて再適用。"
  fi

  # IP 許可はサービス単位の 1 本を入れ替え、パスの規則は全サービスで 1 本にまとめる（path_rules_merged・B37）。
  rules_now="$(get_rules http_request_firewall_custom)"
  rules_new="$(jq -n --argjson now "$rules_now" --argjson add "$add_rules" --arg tag "$TAG" '
      ($now | map(select((.description // "") != ($tag + "-ip-allowlist")))) + $add')"
  rules_new="$(path_rules_merged "$rules_new" "$MCP_HOST" "$expr_path")" \
    || die "パスの規則をまとめられない（既存の規則に節として読めない式がある）＝書いていない。status で確かめる"
  check_custom_rules "$rules_new"
  put_rules http_request_firewall_custom "$rules_new"
  if [[ "${DRY_RUN:-}" == "1" ]]; then :; elif [[ "${IP_ALLOWLIST:-off}" == "off" ]]; then log "✅ WAF カスタムルールを適用（パスの規則＝${path_rule}・IP 許可は作らない）"; else log "✅ IP 許可リストを適用（パスの規則＝${path_rule}）"; fi

  # ② レート制限（anti-flood）＝1 本を作り直す。RL_HOSTS 未指定なら既存ルールのホストを引き継ぐ（置き換え事故の防止）
  local expr_rl rl_now rl_new hosts
  rl_now="$(get_rules http_ratelimit)"
  hosts="$(rl_hosts_effective "$rl_now")"
  log "レート制限の対象ホスト: ${hosts}"
  expr_rl="$(printf '%s' "$hosts" | tr ',' '\n' | sed '/^$/d;s/.*/(http.host eq "&")/' | paste -sd'|' - | sed 's/|/ or /g')"
  rl_new="$(jq -n --argjson now "$rl_now" --arg expr "$expr_rl" --arg tag "$TAG" \
              --argjson period "$RL_PERIOD" --argjson reqs "$RL_REQS" --argjson mt "$RL_TIMEOUT" '
      ($now | map(select((.description // "") | startswith("polyarchy-") | not)))
      + [{action:"block", expression:$expr, description:"polyarchy-mcp-ratelimit", enabled:true,
          ratelimit:{characteristics:["ip.src","cf.colo.id"], period:$period,
                     requests_per_period:$reqs, mitigation_timeout:$mt}}]')"
  put_rules http_ratelimit "$rl_new"
  if [[ "${DRY_RUN:-}" == "1" ]]; then
    echo ""
    log "plan＝何も書いていない。この内容でよければ、同じ環境変数で apply（運営者がターミナルで）"
    return 0
  fi
  log "✅ レート制限を適用"
  echo ""
  log "反映は即時。確認 → bash ${BASH_SOURCE[0]##*/} status（パスの規則の節とレート制限のホスト）→ test"
}

cmd_remove() {
  zone_info
  local now new
  # カスタムルール＝このサービスの IP 許可の 1 本と、まとめた 1 本の中の MCP_HOST の節だけを外す（ほかのホストの節は残す）。
  now="$(get_rules http_request_firewall_custom)"
  new="$(jq -n --argjson now "$now" --arg tag "$TAG" '$now | map(select((.description // "") != ($tag + "-ip-allowlist")))')"
  new="$(path_rules_merged "$new" "$MCP_HOST" "")" \
    || die "パスの規則をまとめられない（既存の規則に節として読めない式がある）＝書いていない。status で確かめる"
  check_custom_rules "$new"
  put_rules http_request_firewall_custom "$new"
  log "✅ http_request_firewall_custom から ${MCP_HOST} のパスの節と ${TAG}-ip-allowlist を削除"
  now="$(get_rules http_ratelimit)"
  new="$(jq -n --argjson now "$now" --arg tag "$TAG" '$now | map(select((.description // "") | startswith($tag) | not))')"
  put_rules http_ratelimit "$new"
  log "✅ http_ratelimit から ${TAG}-* ルールを削除"
  warn "MCP エンドポイントは再び無制限（authless）に戻った。"
}

probe() { # $1=path → HTTP コード
  curl -sS -m 25 -o /dev/null -w '%{http_code}' -X POST "https://${MCP_HOST}$1" \
    -H 'content-type: application/json' -H 'accept: application/json, text/event-stream' \
    -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' 2>/dev/null || echo ERR
}

cmd_test() {
  load_mcp_path
  local ip c_old c_secret c_other
  ip="$(curl -sS -m 10 https://api.ipify.org 2>/dev/null || echo '不明')"
  log "この端末のグローバルIP: ${ip}"
  if [[ "$MCP_PATH" == "/mcp" ]]; then
    # 秘密パスなしで公開する構成＝/mcp は箱まで届いて認証が 401 を返す・それ以外はエッジが 403 で止める
    c_old="$(probe /mcp)"
    c_other="$(probe /mcp-guard-probe)"
    log "/mcp                    → HTTP ${c_old}   （401 が正＝箱まで届き、ログインを求められる）"
    log "/mcp 以外（/mcp-guard-probe） → HTTP ${c_other}   （403 が正＝エッジで遮断）"
    echo ""
    if [[ "$c_old" == "401" && "$c_other" == "403" ]]; then log "✅ /mcp だけが箱に届いている"
    elif [[ "$c_old" == "403" ]]; then warn "⚠ /mcp がエッジで遮断されている＝古い秘密パスの規則が残っている（apply し直す）"
    elif [[ "$c_other" != "403" ]]; then warn "⚠ /mcp 以外が箱まで届いている＝パスの規則が未適用（apply 直後なら伝播に数十秒）"
    else log "（/mcp=${c_old}：箱が応答していない可能性）"; fi
    log "※ 利用者側ネットワークからの疎通確認は別途必要（この端末からは検証できない）。"
    return 0
  fi
  c_old="$(probe /mcp)"
  log "旧パス /mcp             → HTTP ${c_old}   （403/404 が正・誰でも試せる入口が塞がったか）"
  if [[ -n "$MCP_PATH" ]]; then
    c_secret="$(probe "$MCP_PATH")"
    log "秘密パス（値は非表示）   → HTTP ${c_secret}   （この端末が許可外なら 403 が正）"
  fi
  echo ""
  case "$c_old" in
    403) log "✅ エッジで遮断されている（IP許可リスト／秘密パスが有効）" ;;
    200) warn "⚠ 旧パスに到達できている＝ルール未適用かこのIPが許可対象" ;;
    *)   log "（${c_old}：origin まで届いていない可能性）" ;;
  esac
  log "※ 利用者側ネットワークからの疎通確認は別途必要（この端末からは検証できない）。"
}

# ★上書き漏れの混在で止める（fail-closed・2026-10-09）＝既定値は staging 固定。prod のホスト・ゾーンに staging の
#   秘密パス（SSM_PATH_PARAM）を組み合わせると「staging の秘密パス以外は遮断」のルールが prod に作られ、prod の
#   正規の要求がエッジで全部止まる。片方だけ上書き漏れなら取得に失敗して秘密パスのルール無しで進む（fail-open）。
#   判定の前提＝staging の SSM パス・プロファイル名に "staging" が入る（既定値の命名）。prod の名前に "staging" を入れない。
guard_consistency() {
  local stg=0 v
  for v in "$SSM_PATH_PARAM" "$AWS_PROFILE_CF"; do [[ "$v" == *staging* ]] && stg=$((stg+1)); done
  [[ "$stg" == 1 ]] && die "SSM_PATH_PARAM（${SSM_PATH_PARAM}）と AWS_PROFILE_CF（${AWS_PROFILE_CF}）の環境が食い違う＝片方の上書き漏れ"
  [[ "$ZONE_NAME" != "polyarchy.net" && "$stg" == 2 ]] \
    && die "ZONE_NAME=${ZONE_NAME} だが SSM_PATH_PARAM・AWS_PROFILE_CF が staging の既定のまま＝prod では全部上書きする（PROD_MIGRATION §2.4）"
  [[ "$MCP_HOST" == *".$ZONE_NAME" ]] || die "MCP_HOST=${MCP_HOST} が ZONE_NAME=${ZONE_NAME} の下に無い"
  [[ "$SSM_PATH_PARAM" == */"${SERVICE}"_http_path ]] || die "SSM_PATH_PARAM=${SSM_PATH_PARAM} が SERVICE=${SERVICE} の秘密パス（…/${SERVICE}_http_path）でない"
  return 0
}

# source されたときは関数の定義だけ（test_common が path_rule_expr を呼ぶ）。
[[ "${BASH_SOURCE[0]}" == "$0" ]] || return 0
case "${1:-}" in
  status) cmd_status ;;
  plan)   guard_consistency; DRY_RUN=1 cmd_apply "${2:-connector}" ;;
  apply)  guard_consistency; cmd_apply "${2:-connector}" ;;
  remove) cmd_remove ;;
  test)   cmd_test ;;
  *) die "使い方: cloudflare-guard.sh {status|plan [strict|connector]|apply [strict|connector]|remove|test}" ;;
esac
