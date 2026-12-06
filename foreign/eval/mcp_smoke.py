"""
MCP サーバのスモーク：ツールが 2 本・読み取り専用の注記・検索と一覧が返り値の契約どおり・fail-closed。

    python -m foreign.eval.mcp_smoke

fail-closed（開発計画 §4 の N1〜N3 ほか＝anchor_questions.json の negatives）：収録に無い国・機関で絞った問、期間に
文書の無い問は、results が空で、収録の一覧（coverage_note）が返る（絞り込みを外して近い文書を返さない）。
"""
import asyncio
import json
import os
import re
import sys

os.environ.setdefault("FOREIGN_QUERY_LOG", "off")  # スモークの問を捕捉ログに混ぜない

from foreign.core.paths import EVAL_DIR
from foreign.serving import mcp_server as srv

NEED_KEYS = {"country", "intl_org", "org", "org_name", "doc_id", "title", "date", "doc_kind", "lang", "source_url",
             "text", "policy_tags", "license", "score", "notes"}
ORG_KEYS = {"org", "name", "country", "intl_org", "license", "documents", "period", "languages", "doc_kinds", "docs"}


def main() -> int:
    from polyarchy_common.logsetup import configure_quiet_logging
    configure_quiet_logging()
    bad = []
    tools = asyncio.run(srv.mcp.list_tools())
    names = sorted(t.name for t in tools)
    if names != ["list_foreign_orgs", "search_foreign_policy_docs"]:
        bad.append(f"ツール {names}")
    for t in tools:
        if not (t.annotations and t.annotations.read_only_hint and t.annotations.title
                and t.annotations.destructive_hint is False and t.annotations.open_world_hint is False) or not t.title:
            bad.append(f"{t.name} に title／注釈の title（annotations.title）／注釈の 3 つの明示（readOnlyHint=True・destructiveHint=False・openWorldHint=False）が無い")
        if "layer" in (t.input_schema.get("properties") or {}):
            bad.append(f"{t.name} に layer 引数がある（公開固定に反する）")

    # 国・発行機関・文書は説明文に列挙しない＝説明文にコードが無く、返り値（vocabulary・coverage_note）に収録の全部があること。
    s = srv.svc()
    vocab, note, cov = s.vocabulary(), s.coverage_note(), s.coverage()
    defs = srv.INSTRUCTIONS + srv.SEARCH_DESC + srv.LIST_DESC
    doc_ids = [d["doc_id"] for o in cov.values() for d in o["docs"]]
    listed = sorted(c for c in vocab["countries"] + vocab["orgs"] + doc_ids if re.search(rf"(?<![A-Za-z_]){c}(?![A-Za-z_])", defs))
    if listed:
        bad.append(f"説明文に国・発行機関・文書のコード {listed}（足すたびにコネクタの作り直しが要る形になる）")
    if missing := sorted(o for o in vocab["orgs"] if f"・{o}・" not in note):
        bad.append(f"coverage_note に無い発行機関 {missing}")

    r = srv.search_foreign_policy_docs("What are the pillars of the UK National Space Strategy?", top_k=5)
    if len(r["results"]) != 5:
        bad.append(f"検索が {len(r['results'])} 件（5 件のはず）")
    if "hint" in r:
        bad.append("英語の問に、文書の言語で渡す案内が付いた")
    for h in r["results"]:
        if NEED_KEYS - set(h):
            bad.append(f"返り値に欠け {NEED_KEYS - set(h)}")
            break
        if not h["text"] or not h["source_url"].startswith("https://") or h["license"].get("grade") not in ("◎", "○", "△") \
                or not h["license"].get("terms") or bool(h["country"]) == bool(h["intl_org"]):
            bad.append(f"返り値の中身が契約と違う: {h['doc_id']}")
        if ("page" in h) == ("section" in h) or ("page" in h and not h["source_url"].endswith(f"#page={h['page']}")):
            bad.append(f"頁（PDF）か場所の見出し（HTML）のどちらか一方、のはず: {h['doc_id']}")
    ja = srv.search_foreign_policy_docs("英国の国家宇宙戦略の柱は何か", top_k=3)
    if not ja["results"] or "hint" not in ja:
        bad.append("日本語の問に、文書の言語で渡す案内（hint）が付かない")
    if len(srv.search_foreign_policy_docs("space", top_k=100)["results"]) > 20:
        bad.append("top_k の上限 20 を超えて返した")

    de = srv.search_foreign_policy_docs("Handlungsfelder der Raumfahrtstrategie", countries=["DEU"], top_k=5)
    if not de["results"] or any(h["country"] != "DEU" or h["lang"] != "de" for h in de["results"]):
        bad.append("countries=DEU の絞り込みに別の国・別の言語が混じった（または空）")
    eu = srv.search_foreign_policy_docs("collision avoidance space services", intl_orgs=["EU"], doc_kinds=["法案"], top_k=5)
    if not eu["results"] or any(h["intl_org"] != "EU" or h["country"] or not h["notes"] or not h.get("section")
                                for h in eu["results"]):
        bad.append("intl_orgs=EU の結果が契約と違う（国の欄が空・提案の段階の注記・場所の見出し）")

    negs = json.load(open(EVAL_DIR / "anchor_questions.json", encoding="utf-8"))["negatives"]
    for n in negs:
        got = srv.search_foreign_policy_docs(n["query"], **n["args"])
        if got["results"] or n["note_contains"] not in got.get("coverage_note", ""):
            bad.append(f"{n['id']}: fail-closed でない（{len(got['results'])} 件・coverage_note に「{n['note_contains']}」が"
                       f"{'ある' if n['note_contains'] in got.get('coverage_note', '') else '無い'}）")
    if not srv.search_foreign_policy_docs("x", doc_kinds=["no_such_kind"]).get("vocabulary"):
        bad.append("語彙に無い文書種別を受け付けた")

    lst = srv.list_foreign_orgs()
    if not lst.get("found") or {o["org"] for o in lst["orgs"]} != set(vocab["orgs"]) or lst.get("vocabulary") != vocab:
        bad.append("list_foreign_orgs が収録の全部を返さない")
    for o in lst["orgs"]:
        if ORG_KEYS - set(o) or not o["docs"] or o["documents"] != len(o["docs"]) + o.get("docs_omitted", 0):
            bad.append(f"一覧の主体 {o.get('org')} が契約と違う")
    one = srv.list_foreign_orgs(countries=vocab["countries"][:1])
    if not one["found"] or any(o["country"] != vocab["countries"][0] for o in one["orgs"]):
        bad.append("list_foreign_orgs の国の絞り込み")
    if srv.list_foreign_orgs(countries=["FRA"]).get("found") is not False:
        bad.append("収録に無い国で found が false にならない")
    n_docs = sum(o["documents"] for o in lst["orgs"])
    print(f"[mcp_smoke] ツール {names}・検索 {len(r['results'])} 件・一覧 {len(lst['orgs'])} 主体 {n_docs} 文書・"
          f"fail-closed {len(negs)} 問・取り違え {len(bad)}")
    for b in bad:
        print("  ✗", b)
    print("PASS" if not bad else "FAIL")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
