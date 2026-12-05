"""
stats MCP サーバ（統計参照DB・骨格）。

公開ツール（いずれも読み取り専用・層は公開固定・fail-closed）：
- `find_statistics(query?, tags?, org?, limit?)` … 発見層：どんな統計系列があるかを返す
- `lookup_statistic(series_id, period, region?)` … 参照層：値の**厳密参照**。無ければ found=false（近似・補間しない）
- `list_sources()` … 調査主体コードの一覧

■ 状態（D3 最小版）
レジストリ＝ `stats/data/registry/series.jsonl`（`stats.ingest.seed_registry` が生成）。値＝ `stats/data/values/`（`stats.ingest.estat` 等が取込）。
found=false の理由は細分化（docs/参照粒度設計.md §8）。「探す・引く」の本体（返り値の形・fail-closed の規則）は共有ライブラリ
`polyarchy_values.service`（2026-12-05 に切り出し）＝本モジュールが持つのは**ツールの定義**（名前・説明・引数＝1 文字も変えない）と
統計参照DB に固有の案内（`StatsService`）。ゲート＝ `stats.eval.mcp_smoke`（fail-closed）＋ `stats.eval.exact_match`（原典完全一致）。

■ stdio 安全 / HTTP
recommendations と同型：起動時に実 stdout をトランスポート専用に確保（polyarchy_common.logsetup）。
HTTP 公開は polyarchy_common.mcp_http（stateless・Access JWT は env で自動装着）。

起動（リポジトリ root を cwd に）：
    python -m stats.serving.mcp_server                       # stdio
    python -m stats.serving.mcp_server --http --port 8766    # Streamable HTTP（配信形）
"""
import json
import re
import os
from typing import Optional

from polyarchy_common.capture import append_record
from polyarchy_common.logsetup import configure_quiet_logging, get_logger, guard_stdout_for_stdio
from polyarchy_common.mcp_http import run_session, serve_streamable_http

from polyarchy_values.service import ValueService

from stats.core.paths import QUERY_LOG_PATH, REGISTRY_DIR
from stats.core.source_file import source_file_url
from stats.core.period_basis import label_of as _period_basis
from stats.core.registry import SECTORS, Registry, default_registry
from stats.core.values import ValueStore

configure_quiet_logging()

SERVER_NAME = "polyarchy-stats"
TOOLS_DESC = "公開ツール=[list_datasets, find_statistics, lookup_statistic, lookup_panel, list_sources] 層=公開固定 fail-closed"

# 語彙外の sector・scope への案内（find_statistics と list_datasets で共通＝語彙外は決定的に 0 件なので入口で返す）
SECTOR_HINT = ("sector は次のいずれか（完全一致）＝" + "／".join(SECTORS)
               + "。「家計・労働」「物価・金融」「対外・国際」は中黒込みで 1 部門"
               + "（例：「労働」→「家計・労働」・「物価」→「物価・金融」）。")
SCOPE_HINT = "scope は jp（日本の統計）か intl（国際比較・国別）"

# 参照層の範囲指定（"開始..終了"）：1 応答の値数上限。超えたら found=false reason=range_too_wide（黙って切らない）。
RANGE_LIMIT = int(os.environ.get("STATS_RANGE_LIMIT", "100"))
PANEL_LIMIT = int(os.environ.get("STATS_PANEL_LIMIT", "2500"))      # lookup_panel の 1 応答の値数上限
PANEL_SERIES_LIMIT = int(os.environ.get("STATS_PANEL_SERIES_LIMIT", "200"))  # lookup_panel の系列数上限

# e-Stat API 利用規約が求めるクレジット文（サービス公開時に利用者が参照できる場所へ掲出＝サーバ説明文・公開ドキュメント）。
ESTAT_CREDIT = ("このサービスは、政府統計総合窓口(e-Stat)のAPI機能を使用していますが、"
                "サービスの内容は国によって保証されたものではありません。")

