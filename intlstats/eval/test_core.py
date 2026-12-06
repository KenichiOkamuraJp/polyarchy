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
7. 収録した系列の宣言：系列の数の下限・部門は語彙の内で定義の表どおり・全系列に再配布条件・ID が自分の欄に分かれる・
   期の定義の宣言に漏れが無い・dims の語彙と並び・国内の系列に触れる文には「統計参照DB」を添える
8. 更新の配線の網羅：登録済みの取得元の型は、定型更新（refresh）と鮮度確認（freshness）の両方に配線されている
9. 評価セット：問の数の下限・正例は国を書く・中身が入れ替わる期を絶対の期で問わない
10. 実データ（値ストアがあるとき）：目録・一覧・検索・ヘルスチェックは値を抱えない・目録の収録期間は全部を読んだ範囲と同じ
11. **サービスをまたぐ検査**：OECD STAN の日本の付加価値（対応が「一致」と宣言した活動）＝統計参照DB の国民経済計算
    （経済活動別）の値。統計参照DB の**値のファイルをデータとして読む**（ソースは読まない・import しない）

値ストアや統計参照DB の値のファイルが手元に無いと 10・11 は飛ばす（SKIP）。`INTLSTATS_TEST_STRICT=1`（release.sh が付ける）では
**飛ばした検査が 1 つでもあれば FAIL**（データの復元漏れ・代表系列の改名で検査が黙って外れない）。

