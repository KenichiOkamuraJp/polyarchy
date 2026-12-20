"""
intlstats MCP サーバ（海外統計DB）。

公開ツール（いずれも読み取り専用・層は公開固定・fail-closed）：
- `list_datasets(sector?, org?)` … 発見層の入口：どんな統計表があるか（目録）
- `find_statistics(query?, tags?, org?, sector?, kind?, freq?, dataset?, industry?, size?, limit?)` … 発見層：系列を探す
- `lookup_statistic(series_id, period, region)` … 参照層：値の**厳密参照**。無ければ found=false（近似・補間しない）
- `lookup_panel(period, region, series_ids?, id_pattern?, dims?, verbose?)` … 参照層：複数系列×期間を 1 回で
- `list_sources()` … 調査主体コードの一覧

■ 収録の範囲
国際機関・外国政府が定義・公表した統計。日本の公的統計は統計参照DB（別のサービス）。**国（`region`）に既定値は無い＝必須**
（既定の国を置くと、聞かれていない国の値を黙って返すことになる）。

■ 作り
「探す・引く」の本体（返り値の形・fail-closed の規則）は共有ライブラリ `polyarchy_values.service`。本モジュールが持つのは
**ツールの定義**（名前・説明・引数）と海外統計DB に固有の案内（`IntlStatsService`）。統計参照DB（`stats/`）は import しない。
**ツールの定義とサーバの説明は、箱で有効にする配布で確定**（docs/海外統計DB_開発計画.md §10.4）＝その後は 1 文字でも変えると
ChatGPT のコネクタが作り直し（記録＝`polyarchy_common/tests/tool_definitions/intlstats.json`）。後から系列を足しても説明を変えずに
済むように書いてある＝地域のコードは「返り値の region_codes が正」・会計年度の始まりは「系列の notes が正」・機関や dataset の名前を列挙しない。
ゲート＝ `intlstats.eval.mcp_smoke`（疎通・fail-closed）ほか（一覧と基準はルート README「品質の担保」）。

■ stdio 安全 / HTTP
起動時に実 stdout をトランスポート専用に確保（polyarchy_common.logsetup）。HTTP 公開は polyarchy_common.mcp_http
（stateless・認証は env で自動装着）。

起動（リポジトリ root を cwd に）：
    python -m intlstats.serving.mcp_server                       # stdio
    python -m intlstats.serving.mcp_server --http --port 8769    # Streamable HTTP（配信形）
"""
import os
from typing import Optional

from polyarchy_common.capture import append_record
from polyarchy_common.logsetup import configure_quiet_logging, get_logger, guard_stdout_for_stdio
from polyarchy_common.mcp_http import run_session, serve_streamable_http

from polyarchy_values.periods import periods_overlap
from polyarchy_values.service import ValueService

from intlstats.core.paths import QUERY_LOG_PATH
from intlstats.core.period_basis import label_of as _period_basis
from intlstats.core.registry import SECTORS, Registry, default_registry
from intlstats.core.values import ValueStore

configure_quiet_logging()

SERVER_NAME = "polyarchy-intlstats"
TOOLS_DESC = "公開ツール=[list_datasets, find_statistics, lookup_statistic, lookup_panel, list_sources] 層=公開固定 fail-closed"

# 語彙外の sector への案内（find_statistics と list_datasets で共通＝語彙外は決定的に 0 件なので入口で返す）。語彙は統計参照DB と同じ
SECTOR_HINT = ("sector は次のいずれか（完全一致）＝" + "／".join(SECTORS)
               + "。「家計・労働」「物価・金融」「対外・国際」は中黒込みで 1 部門"
               + "（例：「労働」→「家計・労働」・「物価」→「物価・金融」）。")

# 参照層の範囲指定（"開始..終了"）：1 応答の値数上限。超えたら found=false reason=range_too_wide（黙って切らない）。
RANGE_LIMIT = int(os.environ.get("INTLSTATS_RANGE_LIMIT", "100"))
PANEL_LIMIT = int(os.environ.get("INTLSTATS_PANEL_LIMIT", "2500"))      # lookup_panel の 1 応答の値数上限
PANEL_SERIES_LIMIT = int(os.environ.get("INTLSTATS_PANEL_SERIES_LIMIT", "200"))  # lookup_panel の系列数上限