# 利用者 Claude に渡すサーバ説明（MCP initialize の instructions）。振る舞い指示ではなく「何を返し・何を返さないか」。
SERVER_INSTRUCTIONS = (
    "Polyarchy 統計参照DB（stats）。日本の公的統計・国際機関統計の「値の厳密参照」サービス（読み取り専用・公開データのみ）。"
    "2層構造：発見層（list_datasets＝目録／find_statistics＝系列検索）と参照層（lookup_statistic＝値の完全一致参照）。"
    "値は公表どおりの文字列で返し（換算・丸め・季調・接続なし）、該当が無ければ found=false と理由を返す（近似値・補間値は返さない）。"
    "系列は scope＝jp（日本の統計）と intl（国際比較＝国別 ISO3・IMF/OECD/世銀）に分かれ、発見層は scope で絞れる（指定なしは jp が先）＝"
    "国際比較を明示的に求められていないときは jp を使う（国際系列は定義が各機関のもので日本の国内統計と混ぜない）。"
    "各値には出典（統計名・調査主体・表・アクセサ・URL・取得日・引用1行）と license（再配布・商用利用条件：◎＝出典明示で商用可／"
    "○＝可だが条件あり／△＝商用は要相談）が付く。status=guide の系列は値を持たず、原典の読み方だけを返す。"
    "収録は GDP・四半期速報（QE）・需給ギャップ・潜在成長率・物価・賃金・労働・財政・資金循環・人口・法人企業統計（業種×規模）・"
    "国際機関統計（IMF/OECD/世銀）まで広い＝経済統計の値や有無を扱うときは Web 検索より先にまず find_statistics／list_datasets で"
    "収録を確認する（未収録なら found=false が理由付きで返る＝それが確認の根拠になる）。"
    f"{ESTAT_CREDIT} 統計値そのものは各公表機関に帰属し、本サービスは値を保証しない（原典で確認すること）。"
)



class StatsService(ValueService):
    """統計参照DB に固有の案内と規則（本体は共有ライブラリ）。"""
    SELF_NAME = "stats"
    DATASET_QUERY_EXAMPLE = "法人企業統計 売上高"
    DIMS_AXES_NOTE = "hojin＝業種×規模・その他は dataset ごとの軸"
    ACCOUNTING_BREAKS_WHAT = "壊れるのは**売上高を分母にする比率**（粗利率・原価率・売上高営業利益率・付加価値率）と売上高/売上原価/販管費の水準の前後比較。"
    ACCOUNTING_OVERLAP_NOTICE = ("範囲は会計断層の適用点を含まないが、早期適用等の影響幅（affects_from〜affects_to）と重なる＝一部の法人（規模が大きいほど多い）"
                                 "に影響が入りうる。規模間・業種間の比率比較では脚注を付ける")
    SAMPLE_SUMMARY_NOTE = "sample_caution の系列は標本が薄い（volatile＝散らばりが上位集計の 2 倍以上／small_cell＝母集団<100 社）＝単年の値で語らず数年平均か上位集計で見る"
    CATALOG_EXTRA = {"scopes": {"jp": "日本の統計（全国・都道府県）", "intl": "国際比較（国別 ISO3・IMF/OECD/世銀）"}}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._sample_cache: dict = {}

    def sector_hint(self) -> str:
        return SECTOR_HINT

    def extra_facet_hint(self, extra: dict) -> Optional[str]:
        scope = extra.get("scope")
        return SCOPE_HINT if scope and scope not in ("jp", "intl") else None

    def zero_hit_hint(self, org: Optional[str], extra: dict) -> str:
        # 国際系列（M3）：国・年は系列の次元であって表題の語ではない＝AND に入れると決定的に 0 件。
        if extra.get("scope") == "intl" or (org in ("imf", "oecd", "wb")):
            return ("国際系列では国名・年を検索語に含めない"
                    "（国は lookup_statistic の region 引数〔ISO3〕・年は period 引数。"
                    "表題は指標名のみ＝例：query=名目GDP）。")
        return ""

    def unknown_series_hint(self, series_id: str) -> str:
        if series_id.startswith("mof.hojin."):
            return ("法人企業統計の系列 ID は mof.hojin.<measure>.<業種slug>-<規模slug>.fy（業種 slug は `_` 区切り＝mfg_food・wholesale、"
                    "規模＝allsize・cap1b・cap100m-1b・cap10m-100m・capu10m）。収録済みの measure は list_datasets(org=\"mof\") の measures。")
        return ""

    def region_hint(self, s, region: str) -> Optional[str]:
        if s.region_level == "city" and re.fullmatch(r"\d{2}", region or ""):
            # 都道府県コードで市レベルの系列を引いた（第 11 弾 第 3 便・実利用ログ region=13）＝同じ都道府県の市コードを示す
            cands = [c for c in s.region_codes if c.startswith(region)]
            if cands:
                return f"この系列の地域は市の JIS 5 桁（都道府県コード {region} では引けない）。同じ都道府県の候補: {cands}"
        return None

    def beyond_last_hint(self, s) -> str:
        # 提供範囲より先の期＝同じ measure の政府見通し（kind=projection）があれば案内（第 11 弾 第 7 便・実利用ログ FY2026 ×18）
        proj = self.registry.get(f"cao.mitoshi.{s.measure}.fy")
        if proj is not None:
            return f"。当年度・翌年度の政府見通しは {proj.series_id}（kind=projection・閣議決定）"
        return ""

    def period_basis(self, s) -> Optional[str]:
        # 期の定義（第 12 弾 第 2 便・2026-10-02）＝暦年末・年度末・10 月 1 日現在・期中。宣言は core/period_basis.py
        return _period_basis(s.dataset, s.measure, s.freq)

    def source_file_url(self, accessor: Optional[dict]) -> Optional[str]:
        return source_file_url(accessor)

    def _sample_quality(self, series_id: str) -> dict:
        """生成物 quality.json（stats.ops.series_quality）の系列エントリ。無ければ {}。起動後 1 回読む。"""
        if not self._sample_cache:
            qp = REGISTRY_DIR / "quality.json"
            try:
                self._sample_cache.update(json.loads(qp.read_text(encoding="utf-8")) if qp.exists() else {})
            except Exception as e:  # noqa: BLE001
                self.log.warning("quality.json 読込失敗: %s", e)
            self._sample_cache.setdefault("__loaded__", {})
        return self._sample_cache.get(series_id, {})

    def sample_of(self, series_id: str) -> Optional[dict]:
        """標本の薄さ（第6弾 段3）＝quality.json の flags がある系列だけ。"""
        sq = self._sample_quality(series_id)
        if not sq.get("flags"):
            return None
        sample = {k: sq[k] for k in ("flags", "dispersion", "dispersion_ratio", "dispersion_vs", "n_obs", "population_latest", "population_period") if k in sq}
        sample["note"] = ("データから計算した系列自身の性質（原典の注記ではない）：volatile＝対数差分の散らばりが上位集計（dispersion_vs）の 2 倍以上かつ ≥0.15"
                          "（景気変動ではなく標本誤差由来の振れ）／small_cell＝母集団法人数<100 社。単年の値より数年平均か上位集計で見る。")
        return sample