実行（リポジトリ root）：  python -m intlstats.eval.test_core
"""
from __future__ import annotations

import dataclasses
import logging
import os
import re
import sys
import tempfile
from pathlib import Path

from polyarchy_values.values import ValueRecord, write_values

from intlstats.core.paths import EVAL_DIR, INTLSTATS_DIR, REGISTRY_PATH, ROOT_DIR
from intlstats.core.registry import Registry, Series, default_registry, shared_path
from intlstats.core.values import ValueStore

# 統計参照DB の値のファイルの置き場（データとして読むだけ＝ソースは読まない。手元に無ければ、またぐ検査は飛ばす）
STATS_VALUES_DIR = ROOT_DIR / "stats" / "data" / "values"
MIN_SERIES = 250                                   # 収録の下限（2026-12-05 の移設で 259＝大量の欠落を検知する）
MIN_EVAL = {"exact_match.jsonl": 40, "fail_closed.jsonl": 10, "find_quality.jsonl": 25}   # 評価問の下限（問を黙って減らさない）
PROBE_SERIES = "imf.weo.gdp_real_growth.a.cty"     # 値ストアがあるかを見る代表の系列（/healthz と同じ）


class Skip(Exception):
    """値のファイルが手元に無くて確かめられない（STRICT では FAIL）。"""


def need(store: ValueStore, sid: str, what: str = "海外統計DB の値") -> None:
    if not store.has_data(sid):
        raise Skip(f"{what}が無い（{sid}）")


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
    assert "sector: 語彙外" in bad(sector="宇宙") and not bad(sector="対外・国際")   # 部門は統計参照DB と同じ語彙＝外の語は落ちる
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
        h = _health_check(svc.registry, store)()                           # 小さな登録簿＝下限に届かないので ok は False（空に近い箱を通さない）
        assert h["registry_series"] == 2 and h["with_values"] == 1 and h["ok"] is False and h["values_ok"] is False, h
        assert store.held_records == 0, store.held_records
        # 期の両端は国ごと。国を省く（空）とどの国にも当たらない
        assert store.period_bounds(sid, "USA") == ("2019", "2021") and store.period_bounds(sid, "DEU") == ("2020", "2020")
        assert store.period_bounds(sid, "JPN") is None and store.period_bounds(sid) is None and store.last_period(sid) == "2021"
        assert store.last_period(S_PRICE.series_id) == "" and store.held_records == 0
        # 値を引くと、その系列だけ抱える
        assert svc.lookup_statistic(sid, "2020", "USA")["value"] == "-2.8" and store.held_records == 4, store.held_records
    # 目録の収録期間は、系列の引ける国の全部を通した範囲（一覧の最初の国に値が無くても空にならない・最初の国だけの範囲にもならない）
    from intlstats.serving.mcp_server import IntlStatsService
    for codes in (("JPN", "DEU", "USA"), ("DEU", "USA"), ("DEU", "JPN", "USA")):
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            Registry.write(tmp / "series.jsonl", [dataclasses.replace(S_GROWTH, region_codes=codes), S_PRICE], command="t", definition="t")
            write_values(tmp / "values", S_GROWTH.series_id, _records(S_GROWTH.series_id))
            svc = IntlStatsService(Registry.load(tmp / "series.jsonl"), ValueStore(tmp / "values"), capture=lambda rec: None,
                                   log=logging.getLogger("t.intlstats"))
            rng = svc.list_datasets(None, None)["datasets"][0]["period_range"]
            assert (rng["first"], rng["last"]) == ("2019", "2021") and svc.store.held_records == 0, (codes, rng)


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
    import intlstats.serving.mcp_server  # noqa: F401
    assert not [m for m in sys.modules if m == "stats" or m.startswith("stats.")], "統計参照DB を読み込んでいる"
    bad = [str(f.relative_to(INTLSTATS_DIR)) for f in INTLSTATS_DIR.rglob("*.py")
           if re.search(r"^\s*(?:from|import) stats\b", f.read_text(encoding="utf-8"), re.M)]
    assert not bad, bad


def test_series_declarations() -> None:
    from intlstats.core import period_basis
    from intlstats.core.dataset_notes import SDBS_ANALYSIS_NOTES, STAN_ANALYSIS_NOTES
    from intlstats.core.dim_vocab import dim_label, dim_order
    from intlstats.core.registry import SECTORS
    from intlstats.ingest import seed_registry
    reg = default_registry()
    assert len(reg.series) >= MIN_SERIES, f"系列 {len(reg.series)}（下限 {MIN_SERIES}）"
    ss = list(reg.series.values())
    assert all(s.region_level == "cty" and s.status == "registered" and not s.is_derived for s in ss)
    bad = [s.series_id for s in ss if s.sector not in SECTORS or s.sector != seed_registry.sector_of(s.dataset, s.measure)]
    assert not bad, f"部門が語彙の外か、定義の表と違う {bad[:3]}"
    assert len({s.sector for s in ss}) >= 6, "部門が 1 つに寄っている（付け直しが効いていない）"
    bad = [s.series_id for s in ss if not ((s.license or {}).get("grade") and (s.license or {}).get("url"))]
    assert not bad, f"再配布条件が無い {bad[:3]}"
    bad = [s.series_id for s in ss if reg.split_id(s.series_id) != (s.org, s.dataset, s.measure, s.dims, s.freq)]
    assert not bad, f"split_id が自分の欄に分かれない {bad[:3]}"
    # 期の定義：登録済みの全 dataset が宣言済み・measure の規則・理由つきの未宣言のいずれか。宣言は周期と組み合う
    miss = sorted({s.dataset for s in ss if not period_basis.is_covered(s.dataset)})
    assert not miss, f"期の定義の宣言に漏れ {miss}"
    bad = sorted({f"{s.dataset}/{s.freq}" for s in ss
                  if period_basis.basis_of(s.dataset, s.measure, s.freq) and not period_basis.label_of(s.dataset, s.measure, s.freq)})
    assert not bad, f"期の定義の宣言が周期と組み合わない {bad}"
    # dims：固有の語彙がある dataset は原表の順も持つ（無いと字順に並ぶ）
    no_order = sorted({s.dataset for s in ss if s.dims for a in [reg.split_dims(s.dims)[0]]
                       if dim_label("industry", a, s.dataset) != a and a not in dim_order("industry", s.dataset)})
    assert not no_order, f"dims に固有の語彙があるのに並びが無い {no_order}"
    assert dim_label("industry", "mfg_electronic_optical", "stan") == "電子部品・コンピュータ・情報通信機器"
    # 国内の系列（統計参照DB の系列 ID）に触れる文には「統計参照DB」を添える（このサービスで引けると読ませない）
    domestic = re.compile(r"(?<![a-z0-9_.])(?:mof|cao|boj|soumu|mhlw|meti|ipss|mlit|keidanren)\.[a-z0-9_]+")
    texts = {s.series_id: s.notes for s in ss}
    texts.update({f"dataset_notes.{k}.{kk}": str(v) for k, d in (("sdbs", SDBS_ANALYSIS_NOTES), ("stan", STAN_ANALYSIS_NOTES)) for kk, v in d.items()})
    bare = [k for k, t in texts.items() for m in domestic.finditer(t) if "統計参照DB" not in t[max(0, m.start() - 12):m.start()]]
    assert not bare, f"国内の系列に触れているのに「統計参照DB」が添えていない {bare[:3]}"
    # 季節調整：表題・取得元の指定と欄が食い違わない（欄は検索結果にそのまま出る＝「季節調整済」の系列が false と返っていた・2026-12-06）
    said = {s.series_id: ("季節調整済" in s.title or (s.accessor or {}).get("params", {}).get("s_adj") == "SA") for s in ss}
    bad = [sid for sid, sa in said.items() if sa != reg.series[sid].seasonal_adjustment]
    assert not bad, f"季節調整の欄が表題・取得元の指定と違う {bad[:3]}"
    assert sum(said.values()) >= 3, "季節調整済の系列が見つからない（表題の語が変わって検査が空振りしている）"


def test_update_wiring() -> None:
    import importlib
    from intlstats.ops.freshness import EXCLUDED_TYPES, STATELESS_KINDS, build_probes
    from intlstats.ops.refresh import GATES, TYPE_TO_MODULE
    reg = default_registry()
    types = {s.accessor.get("type", "") for s in reg.series.values() if s.status == "registered" and not s.is_derived}
    unwired = sorted(types - set(TYPE_TO_MODULE) - set(EXCLUDED_TYPES))
    assert not unwired, f"定型更新に配線されていない取得元の型 {unwired}"
    for t, m in TYPE_TO_MODULE.items():
        mod = importlib.import_module(f"intlstats.ingest.{m}")
        handled = getattr(mod, "TYPES", None) or tuple(getattr(mod, "HANDLERS", {}))
        assert t in handled, f"{t} の配線先 intlstats.ingest.{m} がその型を扱わない"
    probes = build_probes(reg)
    unsup = sorted(k for k, p in probes.items() if p["kind"] == "unsupported")
    assert not unsup and probes, f"鮮度確認が探り方を持たない dataset {unsup}"
    assert {p["kind"] for p in probes.values()} >= set(STATELESS_KINDS)
    assert "intlstats.eval.exact_match" in GATES and all(g.startswith("intlstats.") for g in GATES)


def test_eval_sets() -> None:
    from polyarchy_values import evalkit
    reg = default_registry()
    rows = {n: evalkit.read_jsonl(EVAL_DIR / n) for n in MIN_EVAL}
    short = {n: len(r) for n, r in rows.items() if len(r) < MIN_EVAL[n]}
    assert not short, f"評価問が下限より少ない {short}（下限 {MIN_EVAL}）"
    assert all("region" in c for c in rows["fail_closed.jsonl"]), "負例も地域を書く（省いた問は、省いたことを書く＝空の文字列）"
    assert all(re.fullmatch(r"[A-Z]{3}", c.get("region", "")) for c in rows["exact_match.jsonl"]), "正例は国（ISO の 3 文字）を書く"
    assert all(c["series_id"] in reg.series for c in rows["exact_match.jsonl"]), "正例が未登録の系列を問うている"
    targets = [t for e in rows["find_quality.jsonl"] for t in e.get("targets") or []]
    gone = sorted(t for t in targets if t not in reg.series)
    assert not gone, f"発見層の評価問の標的が登録簿に無い {gone[:3]}"


def test_real_store_holds_no_values() -> None:
    from intlstats.serving.mcp_server import HEALTH_MIN_SERIES, IntlStatsService, _health_check
    reg, store = default_registry(), ValueStore()
    need(store, PROBE_SERIES)
    svc = IntlStatsService(reg, store, capture=lambda rec: None, log=logging.getLogger("t.intlstats"))
    cat = svc.list_datasets(None, None)
    svc.list_sources()
    assert svc.find_statistics("労働生産性")["count"] > 0
    h = _health_check(reg, store)()
    assert h["ok"] is True and h["registry_series"] >= HEALTH_MIN_SERIES and h["with_values"] == len(reg.series), h
    assert store.held_records == 0, f"目録・一覧・検索・ヘルスチェックの後に値を {store.held_records} 件抱えている"
    full = ValueStore()                                                    # 突き合わせの相手＝全部を読んで範囲を出す
    for d in cat["datasets"]:
        fs, ls = [], []
        for s in reg.series.values():
            if (s.org, s.dataset) == (d["org"], d["dataset"]):
                for r in s.region_codes:                                   # 目録は系列の引ける国の全部を通した範囲を出す
                    ps = full.periods(s.series_id, r)
                    if ps:
                        fs.append(ps[0]); ls.append(ps[-1])
        assert (d["period_range"]["first"], d["period_range"]["last"]) == (min(fs, default=""), max(ls, default="")), d["dataset"]
        assert d["period_range"]["first"] and d["period_range"]["last"], f"値のある dataset の収録期間が空 {d['dataset']}"
    assert len(cat["datasets"]) == len(reg.catalog())


def test_stan_japan_matches_domestic_sna() -> None:
    """OECD STAN の日本の付加価値（名目・百万円）＝統計参照DB の国民経済計算（経済活動別・十億円）×1000。
    対応を「一致」と宣言した活動だけ（宣言が嘘なら、国内の値と並べたときに黙ってずれる）。統計参照DB の値のファイルを読むだけ。"""
    from polyarchy_values.values import ValueStore as _SharedStore
    from intlstats.core.dim_vocab import STAN_ACTIVITY
    store = ValueStore()
    ident = [slug for slug, _code, _name, mapping in STAN_ACTIVITY if mapping == "identity"]
    need(store, f"oecd.stan.value_added.{ident[0]}.a.cty")
    domestic = _SharedStore(STATS_VALUES_DIR, default_region="JP")
    need(domestic, f"cao.sna_activity.gdp.{ident[0]}.a", "統計参照DB の値のファイル")
    bad, n = [], 0
    for slug in ident:
        a = store.lookup(f"oecd.stan.value_added.{slug}.a.cty", "2024", "JPN")
        b = domestic.lookup(f"cao.sna_activity.gdp.{slug}.a", "2024", "JP")
        if a and b:
            n += 1
            if abs(float(a.value) - float(b.value) * 1000) > 0.6:
                bad.append(slug)
    assert n >= 10 and not bad, f"STAN の日本の 2024 年の値が国内の国民経済計算と合わない（突き合わせ {n} 活動・不一致 {bad}）"


TESTS = (
    ("語彙の宣言（コーパス ID・国の粒度・国コードの形・国の一覧は必須）", test_vocabulary),
    ("登録簿を組で書いて読む・片方だけ変えると読まない・違反は書かない", test_registry_roundtrip),
    ("探す・引く（値の完全一致・理由コード・近い国や期を返さない・パネル・捕捉）", test_find_and_lookup),
    ("目録・一覧・検索・ヘルスチェックは値を抱え込まない", test_listing_holds_no_values),
    ("既定の登録簿が定義から作り直したものと同じ", test_default_registry_matches_definition),
    ("統計参照DB を読み込まない", test_does_not_read_stats),
    ("収録した系列の宣言（数の下限・部門・再配布条件・期の定義・dims・国内の系列への言及・季節調整の欄）", test_series_declarations),
    ("更新の配線の網羅（取得元の型 → 定型更新と鮮度確認）", test_update_wiring),
    ("評価セット（問の数の下限・正例は国を書く・標的が登録簿にある）", test_eval_sets),
    ("実データ：目録・一覧・検索・ヘルスチェックは値を抱えない・収録期間は全部を読んだ範囲と同じ", test_real_store_holds_no_values),
    ("サービスをまたぐ検査：STAN の日本の値＝統計参照DB の国民経済計算（値のファイルを読む）", test_stan_japan_matches_domestic_sna),
)


def main() -> int:
    fails, skipped = 0, []
    for name, fn in TESTS:
        try:
            fn()
            print(f"  ✓ {name}")
        except Skip as e:
            skipped.append(name)
            print(f"  － SKIP {name}: {e}")
        except AssertionError as e:
            fails += 1
            print(f"  ✗ {name}: {e}")
    strict = os.environ.get("INTLSTATS_TEST_STRICT") == "1"
    if strict and skipped:
        print(f"  ✗ INTLSTATS_TEST_STRICT=1：値のファイルに依存する検査のスキップ {len(skipped)} 件（データの復元・代表系列の名前を確かめる）")
        fails += len(skipped)
    print("=" * 60)
    tail = f"検査 {len(TESTS)}・スキップ {len(skipped)}{'・STRICT' if strict else ''}"
    print(f"総合: PASS ✅（{tail}）" if not fails else f"総合: FAIL ✗（{tail}）")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
