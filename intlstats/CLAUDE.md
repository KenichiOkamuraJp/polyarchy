# intlstats — 海外統計DB（Polyarchy の兄弟サービス）

> **状態：規約（セッション作業規約）。** 起案 2026-12-05（段 1＝骨組みと箱の配線・登録簿は空）。
> 計画＝[docs/海外統計DB_開発計画.md](../docs/海外統計DB_開発計画.md)・進捗＝[docs/残タスク.md](../docs/残タスク.md)（B56）。

このフォルダで作業するセッションへの規約。**目的＝把握すべき範囲を本サービスに閉じる**。

## 読む範囲（厳守）

- 読んでよい：`intlstats/` 配下すべて、`polyarchy_common/`（共通契約・各 docstring が仕様）、`polyarchy_values/`（値の厳密参照の部品の共有ライブラリ＝登録簿・値ストア・期の解釈・「探す・引く」の本体・評価の実行部の実体はここ。`intlstats.core.*` は固有の語彙と置き場を宣言する入口）、`deploy/`（配信）、`docs/`（全体計画）。
  - ★ `polyarchy_values/` はほかのコーパスも使う＝このサービスに固有のもの（語彙・国コードの規則・取得元の規則・文言）を書き足さない（`intlstats` 側のサブクラスに書く）。変えたら使っている全サービスのゲートで不変を確かめる。
- **読まない・import しない**：ほかのサービス（`stats/` を含む）のソース。同じ部品は `polyarchy_values` から使う（`test_core` と `test_common` が検査）。必要なのは契約だけ＝[polyarchy_common/README.md](../polyarchy_common/README.md)＋[docs/共通契約.md](docs/共通契約.md)。

## このサービスの性格

- **国際機関・外国政府が定義・公表した統計**の値の厳密参照（発見層＋参照層の 2 層・ベクトルDB ではない）。日本の公的統計は統計参照DB（`stats/`）の範囲＝ここに入れない。
- **値を近似で返してはならない**。無ければ「ない」と理由を返す。近い年・隣の指標・**近い国**の値を返さない。評価は原典との完全一致。
- **`region` に既定値を置かない**（国は ISO 3166-1 の 3 文字・必須）。既定の国を置くと、聞かれていない国の値を黙って返すことになる。2 文字のコード・国名を読み替えない。
- 定義は各機関・各国政府のもの＝日本の国内統計の値と並べて差や比を取る前提で作らない（サーバの説明の先頭で言う）。
- 層は公開固定（`layer` の引数を作らない）。サーバ側で生成 AI を呼ばない。

## 利用セッションでの振る舞い

- found=false・0 件はそれ自体が正しい答え＝理由を伝えて止まる。勝手に取込を実装したり、ほかの情報源で補ったりしない。
- 取込・登録簿の変更・コードの修正は運営者の明示の指示があってから。利用セッションでは `git commit` しない。

## 実行（リポジトリ root を cwd に）

```bash
python -m intlstats.serving.mcp_server                      # stdio
python -m intlstats.serving.mcp_server --http --port 8769   # Streamable HTTP（配信形）
python -m intlstats.eval.mcp_smoke                          # スモーク（疎通・fail-closed・region が必須・stdout クリーン）
python -m intlstats.eval.test_core                          # 単体の検査（語彙・国コード・探す・引く）
python -m intlstats.ingest.seed_registry                    # 登録簿を定義から作り直す（生成物＝data/registry/ の 2 ファイル）
python -m polyarchy_common.tests.test_common                # 共通契約の単体テスト
```

基準と、配布のゲートに入る条件はルート [README](../README.md)「品質の担保」。

## 地雷

- ★ **登録簿（`data/registry/series.jsonl` と `series_shared.json`）は生成物**＝手で直さない。定義（`ingest/seed_registry.py`）を直して作り直す（`test_core` が「定義から作り直したものと 1 バイトも違わない」を見る）。2 ファイルは組（sha256 で照合）＝片方だけ変えると読み込みで止まる。
- ★ **ツールの定義（名前・説明・引数）とサーバの説明は、コネクタが作られた後は変えない**（記録＝`polyarchy_common/tests/tool_definitions/intlstats.json`・変えると ChatGPT のコネクタは作り直し）。コネクタがまだ無い間（箱で有効にする配布まで）は、意図して変えて記録を取り直してよい。
- ★ **箱で有効にする（`ENABLE_INTLSTATS_APP=true`）のは、系列と値を入れてから**＝空のまま有効にした配布は `release.sh` が止める。手順は [deploy/RUNBOOK_OPS.md](../deploy/RUNBOOK_OPS.md) §5「サービスを足す（intlstats）」。
- ★ **値を返さずに多くの系列を見る処理（目録・一覧・検索の行・ヘルスチェック）は、値ストアの `has_data`・`period_bounds`・`last_period` だけを使う**（2026-12-05）＝この 3 つは値を抱えない。`lookup`・`periods` などは系列の値を全部読んで抱える＝全系列に回すと、サービスのメモリが値の全量に近づく（統計参照DB で目録 1 回が 0.15 GB → 2.6 GB になっていた）。`/healthz` は定期的に呼ばれる＝ここで値を抱えると、起動してすぐに全部を抱える。`test_core` が見る。
- 系列の `notes` に、その dataset の全系列に共通の語を書かない・評価問は時間で壊れない形で作る（`@last+N`）＝統計参照DB で踏んだ地雷と同じ（[stats/CLAUDE.md](../stats/CLAUDE.md)「取込の地雷」は読んでよい文書）。
- 運用の地雷（トンネル・IP 許可リスト・秘密の置き場）はルート [CLAUDE.md](../CLAUDE.md) §5。
