"""
海外統計DB の単体の検査（外部に出ない・クレジット0）。

固定すること：
1. 語彙の宣言：コーパス ID・層・`scope` の欄が無い・地域の粒度は国だけ・国コードは ISO 3166-1 の 3 文字・国の一覧は系列ごとに必須
2. 登録簿の書き出しと読み込み：組で書き、読むと同じ系列に戻る・共有の表を片方だけ変えると読まない
3. 「探す・引く」：テストの中だけの小さな登録簿と値で、発見層の到達・値の完全一致・値が無いときの理由
   （期の表記違い・範囲の外・地域なし・国を省いた・未登録）・パネル。**近い国・近い期の値を返さない**
4. 目録・調査主体の一覧・検索・ヘルスチェックは値を 1 件も抱えない（値を引いた系列だけ抱える）
5. 既定の登録簿（git で追跡する生成物）が、定義（seed_registry）から作り直したものと 1 バイトも違わない
6. 統計参照DB（`stats`）を読み込まない

実行（リポジトリ root）：  python -m intlstats.eval.test_core
"""
from __future__ import annotations

import dataclasses
import logging
import sys
import tempfile
from pathlib import Path

from polyarchy_values.values import ValueRecord, write_values

from intlstats.core.paths import INTLSTATS_DIR, REGISTRY_PATH
from intlstats.core.registry import Registry, Series, default_registry, shared_path
from intlstats.core.values import ValueStore

# テストの中だけの系列（実在の統計ではない＝値も架空。登録簿には入れない）
_BASE = dict(org="oecd", source_url="https://example.org/t", accessor={"type": "test"}, unit="％", freq="a",
             granularity="暦年", dataset="tst", stat_name="検査用の統計", table_title="検査用の表", date="2026-01-01",
             first_period="2019", last_period="2021", region_codes=("USA", "DEU"))
S_GROWTH = Series(series_id="oecd.tst.growth.a.cty", title="実質成長率（検査用）", measure="growth", **_BASE)
S_PRICE = Series(series_id="oecd.tst.price.a.cty", title="物価上昇率（検査用）", measure="price", **_BASE)


def _records(sid: str) -> list[ValueRecord]:
    rows = [("2019", "USA", "2.3"), ("2020", "USA", "-2.8"), ("2021", "USA", "5.9"), ("2020", "DEU", "-3.8")]
    return [ValueRecord(series_id=sid, period=p, region=r, value=v, status="", vintage="2026-01", retrieved_at="2026-01-01",
                        accessor={"type": "test", "cell": f"{r}/{p}"}) for p, r, v in rows]


def _service(tmp: Path):
    from intlstats.serving.mcp_server import IntlStatsService
    Registry.write(tmp / "series.jsonl", [S_GROWTH, S_PRICE], command="t", definition="t")   # 本番と同じ道＝書いて読む
    reg = Registry.load(tmp / "series.jsonl")
    write_values(tmp / "values", S_GROWTH.series_id, _records(S_GROWTH.series_id))
    captured: list[dict] = []
    return IntlStatsService(reg, ValueStore(tmp / "values"), capture=captured.append, log=logging.getLogger("t.intlstats")), captured


def test_vocabulary() -> None:
    p = S_GROWTH.payload()
    assert p["corpus"] == "intlstats" and p["layer"] == "公開" and "scope" not in p, p
    assert p["region_level"] == "cty" and p["org_name"] == "OECD", p
    assert S_GROWTH.violations() == [], S_GROWTH.violations()

    def bad(**kw) -> str:
        return " / ".join(dataclasses.replace(S_GROWTH, **kw).violations())
    assert "region_codes: 空" in bad(region_codes=())                       # 既定の国は無い＝必ず書く
    for code in ("JP", "usa", "EU27", "USAX", ""):
        assert "ISO 3166-1" in bad(region_codes=("USA", code)), code        # 2 文字・小文字・数字入り・4 文字・空
    assert "region_level: 語彙外" in bad(region_level="") and "region_level: 語彙外" in bad(region_level="pref")
    assert "sector: 語彙外" in bad(sector="対外・国際")                     # 部門の語彙は未定＝書くと落ちる
    assert ValueStore(Path("/nonexistent")).default_region == ""            # 国を省いた参照はどの国にも当たらない


