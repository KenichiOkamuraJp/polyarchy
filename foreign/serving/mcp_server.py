"""
海外政策文書DB の MCP サーバ（読み取り専用・公開データのみ・層は公開固定）。

    python -m foreign.serving.mcp_server                      # stdio（ローカル）
    python -m foreign.serving.mcp_server --http --port 8770   # Streamable HTTP（配信形）

ツールは 2 本（ツール数の増殖はルーティングを劣化させる＝長期開発計画 §3）：
- search_foreign_policy_docs … 外国政府・国際機関の政策文書のハイブリッド検索（原文の抜粋＋出典）
- list_foreign_orgs          … 収録している主体と文書の一覧（決定論の参照＝収録の確認と「無い」の根拠）
"""
import argparse
import os
import re
import sys

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from polyarchy_common.logsetup import configure_quiet_logging, get_logger, guard_stdout_for_stdio

# 国・機関・文書種別・言語は説明文に列挙しない＝主体や文書を足すたびにツールの定義が変わり、ChatGPT のコネクタの作り直しが
# 要る形にしない。使える値は返り値（list_foreign_orgs の vocabulary・収録に無い値を渡したときの vocabulary・該当なしの
# coverage_note）＝定義の外。mcp_smoke が「説明文にコードが無く、返り値に全部ある」ことを確かめる。
INSTRUCTIONS = (
    "Polyarchy 海外政策文書DB(foreign)。外国政府・国際機関(EU を含む)が発行した政策文書＝国家戦略・政策枠組み・"
    "行政命令・白書・法案(提案の段階)などを横断検索する読み取り専用サービス(公開データのみ)。文書は発行した主体の"
    "サイトの正本を原語のまま収録し(非公式の翻訳・第三者の写しは入れない)、返すのは原文の抜粋と出典(国または国際"
    "機関・発行機関・文書名・発行日・文書種別・言語・頁または条・原文URL・利用条件)。翻訳・要約・文章の生成はしない"
    "(利用側で行う)。日本の主体の文書(政府の決定文書・経済団体の提言)は政策主張DB(search_policy_docs)、日本の"
    "審議会の資料と議事録は審議会議事録DB(search_deliberations)にあり、ここには入れない。統計の値は海外統計DB・"
    "統計参照DB で引く(文書の中の数字は抜粋として返るだけ)。成立した法令の本文と、議会の公聴会・議事録は収録しない。"
    "収録している主体と文書は list_foreign_orgs で返る。収録に無い国・機関の文書は「無い」と返す(ほかの国の文書や"
    "第三者の訳で補わない)。該当が無ければ results は空。"
)

SEARCH_DESC = (
    "外国政府・国際機関の政策文書を検索する(関連度順の原文の抜粋＋出典)。"
    "例：「英国の国家宇宙戦略は防衛の衛星通信にいくら投じるとしているか」"
    "「EU の宇宙法の提案は宇宙機の運用者に何を求めているか」。"
    "query は文書の言語に訳して渡すと当たりやすい(英語の文書なら英語、独語の文書なら独語。固有名詞・数字・制度名は"
    "原語で。日本語のままでも受けるが弱い)。"
    "絞り込み＝countries(国の ISO3 コード＝ヒットの country の値)・intl_orgs(EU・国際機関のコード＝ヒットの "
    "intl_org の値)・orgs(発行機関のコード＝ヒットの org の値)・since/until(発行日 YYYYMMDD)・langs(文書の言語・"
    "ISO 639-1)・doc_kinds(文書種別＝ヒットの doc_kind の値)・policy_tags(分野タグ＝ヒットの policy_tags の値)。"
    "使える値は list_foreign_orgs の vocabulary で返る(収録に無い値を渡したときも返る)。国や機関を特定した問は "
    "countries・intl_orgs で絞る(収録に無ければ results は空で、収録の一覧が返る)。countries と intl_orgs を両方"
    "渡すと、そのどちらかに当たる文書を返す。top_k は既定 5・上限 20。"
)
LIST_DESC = (
    "収録している主体(発行機関)と文書の一覧を返す(検索ではなく決定論の参照)。主体ごとに国または国際機関のコード・"
    "文書の数・期間・言語・文書種別・利用条件と、文書の題名・発行日・原文URL。引数なしで全部、countries(ISO3)・"
    "intl_orgs(EU・国際機関のコード)・orgs(発行機関のコード)で絞れる。ある国・機関の文書を収録しているかの確認と、"
    "「無い」の根拠に使う。検索の絞り込みに使える値(vocabulary)も返る。収録に無い値を渡すと found=false。"
)