# 利用者の LLM に渡すサーバ説明（MCP initialize の instructions）。振る舞い指示ではなく「何を返し・何を返さないか」。
# 先頭で範囲を言う＝日本の統計の問がここへ来ない・ここの値を日本の国内統計と混ぜないため（開発計画 §1.2・§9.4）。
SERVER_INSTRUCTIONS = (
    "Polyarchy 海外統計DB（intlstats）。国際機関・外国政府が定義・公表した統計の「値の厳密参照」サービス（読み取り専用・公開データのみ）。"
    "日本の政府・日本銀行などが公表する日本の公的統計は、このサービスではなく統計参照DB（別のコネクタ）の範囲。"
    "定義は各機関・各国政府のもの＝日本の国内統計の値と並べて差や比を取らない（国どうしの比較は、同じ機関の同じ系列の中で行う）。"
    "2層構造：発見層（list_datasets＝目録／find_statistics＝系列検索）と参照層（lookup_statistic＝値の完全一致参照／lookup_panel＝複数系列の一括参照）。"
    "国は参照層の region 引数（ISO 3166-1 の 3 文字＝例 USA・DEU・JPN）で**必ず指定する**（既定の国は無い）。"
    "系列ごとに使える region のコードは、発見層が返す region_codes が正。国名・年は検索語に入れない"
    "（系列の表題は指標の名前だけ＝国は region・年は period）。"
    "値は公表どおりの文字列で返し（換算・丸め・季調・接続なし）、該当が無ければ found=false と理由を返す（近似値・補間値・近い国の値は返さない）。"
    "各値には出典（統計名・調査主体・表・アクセサ・URL・取得日・引用1行）と license（再配布・商用利用条件：◎＝出典明示で商用可／"
    "○＝可だが条件あり／△＝商用は要相談）が付く。status=guide の系列は値を持たず、原典の読み方だけを返す。"
    "国際機関・外国政府の統計の値や有無を扱うときは Web 検索より先にまず list_datasets／find_statistics で収録を確認する"
    "（未収録なら found=false が理由付きで返る＝それが確認の根拠になる）。"
    "統計値そのものは各公表機関に帰属し、本サービスは値を保証しない（原典で確認すること）。"
)


class IntlStatsService(ValueService):
    """海外統計DB に固有の案内（本体は共有ライブラリ）。"""
    SELF_NAME = "intlstats"
    DATASET_QUERY_EXAMPLE = "労働生産性"
    DIMS_AXES_NOTE = "dataset ごとの軸＝活動（業種）や規模"

    def sector_hint(self) -> str:
        return SECTOR_HINT

    def period_basis(self, s) -> Optional[str]:
        # 期の定義（期中か期末か）。宣言は core/period_basis.py＝原典で確かめられないものは宣言しない
        return _period_basis(s.dataset, s.measure, s.freq)

    def zero_hit_hint(self, org: Optional[str], extra: dict) -> str:
        # 国・年は系列の次元であって表題の語ではない＝AND に入れると決定的に 0 件
        return ("国名・年は検索語に含めない（国は lookup_statistic の region 引数〔ISO 3166-1 の 3 文字〕・年は period 引数。"
                "表題は指標名のみ＝例：query=名目GDP）。日本の公的統計は統計参照DB（別のコネクタ）。")

    def region_hint(self, s, region: str) -> Optional[str]:
        if not region:
            return f"region（国）は必須＝ISO 3166-1 の 3 文字。この系列の提供地域: {list(s.region_codes)}"
        return None

    @staticmethod
    def _withheld_text(region: str, w: dict) -> str:
        when = f"（期 {w['periods']}）" if w.get("periods") else ""
        return (f"region={region} の値{when}は保留しています（{w['checked']} に確認）。{w['reason']}"
                "ほかの系列・ほかの国・ほかの期の値で埋めず、原典で確認してください。")

    def withheld_hint(self, s, region: str, lo, hi) -> Optional[str]:
        # ほかの期には値がある国でも、保留した期を引いたら「範囲の外」ではなく理由を返す（期を限っていない宣言は no_region_values_hint だけ）
        w = (s.accessor.get("withheld") or {}).get(region)
        return self._withheld_text(region, w) if w and w.get("periods") and periods_overlap(w["periods"], lo, hi) else None

    def period_note(self, s, region: str, lo, hi) -> Optional[str]:
        n = (s.accessor.get("period_notes") or {}).get(region)
        return n["note"] if n and periods_overlap(n["periods"], lo, hi) else None

    def no_region_values_hint(self, s, region: str) -> Optional[str]:
        # 取得元の明らかな誤りとして取り込んでいない国（宣言＝ingest/seed_registry.py）。「取得元に無い」とは言わない
        w = (s.accessor.get("withheld") or {}).get(region)
        if w:
            return self._withheld_text(region, w)
        if s.accessor.get("type") == "oecd_sdmx":   # 秘匿の行は取り込まない（ingest/intl.py の OBS_STATUS_MISSING）＝「収録なし」と言い切らない
            return f"region={region} の値は、取得元に収録されていないか、秘匿とされています（提供地域: {list(s.region_codes)}）"
        return None


