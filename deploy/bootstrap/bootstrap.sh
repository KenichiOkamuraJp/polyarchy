#!/usr/bin/env bash
# ═══════════════════════════════════════════════════════════════════════════
# Polyarchy RAG ブートストラップ（Ubuntu 22.04 / x86）。
# user_data から呼ばれるが、SSM で入って手動で再走行しても良い（冪等に作ってある）。
# 手順（ロードマップ§2.2）：
#   ①OS準備 → ②Miniconda → ③env polyarchy(py3.12)+依存はロック（--require-hashes）＋本体 -e . --no-deps → ④fugashi辞書検証
#   → ⑤HFモデル事前DL(EBS固定) → ⑥S3からデータ取得 → ⑦cloudflared導入+config
#   → ⑧MCP 秘密パス＋認証（SSM→env・公開なのに認証なしは FAIL）→ ⑨web 秘密（staging のみ）→ ⑩systemd 設置（mcp/(web)/(stats)/(companies)/(deliberations)/(intlstats)/(foreign)/fuelsync/logprune を enable。cloudflared はカットオーバー時に手動 start）
# 秘密は .env で運ばず SSM Parameter Store から取る（仕様§3.3/§4.1）。ログは日本語。
# ═══════════════════════════════════════════════════════════════════════════
set -euo pipefail
exec > >(tee -a /var/log/polyarchy-bootstrap.log) 2>&1
echo "════════ [bootstrap] 開始 $(date -Is) ════════"

# ── 設定の読み込み（Terraform user_data が書いた確定値）───────────────────────
DEPLOY_ENV=/etc/polyarchy/deploy.env
if [[ ! -f "$DEPLOY_ENV" ]]; then
  echo "[bootstrap] $DEPLOY_ENV が無い。単独実行なら先に作成すること（terraform/user_data.sh.tftpl 参照）" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$DEPLOY_ENV"

: "${AWS_REGION:?}" "${S3_BUCKET:?}" "${PROJECT:?}" "${ENVIRONMENT:?}"
: "${APP_DIR:?}" "${INSTALL_DIR:?}" "${HF_HOME:?}" "${COLLECTION_NAME:?}"
# REPO_DIR＝tar 展開先のリポジトリ root（deploy/ はここ）。旧 deploy.env（APP_DIR のみ）との互換で既定を補う。
REPO_DIR="${REPO_DIR:-$INSTALL_DIR/polyarchy}"
: "${DATA_S3_PREFIX:?}"
# 参照用 Web UI（chat_app）は 2026-09-02 に廃止・2026-10-09 にコードを削除＝未設定は false。true は止める
# （unit の ExecStart の chat_app.py が無い＝起動失敗のループになる）。下の web の分岐は旧構成の再現用に残す。
ENABLE_WEB_APP="${ENABLE_WEB_APP:-false}"
if [[ "$ENABLE_WEB_APP" == "true" ]]; then
  echo "[bootstrap] ✗ ENABLE_WEB_APP=true だが Web UI（recommendations/serving/chat_app.py）のコードは削除済み＝deploy.env を false に" >&2
  exit 1
fi
# stats（統計参照DB・別プロセス :8766）は opt-in。deploy.env に ENABLE_STATS_APP=true で設置（B6 案 B・C2 以降）。
ENABLE_STATS_APP="${ENABLE_STATS_APP:-false}"
# companies（企業情報DB・別プロセス :8767）も opt-in。deploy.env に ENABLE_COMPANIES_APP=true で設置（モデル不要・ランタイム秘密なし）。
ENABLE_COMPANIES_APP="${ENABLE_COMPANIES_APP:-false}"
# deliberations（審議会議事録DB・別プロセス :8768＋専用 Qdrant :6340）も opt-in。deploy.env に ENABLE_DELIBERATIONS_APP=true で設置
# （モデルは recommendations と同じ ruri＋リランカー＝事前DL 済み・ランタイム秘密なし・docs/審議会議事録DB_開発計画.md §8.3）。
ENABLE_DELIBERATIONS_APP="${ENABLE_DELIBERATIONS_APP:-false}"
# intlstats（海外統計DB・別プロセス :8769）も opt-in。deploy.env に ENABLE_INTLSTATS_APP=true で設置（モデル不要・ランタイム秘密なし）。
ENABLE_INTLSTATS_APP="${ENABLE_INTLSTATS_APP:-false}"
# foreign（海外政策文書DB・別プロセス :8770＋専用 Qdrant :6350）も opt-in。deploy.env に ENABLE_FOREIGN_APP=true で設置
# （埋め込みは多言語の重み＝⑤ の事前 DL が置く・リランカーは recommendations と同じ・ランタイム秘密なし・docs/海外政策文書DB_開発計画.md）。
ENABLE_FOREIGN_APP="${ENABLE_FOREIGN_APP:-false}"

SVC_USER=polyarchy
CONDA_DIR=/opt/miniconda
CONDA_ENV=polyarchy
PY_VER=3.12
ENV_PY="$CONDA_DIR/envs/$CONDA_ENV/bin/python"
ENV_PIP="$CONDA_DIR/envs/$CONDA_ENV/bin/pip"
SSM_PREFIX="/$PROJECT/$ENVIRONMENT"

ssm_get() { # $1=パラメータ名(相対) → 値を stdout（無ければ空・失敗させない）
  aws ssm get-parameter --region "$AWS_REGION" --with-decryption \
    --name "$SSM_PREFIX/$1" --query 'Parameter.Value' --output text 2>/dev/null || true
}

# ── ① OS 準備 ────────────────────────────────────────────────────────────────
echo "[bootstrap] ① OS パッケージ"
export DEBIAN_FRONTEND=noninteractive
apt-get update -y
# build-essential＝fugashi 等のCビルド保険／git・curl・bzip2＝取得系。
apt-get install -y build-essential git curl wget bzip2 ca-certificates jq rsync   # rsync＝apply の退避/切り戻し

# サービス用ユーザ（ログインシェル無し・home は INSTALL_DIR）。
if ! id -u "$SVC_USER" >/dev/null 2>&1; then
  useradd --system --create-home --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SVC_USER"
fi
mkdir -p "$INSTALL_DIR" "$HF_HOME" /etc/polyarchy
# コードは root（user_data）が展開済み。以後の書込み先を含め所有をサービスユーザへ。
chown -R "$SVC_USER:$SVC_USER" "$INSTALL_DIR"

# ── ② Miniconda（システム共通・/opt/miniconda）─────────────────────────────
if [[ ! -x "$CONDA_DIR/bin/conda" ]]; then
  echo "[bootstrap] ② Miniconda 導入"
  curl -fsSL https://repo.anaconda.com/miniconda/Miniconda3-latest-Linux-x86_64.sh -o /tmp/miniconda.sh
  bash /tmp/miniconda.sh -b -p "$CONDA_DIR"
  chown -R "$SVC_USER:$SVC_USER" "$CONDA_DIR"
fi

# ── ③ env polyarchy（py3.12）＋依存 ─────────────────────────────────────────
if [[ ! -x "$ENV_PY" ]]; then
  echo "[bootstrap] ③ conda env $CONDA_ENV(py$PY_VER) 作成"
  # 近年の conda は defaults チャンネルの Terms of Service 明示同意が必須で、非対話だと
  # CondaToSNonInteractiveError で create が落ちる。①ToS を受諾（古い conda に tos サブコマンドが
  # 無ければ || true で無視）②create は conda-forge 固定で defaults を回避＝二重の保険。
  sudo -u "$SVC_USER" "$CONDA_DIR/bin/conda" tos accept --override-channels \
    --channel https://repo.anaconda.com/pkgs/main || true
  sudo -u "$SVC_USER" "$CONDA_DIR/bin/conda" tos accept --override-channels \
    --channel https://repo.anaconda.com/pkgs/r || true
  sudo -u "$SVC_USER" "$CONDA_DIR/bin/conda" create -y -n "$CONDA_ENV" \
    -c conda-forge --override-channels "python=$PY_VER"
