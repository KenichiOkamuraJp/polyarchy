# intlstats — 海外統計DB

> **状態：正典（このモジュールの入口）。** 2026-12-05 起案。**現状＝統計参照DB にあった海外の系列と値・評価問・取込が入り（同日）、統計参照DB の側からは外した（2026-12-06）＝海外の系列の持ち主はこのサービスだけ**。2026-12-06 に最初の新しい便＝宇宙の予算（OECD の GBARD と主要科学技術指標・Eurostat の GBARD・米国 行政管理予算局の歴史表）を足した（[開発計画](../docs/海外統計DB_開発計画.md) §5・結果は §5.5）。
> 経緯＝[開発計画](../docs/海外統計DB_開発計画.md) §10・箱への配布の進捗は[残タスク](../docs/残タスク.md)。公開ページ＝`https://docs.polyarchy.net/intlstats`（原稿 `deploy/pages/intlstats.html`）。

国際機関・外国政府が定義・公表した統計の値を、**公表どおりの文字列で**返す参照専用のサービス。日本の公的統計は[統計参照DB](../stats/README.md)の範囲。

## 何を返し、何を返さないか

- 返す：系列の目録（発見層）と、(系列, 期, 国) が完全に一致した値・出典・ライセンスの区分（参照層）。
- 返さない：近い年・近い国・隣の指標の値、換算・補間・集計した値、文章。無ければ `found=false` と理由（`unknown_series`・`period_format`・`out_of_range`・`region_not_available`・`no_values` ほか）。
- 国は ISO 3166-1 の 3 文字で**必ず指定する**（既定の国は無い）。

## ツール（統計参照DB と同じ 5 つの名前・同じ形）

`list_datasets`・`find_statistics`・`lookup_statistic`・`lookup_panel`・`list_sources`。本体は共有ライブラリ `polyarchy_values`。
統計参照DB との違い＝`region` が必須（統計参照DB は省くと全国）。部門（`sector`）は統計参照DB と同じ語彙で、国内で対応する統計と同じ部門を付ける（例 構造的企業統計→企業・財政モニター→財政）。
定義の記録は `polyarchy_common/tests/tool_definitions/intlstats.json`。

## 構成

| 置き場 | 中身 |
|---|---|
| `core/` | 置き場の定義（`paths`）・系列と登録簿（`registry`＝コーパス ID・部門・機関名・地域の粒度・国コードの検証）・値ストア（`values`＝既定の国なし）・ライセンスの表（`licenses`）・dims の語彙と並び（`dim_vocab`）・dataset の分析の定石（`dataset_notes`）・期の定義の宣言（`period_basis`） |
| `serving/mcp_server.py` | ツールの定義・サーバの説明・固有の案内（国を検索語に入れない・`region` は必須）・`/healthz` の下限 |
| `ingest/` | 登録簿の定義と書き出し（`seed_registry`）・取込（`intl`＝IMF・OECD・世界銀行／`eurostat`／`bls`／`omb`＝米国 行政管理予算局の歴史表の Excel）。共通部品の入口は `_base`（実体は `polyarchy_values.ingestkit`） |
| `ops/` | 鮮度確認（`freshness`＝取得元に新しいデータが出たか・値は取り込まない）・定型更新（`refresh`＝更新ありだけ再取込 → ゲート → 人が差分を確かめてコミット） |
| `eval/` | `mcp_smoke`・`test_core`・`exact_match`・`find_quality` |
| `data/registry/`・`data/eval/` | 登録簿（git で追跡する生成物）と評価セット。`data/values/`・`data/cache/`・`data/query_log/` は git 外（値は S3 `data/intlstats/` が原本） |
| `docs/共通契約.md` | 全体との契約（名前・配信・契約値） |
| `docs/再配布条件.md` | 取得元ごとの再配布・商用利用の条件（規約の原文の確認の結果＝`core/licenses.py` の根拠） |

## 取得の作法

統計参照DB と同じ（[stats/README](../stats/README.md)「取得の作法」）＝UA は curl 相当・JS チャレンジ・ログイン・レート制限は突破しない。★ OECD の SDMX は 1 時間 60 ダウンロード（解除の手段なし）＝OECD の dataset をいちどに全部取り直さない（`refresh --dataset` で分ける）。米国 BLS の API（キーなし）は 1 日 25 リクエスト。米国 行政管理予算局の歴史表は、一覧のページ 1 回と Excel 3 本（版が変わるのは年 1 回）。再配布条件は機関ごと（`core/licenses.py`・根拠は [docs/再配布条件.md](docs/再配布条件.md)）。

ローカルで使うなら `.mcp.json.example` を `.mcp.json` に複製して `<PYTHON>`・`<REPO>` を書き換える。実行と地雷は [CLAUDE.md](CLAUDE.md)。