def build_server(registry: Registry, store: Optional[ValueStore] = None):
    from mcp.server.mcpserver import MCPServer
    from mcp.types import ToolAnnotations

    log = get_logger("polyarchy.intlstats")
    mcp = MCPServer(SERVER_NAME, instructions=SERVER_INSTRUCTIONS, log_level="WARNING",
                    subscriptions=False)  # subscriptions=False＝一覧の変化の知らせを待つ口を開けない（ツールは動いている間に変わらない）

    # 公式コネクタの審査要件：全ツールに title と readOnlyHint（読み取り専用）。注釈にも title を入れる。
    def ro(title: str) -> ToolAnnotations:
        return ToolAnnotations(title=title, readOnlyHint=True, destructiveHint=False, openWorldHint=False)
    configure_quiet_logging()
    store = store or ValueStore()

    def _capture(rec: dict) -> None:
        append_record(QUERY_LOG_PATH, rec, logger_name="polyarchy.intlstats.capture")

    svc = IntlStatsService(registry, store, capture=_capture, log=log, range_limit=RANGE_LIMIT,
                           panel_limit=PANEL_LIMIT, panel_series_limit=PANEL_SERIES_LIMIT)

    @mcp.tool(title="海外の統計系列を探す（発見層）", annotations=ro("海外の統計系列を探す（発見層）"))
    def find_statistics(query: str = "", tags: Optional[list[str]] = None, org: Optional[str] = None,
                        sector: Optional[str] = None, kind: Optional[str] = None,
                        freq: Optional[str] = None, dataset: Optional[str] = None,
                        industry: Optional[str] = None, size: Optional[str] = None, limit: int = 20) -> dict:
        """国際機関・外国政府の統計系列を**探す**（発見層）。値は返さない＝値は lookup_statistic で厳密参照する。
        日本の公的統計は対象外（統計参照DB＝別のコネクタ）。

        引数：query=語（統計名・系列ID・表題の部分一致。**国名・年は入れない**＝国は lookup の region・年は period）／
        tags=分野タグ（21分類・政策主張DBと同じ語彙）／org=調査主体コード（list_sources の code）／
        sector=部門（完全一致。有効値＝マクロ／企業／家計・労働／物価・金融／財政／人口／対外・国際＝統計参照DBと同じ語彙。
        「家計・労働」「物価・金融」「対外・国際」は中黒込みで 1 部門＝「労働」「物価」単独は語彙外）／
        kind=observation|projection（推計値を区別）／freq=a|fy|q|fq|h|m|d（期間粒度コード）／dataset=目録（list_datasets）の dataset 名で絞る／
        industry・size＝dims `<業種>-<規模>` の各トークンで絞る（系列 ID の dims 部分と同じ語。語彙は dataset ごと＝families の dims）／limit（≤50）。
        **並びは決定的**：全体（全産業・全規模）の系列が先・業種/規模の細分は後 → 表題一致 → 系列 ID。
        **細分は畳む**：業種・規模の細分は families（kind=series_family）に 1 枚で返す（全体系列は series 行に残す。id_pattern に dims の slug を
        埋めて lookup）。industry または size を指定すると畳まずに行で返す。total＝全該当数・truncated＝limit で切れたとき true。
        **「どんなデータがあるか」の全体像は先に list_datasets**（目録）を呼び、そこから dataset を指定してここで掘る。
        返り値：系列一覧（series_id・title・unit・freq・granularity・first_period/last_period・basis・status・
        **region_codes＝その系列で lookup の region に使えるコードの一覧**・accessor.type・タグ）。status=planned の系列は**未収録**（取得元は特定済みだが値を持たない。lookup は found=false）。
        status=guide の系列は**値を持たない**（取得元の再配布条件により発見層のみ）＝lookup は found=false・reason=guide_only と
        原典の読み方を返すので、値は利用側で原典から読む。
        層は公開固定。該当が無ければ count=0（推測で近い系列を返さない）。
        """
        return svc.find_statistics(query, tags=tags, org=org, sector=sector, kind=kind, freq=freq, dataset=dataset,
                                   industry=industry, size=size, limit=limit)

    @mcp.tool(title="海外の統計値を厳密参照する（参照層）", annotations=ro("海外の統計値を厳密参照する（参照層）"))
    def lookup_statistic(series_id: str, period: str, region: str) -> dict:
        """国際機関・外国政府の統計の値を**厳密に参照**する（参照層）。

        引数：series_id（find_statistics が返す ID）／period（系列の粒度に厳密一致：暦年 "2024"・会計年度 "FY2024"
        （**どの月に始まる年度かは国・機関ごと＝系列の notes が正**）・四半期 "2024Q1"・会計年度の四半期 "FY2024Q1"・
        半期 "FY2024H1"・月 "2024-03"・日 "2024-03-31"。
        **範囲指定も可＝"開始..終了"**（例 "2000..2024"・両端含む・同一粒度・1 応答 100 値まで）＝時系列を 1 回で引ける）／
        **region＝国（必須・既定なし）**：国は ISO 3166-1 の 3 文字（例 USA・DEU・FRA・JPN）。**その系列で使えるコードは
        find_statistics が返す region_codes が正**（そこに無いコードは region_not_available）。
        返り値：found=true なら value（公表どおりの文字列・換算なし）・unit・period・region・kind（observation|projection）・
        vintage・source（統計名・表・アクセサ・URL・取得日・引用1行）・quality（系列に断層があるとき：usable_from・breaks）。
        範囲指定では values=[{period,value,…}…]（収録がある期のみ＝欠測期は補間せず単に含まれない）・count・source（系列単位）。
        **該当が無ければ found=false と reason**（unknown_series／period_format／out_of_range／region_not_available／
        not_published／no_values／derived_see_components／guide_only／range_too_wide＝該当が 100 値超）と
        hint（正しい表記・提供範囲・提供地域。値は含めない）。
        近い年・近い国・隣の指標・補間値・派生計算値は返さない（捏造防止）。定義は各機関のもの＝日本の国内統計の値と混ぜない。
        **intlstats は値を保証しない**（原典で確認すること）。層は公開固定。
        """
        return svc.lookup_statistic(series_id, period, region)

    @mcp.tool(title="海外の複数系列×期間を一括参照する（参照層・パネル）", annotations=ro("海外の複数系列×期間を一括参照する（参照層・パネル）"))
    def lookup_panel(period: str, region: str, series_ids: Optional[list[str]] = None, id_pattern: Optional[str] = None,
                     dims: Optional[dict] = None, verbose: bool = True) -> dict:
        """複数の系列を**1 回で**参照する（参照層のパネル版）。lookup_statistic を系列ごとに繰り返すのと同じ値・同じ fail-closed。

        引数：period＝lookup_statistic と同じ（単一 "2024" か範囲 "2009..2024"）／
        **region＝国（必須・既定なし・全系列に共通）**：国は ISO 3166-1 の 3 文字（系列ごとに使えるコードは region_codes が正）。
        国どうしを比べるときは国ごとに呼ぶ／
        series_ids＝系列 ID の一覧、**または** id_pattern＋dims＝find_statistics の families が返す id_pattern に dims の slug を埋めて展開
        （dims に無い位置は収録済みの全 slug）。両方を指定すれば和集合。
        上限＝系列 200・値 2,500（超えると found=false reason=range_too_wide と該当数を返す＝黙って切らない。分割して呼ぶ）。
        返り値：found＝1 系列でも値があれば true／values＝{series_id: {period: value}}（収録がある期のみ＝欠測は補間しない）／
        cell_flags＝status や kind=projection が付くセルだけ／series＝系列ごとの {title, unit, source, quality}／
        sources＝出典の共通部分（表ごとに 1 回）／quality_groups・breaks_catalog＝断層の定義／
        verbose=false＝series を省き units と quality_of だけ返す（値・出典・品質サマリは同じ。大きなパネル向け）／
        errors＝値を返せなかった系列の {series_id, reason, hint}（他の系列は返す）／quality_summary＝パネル全体の判定。
        値は公表どおりの文字列（換算・丸め・季調・接続なし）。intlstats は値を保証しない（原典で確認すること）。層は公開固定。
        """
        return svc.lookup_panel(period, series_ids, id_pattern, dims, region, verbose)

    @mcp.tool(title="海外統計の目録（発見層の入口）", annotations=ro("海外統計の目録（発見層の入口）"))
    def list_datasets(sector: Optional[str] = None, org: Optional[str] = None) -> dict:
        """利用できる海外の統計の**目録**（発見層の入口）。「どんなデータがあるか」と聞かれたら**まずこれ**を呼ぶ。

        系列を dataset（統計表の単位）ごとに集約して返す：統計名・調査主体・部門（sector）・系列数（値あり／派生／planned）・粒度・
        提供期間（値ストアの実範囲 min〜max）・地域粒度・単位・基準・分野タグ・代表 series_id・measure 一覧・
        **license**（再配布・商用利用条件：◎＝出典明示で商用可／○＝可だが条件あり／△＝商用は要相談）。
        引数 sector（部門＝find_statistics と同じ語彙）／org（調査主体コード）で絞れる。収録は国際機関・外国政府の統計だけ（日本の公的統計は統計参照DB＝別のコネクタ）。
        次の一手：気になる dataset を find_statistics(dataset=…) で掘り、series_id を確定して lookup_statistic（region＝国は必須）で値を引く。
        値は返さない。planned は未収録（取得元は特定済み・値なし）＝lookup は found=false。層は公開固定。
        """
        return svc.list_datasets(sector, org)

    @mcp.tool(title="調査主体コードの一覧", annotations=ro("調査主体コードの一覧"))
    def list_sources() -> dict:
        """登録済みの調査主体コード（org＝国際機関・外国政府の機関）ごとの系列数・値ありの系列数を返す。"""
        return svc.list_sources()

    return mcp, log