fi

# 依存は pyproject の 3 層（共通／recommendations／stats）。箱は recommendations が主役なので既定 extras は recommendations(+stats)。
# stats だけの箱なら PIP_EXTRAS=stats（torch を引かない＝bootstrap が大幅に軽い）。
# ★2026-09-04（B17 (1)・運用設計 §2.6）：依存は**ロックファイル（sha256 付き）からのみ**入れる＝
#   deploy/requirements/lock-<extras>.txt（pip-compile --generate-hashes・箱と同じ Linux x86_64／py3.12 で生成。
#   再生成の手順＝RUNBOOK §7）。--require-hashes＝ロックに無い版・ハッシュ不一致の配布物は入らない（汚染パッケージの混入を塞ぐ）。
#   torch は CPU 版（+cpu・download.pytorch.org）をロックが指す＝以前の「torch を先に別 index で入れる」段は不要になった。
#   本体は -e . を --no-deps（依存解決はロックが唯一の真実）・--no-build-isolation（ビルド時依存 setuptools/wheel もロックに含めて固定）。
PIP_EXTRAS="${PIP_EXTRAS:-recommendations,stats}"
LOCK_FILE="$REPO_DIR/deploy/requirements/lock-${PIP_EXTRAS//,/-}.txt"
if [[ ! -f "$LOCK_FILE" ]]; then
  echo "[bootstrap] ✗ ロックファイルが無い: ${LOCK_FILE}（PIP_EXTRAS=${PIP_EXTRAS} に対応するロックを RUNBOOK §7 の手順で生成して tar に含めること）" >&2
  exit 1
fi
echo "[bootstrap] ③ 依存インストール（extras=${PIP_EXTRAS}・ロック $(basename "$LOCK_FILE")・--require-hashes）"
sudo -u "$SVC_USER" env HF_HOME="$HF_HOME" "$ENV_PIP" install --no-input --require-hashes -r "$LOCK_FILE"
sudo -u "$SVC_USER" env HF_HOME="$HF_HOME" "$ENV_PIP" install --no-input --no-deps --no-build-isolation -e "$REPO_DIR"
# ロックに無いものを外す（B46 (b)・2026-10-19）＝pip install -r はロックから外れたものを消さない＝前の版のロックの依存（生成 AI の
# API のクライアントなど）が箱に残る。外すのは env にあってロックに無いもの（pip と本体は残す・check_lock.py --not-in-lock）。
# 切り戻しは旧版のロックで入れ直す（apply の pip_resolve）＝外したものも戻る。
# 空の行は数えない（外すものが 0 件の配布で空の行を 1 件と数え `pip uninstall ''` で止まった・2026-10-20＝test_common が 0 件も動かす）。
NOT_IN_LOCK=()
while IFS= read -r pkg; do
  [[ -n "$pkg" ]] && NOT_IN_LOCK+=("$pkg")