def test_registry_roundtrip() -> None:
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "series.jsonl"
        Registry.write(path, [S_GROWTH, S_PRICE], command="t", definition="t")
        reg = Registry.load(path)
        assert list(reg.series) == [S_GROWTH.series_id, S_PRICE.series_id]
        got = reg.series[S_GROWTH.series_id]                               # 機関の表示名は書き出しのときに入る
        assert type(got) is Series and got == dataclasses.replace(S_GROWTH, org_name="OECD"), got
        # 共有の表を片方だけ変えると読まない（組は sha256 で照合）
        sp = shared_path(path)
        sp.write_text(sp.read_text(encoding="utf-8").replace("検査用の表", "別の表"), encoding="utf-8")
        try:
            Registry.load(path)
        except ValueError as e:
            assert "sha256" in str(e), e
        else:
            raise AssertionError("共有の表を変えても読めてしまう")
        # 違反する系列は書かない（何も書かずに例外）
        path2 = Path(d) / "x" / "series.jsonl"
        try:
            Registry.write(path2, [dataclasses.replace(S_GROWTH, region_codes=("JP",))], command="t", definition="t")
        except ValueError:
            assert not path2.exists()
        else:
            raise AssertionError("違反する系列を書いてしまう")


def test_find_and_lookup() -> None:
    with tempfile.TemporaryDirectory() as d:
        svc, captured = _service(Path(d))
        sid = S_GROWTH.series_id
        r = svc.find_statistics("成長率")
        assert r["count"] == 1 and r["series"][0]["series_id"] == sid and r["series"][0]["has_values"] is True, r
        assert r["series"][0]["region_codes"] == ["USA", "DEU"] and "scope" not in r["series"][0]
        r = svc.find_statistics("アメリカ 成長率")                          # 国名を検索語に入れると 0 件＝国は region へ、と案内
        assert r["count"] == 0 and "region" in r["hint"] and r["matched_tokens"] == {"アメリカ": 0, "成長率": 1}, r

        ok = svc.lookup_statistic(sid, "2020", "USA")
        assert ok["found"] is True and ok["value"] == "-2.8" and ok["region"] == "USA", ok       # 公表どおりの文字列
        assert ok["source"]["accessor"]["cell"] == "USA/2020" and ok["source"]["org_name"] == "OECD", ok["source"]
        assert svc.lookup_statistic(sid, "2020", "DEU")["value"] == "-3.8"
        rng = svc.lookup_statistic(sid, "2019..2021", "USA")
        assert rng["found"] is True and [v["value"] for v in rng["values"]] == ["2.3", "-2.8", "5.9"], rng

        def nf(period: str, region: str, s: str = sid) -> dict:
            x = svc.lookup_statistic(s, period, region)
            assert x["found"] is False and "value" not in x and "values" not in x, x
            return x
        assert nf("FY2020", "USA")["reason"] == "period_format"            # 暦年の系列に年度の表記
        assert nf("2021", "DEU")["reason"] == "out_of_range"               # DEU は 2020 だけ＝USA の 2021 を返さない
        assert nf("2019..2019", "DEU")["reason"] == "out_of_range"
        assert nf("2030", "USA")["reason"] == "out_of_range"
        x = nf("2020", "JPN")                                              # 持っていない国＝近い国の値を返さない
        assert x["reason"] == "region_not_available" and "USA" in x["hint"], x
        x = nf("2020", "")                                                 # 国を省いた（空）＝どの国にも当たらない
        assert x["reason"] == "region_not_available" and "必須" in x["hint"], x
        assert nf("2020", "JP")["reason"] == "region_not_available"        # 2 文字のコードは読み替えない
        assert nf("2020", "USA", S_PRICE.series_id)["reason"] == "no_values"
        assert nf("2020", "USA", "oecd.tst.nosuch.a.cty")["reason"] == "unknown_series"

        p = svc.lookup_panel("2019..2021", [sid, S_PRICE.series_id, "oecd.tst.nosuch.a.cty"], None, None, "USA", True)
        assert p["found"] is True and p["values"] == {sid: {"2019": "2.3", "2020": "-2.8", "2021": "5.9"}}, p
        assert {e["series_id"]: e["reason"] for e in p["errors"]} == {S_PRICE.series_id: "no_values",
                                                                     "oecd.tst.nosuch.a.cty": "unknown_series"}, p["errors"]
        cat = svc.list_datasets(None, None)
        assert cat["count"] == 1 and cat["datasets"][0]["dataset"] == "tst" and "scopes" not in cat, cat
        assert cat["datasets"][0]["period_range"] == {"first": "2019", "last": "2021", "note": cat["datasets"][0]["period_range"]["note"]}
        assert svc.list_sources()["sources"] == [{"code": "oecd", "org_name": "OECD", "series_count": 2, "with_values": 1}]
        # 捕捉ログ：呼び出しごとに 1 行・国も残る
        looks = [c for c in captured if c.get("tool") == "lookup_statistic"]
        assert len(looks) == 12 and {c["region"] for c in looks} == {"USA", "DEU", "JPN", "JP", ""}, len(looks)