def build_server(registry: Registry, store: Optional[ValueStore] = None):
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    log = get_logger("polyarchy.stats")
    mcp = MCPServer(SERVER_NAME, instructions=SERVER_INSTRUCTIONS, log_level="WARNING",
                    subscriptions=False)  # subscriptions=False＝新しい版の subscriptions/listen（一覧の変化の知らせを待つ口）を受けない＝ツールは動いている間に変わらない（B36）
    # 公式コネクタの審査要件：全ツールに title と readOnlyHint（読み取り専用）。
    def ro(title: str) -> ToolAnnotations:  # 注釈にも title を入れる（ディレクトリのポータルが見るのは annotations.title＝最上位の title だけでは「title が無い」と指摘される・2026-10-10）
        return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    configure_quiet_logging()
    store = store or ValueStore()

    def _capture(rec: dict) -> None:
        append_record(QUERY_LOG_PATH, rec, logger_name="polyarchy.stats.capture")

    svc = StatsService(registry, store, capture=_capture, log=log, range_limit=RANGE_LIMIT,
                       panel_limit=PANEL_LIMIT, panel_series_limit=PANEL_SERIES_LIMIT)

    @mcp.tool(title="統計系列を探す（発見層）", annotations=ro("統計系列を探す（発見層）"))
    def find_statistics(query: str = "", tags: Optional[list[str]] = None, org: Optional[str] = None,
                        sector: Optional[str] = None, kind: Optional[str] = None,
                        freq: Optional[str] = None, dataset: Optional[str] = None,
                        industry: Optional[str] = None, size: Optional[str] = None, scope: Optional[str] = None, limit: int = 20) -> dict:
        """統計系列を**探す**（発見層）。値は返さない＝値は lookup_statistic で厳密参照する。

        引数：query=語（統計名・系列ID・表題の部分一致）／tags=分野タグ（21分類・政策主張DBと同じ語彙）／
        org=調査主体コード（mof soumu cao boj mhlw imf …）／sector=部門（完全一致。有効値＝マクロ／企業／家計・労働／物価・金融／財政／人口／対外・国際。
        「家計・労働」「物価・金融」「対外・国際」は中黒込みで 1 部門＝「労働」「物価」単独は語彙外）／
        kind=observation|projection（推計値を区別）／freq=a|fy|q|fq|h|m|d（期間粒度コード）／dataset=目録（list_datasets）の dataset 名で絞る／
        industry・size＝dims `<業種>-<規模>` の各トークンで絞る（法人企業統計 hojin：業種 62 スラグ＝allexfin・mfg・nonmfg・mfg_food・wholesale・construction …、
        規模＝allsize・cap1b・cap100m-1b・cap10m-100m。系列 ID の dims 部分と同じ語）／
        **scope＝jp|intl**（jp＝日本の統計〔全国・都道府県〕／intl＝国際比較〔国別・IMF/OECD/世銀〕。指定が無ければ両方返すが **jp が先**＝
        国際比較は明示的に求められたときだけ scope=intl を付ける）／limit（≤50）。
        **並びは決定的**：全体（全産業・全規模）の系列が先・業種/規模の細分は後 → 表題一致 → 系列 ID。
        **細分は畳む**：families（kind=series_family）に 1 枚で返す。畳み軸は dataset ごとに 3 種：
        (1) dims 軸＝業種・規模の細分（hojin 等。全体系列は series 行に残す。id_pattern に dims の slug を埋めて lookup。
        例 mof.hojin.sales.mfg_food-allsize.fy）／(2) variant 軸＝QE（qe2020）の需要項目×種別の直積（axis=variant・items に項目 slug。
        GDP は series 行に残す）／(3) freq 軸＝同一指標の周期違い（cao_gap。axis=freq・freqs に各周期の series_id。最も細かい周期を行に残す）。
        industry または size（dims 軸）・freq（freq 軸）を指定すると畳まずに行で返す。total＝全該当数・truncated＝limit で切れたとき true。
        **「どんなデータがあるか」の全体像は先に list_datasets**（目録）を呼び、そこから dataset を指定してここで掘る。
        返り値：系列一覧（series_id・title・unit・freq・granularity・first_period/last_period・basis・status・accessor.type・タグ）。
        status=planned の系列は**未収録**（取得元は特定済みだが値を持たず、取込時期も未定＝「取込予定」ではない。lookup は found=false）。
        status=guide の系列は**値を持たない**（取得元の再配布条件により発見層のみ）＝lookup は found=false・reason=guide_only と
        原典の読み方（URL・表・行・列）を返すので、値は利用側で原典から読む。
        層は公開固定。該当が無ければ count=0（推測で近い系列を返さない）。
        """
        return svc.find_statistics(query, tags=tags, org=org, sector=sector, kind=kind, freq=freq, dataset=dataset,
                                   industry=industry, size=size, limit=limit, scope=scope)

    @mcp.tool(title="統計値を厳密参照する（参照層）", annotations=ro("統計値を厳密参照する（参照層）"))
    def lookup_statistic(series_id: str, period: str, region: str = "JP") -> dict:
        """統計の値を**厳密に参照**する（参照層）。

        引数：series_id（find_statistics が返す ID）／period（系列の粒度に厳密一致：暦年 "2024"・年度 "FY2024"・
        四半期 "2024Q1"・年度四半期 "FY2024Q1"・半期 "FY2024H1"・月 "2024-03"・日 "2024-03-31"。
        **範囲指定も可＝"開始..終了"**（例 "FY2000..FY2024"・両端含む・同一粒度・1 応答 100 値まで）＝時系列を 1 回で引ける）／
        region（既定 "JP"、都道府県は JIS 2桁、国は ISO3）。
        返り値：found=true なら value（公表どおりの文字列・換算なし）・unit・period・region・kind（observation|projection）・
        vintage・source（統計名・表・アクセサ＝原典の同じセルに戻れる・URL・取得日・引用1行）・
        **quality**（系列に断層があるとき：usable_from＝分類改定由来の連続利用開始期／breaks＝断層の一覧。各断層の kind＝
        classification（分類改定・別系列）|population（母集団推計・水準補正可）|accounting（会計基準・企業形態＝**比率は断層を跨いで比較不可**）|
        coverage（表章範囲の注記）／sample＝標本の薄さ（データから計算：volatile＝散らばりが上位集計の 2 倍以上・small_cell＝母集団法人数<100 社＝単年より数年平均で）。
        範囲指定では breaks_in_range（適用点が範囲内）と breaks_affecting_range（早期適用等の影響幅が重なる）・
        caution（会計断層の適用点を含む＝比率は跨がない）／notice（影響幅のみ重なる＝脚注）も返す）。
        範囲指定では values=[{period,value,…}…]（収録がある期のみ＝欠測期は補間せず単に含まれない）・count・
        source（**系列単位**＝セル位置アクセサは単一 period の lookup で取得可）。
        **該当が無ければ found=false と reason**（unknown_series／period_format／out_of_range／region_not_available／
        not_published／no_values／derived_see_components／guide_only／range_too_wide＝該当が 100 値超）と
        hint（正しい表記・提供範囲・構成系列。値は含めない）。
        reason=guide_only は値を保持しない系列（再配布条件により発見層のみ）＝guide（原典 URL・文書名・表・行・列・単位・注意）を返す。
        **値は利用側が原典を読んで取得する。stats はその値を保証しない**（原典で確認すること）。
        近い年・隣の指標・補間値・派生計算値は返さない（捏造防止）。層は公開固定。
        """
        return svc.lookup_statistic(series_id, period, region)

    @mcp.tool(title="複数系列×期間を一括参照する（参照層・パネル）", annotations=ro("複数系列×期間を一括参照する（参照層・パネル）"))
    def lookup_panel(period: str, series_ids: Optional[list[str]] = None, id_pattern: Optional[str] = None,
                     dims: Optional[dict] = None, region: str = "JP", verbose: bool = True) -> dict:
        """複数の系列を**1 回で**参照する（参照層のパネル版）。lookup_statistic を系列ごとに繰り返すのと同じ値・同じ fail-closed。

        引数：period＝lookup_statistic と同じ（単一 "FY2024" か範囲 "FY2009..FY2024"）／
        series_ids＝系列 ID の一覧、**または** id_pattern＋dims＝find_statistics の families が返す id_pattern
        （例 "mof.hojin.sales.{industry}-{size}.fy"）に dims（例 {"industry": ["mfg","wholesale"], "size": ["allsize"]}）を埋めて展開
        （dims に無い位置は収録済みの全 slug）。両方を指定すれば和集合／region＝全系列に共通。
        上限＝系列 200・値 2,500（超えると found=false reason=range_too_wide と該当数を返す＝黙って切らない。分割して呼ぶ）。
        返り値：found＝1 系列でも値があれば true／values＝{series_id: {period: value}}（収録がある期のみ＝欠測は補間しない。
        pandas なら DataFrame.from_dict(values) で 期×系列 の表）／cell_flags＝status や kind=projection が付くセルだけ／
        series＝系列ごとの {title, unit, source{ref（＋表と異なるときだけ vintage/retrieved_at/citation）}, quality＝quality_groups のキー, sample（標本の薄さ・系列固有）}／
        sources＝出典の共通部分（表ごとに 1 回・series[].source.ref で参照。citation_template の {item}{period}{retrieved_at} に系列の title・period・retrieved_at を埋めると系列の引用 1 行）／
        quality_groups＝同じ品質メタ（usable_from・breaks・caution）を持つ系列をまとめた定義（series[].quality で参照）／breaks_catalog＝断層の定義（"期|kind" → 定義）／
        verbose=false＝series を省き units（単位→系列 ID）と quality_of（品質グループ→系列 ID）だけ返す（値・出典・品質サマリは同じ。大きなパネル向け）／
        errors＝値を返せなかった系列の {series_id, reason, hint}（unknown_series・out_of_range 等＝他の系列は返す）／
        **quality_summary**＝パネル全体の判定：caution（会計断層の適用点を範囲内に含む系列）・notice（早期適用等の影響幅のみ重なる系列）・
        usable_from_max（全系列が分類改定を跨がずに使える最も遅い開始期）・breaks_by_period（期→系列数）・sample_caution（標本の薄い系列）＝分析コードは最初にこれだけ見れば弾ける。
        値は公表どおりの文字列（換算・丸め・季調・接続なし）。stats は値を保証しない（原典で確認すること）。層は公開固定。
        """
        return svc.lookup_panel(period, series_ids, id_pattern, dims, region, verbose)

    @mcp.tool(title="統計の目録（発見層の入口）", annotations=ro("統計の目録（発見層の入口）"))
    def list_datasets(sector: Optional[str] = None, org: Optional[str] = None, scope: Optional[str] = None) -> dict:
        """利用できる統計の**目録**（発見層の入口）。「どんなデータがあるか」と聞かれたら**まずこれ**を呼ぶ。

        系列を dataset（統計表の単位：法人企業統計・CPI・SNA 年次推計・IMF WEO・地方財政計画 …）ごとに集約して返す：
        統計名・調査主体・部門（sector）・系列数（値あり／派生／planned）・粒度・提供期間（値ストアの実範囲 min〜max）・地域粒度・単位・基準・
        分野タグ・代表 series_id・measure 一覧・**license**（再配布・商用利用条件：◎＝出典明示で商用可／○＝可だが要再確認／△＝商用は要相談・要確認）。
        引数 sector／org／**scope（jp＝日本の統計／intl＝国際比較・国別）**で絞れる。各行に scope が付く。全体で 30〜40 行＝1 回で全体像が収まる。
        **国際比較を求められていないときは scope=jp で引く**（国際系列＝IMF/OECD/世銀は国別 ISO3 で region が要る・定義も各機関のもの＝日本の国内分析と混ぜない）。
        次の一手：気になる dataset を find_statistics(dataset=…) で掘り、series_id を確定して lookup_statistic で値を引く。
        値は返さない。planned は未収録（取得元は特定済み・値なし・取込時期未定）＝lookup は found=false。層は公開固定。
        """
        return svc.list_datasets(sector, org, scope=scope)

    @mcp.tool(title="調査主体コードの一覧", annotations=ro("調査主体コードの一覧"))
    def list_sources() -> dict:
        """登録済みの調査主体コード（org）ごとの系列数・値ありの系列数を返す。"""
        return svc.list_sources()

    return mcp, log