done < <(sudo -u "$SVC_USER" "$ENV_PY" "$REPO_DIR/deploy/scripts/check_lock.py" --not-in-lock "$LOCK_FILE")
if (( ${#NOT_IN_LOCK[@]} )); then
  echo "[bootstrap] ③ ロックに無いものを外す（${#NOT_IN_LOCK[@]} 件）: ${NOT_IN_LOCK[*]}"
  sudo -u "$SVC_USER" "$ENV_PIP" uninstall --no-input -y "${NOT_IN_LOCK[@]}"
fi

# ── ④ fugashi 辞書の検証（Mac の暗黙依存に注意・ロードマップ§6）───────────────
if [[ ",$PIP_EXTRAS," == *",recommendations,"* ]]; then
echo "[bootstrap] ④ fugashi(unidic-lite) 動作確認"
sudo -u "$SVC_USER" env HF_HOME="$HF_HOME" "$ENV_PY" - <<'PY'
import fugashi
tagger = fugashi.Tagger()  # unidic-lite が無いとここで失敗する
print("[bootstrap] fugashi OK:", [w.surface for w in tagger("日本語形態素の動作確認")])
PY
fi

# ── ⑤ HFモデルの重みを S3 から配置（EBS 固定・箱を HF Hub に接続させない＝B17 (3)・2026-10-10）──────────
# 重みは release.sh の上り（upload_to_s3.sh）が手元の HF キャッシュ＝ゲートが測った重みを S3 `data/models/` に置く。
# ここでは S3 → $HF_HOME/s3_models/ に同期し、prefetch_models.py が SHA256SUMS で照合して HF キャッシュの
# snapshots/<commit>/ に hardlink で置く（合わなければ止まる）。サービスと箱上 smoke は HF_HUB_OFFLINE=1 で読む。
# S3 にまだ無い commit（上りの前の環境）だけは HF から取る（★の行が出る）。
if [[ ",$PIP_EXTRAS," == *",recommendations,"* ]]; then
echo "[bootstrap] ⑤ HFモデルの重みを S3 から配置 s3://$S3_BUCKET/$DATA_S3_PREFIX/models/ → $HF_HOME"
mkdir -p "$HF_HOME/s3_models"
aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/models/" "$HF_HOME/s3_models/" --region "$AWS_REGION" --exact-timestamps --only-show-errors
chown -R "$SVC_USER:$SVC_USER" "$HF_HOME"
sudo -u "$SVC_USER" env HF_HOME="$HF_HOME" "$ENV_PY" \
  "$REPO_DIR/deploy/bootstrap/prefetch_models.py" --staged "$HF_HOME/s3_models"
fi

# ── ⑥ データを S3 から取得（Qdrant/BM25 語彙/eval/catalog 等。捕捉ログ query_log と cache は箱で生まれるもの＝戻さない）──
echo "[bootstrap] ⑥ S3 からデータ同期 s3://$S3_BUCKET/$DATA_S3_PREFIX/"
mkdir -p "$APP_DIR/data"
# ★sync は root で実行する。sudo -u polyarchy だと data/ が root 所有のときサブディレクトリを
#   作れず Permission denied になる（root は任意のパスを作成可・IMDS の instance role 資格は
#   どのユーザからでも使える）。取得後に所有権をまとめて polyarchy へ渡す。
# --delete は付けない（箱側で溜まった捕捉ログ＝燃料を消さない）。
# cache/ は箱で作る（新着チェックの結果 等）＝S3 に古い写しが残っていても箱の最新を上書きしない（2026-10-02）。
# query_log/ も箱で作る（S3 の data/query_log/ は fuelsync の保護コピー＝最長 1 時間前）＝戻すと自動適用のたびに
#   箱の原本の追記分が消える（cache/ と同じ機構・2026-10-09）。箱で生まれるものの除外は test_common が全同期で検査する。
# deliberations/ は審議会DB の束（S3 `data/deliberations/`）＝フラグに関係なく除外する（政策主張DB の data/ に紛れ込ませない）。
# foreign/ も同じ（海外政策文書DB の束＝S3 `data/foreign/`）。
# models/ は HF モデルの重み＝⑤ が $HF_HOME へ置く（同じく除外）。
aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/" "$APP_DIR/data/" --region "$AWS_REGION" --exact-timestamps --exclude "stats/*" --exclude "companies/*" --exclude "deliberations/*" --exclude "intlstats/*" --exclude "foreign/*" --exclude "models/*" --exclude "cache/*" --exclude "query_log/*"
# .streamlit/config.toml は code tar に同梱済（fileWatcherType=none・§32.3）。
chown -R "$SVC_USER:$SVC_USER" "$APP_DIR/data"
# stats（統計参照DB）のデータ＝S3 `data/stats/` → `stats/data/`（共通契約 §4）。tar は */data を除外するので
# registry（git 追跡）も S3 経由で届ける。query_log は箱で生成（--delete なし・上の recommendations と同じ思想）。
if [[ "$ENABLE_STATS_APP" == "true" ]]; then
  echo "[bootstrap] ⑥ stats データ同期 s3://$S3_BUCKET/$DATA_S3_PREFIX/stats/ → $REPO_DIR/stats/data/"
  mkdir -p "$REPO_DIR/stats/data"
  aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/stats/" "$REPO_DIR/stats/data/" --region "$AWS_REGION" --exact-timestamps --exclude "query_log/*" --exclude "cache/*"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/stats/data"
fi
# companies（企業情報DB）のデータ＝S3 `data/companies/` → `companies/data/`（値の置き場 store/ と評価問 eval/）。
# 原本の zip（cache/）は S3 の別 prefix に置き、箱には運ばない。EDINET の API キーも箱には運ばない（取込は作業用 PC）。
if [[ "$ENABLE_COMPANIES_APP" == "true" ]]; then
  echo "[bootstrap] ⑥ companies データ同期 s3://$S3_BUCKET/$DATA_S3_PREFIX/companies/ → $REPO_DIR/companies/data/"
  mkdir -p "$REPO_DIR/companies/data"
  aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/companies/" "$REPO_DIR/companies/data/" --region "$AWS_REGION" --exact-timestamps --exclude "query_log/*" --exclude "cache/*"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/companies/data"
fi
# intlstats（海外統計DB）のデータ＝S3 `data/intlstats/` → `intlstats/data/`（登録簿 registry/・値 values/・評価問 eval/）。
# tar は */data を除外するので registry・eval（git 追跡）も S3 経由で届ける。query_log は箱で生成（--delete なし）。
if [[ "$ENABLE_INTLSTATS_APP" == "true" ]]; then
  echo "[bootstrap] ⑥ intlstats データ同期 s3://$S3_BUCKET/$DATA_S3_PREFIX/intlstats/ → $REPO_DIR/intlstats/data/"
  mkdir -p "$REPO_DIR/intlstats/data"
  aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/intlstats/" "$REPO_DIR/intlstats/data/" --region "$AWS_REGION" --exact-timestamps --exclude "query_log/*" --exclude "cache/*"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/intlstats/data"
fi
# ★ S3→箱の sync は --exact-timestamps を付ける：既定の sync は大きさが同じファイルを取り直さない＝中身が変わっても
#   大きさが同じなら古いまま残る（2026-10-07：審議会DB の束の bundle.json が 614 バイトのまま＝6,121→9,402 点の束が
#   「変わっていない」と判定され、10-04 以降の 4 回の配布で復元されなかった）。箱のファイルは S3 から写したもの＝時刻が
#   S3 と一致するので、付けても全部を取り直すことにはならない。
# deliberations（審議会議事録DB）のデータ＝S3 `data/deliberations/bundle/` → `deliberations/data/bundle/`（Qdrant のスナップショット＋
# 語彙・目録・解析結果＝deliberations.ops.bundle）。Qdrant への復元は ⑩ で専用 Qdrant を上げた後（束が変わったときだけ）。
if [[ "$ENABLE_DELIBERATIONS_APP" == "true" ]]; then
  echo "[bootstrap] ⑥ deliberations データ同期 s3://$S3_BUCKET/$DATA_S3_PREFIX/deliberations/bundle/ → $REPO_DIR/deliberations/data/bundle/"
  mkdir -p "$REPO_DIR/deliberations/data/bundle"
  aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/deliberations/bundle/" "$REPO_DIR/deliberations/data/bundle/" --region "$AWS_REGION" --delete --exact-timestamps --exclude ".restored_*"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/deliberations/data"
fi
# foreign（海外政策文書DB）のデータ＝S3 `data/foreign/bundle/` → `foreign/data/bundle/`（Qdrant のスナップショット＋語彙＝
# foreign.ops.bundle）。Qdrant への復元は ⑩ で専用 Qdrant を上げた後（束が変わったときだけ）。
if [[ "$ENABLE_FOREIGN_APP" == "true" ]]; then
  echo "[bootstrap] ⑥ foreign データ同期 s3://$S3_BUCKET/$DATA_S3_PREFIX/foreign/bundle/ → $REPO_DIR/foreign/data/bundle/"
  mkdir -p "$REPO_DIR/foreign/data/bundle"
  aws s3 sync "s3://$S3_BUCKET/$DATA_S3_PREFIX/foreign/bundle/" "$REPO_DIR/foreign/data/bundle/" --region "$AWS_REGION" --delete --exact-timestamps --exclude ".restored_*"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/foreign/data"
fi
# 捕捉ログ（燃料）は箱で生まれる＝上の同期では戻さない。ただし**新しい箱**（手元に queries.jsonl が無い）だけは S3 の保護コピー
# から 1 回だけ戻す＝戻さないと最初の fuelsync が S3 の現行版を新しい箱の小さいファイルで上書きし、旧版は非現行 1 日で消える
# （燃料が途切れる・2026-10-09）。戻した記録も logprune が ts で 30 日を超えた分を削る。サービスの一覧は fuelsync.sh と同じ（test_common）。
restore_fuel() { # $1=手元の query_log ディレクトリ $2=S3 の data/ の後ろ（fuelsync.sh の sync_one の第 3 引数）
  # 有効にしていないサービスには何も作らない＝ふつうは data/ が無いことで見分けるが、intlstats は登録簿（git 追跡）が data/ にある
  # ＝無効な箱にも data/ が在る。ここで作ると、fuelsync が空のフォルダを同期して「ok」と書く（「absent＝サービスが無い」にならない）。
  case "$2" in intlstats/*) [[ "$ENABLE_INTLSTATS_APP" == "true" ]] || return 0 ;; esac
  [[ -d "$(dirname "$1")" && ! -f "$1/queries.jsonl" ]] || return 0
  mkdir -p "$1"
  if aws s3 cp "s3://$S3_BUCKET/$DATA_S3_PREFIX/$2/queries.jsonl" "$1/queries.jsonl" --region "$AWS_REGION" --only-show-errors 2>/dev/null; then
    echo "[bootstrap] ⑥ 新しい箱＝捕捉ログを S3 の保護コピーから戻した（$2）"
  fi
  chown -R "$SVC_USER:$SVC_USER" "$1"
}
restore_fuel "$APP_DIR/data/query_log" query_log
restore_fuel "$REPO_DIR/stats/data/query_log" stats/query_log
restore_fuel "$REPO_DIR/companies/data/query_log" companies/query_log
restore_fuel "$REPO_DIR/deliberations/data/query_log" deliberations/query_log
restore_fuel "$REPO_DIR/intlstats/data/query_log" intlstats/query_log
restore_fuel "$REPO_DIR/foreign/data/query_log" foreign/query_log

# ── ⑥b Qdrant 導入（VECTOR_BACKEND=qdrant のときだけ・v7 本線）──
# サーバは systemd 常駐（qdrant.service・⑩で設置）。docker は箱に入れない（依存を増やさない）。
# ★版はローカル qdrant-dev と同じに固定＝ストレージ形式の互換を保証（data/qdrant は
#   S3 経由の「ディレクトリ丸ごと配布」なので、読む側の版が新しすぎ/古すぎると起動しない）。
VECTOR_BACKEND="${VECTOR_BACKEND:-qdrant}"   # qdrant のみ有効（Chroma 経路は 2026-08-28 に全廃。user_data が常に明示する）
QDRANT_VERSION=1.19.0
QDRANT_SHA256=9ec667456443463eee390e43cd36988af6b730c6db807b4e39f57c303d0264a3
if [[ "$VECTOR_BACKEND" == "qdrant" ]]; then
  if ! { command -v qdrant >/dev/null 2>&1 && qdrant --version 2>/dev/null | grep -qF "$QDRANT_VERSION"; }; then
    echo "[bootstrap] ⑥b Qdrant v${QDRANT_VERSION} 導入（GitHub リリース・sha256 検証）"
    # ★musl（静的リンク）ビルドを使う：linux-gnu ビルドは GLIBC 2.38 要求で Ubuntu 22.04（glibc 2.35）では起動しない（2026-08-28 実測）。
    curl -fsSL -o /tmp/qdrant.tar.gz \
      "https://github.com/qdrant/qdrant/releases/download/v${QDRANT_VERSION}/qdrant-x86_64-unknown-linux-musl.tar.gz"
    echo "${QDRANT_SHA256}  /tmp/qdrant.tar.gz" | sha256sum -c -
    tar -xzf /tmp/qdrant.tar.gz -C /tmp qdrant
    install -m 755 /tmp/qdrant /usr/local/bin/qdrant
    rm -f /tmp/qdrant.tar.gz /tmp/qdrant
  fi
  # データが未配布なら早めに警告（qdrant は空ストレージでも起動するが検索は該当コレクション無しで失敗する）。
  if [[ ! -d "$APP_DIR/data/qdrant/collections" ]]; then
    echo "[bootstrap] ⚠ $APP_DIR/data/qdrant/collections が無い＝S3 data/qdrant/ 未配布？（upload_to_s3.sh を確認）" >&2
  fi
fi

# ── ⑦ cloudflared 導入＋config（資格情報は SSM から・DNS は UUID 向きで不変）────
echo "[bootstrap] ⑦ cloudflared"
if ! command -v cloudflared >/dev/null 2>&1; then
  mkdir -p /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo "deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared jammy main" \
    > /etc/apt/sources.list.d/cloudflared.list
  apt-get update -y
  apt-get install -y cloudflared
fi

mkdir -p /etc/cloudflared
TUNNEL_ID="$(ssm_get cloudflared_tunnel_id)"
TUNNEL_CRED="$(ssm_get cloudflared_credentials)"  # tunnel の <UUID>.json の中身（SecureString）
if [[ -n "$TUNNEL_ID" && -n "$TUNNEL_CRED" ]]; then
  printf '%s' "$TUNNEL_CRED" > "/etc/cloudflared/$TUNNEL_ID.json"  # echo だと -e 等の解釈事故を避ける
  chmod 600 "/etc/cloudflared/$TUNNEL_ID.json"
  # ingress：enable_web_app に応じて Web(8502) を出すか出さないか（prod は MCP のみ）。
  {
    echo "tunnel: $TUNNEL_ID"
    echo "credentials-file: /etc/cloudflared/$TUNNEL_ID.json"
    echo "ingress:"
    echo "  - hostname: $TUNNEL_HOST_MCP"
    echo "    service: http://localhost:8765"
    if [[ "$ENABLE_WEB_APP" == "true" && -n "${TUNNEL_HOST_WEB:-}" ]]; then
      echo "  - hostname: $TUNNEL_HOST_WEB"
      echo "    service: http://localhost:8502"
    fi
    if [[ "$ENABLE_STATS_APP" == "true" && -n "${TUNNEL_HOST_STATS:-}" ]]; then
      echo "  - hostname: $TUNNEL_HOST_STATS"
      echo "    service: http://localhost:8766"
    fi
    if [[ "$ENABLE_COMPANIES_APP" == "true" && -n "${TUNNEL_HOST_COMPANIES:-}" ]]; then
      echo "  - hostname: $TUNNEL_HOST_COMPANIES"
      echo "    service: http://localhost:8767"
    fi
    if [[ "$ENABLE_DELIBERATIONS_APP" == "true" && -n "${TUNNEL_HOST_DELIBERATIONS:-}" ]]; then
      echo "  - hostname: $TUNNEL_HOST_DELIBERATIONS"
      echo "    service: http://localhost:8768"
    fi
    if [[ "$ENABLE_INTLSTATS_APP" == "true" && -n "${TUNNEL_HOST_INTLSTATS:-}" ]]; then
      echo "  - hostname: $TUNNEL_HOST_INTLSTATS"
      echo "    service: http://localhost:8769"
    fi
    if [[ "$ENABLE_FOREIGN_APP" == "true" && -n "${TUNNEL_HOST_FOREIGN:-}" ]]; then
      echo "  - hostname: $TUNNEL_HOST_FOREIGN"
      echo "    service: http://localhost:8770"
    fi
    echo "  - service: http_status:404"
  } > /etc/cloudflared/config.yml
  echo "[bootstrap] cloudflared config を生成（tunnel=${TUNNEL_ID}）"
  # ★本スクリプトは config を書くだけで cloudflared を再起動しない（起動時にしか config を読まない）。再走行で ingress が
  #   変わった場合の再読込は自動適用（apply_data_update.sh の reload_ingress＝変わったときだけ restart）が行う。
  #   手で再走行したときは `systemctl restart cloudflared` を自分で（RUNBOOK §5「サービスを足す」）。
else
  echo "[bootstrap] ⚠ SSM に cloudflared_tunnel_id/credentials 未登録。config は後で（README §2/§7）。" >&2
fi

# ── ⑧ MCP の秘密パス（両環境）＝SSM → EnvironmentFile ─────────────────────────
# 公開URLに埋める「合言葉」。Claude のカスタムコネクタは Anthropic 経由で来るため送信元IPで
# 組織を絞れない（deploy/PROD_MIGRATION.md §2.4 の★）。その補完として推測不可能なパスを使う。
MCP_PATH="$(ssm_get mcp_http_path)"
# ── 認証の配線（この節の 2 関数だけ。サービスごとの呼び出しは write_service_env の 1 行）──────────
# 案 B（現行）：SSM auth_issuer＋auth_aud_<svc> → そのサービスの env に MCP_AUTH_ISSUER/AUD/RESOURCE_URL
#   （origin 側の装着は polyarchy_common.access.install_auth の 1 か所。resource URL は公開ホスト＋秘密パス）。
# 案 A（不採用・資産温存）：SSM access_team_domain＋access_aud_<svc> → MCP_ACCESS_TEAM_DOMAIN/AUD。
# ★利用者はログイン必須（ルート CLAUDE.md §3）：トンネルがあり公開ホストがあるサービスに認証が無ければ FAIL
#   （自動適用では bootstrap の失敗＝その配布の切り戻し）。トンネルを張らない構成（公開しない）には掛からない。
ACCESS_TEAM="$(ssm_get access_team_domain)"
AUTH_ISSUER_SSM="$(ssm_get auth_issuer)"
auth_env_lines() { # $1=サービス名（ログ用） $2=秘密パス $3=Access AUD $4=IdP AUD $5=公開ホスト → env の行を stdout・公開なのに認証なしは exit 1
  local svc="$1" p="$2" aud="$3" idp_aud="$4" pub_host="$5" on=""
  if [[ -n "$aud" && -n "$ACCESS_TEAM" ]]; then
    printf 'MCP_ACCESS_TEAM_DOMAIN=%s\nMCP_ACCESS_AUD=%s\n' "$ACCESS_TEAM" "$aud"
    echo "[bootstrap] $svc: Access JWT 検証を有効化（team=${ACCESS_TEAM}）" >&2; on=1
  fi
  if [[ -n "$idp_aud" && -n "$AUTH_ISSUER_SSM" && -n "$pub_host" ]]; then
    printf 'MCP_AUTH_ISSUER=%s\nMCP_AUTH_AUD=%s\nMCP_AUTH_RESOURCE_URL=https://%s%s\n' \
      "$AUTH_ISSUER_SSM" "$idp_aud" "$pub_host" "${p:-/mcp}"
    echo "[bootstrap] $svc: IdP Bearer 検証を有効化（issuer=${AUTH_ISSUER_SSM}・案 B）" >&2; on=1
  fi
  if [[ -z "$on" && -n "${TUNNEL_ID:-}" && -n "${TUNNEL_CRED:-}" && -n "$pub_host" ]]; then  # ⑦ で ingress を書いた条件と同じ
    echo "[bootstrap] ✗ $svc は公開ホスト ${pub_host} に出るのに認証が無い（SSM auth_issuer／auth_aud_${svc} を確認）＝起動しない" >&2
    return 1
  fi
}
relay_port() { # $1=サービス名 → 中継の口のポート（公開の口＋100・unit の --port と対＝test_common が突き合わせる）
  case "$1" in mcp) echo 8865;; stats) echo 8866;; companies) echo 8867;; deliberations) echo 8868;; intlstats) echo 8869;; foreign) echo 8870;; esac
}
write_service_env() { # $1=サービス名 $2=env ファイル $3=秘密パス $4=Access AUD $5=IdP AUD $6=公開ホスト → 内容があれば 600 で書く・無ければ削除
  local svc="$1" f="$2" p="$3" auth challenge offload privacy relay limit
  auth="$(auth_env_lines "$svc" "$p" "$4" "${5:-}" "${6:-}")" || exit 1
  # 掲載先によるドメインの確認（任意）＝SSM openai_apps_challenge_<svc> があれば、そのサービスが確認用の文字列を返す
  #   （polyarchy_common.httplog.domain_challenge_middleware。無ければ行を書かない＝そのパスは 404 のまま）。
  challenge="$(ssm_get "openai_apps_challenge_${svc}")"
  # ツールの実行をイベントループの上に戻す（任意・運営者の箱の一時の事情＝SSM tool_offload_<svc>＝0 のときだけ・2026-10-15）。
  #   unit に書かない＝リポジトリを複製した箱には運ばない（既定＝別のスレッド・docs/性能と同時実行_開発計画.md 段 1）。
  offload=""
  if [[ "$(ssm_get "tool_offload_${svc}")" == "0" ]]; then
    offload=1
    echo "[bootstrap] $svc: ツールの実行をイベントループの上に戻す（SSM tool_offload_${svc}=0）" >&2
  fi
  # サーバの説明が案内するプライバシーページ（任意・SSM privacy_url・2026-10-15）＝無ければ上流のページ。複製した導入団体の箱は
  #   自分のページを入れる（deploy/PROD_MIGRATION.md §6）。https で始まり空白の無い値だけ（env の行を壊さない）。
  privacy="$(ssm_get privacy_url)"
  if [[ -n "$privacy" && ! "$privacy" =~ ^https://[^[:space:]]+$ ]]; then
    echo "[bootstrap] ⚠ SSM privacy_url の形が想定外（https:// で始まり空白なし）＝使わない" >&2
    privacy=""
  fi
  # 中継の口（任意・既定は閉・SSM relay_allow_cidrs・2026-10-16・B44 第 2 便）＝同じネットワークの中の中継のクライアント（bot）だけが
  #   使う、ログインの無い口（ルート CLAUDE.md §3 の唯一の例外・polyarchy_common/relay.py）。値の正は env ファイルの RELAY_SOURCE_CIDRS
  #   （deploy.sh secrets が SSM へ・空にしたら off）。プライベートの範囲かはサーバが確かめる＝ここでは env の行を壊さない形だけ見る。
  relay="$(ssm_get relay_allow_cidrs)"
  if [[ "$relay" == "off" ]]; then
    relay=""
  elif [[ -n "$relay" && ! "$relay" =~ ^[0-9./,]+$ ]]; then
    echo "[bootstrap] ⚠ SSM relay_allow_cidrs の形が想定外（CIDR のカンマ区切り）＝中継の口は開かない" >&2
    relay=""
  elif [[ -n "$relay" ]]; then
    echo "[bootstrap] $svc: 中継の口を開く（:$(relay_port "$svc")・許可の範囲 ${relay}）" >&2
  fi
  # 利用者ごとの上限（任意・既定は上限なし・SSM user_calls_per_hour＝1 人が直近 1 時間に呼べるツールの数・サービスごと・2026-10-16・
  #   B44 第 2 便）。正の整数だけ書く（0・数でない値は書かない＝上限なし）。値の決め方は RUNBOOK §1「利用者ごとの上限」。
  limit="$(ssm_get user_calls_per_hour)"
  if [[ -n "$limit" && ! "$limit" =~ ^[1-9][0-9]*$ ]]; then
    [[ "$limit" != "0" ]] && echo "[bootstrap] ⚠ SSM user_calls_per_hour の形が想定外（正の整数）＝上限なし" >&2
    limit=""
  fi
  if [[ -z "$p" && -z "$auth" && -z "$challenge" && -z "$offload" && -z "$privacy" && -z "$relay" && -z "$limit" ]]; then rm -f "$f"; return 0; fi
  umask 077
  : > "$f"
  [[ -n "$p" ]] && printf 'MCP_HTTP_PATH=%s\n' "$p" >> "$f"
  [[ -n "$auth" ]] && printf '%s\n' "$auth" >> "$f"
  [[ -n "$challenge" ]] && printf 'MCP_OPENAI_APPS_CHALLENGE=%s\n' "$challenge" >> "$f"
  [[ -n "$offload" ]] && printf 'MCP_TOOL_OFFLOAD=0\n' >> "$f"
  [[ -n "$privacy" ]] && printf 'MCP_PRIVACY_URL=%s\n' "$privacy" >> "$f"
  [[ -n "$relay" ]] && printf 'MCP_RELAY_PORT=%s\nMCP_RELAY_ALLOW_CIDRS=%s\n' "$(relay_port "$svc")" "$relay" >> "$f"
  [[ -n "$limit" ]] && printf 'MCP_USER_CALLS_PER_HOUR=%s\n' "$limit" >> "$f"
  chown "$SVC_USER:$SVC_USER" "$f"; chmod 600 "$f"; umask 022
}
write_service_env mcp /etc/polyarchy/mcp.env "$MCP_PATH" "$(ssm_get access_aud_mcp)" "$(ssm_get auth_aud_mcp)" "${TUNNEL_HOST_MCP:-}"
if [[ -n "$MCP_PATH" ]]; then
  echo "[bootstrap] MCP 秘密パスを SSM から設定（値はログに出さない）"
else
  echo "[bootstrap] ⚠ SSM に mcp_http_path 未登録＝既定パス /mcp で起動（推測可能）" >&2
fi

# ── ⑨ 秘密（staging web のみ Anthropic）＝SSM → EnvironmentFile ─────────────────
# prod は enable_web_app=false＝この経路を通らず「ランタイム秘密ゼロ」（仕様§2.3）。
if [[ "$ENABLE_WEB_APP" == "true" ]]; then
  ANTHROPIC_KEY="$(ssm_get anthropic_api_key)"
  if [[ -n "$ANTHROPIC_KEY" ]]; then
    umask 077
    printf 'ANTHROPIC_API_KEY=%s\n' "$ANTHROPIC_KEY" > /etc/polyarchy/web.env
    chown "$SVC_USER:$SVC_USER" /etc/polyarchy/web.env
    chmod 600 /etc/polyarchy/web.env
    echo "[bootstrap] web.env を SSM から生成（600・${SVC_USER}）"
  else
    echo "[bootstrap] ⚠ enable_web_app=true だが SSM anthropic_api_key 未登録＝web は生成不可" >&2
  fi
fi

# ── ⑩ systemd ユニット設置 ──────────────────────────────────────────────────
echo "[bootstrap] ⑩ systemd ユニット設置"
UNIT_SRC="$REPO_DIR/deploy/systemd"
install -m 644 "$UNIT_SRC/polyarchy-mcp.service" /etc/systemd/system/polyarchy-mcp.service
install -m 644 "$UNIT_SRC/polyarchy-fuelsync.service" /etc/systemd/system/polyarchy-fuelsync.service
install -m 644 "$UNIT_SRC/polyarchy-fuelsync.timer" /etc/systemd/system/polyarchy-fuelsync.timer
install -m 755 "$REPO_DIR/deploy/bootstrap/fuelsync.sh" /usr/local/bin/polyarchy-fuelsync  # unit の ExecStart（2026-10-01）
# 捕捉ログの保持期間（既定30日）を守る削除ジョブ（プライバシーポリシーの約束）。
install -m 644 "$UNIT_SRC/polyarchy-logprune.service" /etc/systemd/system/polyarchy-logprune.service
install -m 755 "$REPO_DIR/deploy/bootstrap/logprune.sh" /usr/local/bin/polyarchy-logprune  # unit の ExecStart（2026-10-12）
# 定期実行のユニットの失敗を知らせる口（各ユニットの OnFailure の相手・2026-10-12）
install -m 644 "$UNIT_SRC/polyarchy-unit-failed@.service" "/etc/systemd/system/polyarchy-unit-failed@.service"
install -m 755 "$REPO_DIR/deploy/bootstrap/unit_failed.sh" /usr/local/bin/polyarchy-unit-failed
install -m 644 "$UNIT_SRC/polyarchy-logprune.timer" /etc/systemd/system/polyarchy-logprune.timer
install -m 644 "$UNIT_SRC/cloudflared.service" /etc/systemd/system/cloudflared.service
# 政策主張DB と Qdrant の書ける先（unit の ReadWritePaths＝B46 (a)）を先に作る。ProtectSystem=strict の下では親が読むだけ＝
# サービスが自分で作れない・無いと unit が起動しない（ほかのサービスの分は各 ENABLE_* の節で作る）。
mkdir -p "$APP_DIR/data/query_log"; chown "$SVC_USER:$SVC_USER" "$APP_DIR/data/query_log"
if [[ "$VECTOR_BACKEND" == "qdrant" ]]; then
  mkdir -p "$APP_DIR/data/qdrant" "$APP_DIR/data/qdrant_snapshots"
  chown "$SVC_USER:$SVC_USER" "$APP_DIR/data/qdrant" "$APP_DIR/data/qdrant_snapshots"
  install -m 644 "$UNIT_SRC/qdrant.service" /etc/systemd/system/qdrant.service
else
  rm -f /etc/systemd/system/qdrant.service  # chroma の箱には置かない
fi
if [[ "$ENABLE_WEB_APP" == "true" ]]; then
  install -m 644 "$UNIT_SRC/polyarchy-web.service" /etc/systemd/system/polyarchy-web.service
else
  rm -f /etc/systemd/system/polyarchy-web.service  # prod は web ユニットを置かない
fi
if [[ "$ENABLE_STATS_APP" == "true" ]]; then
  # stats の秘密パス（SSM stats_http_path・無ければ既定 /mcp）＋認証（⑧の write_service_env）。mcp.env とは別ファイル。
  write_service_env stats /etc/polyarchy/stats.env "$(ssm_get stats_http_path)" "$(ssm_get access_aud_stats)" "$(ssm_get auth_aud_stats)" "${TUNNEL_HOST_STATS:-}"
  # e-Stat appId（SSM estat_app_id・SecureString）→ /etc/polyarchy/estat.env（更新チェックの freshness が読む。値はログに出さない）。
  # 環境ごとに取得する（導入団体 prod は導入団体が取得した appId）。無ければファイルを消す＝e-Stat 系は検知対象外。
  ESTAT_ID="$(ssm_get estat_app_id)"
  if [[ -n "$ESTAT_ID" ]]; then
    umask 077; printf 'ESTAT_APP_ID=%s\n' "$ESTAT_ID" > /etc/polyarchy/estat.env
    chown "$SVC_USER:$SVC_USER" /etc/polyarchy/estat.env; chmod 600 /etc/polyarchy/estat.env; umask 022
    echo "[bootstrap] stats: e-Stat appId を SSM から設定（estat.env）"
  else
    rm -f /etc/polyarchy/estat.env
    echo "[bootstrap] ⚠ SSM に estat_app_id 未登録＝更新チェックの e-Stat 系は検知しない" >&2
  fi
  mkdir -p "$REPO_DIR/stats/data/query_log" "$REPO_DIR/stats/data/cache"; chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/stats/data"
  install -m 644 "$UNIT_SRC/polyarchy-stats.service" /etc/systemd/system/polyarchy-stats.service
else
  rm -f /etc/systemd/system/polyarchy-stats.service
fi
# 取得の UA に載せる発行体向けの連絡先（任意・SSM crawler_contact・2026-10-30）→ /etc/polyarchy/crawler.env（更新チェックの
# 政策主張DB の新着チェックが読む）。コードに連絡先を書かない＝環境ごとに運営者が登録する。メールアドレスか URL の形だけを書く
# （更新チェックが source する＝記号を通さない）。無ければファイルを消す＝連絡先なしの UA。
CONTACT="$(ssm_get crawler_contact)"
if [[ "$CONTACT" =~ ^[A-Za-z0-9._%+@:/-]+$ ]]; then
  printf 'CRAWLER_CONTACT=%s\n' "$CONTACT" > /etc/polyarchy/crawler.env; chmod 644 /etc/polyarchy/crawler.env
  echo "[bootstrap] 取得の UA の連絡先を SSM から設定（crawler.env）"
else
  rm -f /etc/polyarchy/crawler.env
  if [[ -z "$CONTACT" ]]; then echo "[bootstrap] ⚠ SSM に crawler_contact 未登録＝取得の UA に連絡先が載らない" >&2
  else echo "[bootstrap] ⚠ SSM crawler_contact の形が想定外（メールアドレスか URL・空白なし）＝使わない" >&2; fi
fi
if [[ "$ENABLE_COMPANIES_APP" == "true" ]]; then
  # companies の秘密パス（SSM companies_http_path・無ければ既定 /mcp）＋認証（SSM auth_aud_companies＝案 B のスイッチ）。
  write_service_env companies /etc/polyarchy/companies.env "$(ssm_get companies_http_path)" "$(ssm_get access_aud_companies)" "$(ssm_get auth_aud_companies)" "${TUNNEL_HOST_COMPANIES:-}"
  mkdir -p "$REPO_DIR/companies/data/query_log"; chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/companies/data"
  install -m 644 "$UNIT_SRC/polyarchy-companies.service" /etc/systemd/system/polyarchy-companies.service
else
  rm -f /etc/systemd/system/polyarchy-companies.service
fi
if [[ "$ENABLE_INTLSTATS_APP" == "true" ]]; then
  # intlstats の秘密パス（SSM intlstats_http_path・無ければ既定 /mcp）＋認証（SSM auth_aud_intlstats）。
  write_service_env intlstats /etc/polyarchy/intlstats.env "$(ssm_get intlstats_http_path)" "$(ssm_get access_aud_intlstats)" "$(ssm_get auth_aud_intlstats)" "${TUNNEL_HOST_INTLSTATS:-}"
  mkdir -p "$REPO_DIR/intlstats/data/query_log"; chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/intlstats/data"
  install -m 644 "$UNIT_SRC/polyarchy-intlstats.service" /etc/systemd/system/polyarchy-intlstats.service
elif [[ -f /etc/systemd/system/polyarchy-intlstats.service ]]; then
  # 無効にした箱では止めてから撤去する（プロセスを残さない）。設置したことの無い箱では何もしない。
  systemctl disable --now polyarchy-intlstats.service 2>/dev/null || true
  rm -f /etc/systemd/system/polyarchy-intlstats.service
fi
if [[ "$ENABLE_DELIBERATIONS_APP" == "true" ]]; then
  # deliberations の秘密パス（SSM deliberations_http_path・無ければ既定 /mcp）＋認証（SSM auth_aud_deliberations＝案 B のスイッチ）。
  write_service_env deliberations /etc/polyarchy/deliberations.env "$(ssm_get deliberations_http_path)" "$(ssm_get access_aud_deliberations)" "$(ssm_get auth_aud_deliberations)" "${TUNNEL_HOST_DELIBERATIONS:-}"
  mkdir -p "$REPO_DIR/deliberations/data/query_log" "$REPO_DIR/deliberations/data/qdrant" "$REPO_DIR/deliberations/data/qdrant_snapshots"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/deliberations/data"
  install -m 644 "$UNIT_SRC/qdrant-deliberations.service" /etc/systemd/system/qdrant-deliberations.service
  install -m 644 "$UNIT_SRC/polyarchy-deliberations.service" /etc/systemd/system/polyarchy-deliberations.service
else
  # 無効にした箱では止めてから撤去する（プロセスを残さない）。設置したことの無い箱では何もしない。
  for u in polyarchy-deliberations qdrant-deliberations; do
    if [[ -f "/etc/systemd/system/$u.service" ]]; then
      systemctl disable --now "$u.service" 2>/dev/null || true
      rm -f "/etc/systemd/system/$u.service"
    fi
  done
fi
if [[ "$ENABLE_FOREIGN_APP" == "true" ]]; then
  # foreign の秘密パス（SSM foreign_http_path・無ければ既定 /mcp）＋認証（SSM auth_aud_foreign＝案 B のスイッチ）。
  write_service_env foreign /etc/polyarchy/foreign.env "$(ssm_get foreign_http_path)" "$(ssm_get access_aud_foreign)" "$(ssm_get auth_aud_foreign)" "${TUNNEL_HOST_FOREIGN:-}"
  mkdir -p "$REPO_DIR/foreign/data/query_log" "$REPO_DIR/foreign/data/qdrant" "$REPO_DIR/foreign/data/qdrant_snapshots"
  chown -R "$SVC_USER:$SVC_USER" "$REPO_DIR/foreign/data"
  install -m 644 "$UNIT_SRC/qdrant-foreign.service" /etc/systemd/system/qdrant-foreign.service
  install -m 644 "$UNIT_SRC/polyarchy-foreign.service" /etc/systemd/system/polyarchy-foreign.service
else
  # 無効にした箱では止めてから撤去する（プロセスを残さない）。設置したことの無い箱では何もしない。
  for u in polyarchy-foreign qdrant-foreign; do
    if [[ -f "/etc/systemd/system/$u.service" ]]; then
      systemctl disable --now "$u.service" 2>/dev/null || true
      rm -f "/etc/systemd/system/$u.service"
    fi
  done
fi
# ユニットは固定パス＋EnvironmentFile=/etc/polyarchy/deploy.env で自己完結（deploy.env は
# user_data が生成済＝APP_DIR/HF_HOME/COLLECTION_NAME/S3_BUCKET 等）。drop-in は不要。

systemctl daemon-reload
# アプリ面は起動（origin を先に健全化）。cloudflared はアプリ面の健全を確認した後に手動 start＝
# 二重 origin（Mac と EC2 が同一トンネルに同時接続）を避ける安全順序（README §7）。
# ★稼働中の箱での再走行（自動適用）では、⑦ が ingress を書き換えていたときだけ apply 側が cloudflared を再起動する。
# enable + restart（enable --now は既存起動プロセスを再起動しない＝再走行でユニット更新が反映されない）。
# Qdrant はアプリより先に上げる（mcp/web は localhost:6333 に接続する。ユニット側も After=qdrant.service）。
if [[ "$VECTOR_BACKEND" == "qdrant" ]]; then
  systemctl enable qdrant.service
  systemctl restart qdrant.service
  # 応答できる状態を待ってから政策主張DB を上げ直す（最長 120 秒・審議会DB の側と同じ形）。unit の After=qdrant.service は起動の順を
  # 決めるだけで応答は待たない＝配布のたびに 1 回目の起動が Connection refused の Traceback を出し Restart=always で上げ直っていた
  # （2026-10-14・10-16・10-18 の staging＝害は無いが障害のときに読み違える行・2026-10-18）。待っても応答しなければ従来どおり進む
  # （自動適用は svc_start で改めて最長 300 秒待つ・単独の再走行では起動の失敗が journal に残る）。
  for _ in $(seq 1 24); do curl -fsS -m 3 http://127.0.0.1:6333/collections >/dev/null 2>&1 && break; sleep 5; done
fi
systemctl enable polyarchy-mcp.service
systemctl restart polyarchy-mcp.service
# polyarchy で動く生成物の置き場（同期の結果・ダッシュボード・週次レポート）を、最初のタイマーより先に polyarchy の持ち物で作る
# （root の自動適用が先に作ると書けない＝2026-10-28・新しい環境の初回構築で unit-failed）。install -d は既にあっても持ち主を直す。
install -d -o "$SVC_USER" -g "$SVC_USER" "$REPO_DIR/ops" "$REPO_DIR/ops/dashboard" "$REPO_DIR/ops/usage"
systemctl enable --now polyarchy-fuelsync.timer
systemctl enable --now polyarchy-logprune.timer
if [[ "$ENABLE_WEB_APP" == "true" ]]; then
  systemctl enable polyarchy-web.service
  systemctl restart polyarchy-web.service || echo "[bootstrap] ⚠ web 起動失敗（web.env 未登録の可能性）" >&2
fi
if [[ "$ENABLE_STATS_APP" == "true" ]]; then
  systemctl enable polyarchy-stats.service
  systemctl restart polyarchy-stats.service || echo "[bootstrap] ⚠ stats 起動失敗" >&2
fi
if [[ "$ENABLE_COMPANIES_APP" == "true" ]]; then
  systemctl enable polyarchy-companies.service
  systemctl restart polyarchy-companies.service || echo "[bootstrap] ⚠ companies 起動失敗" >&2
fi
if [[ "$ENABLE_INTLSTATS_APP" == "true" ]]; then
  systemctl enable polyarchy-intlstats.service
  systemctl restart polyarchy-intlstats.service || echo "[bootstrap] ⚠ intlstats 起動失敗" >&2
fi
if [[ "$ENABLE_DELIBERATIONS_APP" == "true" ]]; then
  # 専用 Qdrant → 応答待ち（最長 120 秒）→ 束が変わったか欠けたときだけ復元 → MCP。
  systemctl enable qdrant-deliberations.service
  systemctl restart qdrant-deliberations.service
  for _ in $(seq 1 24); do curl -fsS -m 3 http://127.0.0.1:6340/collections >/dev/null 2>&1 && break; sleep 5; done
  if [[ -f "$REPO_DIR/deliberations/data/bundle/deliberations_v1/bundle.json" ]]; then
    sudo -u "$SVC_USER" bash -lc "cd $REPO_DIR; PYTHONPATH=$REPO_DIR $ENV_PY -m deliberations.ops.bundle restore --if-changed --url http://127.0.0.1:6340" \
      || echo "[bootstrap] ⚠ deliberations の束の復元に失敗（検索は旧データか空）" >&2
  else
    echo "[bootstrap] ⚠ deliberations の束が無い＝S3 data/deliberations/bundle/ 未配布？（release.sh を確認）" >&2
  fi
  systemctl enable polyarchy-deliberations.service
  systemctl restart polyarchy-deliberations.service || echo "[bootstrap] ⚠ deliberations 起動失敗" >&2
fi
if [[ "$ENABLE_FOREIGN_APP" == "true" ]]; then
  # 専用 Qdrant → 応答待ち（最長 120 秒）→ 束が変わったか欠けたときだけ復元 → MCP。
  systemctl enable qdrant-foreign.service
  systemctl restart qdrant-foreign.service
  for _ in $(seq 1 24); do curl -fsS -m 3 http://127.0.0.1:6350/collections >/dev/null 2>&1 && break; sleep 5; done
  if [[ -f "$REPO_DIR/foreign/data/bundle/foreign_v1/bundle.json" ]]; then
    sudo -u "$SVC_USER" bash -lc "cd $REPO_DIR; PYTHONPATH=$REPO_DIR $ENV_PY -m foreign.ops.bundle restore --if-changed --url http://127.0.0.1:6350" \
      || echo "[bootstrap] ⚠ foreign の束の復元に失敗（検索は旧データか空）" >&2
  else
    echo "[bootstrap] ⚠ foreign の束が無い＝S3 data/foreign/bundle/ 未配布？（release.sh を確認）" >&2
  fi
  systemctl enable polyarchy-foreign.service
  systemctl restart polyarchy-foreign.service || echo "[bootstrap] ⚠ foreign 起動失敗" >&2
fi

# ── ⑪ 運用（運用設計 §1.1/§1.2/§4.2 段2＝A1 と同時・2026-08-28）────────
# メトリクス（health×2・disk）は health スクリプトが送る（CW agent の metrics は使わない＝アラーム定義が単純）。
# ログは SyslogIdentifier→rsyslog でサービス別ファイル→ CW agent が CloudWatch Logs（保持 30 日）へ。
echo "[bootstrap] ⑪ 運用（CW agent・ログ転送・health timer・週次レポート）"
if ! dpkg -s amazon-cloudwatch-agent >/dev/null 2>&1; then
  curl -fsSL -o /tmp/cwagent.deb https://amazoncloudwatch-agent.s3.amazonaws.com/ubuntu/amd64/latest/amazon-cloudwatch-agent.deb
  dpkg -i /tmp/cwagent.deb
  rm -f /tmp/cwagent.deb
fi
install -m 644 "$REPO_DIR/deploy/bootstrap/cloudwatch-agent.json" /opt/aws/amazon-cloudwatch-agent/etc/polyarchy-cwagent.json
/opt/aws/amazon-cloudwatch-agent/bin/amazon-cloudwatch-agent-ctl -a fetch-config -m ec2 \
  -c file:/opt/aws/amazon-cloudwatch-agent/etc/polyarchy-cwagent.json -s >/dev/null

mkdir -p /var/log/polyarchy
chown syslog:adm /var/log/polyarchy
install -m 644 "$REPO_DIR/deploy/bootstrap/rsyslog-polyarchy.conf" /etc/rsyslog.d/30-polyarchy.conf
install -m 644 "$REPO_DIR/deploy/bootstrap/logrotate-polyarchy" /etc/logrotate.d/polyarchy
systemctl restart rsyslog
# journal の保持の上限（アクセスログの user=<hash> が journal にも入る）＝変わったときだけ journald を再起動（再走行で揺らさない）。
if ! cmp -s "$REPO_DIR/deploy/bootstrap/journald-polyarchy.conf" /etc/systemd/journald.conf.d/30-polyarchy.conf; then
  install -D -m 644 "$REPO_DIR/deploy/bootstrap/journald-polyarchy.conf" /etc/systemd/journald.conf.d/30-polyarchy.conf
  systemctl restart systemd-journald
fi

install -m 755 "$REPO_DIR/deploy/bootstrap/health_metric.sh" /usr/local/bin/polyarchy-health-metric
install -m 755 "$REPO_DIR/deploy/bootstrap/usage_report_weekly.sh" /usr/local/bin/polyarchy-usage-report
# 週次利用レポートで運営者自身の利用を除くための利用者ハッシュ（任意・SSM usage_operator_hashes＝16 桁の 16 進をカンマ区切り）
# → /etc/polyarchy/usage.env（週次レポートが読む）。無ければ消す＝除いた数字は作らない。形の外の値は書かない（env は source される）。
OP_HASHES="$(ssm_get usage_operator_hashes)"
if [[ "$OP_HASHES" =~ ^[0-9a-f]{16}(,[0-9a-f]{16})*$ ]]; then
  umask 077; printf 'USAGE_OPERATOR_HASHES=%s\n' "$OP_HASHES" > /etc/polyarchy/usage.env
  chown "$SVC_USER:$SVC_USER" /etc/polyarchy/usage.env; chmod 600 /etc/polyarchy/usage.env; umask 022
  echo "[bootstrap] 週次利用レポート: 運営者の利用者ハッシュを SSM から設定（usage.env・値はログに出さない）"
else
  [[ -z "$OP_HASHES" ]] || echo "[bootstrap] ⚠ SSM usage_operator_hashes の形が想定外＝使わない（16 桁の 16 進をカンマ区切り）" >&2
  rm -f /etc/polyarchy/usage.env
fi
install -m 755 "$REPO_DIR/deploy/bootstrap/ops_dashboard.sh" /usr/local/bin/polyarchy-dashboard
install -m 755 "$REPO_DIR/deploy/bootstrap/update_check.sh" /usr/local/bin/polyarchy-update-check
install -m 755 "$REPO_DIR/deploy/bootstrap/apply_data_update.sh" /usr/local/bin/polyarchy-data-apply
install -m 755 "$REPO_DIR/deploy/bootstrap/edge_probe.sh" /usr/local/bin/polyarchy-edge-probe  # 外からの到達の確認（2026-10-12）
install -m 755 "$REPO_DIR/deploy/bootstrap/top_user_metric.sh" /usr/local/bin/polyarchy-top-user  # 最多の 1 人の呼び出しの数（2026-10-15）
install -m 644 "$UNIT_SRC/polyarchy-health.service" /etc/systemd/system/polyarchy-health.service
install -m 644 "$UNIT_SRC/polyarchy-health.timer" /etc/systemd/system/polyarchy-health.timer
install -m 644 "$UNIT_SRC/polyarchy-usagereport.service" /etc/systemd/system/polyarchy-usagereport.service
install -m 644 "$UNIT_SRC/polyarchy-usagereport.timer" /etc/systemd/system/polyarchy-usagereport.timer
install -m 644 "$UNIT_SRC/polyarchy-dashboard.service" /etc/systemd/system/polyarchy-dashboard.service
install -m 644 "$UNIT_SRC/polyarchy-dashboard.timer" /etc/systemd/system/polyarchy-dashboard.timer
install -m 644 "$UNIT_SRC/polyarchy-updatecheck.service" /etc/systemd/system/polyarchy-updatecheck.service
install -m 644 "$UNIT_SRC/polyarchy-updatecheck.timer" /etc/systemd/system/polyarchy-updatecheck.timer
install -m 644 "$UNIT_SRC/polyarchy-dataapply.service" /etc/systemd/system/polyarchy-dataapply.service
install -m 644 "$UNIT_SRC/polyarchy-dataapply.timer" /etc/systemd/system/polyarchy-dataapply.timer
install -m 644 "$UNIT_SRC/polyarchy-edgeprobe.service" /etc/systemd/system/polyarchy-edgeprobe.service
install -m 644 "$UNIT_SRC/polyarchy-edgeprobe.timer" /etc/systemd/system/polyarchy-edgeprobe.timer
install -m 644 "$UNIT_SRC/polyarchy-topuser.service" /etc/systemd/system/polyarchy-topuser.service
install -m 644 "$UNIT_SRC/polyarchy-topuser.timer" /etc/systemd/system/polyarchy-topuser.timer
systemctl daemon-reload
systemctl enable --now polyarchy-health.timer
systemctl enable --now polyarchy-usagereport.timer
systemctl enable --now polyarchy-dashboard.timer
systemctl enable --now polyarchy-updatecheck.timer
systemctl enable --now polyarchy-dataapply.timer
systemctl enable --now polyarchy-edgeprobe.timer
systemctl enable --now polyarchy-topuser.timer
systemctl restart polyarchy-edgeprobe.timer   # 稼働中の timer に刻みの変更を効かせる（時計の刻みの timer＝restart では走らない）
systemctl restart polyarchy-health.timer      # 同上（2026-10-13＝前の実行から数える刻みを時計の分ごとに替えた）

echo "════════ [bootstrap] 完了 $(date -Is) ════════"
echo "[bootstrap] 次＝回帰ゲート4種を PASS（README §6）→ Tunnel カットオーバー（README §7）"
