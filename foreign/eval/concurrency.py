"""
同時実行のゲート：ツールを同時に動かしても、1 本ずつ動かしたときと結果が同じ。

待受（`polyarchy_common.mcp_http`）は、本サービスのツールを N 本まで同時に別のスレッドで動かす（N＝unit の
MCP_TOOL_CONCURRENCY）。検索の部品が呼び出しをまたいで状態を共有していると、同時に動いた呼び出しが互いの条件を
取り違え、黙って別の結果を返す。本ゲートは本番と同じツールの関数を、アンカーの評価問から作った呼び出しの列で
2 通りに流して突き合わせる：① 1 本ずつ（順に）② 同時に CONCURRENCY 本（順を混ぜて・スレッドで）。
アンカーの問の全部（日本語・英語・独語の版＝絞り込みなし）・正解の文書の国／国際機関・言語・文書種別で絞った問・
収録に無い国で絞った問（fail-closed）・収録の一覧（list_foreign_orgs）を混ぜる。
突き合わせは返り値の全体（点数は小数 4 桁に丸める）。捕捉ログは一時ファイルへ＝全部の呼び出しの行が欠けず、
どの行も 1 行の JSON として読める。

合否は終了コード（release.sh のゲート）：全部の呼び出しが同じ・捕捉ログの行が全部そろうときだけ 0。

実行（手元の専用 Qdrant が前提＝foreign/CLAUDE.md）：
    python -m foreign.eval.concurrency
"""
import json
import os
import random
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_TMP_LOG = Path(tempfile.gettempdir()) / "polyarchy_foreign_concurrency_qlog.jsonl"
os.environ["FOREIGN_QUERY_LOG"] = str(_TMP_LOG)                    # 捕捉ログは一時ファイルへ（本番の燃料を汚さない）

CONCURRENCY = int(os.environ.get("CONCURRENCY_GATE_N", "3"))   # 箱の unit と同じ数（deploy/systemd/polyarchy-foreign.service）


def _round(x):
    if isinstance(x, float):
        return round(x, 4)
    if isinstance(x, dict):
        return {k: _round(v) for k, v in x.items()}
    if isinstance(x, list):
        return [_round(v) for v in x]
    return x


def calls() -> list[tuple[str, dict]]:
    from foreign.core.paths import EVAL_DIR
    data = json.loads((EVAL_DIR / "anchor_questions.json").read_text(encoding="utf-8"))
    s = __import__("foreign.serving.mcp_server", fromlist=["svc"]).svc()
    where = {d["doc_id"]: (o, d) for o in s.coverage().values() for d in o["docs"]}   # 文書 → 主体と文書（索引から）
    out: list[tuple[str, dict]] = []
    n = 0
    for q in data["questions"]:
        o, d = where[q["doc_id"]]
        for lang in ("ja", "en", "de"):
            if lang not in q:
                continue
            out.append(("search_foreign_policy_docs", {"query": q[lang], "top_k": 5 + n % 3 * 5}))
            side = {"countries": [o["country"]]} if o["country"] else {"intl_orgs": [o["intl_org"]]}
            if n % 3 == 0:
                out.append(("search_foreign_policy_docs", {"query": q[lang], **side, "langs": [d["lang"]]}))
            elif n % 3 == 1:
                out.append(("search_foreign_policy_docs", {"query": q[lang], "doc_kinds": [d["doc_kind"]],
                                                           "since": int(d["date"][:4]) * 10000 + 101}))
            else:
                out.append(("search_foreign_policy_docs", {"query": q[lang], "orgs": [o["org"]],
                                                           "policy_tags": d["policy_tags"][:1]}))
            n += 1
    out += [("search_foreign_policy_docs", {"query": x["query"], **x["args"]}) for x in data["negatives"]]
    out.append(("list_foreign_orgs", {}))
    out += [("list_foreign_orgs", {"countries": [c]}) for c in s.vocabulary()["countries"]]
    out += [("list_foreign_orgs", {"intl_orgs": [c]}) for c in s.vocabulary()["intl_orgs"]]
    return out


def main() -> int:
    from foreign.serving import mcp_server as srv
    from polyarchy_common.logsetup import configure_quiet_logging

    configure_quiet_logging()
    _TMP_LOG.unlink(missing_ok=True)
    srv.svc()                                                   # 本番の待受と同じく、先に読み込む
    fns = {t.name: t.fn for t in srv.mcp._tool_manager.list_tools()}
    cs = calls()

    def run(i: int):
        name, args = cs[i]
        return i, _round(json.loads(json.dumps(fns[name](**{k: v for k, v in args.items() if v is not None}),
                                               ensure_ascii=False, default=str)))

    t0 = time.monotonic()
    serial = dict(run(i) for i in range(len(cs)))
    t1 = time.monotonic()
    order = list(range(len(cs)))
    random.Random(20261014).shuffle(order)
    with ThreadPoolExecutor(max_workers=CONCURRENCY) as ex:
        conc = dict(ex.map(run, order))
    t2 = time.monotonic()

    diff = [i for i in range(len(cs)) if serial[i] != conc[i]]
    lines = _TMP_LOG.read_text(encoding="utf-8").splitlines() if _TMP_LOG.exists() else []
    bad_lines = 0
    for ln in lines:
        try:
            json.loads(ln)
        except json.JSONDecodeError:
            bad_lines += 1
    kinds = {n: sum(1 for c in cs if c[0] == n) for n in fns}
    print(f"[同時実行] {srv.svc().collection}: 呼び出し {len(cs)} 本（{'・'.join(f'{k} {v}' for k, v in kinds.items() if v)}）"
          f"・1 本ずつ {t1 - t0:.1f} 秒・同時 {CONCURRENCY} 本 {t2 - t1:.1f} 秒")
    print(f"結果の食い違い {len(diff)} 本・捕捉ログ {len(lines)} 行（期待 {2 * len(cs)}）・壊れた行 {bad_lines}")
    for i in diff[:10]:
        print(f"  ✗ {cs[i][0]} {json.dumps(cs[i][1], ensure_ascii=False)[:120]}")
    ok = not diff and len(lines) == 2 * len(cs) and bad_lines == 0
    print("PASS" if ok else "FAIL")
    _TMP_LOG.unlink(missing_ok=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