def main() -> None:
    import anyio
    from mcp.server.stdio import stdio_server

    real_stdout = guard_stdout_for_stdio()
    log = get_logger("polyarchy.intlstats")
    log.info("intlstats MCP サーバ起動中: 名称=%s", SERVER_NAME)
    mcp, log = build_server(default_registry())
    log.info("intlstats MCP サーバ待受開始: %s", TOOLS_DESC)

    async def _serve() -> None:
        async with stdio_server(stdout=anyio.wrap_file(real_stdout)) as (read_stream, write_stream):
            await run_session(mcp, read_stream, write_stream)

    anyio.run(_serve)


# /healthz の下限＝登録簿の系列の数（読み込みの欠け・空の登録簿のまま有効にした箱を拾う）と、代表の 1 系列に値があること
# （値の置き場の同期の欠けを拾う）。下限は収録が増えたら上げる。代表の系列は、移設の初日からある本線の dataset から。
HEALTH_MIN_SERIES = 200
HEALTH_PROBE = "imf.weo.gdp_real_growth.a.cty"


def _health_check(registry: Registry, store: ValueStore):
    """/healthz 用の軽い検査：登録簿の系列の数が下限以上・代表の 1 系列に値があること・値を持つ系列の数。
    **値は抱えない**（`has_data` だけ＝値ファイルの最初の 1 行を見る。/healthz は定期的に呼ばれる＝ここで値を読むと、
    起動してすぐに値の全量を抱える）。"""
    def check() -> dict:
        n = len(registry.series)
        values_ok = store.has_data(HEALTH_PROBE)
        return {"ok": n >= HEALTH_MIN_SERIES and values_ok, "registry_series": n, "values_ok": values_ok, "probe": HEALTH_PROBE,
                "with_values": sum(1 for sid in registry.series if store.has_data(sid))}

    return check


def main_http(host: str = "127.0.0.1", port: int = 8769, path: str = "/mcp") -> None:
    configure_quiet_logging()
    log = get_logger("polyarchy.intlstats")
    log.info("intlstats MCP サーバ起動中(HTTP)")
    registry = default_registry()
    store = ValueStore()
    mcp, log = build_server(registry, store)
    serve_streamable_http(mcp, host=host, port=port, path=path, tools_desc=TOOLS_DESC,
                          logger_name="polyarchy.intlstats", health_check=_health_check(registry, store))


if __name__ == "__main__":
    import argparse

    _p = argparse.ArgumentParser(description="Polyarchy intlstats MCP サーバ（既定=stdio・--http で Streamable HTTP）")
    _p.add_argument("--http", action="store_true")
    _p.add_argument("--host", default=os.environ.get("MCP_HTTP_HOST", "127.0.0.1"))
    _p.add_argument("--port", type=int, default=int(os.environ.get("MCP_HTTP_PORT", "8769")))
    _p.add_argument("--path", default=os.environ.get("MCP_HTTP_PATH", "/mcp"))
    _a = _p.parse_args()
    if _a.http:
        main_http(_a.host, _a.port, _a.path)
    else:
        main()