def test_listing_holds_no_values() -> None:
    """目録・調査主体の一覧・検索・ヘルスチェックは、値を 1 件も抱えない（全系列をなめる入口＝抱えるとメモリが値の全量になる）。"""
    from intlstats.serving.mcp_server import _health_check
    with tempfile.TemporaryDirectory() as d:
        svc, _captured = _service(Path(d))
        store, sid = svc.store, S_GROWTH.series_id
        assert svc.find_statistics("成長率")["count"] == 1
        cat = svc.list_datasets(None, None)
        assert cat["datasets"][0]["period_range"]["first"] == "2019" and cat["datasets"][0]["period_range"]["last"] == "2021", cat
        assert svc.list_sources()["sources"][0]["with_values"] == 1
        assert _health_check(svc.registry, store)() == {"ok": True, "registry_series": 2, "with_values": 1}
        assert store.held_records == 0, store.held_records
        # 期の両端は国ごと。国を省く（空）とどの国にも当たらない
        assert store.period_bounds(sid, "USA") == ("2019", "2021") and store.period_bounds(sid, "DEU") == ("2020", "2020")
        assert store.period_bounds(sid, "JPN") is None and store.period_bounds(sid) is None and store.last_period(sid) == "2021"
        assert store.last_period(S_PRICE.series_id) == "" and store.held_records == 0
        # 値を引くと、その系列だけ抱える
        assert svc.lookup_statistic(sid, "2020", "USA")["value"] == "-2.8" and store.held_records == 4, store.held_records


def test_default_registry_matches_definition() -> None:
    from intlstats.ingest import seed_registry
    reg = default_registry()
    assert len(reg.series) == len(seed_registry.build())
    assert all(type(s) is Series and not s.violations() for s in reg.series.values())
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / REGISTRY_PATH.name
        import contextlib
        import io
        with contextlib.redirect_stdout(io.StringIO()):
            seed_registry.main(path)
        for a, b in ((path, REGISTRY_PATH), (shared_path(path), shared_path(REGISTRY_PATH))):
            assert a.read_bytes() == b.read_bytes(), f"{b.name} が定義から作り直したものと違う（python -m intlstats.ingest.seed_registry）"


def test_does_not_read_stats() -> None:
    import re
    import intlstats.serving.mcp_server  # noqa: F401
    assert not [m for m in sys.modules if m == "stats" or m.startswith("stats.")], "統計参照DB を読み込んでいる"
    bad = [str(f.relative_to(INTLSTATS_DIR)) for f in INTLSTATS_DIR.rglob("*.py")
           if re.search(r"^\s*(?:from|import) stats\b", f.read_text(encoding="utf-8"), re.M)]
    assert not bad, bad


TESTS = (
    ("語彙の宣言（コーパス ID・国の粒度・国コードの形・国の一覧は必須）", test_vocabulary),
    ("登録簿を組で書いて読む・片方だけ変えると読まない・違反は書かない", test_registry_roundtrip),
    ("探す・引く（値の完全一致・理由コード・近い国や期を返さない・パネル・捕捉）", test_find_and_lookup),
    ("目録・一覧・検索・ヘルスチェックは値を抱え込まない", test_listing_holds_no_values),
    ("既定の登録簿が定義から作り直したものと同じ", test_default_registry_matches_definition),
    ("統計参照DB を読み込まない", test_does_not_read_stats),
)


def main() -> int:
    fails = 0
    for name, fn in TESTS:
        try:
            fn()
            print(f"  ✓ {name}")
        except AssertionError as e:
            fails += 1
            print(f"  ✗ {name}: {e}")
    print("=" * 60)
    print(f"総合: PASS ✅（検査 {len(TESTS)}）" if not fails else f"総合: FAIL ✗（{fails}/{len(TESTS)}）")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
