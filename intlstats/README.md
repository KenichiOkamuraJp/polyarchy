# intlstats — 海外統計DB

> **状態：正典（このモジュールの入口）。** 2026-12-05 起案。**現状＝骨組みと箱の配線だけ（登録簿は空・箱では無効）**。
> 系列と値は次の段で統計参照DB から移す（[開発計画](../docs/海外統計DB_開発計画.md) §3・進捗は[残タスク](../docs/残タスク.md)）。

国際機関・外国政府が定義・公表した統計の値を、**公表どおりの文字列で**返す参照専用のサービス。日本の公的統計は[統計参照DB](../stats/README.md)の範囲。

## 何を返し、何を返さないか

- 返す：系列の目録（発見層）と、(系列, 期, 国) が完全に一致した値・出典・ライセンスの区分（参照層）。
- 返さない：近い年・近い国・隣の指標の値、換算・補間・集計した値、文章。無ければ `found=false` と理由（`unknown_series`・`period_format`・`out_of_range`・`region_not_available`・`no_values` ほか）。
- 国は ISO 3166-1 の 3 文字で**必ず指定する**（既定の国は無い）。

## ツール（統計参照DB と同じ 5 つの名前・同じ形）

`list_datasets`・`find_statistics`・`lookup_statistic`・`lookup_panel`・`list_sources`。本体は共有ライブラリ `polyarchy_values`。
統計参照DB との違い＝`scope` の引数が無い（全部が海外）・`region` が必須・部門（`sector`）の絞り込みはまだ無い（語彙は系列を移すときに決める）。
定義の記録は `polyarchy_common/tests/tool_definitions/intlstats.json`。

## 構成

| 置き場 | 中身 |
|---|---|
| `core/` | 置き場の定義（`paths`）・系列と登録簿（`registry`＝コーパス ID・機関名・地域の粒度・国コードの検証）・値ストア（`values`＝既定の国なし） |
| `serving/mcp_server.py` | ツールの定義・サーバの説明・固有の案内（国を検索語に入れない・`region` は必須） |
| `ingest/seed_registry.py` | 登録簿の定義（いまは 0 系列）と書き出し |
| `eval/` | `mcp_smoke`・`test_core`・`exact_match`・`find_quality`（後の 2 つは評価セットが入ってから） |
| `data/registry/` | 登録簿（git で追跡する生成物）。`data/values/`・`data/cache/`・`data/query_log/` は git 外（S3 `data/intlstats/` が原本） |
| `docs/共通契約.md` | 全体との契約（名前・配信・契約値） |

ローカルで使うなら `.mcp.json.example` を `.mcp.json` に複製して `<PYTHON>`・`<REPO>` を書き換える。実行と地雷は [CLAUDE.md](CLAUDE.md)。
