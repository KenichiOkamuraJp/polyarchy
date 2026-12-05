"""
intlstats MCP スモークテスト（実プロトコル越し・クレジット0）。

固定する契約（登録簿が空でも、系列が入った後でも成り立つもの＝箱の自動適用もこれを回す）：
1. 公開ツールが [list_datasets, find_statistics, lookup_statistic, lookup_panel, list_sources] であり、どれにも layer 引数が無い・
   全ツールに title と読み取り専用の注釈
2. **国（region）は必須**＝lookup_statistic・lookup_panel の引数に既定値が無く、省いた呼び出しは受け付けない（値を返さない）。
   `scope` の引数は無い（全部が海外）
3. 未登録の系列を lookup すると **found=false・unknown_series**（近似で何かを返さない＝fail-closed）
4. 発見層は該当なしで count=0・目録と調査主体の一覧は登録簿の中身と同じ数
5. stdout がプロトコル以外で汚れていない（stdio 越しに JSON-RPC が壊れず往復できること自体が証明）
6. 捕捉ログ（INTLSTATS_QUERY_LOG）に fail-closed の記録が残る

系列ごとの値の確認（どの系列で何を確かめるか）は `exact_match`・`find_quality` と、系列を移す段でここに足す問が持つ。

実行（リポジトリ root）：  python -m intlstats.eval.mcp_smoke
"""
import asyncio

from mcp import ClientSession
from mcp.client.stdio import stdio_client

from polyarchy_values import evalkit

from intlstats.core.registry import default_registry
from intlstats.eval._client import payload as _payload, server_params


async def main() -> int:
    params, tmp_log = server_params("polyarchy_intlstats_smoke_qlog.jsonl")
    tmp_log.unlink(missing_ok=True)
    reg = default_registry()
    n_datasets, n_orgs = len(reg.catalog()), len({s.org for s in reg.series.values()})
    print("=== intlstats MCP スモークテスト開始（stdio 越しに intlstats.serving.mcp_server へ接続）===")
    print(f"    登録簿: {len(reg.series)} 系列・{n_datasets} dataset・{n_orgs} 機関")
    ok = True
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            tools = (await session.list_tools()).tools
            ok &= evalkit.check_tools(tools)                                                         # [1]
            head = (init.instructions or "")[:60]
            print(f"    サーバの説明の先頭: {head}…")
            ok &= "国際機関・外国政府" in head                                                         # 先頭で範囲を言う

            by_name = {t.name: t.input_schema or {} for t in tools}
            req = {n: set(s.get("required") or []) for n, s in by_name.items()}
            props = {n: set((s.get("properties") or {})) for n, s in by_name.items()}
            print(f"[2] 必須の引数: lookup_statistic={sorted(req['lookup_statistic'])} lookup_panel={sorted(req['lookup_panel'])}")
            ok &= req["lookup_statistic"] == {"series_id", "period", "region"} and req["lookup_panel"] == {"period", "region"}
            ok &= not any("scope" in p for p in props.values())
            for name, args in (("lookup_statistic", {"series_id": "nonexistent.series.x.a.cty", "period": "2024"}),
                               ("lookup_panel", {"period": "2024", "series_ids": ["nonexistent.series.x.a.cty"]})):
                res = await session.call_tool(name, args)
                body = _payload(res)
                refused = bool(res.is_error) and "found" not in body and "value" not in body and "values" not in body
                print(f"[2b] region を省いた {name}: 受け付けない={refused}")
                ok &= refused

            r = _payload(await session.call_tool("lookup_statistic",
                                                 {"series_id": "nonexistent.series.x.a.cty", "period": "2024", "region": "USA"}))
            print(f"[3] 未登録系列の参照: found={r.get('found')} reason={r.get('reason')}")
            ok &= r.get("found") is False and r.get("reason") == "unknown_series" and "value" not in r
            r = _payload(await session.call_tool("lookup_panel", {"period": "2024", "region": "USA",
                                                                  "series_ids": ["nonexistent.series.x.a.cty"]}))
            print(f"[3b] lookup_panel 全滅: found={r.get('found')} reason={r.get('reason')}")
            ok &= r.get("found") is False and r.get("reason") == "no_values_in_panel" and not r.get("values")

            r = _payload(await session.call_tool("find_statistics", {"query": "存在しない統計XYZ"}))
            print(f"[4] 発見層（該当なし）: count={r.get('count')} layer={r.get('layer')}")
            ok &= r.get("count") == 0 and "region" in (r.get("hint") or "")
            r = _payload(await session.call_tool("list_datasets", {}))
            print(f"[4b] list_datasets: {r.get('count')} datasets（登録簿 {n_datasets}・値を含まない: {all('value' not in d for d in r.get('datasets') or [])}）")
            ok &= r.get("count") == n_datasets and all("value" not in d for d in r.get("datasets") or [])
            r = _payload(await session.call_tool("list_sources", {}))
            print(f"[4c] list_sources: {len(r.get('sources') or [])} org（登録簿 {n_orgs}）")
            ok &= isinstance(r.get("sources"), list) and len(r["sources"]) == n_orgs

    rows = evalkit.read_capture(tmp_log)
    print(f"[6] 捕捉ログ: {len(rows)} 行（found=false の記録: {sum(1 for x in rows if x.get('found') is False)}）")
    ok &= len(rows) >= 2 and any(x.get("found") is False and x.get("reason") == "unknown_series" for x in rows)
    src_rows = [x for x in rows if x.get("tool") == "list_sources"]
    ok &= bool(src_rows) and all(isinstance(x.get("result_count"), int) for x in src_rows)
    print("=" * 60)
    print("総合: PASS ✅（疎通・fail-closed・国は必須・層公開固定・stdout クリーン・捕捉配線）" if ok else "総合: FAIL ✗")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
