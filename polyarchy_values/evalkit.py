"""
評価の実行部（どのコーパスでも同じ部分）。評価セット・起動するサーバ・登録簿・値ストアは各コーパスが渡す。

- 原典完全一致（`exact_match`）：実プロトコル（stdio）越しに lookup_statistic を叩く。
  - 正例：value が expected_value と**文字列として一致**し、source.accessor が source_locator の各キーと一致（＝原典の同じセルに戻れる）。
  - 負例：found=false かつ reason が期待どおり（近似で何かを返さない）。
  - 1 件でも外れたら FAIL（終了コード 1）。原典の改定で外れた場合は expected を人手で再確認して更新する（自動更新しない）。
  - 時間で壊れない作り方：負例で「収録の最終期より先」を問うときは、period を `@last+N`（その系列・地域の収録の最終期から
    N 期先）で書く。絶対の期で書くと、取得元が次の期を公表した日に必ず落ちる＝最終期より先の絶対の期は FAIL にする。
- 発見層の到達（`find_quality`）：「この語で引いたら目的の系列に到達できるか」。**到達**＝limit 内の series 行に居る、
  **または**返ってきたファミリーカードから series_id を機械的に組める（＝往復なしで lookup に進める）。
  status=pass のエントリが落ちたら FAIL（todo の未達は許容）。expect=zero は「本当に無い語」＝total 0 を期待
  （照合の弱め過ぎ・収録範囲との同期の検知）。判定は行・カードベース（total は使わない）。

- smoke の共通部（`check_tools`・`read_capture`）：どのコーパスでも同じ入口の契約＝ツールの顔ぶれ・`layer` の引数が無い・
  全ツールに title と読み取り専用の注釈／捕捉ログの読み取り。コーパスごとの問（どの系列で何を確かめるか）は各コーパスの smoke が持つ。

基準値・評価問はここに置かない（各コーパスの評価セットと README「品質の担保」）。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Optional

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from polyarchy_values.periods import parse, shift
from polyarchy_values.registry import Registry
from polyarchy_values.values import ValueStore


# ---------------------------------------------------------------- ゲート共通のクライアント部品

def server_params(module: str, *, cwd: Path, query_log_env: str, query_log_name: str) -> tuple[StdioServerParameters, Path]:
    """サーバ起動パラメータ（`python -m <module>`・cwd=リポ root・捕捉ログは一時ファイルへ）。返り値：(params, 捕捉ログのパス)。"""
    tmp_log = Path(tempfile.gettempdir()) / query_log_name
    params = StdioServerParameters(command=sys.executable, args=["-m", module], cwd=str(cwd),
                                   env={**os.environ, query_log_env: str(tmp_log)})
    return params, tmp_log


def payload(result) -> dict:
    """call_tool の結果から dict を取り出す（structuredContent 優先・無ければ text block の JSON）。"""
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        return sc
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if text:
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return {"_text": text}
    return {}


def read_jsonl(path: Path) -> list[dict]:
    """評価セット（1 行＝1 問・空行と `#` の行は読まない）。"""
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]


# ---------------------------------------------------------------- smoke の共通部（入口の契約）

# 値の厳密参照のサービスが公開するツール（名前順）。発見層 2 つ・参照層 2 つ・調査主体の一覧。
TOOL_NAMES = ["find_statistics", "list_datasets", "list_sources", "lookup_panel", "lookup_statistic"]


def check_tools(tools: list) -> bool:
    """公開ツールの顔ぶれ・`layer` の引数が無い・全ツールに title と読み取り専用の注釈（表示つき・戻り値＝合否）。
    tools＝`session.list_tools()` の tools。"""
    ok = True
    names = sorted(t.name for t in tools)
    print(f"[1] 公開ツール: {names}")
    ok &= names == TOOL_NAMES
    for t in tools:
        props = (t.input_schema or {}).get("properties", {})
        if any("layer" in p.lower() for p in props):
            print(f"    ✗ {t.name} に layer 引数がある"); ok = False
        # 入口の契約（ルート README §2）＝全ツールに title と readOnlyHint
        if not (t.annotations and t.annotations.read_only_hint and t.annotations.title
                and t.annotations.destructive_hint is False and t.annotations.open_world_hint is False) or not t.title:
            print(f"    ✗ {t.name} に title／注釈の title（annotations.title）／注釈の 3 つの明示（readOnlyHint=True・destructiveHint=False・openWorldHint=False）が無い"); ok = False
    print("    layer 引数: なし（機密は要求不可）・全ツールに title と readOnlyHint")
    return ok


def read_capture(path: Path) -> list[dict]:
    """捕捉ログ（1 行＝1 呼び出し）を読む。無ければ空。"""
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()] if path.exists() else []


# ---------------------------------------------------------------- 原典完全一致・fail-closed

def resolve_period(period: str, last: str) -> Optional[str]:
    """`@last+N` を収録の最終期 last から解決する（絶対の期はそのまま）。last が空なら None。"""
    if not period.startswith("@last+"):
        return period
    return shift(last, int(period.removeprefix("@last+"))) if last else None


async def exact_match(params: StdioServerParameters, pos: list[dict], neg: list[dict], store: ValueStore, *, where: str) -> int:
    """正例・負例を実サーバに流して合否を返す（0＝PASS・1＝FAIL）。where＝評価セットの置き場（空のときの案内）。"""
    if not pos and not neg:
        print(f"評価セットが空（{where}）"); return 1
    region0 = store.default_region
    print(f"=== 原典完全一致ゲート: 正例 {len(pos)}・負例 {len(neg)} ===")
    fails: list[str] = []
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for c in pos:
                r = payload(await session.call_tool("lookup_statistic", {"series_id": c["series_id"], "period": c["period"],
                                                                         "region": c.get("region", region0)}))
                ok = r.get("found") is True and str(r.get("value")) == str(c["expected_value"])
                acc = (r.get("source") or {}).get("accessor") or {}
                loc = c.get("source_locator") or {}
                ok_loc = all(str(acc.get(k)) == str(v) for k, v in loc.items())
                if c.get("expected_kind"):
                    ok_loc = ok_loc and r.get("kind") == c["expected_kind"]
                mark = "✓" if ok and ok_loc else "✗"
                print(f"  {mark} {c['id']}: {c['series_id']} {c['period']} 期待={c['expected_value']} 実際={r.get('value')} found={r.get('found')} locator={'一致' if ok_loc else '不一致'}")
                if not (ok and ok_loc):
                    fails.append(c["id"])
            for c in neg:
                ps = store.periods(c["series_id"], c.get("region", region0))
                last = ps[-1] if ps else ""
                period = resolve_period(c["period"], last)
                if period is None:
                    print(f"  ✗ {c['id']}: {c['period']} を解決できない（収録なし）"); fails.append(c["id"]); continue
                pl, pp = parse(last), parse(period)
                if (not c["period"].startswith("@") and c.get("reason") == "out_of_range" and pl and pp
                        and pp.sort_key() > pl.sort_key()):
                    print(f"  ✗ {c['id']}: {period} は収録の最終期 {last} より先＝次の公表で落ちる形。period を @last+N で書く")
                    fails.append(c["id"] + ":absolute_future"); continue
                r = payload(await session.call_tool("lookup_statistic", {"series_id": c["series_id"], "period": period,
                                                                         "region": c.get("region", region0)}))
                ok = r.get("found") is False and (not c.get("reason") or r.get("reason") == c["reason"])
                rel = f"（{c['period']}＝{period}）" if period != c["period"] else ""
                print(f"  {'✓' if ok else '✗'} {c['id']}{rel}: found={r.get('found')} reason={r.get('reason')}（期待 {c.get('reason')}）")
                if not ok:
                    fails.append(c["id"])
                if "value" in r:
                    print(f"  ✗ {c['id']}: found=false なのに value を含む"); fails.append(c["id"] + ":value")
    print("=" * 60)
    if fails:
        print(f"総合: FAIL ✗ {len(fails)} 件: {fails}")
        return 1
    print(f"総合: PASS ✅（正例 {len(pos)} 完全一致・負例 {len(neg)} fail-closed）")
    return 0


# ---------------------------------------------------------------- 発見層の到達

def family_member_ids(reg: Registry, card: dict) -> set[str]:
    """ファミリーカードから機械的に組める series_id の集合（＝利用側が往復なしで到達できる範囲）。"""
    axis = card.get("axis", "dims")
    if axis == "freq":
        return {x["series_id"] for x in card.get("freqs", [])}
    if axis == "variant":
        pat = card.get("id_pattern", "")
        return {pat.replace("{item}", it["slug"]) for it in card.get("items", [])}
    # dims 軸：カードは id_pattern＋dims 語彙＝メンバーは同一 dataset+measure+freq の細分（畳み時の定義と同じ）
    return {x.series_id for x in reg.series.values()
            if x.dataset == card.get("dataset") and x.measure == card.get("measure")
            and x.freq == card.get("freq") and reg._specificity(x) > 0}


def check(reg: Registry, e: dict) -> tuple[bool, str]:
    """1 エントリの判定。返り値＝(成功?, 診断メモ)。"""
    facets = {k: v for k, v in (e.get("facets") or {}).items() if v}
    rows, fams, total = reg.search_collapsed(e["query"], limit=int(e.get("limit", 20)), **facets)
    if e.get("expect") == "zero":
        return total == 0, f"total={total}（0 を期待）"
    ids = {s.series_id for s in rows}
    via_card: set[str] = set()
    for f in fams:
        via_card |= family_member_ids(reg, f)
    missing = [t for t in e["targets"] if t not in ids and t not in via_card]
    how = "・".join(("行" if t in ids else "カード") for t in e["targets"] if t not in missing)
    return not missing, (f"未到達 {missing}（rows {len(rows)}・cards {len(fams)}・total {total}）" if missing
                        else f"到達（{how}）")


def find_quality(reg: Registry, entries: list[dict], *, verbose: bool, where: str) -> int:
    """全エントリを判定して合否を返す（0＝pass エントリ全て到達・1＝pass エントリに脱落あり）。where＝評価セットの置き場。"""
    if not entries:
        print(f"評価セットが空（{where}）", file=sys.stderr)
        return 1
    n_ok = n_pass_fail = n_todo_fail = 0
    for e in entries:
        ok, memo = check(reg, e)
        locked = e.get("status") == "pass"
        if ok:
            n_ok += 1
        elif locked:
            n_pass_fail += 1
        else:
            n_todo_fail += 1
        if verbose or not ok:
            mark = "✓" if ok else ("✗" if locked else "△")
            print(f"  {mark} [{e.get('status','todo')}] {e['id']}: {e['query']!r} {memo}")
    n = len(entries)
    print("=" * 60)
    print(f"到達率: {n_ok}/{n}（{100.0 * n_ok / n:.1f}%）＝pass 脱落 {n_pass_fail}・todo 未達 {n_todo_fail}（△＝RED のまま追加された改善対象）")
    if n_pass_fail:
        print("総合: FAIL ✗（status=pass のエントリが脱落＝発見層の回帰）")
        return 1
    print("総合: PASS ✅（pass エントリは全て到達。todo の未達は改善対象として許容）")
    return 0