log = get_logger("polyarchy.foreign.mcp")
mcp = MCPServer("polyarchy-foreign", instructions=INSTRUCTIONS, subscriptions=False)  # subscriptions=False＝一覧の変化の知らせを待つ口を受けない＝ツールは動いている間に変わらない
_svc = None
_JA = re.compile(r"[぀-ヿ一-鿿]")


def svc():
    global _svc
    if _svc is None:
        from foreign.core.search import ForeignSearch
        _svc = ForeignSearch()
    return _svc


def capture(tool: str, args: dict, n: int) -> None:
    """捕捉ログ（評価の燃料・30 日で削除）：ツール名・引数・件数・時刻（＋認証済みなら user_hash）。会話本文は取らない。"""
    from pathlib import Path

    from foreign.core.paths import QUERY_LOG
    from polyarchy_common.capture import append_record
    path = Path(os.getenv("FOREIGN_QUERY_LOG", str(QUERY_LOG)))
    if os.getenv("FOREIGN_QUERY_LOG", "") != "off":
        append_record(path, {"tool": tool, **{k: v for k, v in args.items() if v not in (None, [], "")},
                             "hits": n}, logger_name="polyarchy.foreign.capture")


def _tuple(x) -> tuple:
    if not x:
        return ()
    return tuple(x) if isinstance(x, (list, tuple)) else (x,)


@mcp.tool(name="search_foreign_policy_docs", title="海外政策文書DB：政策文書の検索", description=SEARCH_DESC,
          annotations=ToolAnnotations(title="海外政策文書DB：政策文書の検索", readOnlyHint=True, destructiveHint=False, openWorldHint=False))
def search_foreign_policy_docs(query: str, countries: list[str] | None = None, intl_orgs: list[str] | None = None,
                               orgs: list[str] | None = None, since: int | None = None, until: int | None = None,
                               langs: list[str] | None = None, doc_kinds: list[str] | None = None,
                               policy_tags: list[str] | None = None, top_k: int = 5) -> dict:
    from foreign.core import config
    from foreign.core.search import ForeignFilter
    s = svc()
    given = {"countries": _tuple(countries), "intl_orgs": _tuple(intl_orgs), "orgs": _tuple(orgs),
             "langs": _tuple(langs), "doc_kinds": _tuple(doc_kinds), "policy_tags": _tuple(policy_tags)}
    k = max(1, min(int(top_k or config.TOP_K), config.TOP_K_MAX))
    logged = {"query": query, "countries": countries, "intl_orgs": intl_orgs, "orgs": orgs, "since": since,
              "until": until, "langs": langs, "doc_kinds": doc_kinds, "policy_tags": policy_tags, "top_k": k}
    if bad := s.not_held(**given):   # 収録に無い国・機関など＝絞り込みを外して近い文書を返したりしない（fail-closed）
        capture("search_foreign_policy_docs", logged, 0)
        return {"query": query, "results": [], "error": "収録に無い値: " + "・".join(f"{a}={'/'.join(v)}" for a, v in bad.items()), "vocabulary": s.vocabulary(),
                "coverage_note": s.coverage_note()}
    flt = ForeignFilter(date_from=since, date_to=until, **given)
    hits = s.search(query, flt, top_k=k)
    capture("search_foreign_policy_docs", logged, len(hits))
    out = {"query": query, "results": [h.to_dict() for h in hits]}
    if not hits:
        out["coverage_note"] = s.coverage_note()
    elif _JA.search(query):   # 案内は返り値に置く（説明文を変えるとコネクタの作り直しが要る）
        langs_hit = sorted({h.meta["lang"] for h in hits})
        out["hint"] = (f"query が日本語。文書は原語（この結果は {'・'.join(langs_hit)}）＝同じ問を文書の言語に訳して"
                       "渡すと当たりやすい（固有名詞・数字・制度名は原語で）。")
    return out