def main() -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    real_stdout = guard_stdout_for_stdio()
    log = get_logger("polyarchy.stats")
    log.info("stats MCP サーバ起動中: 名称=%s", SERVER_NAME)
    mcp, log = build_server(default_registry())
    log.info("stats MCP サーバ待受開始: %s", TOOLS_DESC)

    async def _serve() -> None:
        async with stdio_server(stdout=anyio.wrap_file(real_stdout)) as (read_stream, write_stream):
            await run_session(mcp, read_stream, write_stream)

    anyio.run(_serve)


def _health_check(registry: Registry, store: ValueStore):
    """/healthz 用の軽い検査（運用設計 §1）：レジストリ読込数＋代表 1 系列に値があること。"""
    rep = "cao.sna2020.gdp_nominal.fy"  # 代表系列（本線 dataset・値ストア読込の生存確認）

    def check() -> dict:
        n = len(registry.series)
        values_ok = store.has_data(rep) and bool(store.all_periods(rep))
        return {"ok": n >= 500 and values_ok, "registry_series": n, "values_ok": values_ok, "probe": rep}

    return check


def main_http(host: str = "127.0.0.1", port: int = 8766, path: str = "/mcp") -> None:
    configure_quiet_logging()
    log = get_logger("polyarchy.stats")
    log.info("stats MCP サーバ起動中(HTTP)")
    registry = default_registry()
    store = ValueStore()
    mcp, log = build_server(registry, store)
    serve_streamable_http(mcp, host=host, port=port, path=path, tools_desc=TOOLS_DESC,
                          logger_name="polyarchy.stats", health_check=_health_check(registry, store))


if __name__ == "__main__":
    import argparse

    _p = argparse.ArgumentParser(description="Polyarchy stats MCP サーバ（既定=stdio・--http で Streamable HTTP）")
    _p.add_argument("--http", action="store_true")
    _p.add_argument("--host", default=os.environ.get("MCP_HTTP_HOST", "127.0.0.1"))
    _p.add_argument("--port", type=int, default=int(os.environ.get("MCP_HTTP_PORT", "8766")))
    _p.add_argument("--path", default=os.environ.get("MCP_HTTP_PATH", "/mcp"))
    _a = _p.parse_args()
    if _a.http:
        main_http(_a.host, _a.port, _a.path)
    else:
        main()
