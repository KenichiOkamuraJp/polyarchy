# foreign — 海外政策文書DB

> **状態：規約（セッション作業規約）。**

このフォルダで作業するセッションへの規約（2026-12-06 作成）。設計＝[docs/海外政策文書DB_開発計画.md](../docs/海外政策文書DB_開発計画.md)、進捗＝[docs/残タスク.md](../docs/残タスク.md) B57。

## 読む範囲（厳守）

- 読んでよい：`foreign/` 配下すべて、`polyarchy_common/`（共通契約）、`polyarchy_retrieval/`（検索部品の共有ライブラリ＝政策主張DB・審議会議事録DB も使う。変えたら全部のゲートで不変を確認）、`deploy/`、`docs/`。
- **読まない**：ほかのサービス（`recommendations/`・`deliberations/`・`stats/`・`intlstats/`・`companies/`）のソース。

## このサービスの性格

- **外国政府・国際機関（EU を含む）が発行した主張文書**（国家戦略・政策枠組み・行政命令・白書・提案の段階の法案）。日本の主体の文書は入れない（政策主張DB・審議会議事録DB）。成立した法令の本文・議会の過程文書（公聴会・議事録）・統計の値も入れない。
- **発行した主体のサイトの正本を原語のまま**。第三者の写し・非公式の翻訳は入れない。返すのは原文の抜粋と出典（国または国際機関・発行機関・文書名・発行日・文書種別・言語・頁または条・原文 URL・利用条件）。**翻訳・要約をしない**（サーバ側で生成 AI を呼ばない＝訳と要約は利用側）。
- **推定しない**：国・発行機関・発行日・文書種別・言語・分野タグは、取込の目録（`ingest/sources.py`）に人が書いた値。本文から推し量らない。国は ISO3、EU・国際機関は国の欄に入れず `intl_org` に持つ。
- **文書は 1 本ずつ名前で登録する**（一覧のページを辿って自動で増やさない）。利用条件を原文で確かめた主体の文書だけ（[docs/再配布条件.md](docs/再配布条件.md)）。
- 層は公開固定（ツールに layer 引数を作らない）。ツールは 2 本（`search_foreign_policy_docs`・`list_foreign_orgs`）。
- fail-closed：収録に無い国・機関で絞った問は results が空で、収録の一覧（`coverage_note`・`vocabulary`）が返る。絞り込みを外して近い文書を返さない・ほかの国の文書で補わない。

## 文書

- [docs/再配布条件.md](docs/再配布条件.md)（設計）＝主体ごとの利用条件・`license` の判定・返す形の契約値・入れていない主体と理由

## 実行（リポジトリ root を cwd に）

```bash
python -m foreign.ingest.collect             # 収集（目録の原本を data/raw へ。手元にあるものは取り直さない。--offline／--from <フォルダ>）
python -m foreign.ingest.build               # 抽出・断片化（data/cache/units.jsonl）
python -m foreign.ingest.qdrant_ingest       # Qdrant へ（専用の qdrant-foreign・:6350）
python -m foreign.eval.retrieval             # 検索のアンカー（基準はルート README「品質の担保」・日本語の問と英語の問を別々に）
python -m foreign.eval.attribution_gate      # 帰属の正しさ（取り違え 0）
python -m foreign.eval.layer_gate            # 層
python -m foreign.eval.mcp_smoke             # ツール・返り値の契約・fail-closed
python -m foreign.eval.concurrency           # ツールを同時に動かしても結果が同じ（1 本ずつの結果と突き合わせる）
python -m foreign.ops.bundle export          # 箱へ運ぶ束（索引のスナップショット＋BM25 の語彙）を書き出す（通常は release.sh が呼ぶ）
```

## 部品（2026-12-06 に手元の実測で決めた＝開発計画 §10）

埋め込み＝多言語（`multilingual_e5_base_pfx`）／リランカー＝ほかの文書検索と同じ／BM25 の語の分け方＝空白と小文字化（`simple`）／断片の文字＝「文書名 (機関, 発行日)␤本文」を埋め込み・BM25・リランカーの 3 つとも／形と数＝意味検索 50＋BM25 50 → RRF → 上位 30 を並べ替え → 既定 5 件・上限 20。調整値は `core/config.py` だけ。

## 地雷

