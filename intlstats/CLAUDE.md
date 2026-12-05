# intlstats — 海外統計DB（Polyarchy の兄弟サービス）

> **状態：規約（セッション作業規約）。** 起案 2026-12-05（同日に統計参照DB の海外の系列・値・評価問・取込を入れた）。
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
python -m intlstats.eval.test_core                          # 単体の検査（語彙・国コード・探す・引く・系列の宣言・配線・またぐ検査）
python -m intlstats.eval.exact_match                        # 原典完全一致（正例・負例）
python -m intlstats.eval.find_quality                       # 発見層の到達
python -m intlstats.ops.freshness                           # 取得元に新しいデータが出たか（読み取りだけ・通信する）
python -m intlstats.ops.refresh --dry-run                   # 定型更新の計画だけ（--dry-run を外すと再取込 → ゲート・コミットはしない）
python -m intlstats.ingest.seed_registry                    # 登録簿を定義から作り直す（生成物＝data/registry/ の 2 ファイル）
python -m polyarchy_common.tests.test_common                # 共通契約の単体テスト
```

基準と、配布のゲートに入る条件はルート [README](../README.md)「品質の担保」。

## 地雷

- ★ **登録簿（`data/registry/series.jsonl` と `series_shared.json`）は生成物**＝手で直さない。定義（`ingest/seed_registry.py`）を直して作り直す（`test_core` が「定義から作り直したものと 1 バイトも違わない」を見る）。2 ファイルは組（sha256 で照合）＝片方だけ変えると読み込みで止まる。
- ★ **ツールの定義（名前・説明・引数）とサーバの説明は、コネクタが作られた後は変えない**（記録＝`polyarchy_common/tests/tool_definitions/intlstats.json`・変えると ChatGPT のコネクタは作り直し）。コネクタがまだ無い間（箱で有効にする配布まで）は、意図して変えて記録を取り直してよい。
- ★ **箱で有効にする（`ENABLE_INTLSTATS_APP=true`）のは、系列と値を入れてから**＝空のまま有効にした配布は `release.sh` が止める。手順は [deploy/RUNBOOK_OPS.md](../deploy/RUNBOOK_OPS.md) §5「サービスを足す（intlstats）」。
- ★ **統計参照DB から同じ系列を外す配布が箱に入るまで、海外の系列の定型更新（`ops/refresh`）を流さない**＝箱の統計参照DB が古い値のまま同じ系列 ID を答え、2 つのサービスで食い違う。外すコードは 2026-12-06 に入った（統計参照DB の側には、もう海外の取込も定型更新も無い）＝箱に入ったかは[残タスク](../docs/残タスク.md) B56。入った後は、海外の系列の持ち主はこのサービスだけ＝定型更新を流してよい。
- ★ **取得元の利用条件の根拠は [docs/再配布条件.md](docs/再配布条件.md)**（2026-12-06 に統計参照DB の文書から移した）＝取得元を足すときは、規約を原文で確かめてこの文書に行を足してから `core/licenses.py` に区分を書く。公開ページ（`deploy/pages/intlstats.html`）の取得元の表にも足す（掲出義務＝[docs/共通契約.md](docs/共通契約.md) §4）。
- ★ **部門は `ingest/seed_registry.py` の表（dataset ごとの既定と、指標ごとの例外）で決める**＝国内で対応する統計と同じ部門。部門の語彙は統計参照DB と同じで、ツールの説明に並んでいる＝語彙を変えるとコネクタは作り直し。
- ★ **国内の系列に触れる文（注記・dataset の注記）には「統計参照DB の系列」と添える**＝このサービスでは引けない系列 ID を裸で書かない（`test_core` が見る）。
- ★ **取得元の型を足したら `ops/refresh.py`（型→取込）と `ops/freshness.py`（探り方）に足す**。機関を足したら `core/registry.py` の機関名と `core/licenses.py` にも（型の配線の漏れと、ライセンスの区分が付いていない系列は `test_core` が落とす。機関名は検査が無い＝無いとコードのまま表示される）。
- ★ **`test_core` のサービスをまたぐ検査は、統計参照DB の値のファイルをデータとして読む**（`stats/` のソースは読まない）。手元に無ければ飛ばす＝配布のゲートは `INTLSTATS_TEST_STRICT=1` で、飛ばしたら落ちる。
- ★ **値を返さずに多くの系列を見る処理（目録・一覧・検索の行・ヘルスチェック）は、値ストアの `has_data`・`period_bounds`・`last_period` だけを使う**（2026-12-05）＝この 3 つは値を抱えない。`lookup`・`periods` などは系列の値を全部読んで抱える＝全系列に回すと、サービスのメモリが値の全量に近づく（統計参照DB で目録 1 回が 0.15 GB → 2.6 GB になっていた）。`/healthz` は定期的に呼ばれる＝ここで値を抱えると、起動してすぐに全部を抱える。`test_core` が見る。
- ★ **系列を 1 つの国で代表させない**（2026-12-05）＝国の一覧の最初の国に値があるとは限らない（機関が公表していない国がある）。目録の収録期間を最初の国だけで出していて、空になる dataset と、その国の範囲しか出ない dataset があった。系列の範囲・有無は、引ける国の全部を通して見る（`test_core` が見る）。
- 系列の `notes` に、その dataset の全系列に共通の語を書かない・評価問は時間で壊れない形で作る（`@last+N`）＝統計参照DB で踏んだ地雷と同じ（[stats/CLAUDE.md](../stats/CLAUDE.md)「取込の地雷」は読んでよい文書）。
- 運用の地雷（トンネル・IP 許可リスト・秘密の置き場）はルート [CLAUDE.md](../CLAUDE.md) §5。