@mcp.tool(name="list_foreign_orgs", title="海外政策文書DB：収録している主体と文書の一覧", description=LIST_DESC,
          annotations=ToolAnnotations(title="海外政策文書DB：収録している主体と文書の一覧", readOnlyHint=True, destructiveHint=False, openWorldHint=False))
def list_foreign_orgs(countries: list[str] | None = None, intl_orgs: list[str] | None = None,
                      orgs: list[str] | None = None) -> dict:
    s = svc()
    given = {"countries": _tuple(countries), "intl_orgs": _tuple(intl_orgs), "orgs": _tuple(orgs)}
    logged = {"countries": countries, "intl_orgs": intl_orgs, "orgs": orgs}
    if bad := s.not_held(**given):
        capture("list_foreign_orgs", logged, 0)
        return {"found": False, "orgs": [], "error": "収録に無い値: " + "・".join(f"{a}={'/'.join(v)}" for a, v in bad.items()), "vocabulary": s.vocabulary(),
                "coverage_note": s.coverage_note()}
    items = s.list_orgs(**given)
    capture("list_foreign_orgs", logged, len(items))
    return {"found": bool(items), "orgs": items, "vocabulary": s.vocabulary(),
            "note": "上の主体以外の国・国際機関の文書は未収録。日本の主体の文書は政策主張DB・審議会議事録DB。"}


def _health() -> dict:
    # 生き死にの判定＝専用の Qdrant（config.QDRANT_URL）へ live に count を取る（Qdrant の死亡を検出）。
    # 起動時に読んだ点数では Qdrant が落ちても ok のまま＝使わない。待ちは healthz の打ち切りより短く。
    from foreign.core import config
    from polyarchy_common.httplog import HEALTH_TIMEOUT_SECONDS
    from polyarchy_retrieval.qdrant import QdrantCorpusStore
    n = QdrantCorpusStore({config.COLLECTION: config.COLLECTION}, url=config.QDRANT_URL,
                          timeout=max(1, int(HEALTH_TIMEOUT_SECONDS))).count(config.COLLECTION)
    return {"ok": n > 0, "points": n, "collection": config.COLLECTION}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--http", action="store_true")
    ap.add_argument("--host", default=os.environ.get("MCP_HTTP_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("MCP_HTTP_PORT", "8770")))
    args = ap.parse_args()
    configure_quiet_logging()
    if args.http:
        from polyarchy_common.mcp_http import serve_streamable_http
        svc()  # 起動時に読み込む（最初の問を待たせない）
        serve_streamable_http(mcp, host=args.host, port=args.port, path=os.getenv("MCP_HTTP_PATH", "/mcp"),
                              tools_desc="tools=search_foreign_policy_docs,list_foreign_orgs",
                              logger_name="polyarchy.foreign.mcp", health_check=_health,
                              parallel_safe=True)   # ツールを同時に動かしても結果が同じ（foreign/eval/concurrency・同時の数は unit）
        return
    real = guard_stdout_for_stdio()
    from io import TextIOWrapper

    import anyio
    from mcp.server.stdio import stdio_server

    async def run():
        async with stdio_server(stdout=anyio.wrap_file(TextIOWrapper(real.buffer, encoding="utf-8"))) as (r, w):
            from polyarchy_common.mcp_http import run_session
            await run_session(mcp, r, w)
    anyio.run(run)


if __name__ == "__main__":
    sys.exit(main())