- ★ **手元の Qdrant は専用のコンテナ**（`qdrant-foreign`・`-p 6350:6333`・`foreign/data/qdrant` をマウント・再起動ポリシーなし＝Docker を上げ直した後は `docker start qdrant-foreign`）。政策主張DB の `qdrant-dev`・審議会議事録DB の `qdrant-delib` に評価前のコレクションを混ぜない。
- ★ **env は `FOREIGN_` を付ける**（箱では deploy.env が全ユニット共通＝ほかのサービスの `COLLECTION_NAME` などを拾わない）。
- ★ **多言語の埋め込みの重みは、読み込みで使うファイルだけを運ぶ**（2026-12-06）：版は `polyarchy_retrieval/models.py` の `PINNED_REVISIONS`（本番の表＝S3 への上りと箱の事前 DL が全部を対象にする＝このサービスを無効にした環境の配布も運ぶ）。Hub の置き場には読み込みで使わない形（onnx・openvino・古い形式の重み）もあり、読み込んだだけの手元のキャッシュには無い＝全部そろっていることを求めると、ゲートが通った後の上りで配布が止まる。運ばないものは `deploy/bootstrap/prefetch_models.py` の `NOT_LOADED` に書く（`test_common` が見る）。埋め込みを替えるときは、配布用の env で 1 度読み込んでから `prefetch_models.py --stage-upload <空のフォルダ>` が通ることを先に確かめる。
- ★ **BM25 の語の分け方は索引の語彙に名前が刻まれる**＝違う分け方で引くと共有ライブラリが止める。`config.BM25_TOKENIZER` を変えたら索引を作り直す。
- ★ **発行機関の名前（`Issuer.name`）は原語の正式名だけ**にする（略称や上位の組織を並べない）。名前は断片の見出しに入る＝その文書の全断片に同じ語が付き、その語を含む問で頁の見分けがつかなくなる（2026-12-06：インドの発行機関に略称を足したら、ISRO の役割を聞く問が 1 位から 4 位に下がった）。経緯や上位の組織は `Document.note`（一覧に出る・検索の対象ではない）へ。
- ★ **国・発行機関・文書のコードをツールの説明文に列挙しない**＝主体や文書を足すたびにツールの定義が変わり、ChatGPT のコネクタは作り直しになる。使える値は返り値（`vocabulary`・`coverage_note`）で知らせる（`mcp_smoke` が見る）。利用側への案内（検索語を文書の言語で、など）を足すときも返り値（`hint`・`notes`）へ。
- ★ **評価問の正解を「1 頁だけ」で置かない**：同じ事実を原文が複数の頁・条で述べている長い文書では、正しく当てているのに外れと数える（F01・F08）。外れた問は上位 5 件の中身を見てから結論を書く。アンカーは回帰の検知であって最大化する KPI ではない＝問に合わせた検索側の調整をしない。
- ★ **抽出は PyMuPDF の版で変わりうる**（頁のブロックの切れ方）＝取込は版をロックした env で。EUR-Lex の HTML は段落の通し番号を正解の範囲に使っている＝抽出の規則（`ingest/extract.py`）を変えたら評価問の段落の番号を原文で確かめ直す。
- ★ **取得は突破しない**：200 以外・WAF のチャレンジ・中身が期待の形でない（PDF でない・本文の無い HTML）ときは取らずに止める。取れない主体は、運営者がブラウザで所在と利用条件を確かめてから `--from` で入れるかを決める。
- ★ **箱の配線は入っているが、既定は無効**（`ENABLE_FOREIGN_APP=false`・2026-12-06）。有効にする手順＝[deploy/RUNBOOK_OPS.md](../deploy/RUNBOOK_OPS.md) §5「サービスを足す（foreign を有効にする）」（配布は 2 回）。箱へ運ぶのは束（索引のスナップショット＋BM25 の語彙）だけ＝原本・断片の中間ファイルは運ばない（収録の一覧は索引から作る）。実行中に書く先は捕捉ログだけ＝足すなら unit の `ReadWritePaths` と bootstrap の両方に。
- ★ **サーバはツールを同時に動かす**（`parallel_safe=True`・同時の数は unit の `MCP_TOOL_CONCURRENCY`）＝検索の部品に、呼び出しをまたいで書き換える状態を足さない（条件は呼び出しごとに渡す）。`eval/concurrency` が同時に流して 1 本ずつと突き合わせる＝ツールや絞り込みを足したら、このゲートの呼び出しにも足す。
