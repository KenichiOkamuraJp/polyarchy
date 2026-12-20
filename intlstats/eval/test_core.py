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
12. 取込の読み方（通信しない・検査の中だけの小さな入力）：Eurostat は値を原文の文字列のまま読む（`4.10` を `4.1` にしない）・
    状態の印を残す／OECD は指定した欄の印を全部残す（指定の無い系列は前と同じ）／米国 OMB の Excel は、版・行・見出しが
    1 つに決まらなければ止まる・見込みの列を採らない・整数でない値を丸めない
13. 実データ（宇宙の予算）：国の一覧のどの国にも値がある・状態の印と通貨コードが残っている・末尾の 0 が落ちていない・
    見込みの年度が入っていない

14. 取込の前後の見張り（`polyarchy_values.revision`）：あった値が消えた・国の値が全部 0 になった dataset は取込前に戻して止める・
    丸めで 1 つだけ 0 になった値では止めない・一部の系列だけ取れた dataset は戻す（版を混ぜない）・認めた dataset だけ通す
15. OECD の企業統計の取得は指標ごとに 1 回（1 時間 60 件の制限）

16. 取得元の明らかな誤りの保留：宣言した系列 × 国の、宣言した値だけを取り込まない（取得元が直せば自動で入る）・引くと「ない」と理由を返す

17. OECD が「値が無い（秘匿）」の印を付けた行は、値の欄に 0 があっても採らない（ほかの印の 0 は公表値＝採る。
    企業統計の「信頼性が低い」の印の 0 だけは、系列の定義に宣言して採らない）

値ストアや統計参照DB の値のファイルが手元に無いと 10・11・13 は飛ばす（SKIP）。`INTLSTATS_TEST_STRICT=1`（release.sh が付ける）では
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
MIN_SERIES = 260                                   # 収録の下限（2026-12-06 に宇宙の予算の 8 系列を足して 267＝大量の欠落を検知する）
MIN_EVAL = {"exact_match.jsonl": 55, "fail_closed.jsonl": 15, "find_quality.jsonl": 30}   # 評価問の下限（問を黙って減らさない）
SPACE_DATASETS = ("gbard", "msti", "gbard_eu", "us_budget")   # 宇宙の予算（2026-12-06・B56 段 3）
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
    from intlstats.core.dataset_notes import ANALYSIS_NOTES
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
    texts.update({f"dataset_notes.{k}.{kk}": str(v) for k, d in ANALYSIS_NOTES.items() for kk, v in d.items()})
    assert set(ANALYSIS_NOTES) <= {s.dataset for s in ss}, "説明だけあって系列の無い dataset がある"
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


def _raises(fn, exc) -> bool:
    try:
        fn()
    except exc:
        return True
    return False


def _xlsx(rows: list[list]) -> bytes:
    """検査用の小さな xlsx（文字は共有文字列・数は書かれた文字のまま）。rows＝行の一覧・各セルは str（文字）か ("n", "24070.0")（数）。"""
    import io
    import zipfile
    from xml.sax.saxutils import escape
    shared: list[str] = []
    body = []
    for i, row in enumerate(rows, 1):
        cells = []
        for j, v in enumerate(row):
            ref = f"{chr(65 + j)}{i}"
            if isinstance(v, tuple):
                cells.append(f'<c r="{ref}" t="n"><v>{v[1]}</v></c>')
            elif v != "":
                shared.append(v)
                cells.append(f'<c r="{ref}" t="s"><v>{len(shared) - 1}</v></c>')
        body.append(f'<row r="{i}">{"".join(cells)}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                                      '<sheets><sheet name="Table" r:id="rId1" sheetId="1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                                                 '<Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="t"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>{"".join(f"<si><t>{escape(x)}</t></si>" for x in shared)}</sst>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(body)}</sheetData></worksheet>')
    return buf.getvalue()


def test_ingest_readers() -> None:
    """取込の読み方（通信しない）。値を作り変えない・決まらなければ止まる、を小さな入力で固定する。"""
    from intlstats.ingest import eurostat, intl, omb
    # Eurostat：数として読まない（末尾の 0）・状態の印・国と期の線形の番号
    doc = eurostat.loads('{"id":["unit","geo","time"],"size":[1,2,2],"value":{"0":4.10,"1":3.83,"3":0.00},"status":{"1":"p","3":"bd"},'
                         '"dimension":{"geo":{"category":{"index":{"DE":0,"FR":1}}},"time":{"category":{"index":{"2024":0,"2025":1}}}}}')
    assert eurostat.unpack(doc) == [("DE", "2024", "4.10", ""), ("DE", "2025", "3.83", "p"), ("FR", "2025", "0.00", "bd")], eurostat.unpack(doc)
    assert eurostat.flag_text("bd") == "b=系列断層／d=定義が異なる" and eurostat.flag_text("") == "" and eurostat.flag_text("?") == "?"
    assert _raises(lambda: eurostat.unpack({**doc, "id": ["unit", "geo", "time"], "size": ["2", "2", "2"]}), eurostat.EurostatError)
    assert eurostat.ISO2TO3["EL"] == "GRC" and len(eurostat.ISO2TO3) == 27 and "UK" not in eurostat.ISO2TO3 and "JP" not in eurostat.ISO2TO3
    # Eurostat の系列の国の一覧は EU 加盟国の中だけ（域外の国のデータは商用の再利用が認められていない＝docs/再配布条件.md）
    outside = [(s.series_id, r) for s in default_registry().series.values() if s.org == "eurostat"
               for r in s.region_codes if r not in set(eurostat.ISO2TO3.values())]
    assert not outside, f"Eurostat の系列に EU 加盟国でない国がある {outside[:5]}"
    # OECD：指定した欄の印を全部残す・指定が無ければ最初の欄だけ（既存の系列の値を変えない）・filter と国で選ぶ
    rows = [{"REF_AREA": "JPN", "U": "XDC", "TIME_PERIOD": "2023", "OBS_VALUE": "475625.41", "OBS_STATUS": "B", "OBS_STATUS_2": "D", "AUX_OBS_STATUS": ""},
            {"REF_AREA": "JPN", "U": "USD_PPP", "TIME_PERIOD": "2023", "OBS_VALUE": "5068.9", "OBS_STATUS": "D", "OBS_STATUS_2": "", "AUX_OBS_STATUS": ""},
            {"REF_AREA": "DEU", "U": "XDC", "TIME_PERIOD": "2010", "OBS_VALUE": "1000", "OBS_STATUS": "", "OBS_STATUS_2": "", "AUX_OBS_STATUS": "S2"},
            {"REF_AREA": "CAN", "U": "XDC", "TIME_PERIOD": "1981", "OBS_VALUE": "", "OBS_STATUS": "K", "OBS_STATUS_2": "", "AUX_OBS_STATUS": ""},
            {"REF_AREA": "TWN", "U": "XDC", "TIME_PERIOD": "2023", "OBS_VALUE": "1", "OBS_STATUS": "", "OBS_STATUS_2": "", "AUX_OBS_STATUS": ""}]
    base = dict(_BASE, region_codes=("JPN", "DEU", "CAN"))
    plain = Series(series_id="oecd.tst.a.a.cty", title="t", measure="a", **{**base, "accessor": {"type": "oecd_sdmx", "filter": {"U": "XDC"}}})
    full = dataclasses.replace(plain, accessor={**plain.accessor, "flag_columns": ["OBS_STATUS", "OBS_STATUS_2", "AUX_OBS_STATUS"]})
    assert [(r["REF_AREA"], st) for r, st in intl.oecd_select(plain, rows)] == [("JPN", "B=系列断層"), ("DEU", "")]
    assert [(r["REF_AREA"], st) for r, st in intl.oecd_select(full, rows)] == [
        ("JPN", "B=系列断層／D=定義が異なる"), ("DEU", "S2=内訳が未改定で、改定後の合計と合わない")]
    # 米国 OMB：一覧のページから版を 1 つに決める・表を行の名前と見出しで読む
    link = '<a href="https://example.gov/wp-content/uploads/2026/04/{}">Table 3.2</a>'
    assert omb.find_file(link.format("hist03z2_fy2027.xlsx") + link.format("hist05z1_fy2027.xlsx"), "3.2") == (
        "https://example.gov/wp-content/uploads/2026/04/hist03z2_fy2027.xlsx", "FY 2027 Budget")
    assert _raises(lambda: omb.find_file(link.format("hist05z1_fy2027.xlsx"), "3.2"), omb.OmbError)                       # 無い
    assert _raises(lambda: omb.find_file(link.format("hist03z2_fy2027.xlsx") + link.format("hist03z2_fy2028.xlsx"), "3.2"), omb.OmbError)   # 版が 2 つ
    assert omb.integer_text("24070.0", "t") == "24070" and omb.integer_text("-5.0", "t") == "-5" and omb.integer_text("0", "t") == "0"
    assert omb.integer_text("N/A", "t") is None and omb.integer_text("..........", "t") is None and omb.integer_text("", "t") is None
    assert _raises(lambda: omb.integer_text("12.5", "t"), omb.OmbError) and _raises(lambda: omb.integer_text("abc", "t"), omb.OmbError)
    table = [["Table 3.2"], ["Function", "1976", "TQ", "1977", "2025", "2026 estimate"],
             ["252 Space", ("n", "3227.0"), ("n", "850.0"), ("n", "3498.0"), ("n", "23604.0"), ("n", "23739.0")],
             ["253 Other", ("n", "1.0"), ("n", "2.0"), "N/A", ("n", "4.0"), ("n", "5.0")]]
    sheet, cells = omb.read_sheet(_xlsx(table))
    assert sheet == "Table" and cells[3]["B"] == "3227.0", cells                                                      # 数は書かれた文字のまま読む
    kw = dict(header="Function", where="t")
    assert omb.extract(cells, row_label="252 Space", **kw) == [("FY1976", "3227", "B3"), ("FY1977", "3498", "D3"), ("FY2025", "23604", "E3")]
    assert omb.extract(cells, row_label="253 Other", **kw) == [("FY1976", "1", "B4"), ("FY2025", "4", "E4")]          # N/A は値を作らない
    assert _raises(lambda: omb.extract(cells, row_label="254 None", **kw), omb.OmbError)                              # 行が無い
    assert _raises(lambda: omb.extract({**cells, 5: cells[3]}, row_label="252 Space", **kw), omb.OmbError)            # 行が 2 つ
    assert _raises(lambda: omb.extract({**cells, 2: {**cells[2], "F": "2026 request"}}, row_label="252 Space", **kw), omb.OmbError)   # 知らない見出し
    assert _raises(lambda: omb.extract({**cells, 3: {**cells[3], "E": "23604.5"}}, row_label="252 Space", **kw), omb.OmbError)       # 整数でない


def test_space_budget_data() -> None:
    """宇宙の予算の実データ：国の一覧のどの国にも値がある（取得元に実在する国だけを並べる）・印と通貨コード・末尾の 0・見込みを採らない。"""
    reg, store = default_registry(), ValueStore()
    ss = [s for s in reg.series.values() if s.dataset in SPACE_DATASETS]
    assert len(ss) == 8 and {s.dataset for s in ss} == set(SPACE_DATASETS), [s.series_id for s in ss]
    need(store, "oecd.gbard.space_lcu_current.a.cty")
    empty = [(s.series_id, r) for s in ss for r in s.region_codes if store.period_bounds(s.series_id, r) is None]
    assert not empty, f"国の一覧にあるのに値が無い {empty[:5]}"
    # 国によって年の範囲が違う＝1 つの国の範囲で全体を語れない（日本の最終年 ≠ 全体の最終年・ロシアは途中で止まっている）
    gb = "oecd.gbard.space_lcu_current.a.cty"
    assert store.period_bounds(gb, "RUS")[1] < store.period_bounds(gb, "JPN")[1] <= store.last_period(gb)
    v = store.lookup(gb, "2023", "JPN")
    assert v and "D=定義が異なる" in v.status and v.accessor["CURRENCY"] == "JPY", v
    assert store.lookup(gb, "2023", "FRA").accessor["CURRENCY"] == "EUR"
    flags = {store.lookup(gb, p, "JPN").status for p in store.periods(gb, "JPN")}
    assert any("／" in f for f in flags), "日本の値に、複数の欄の印が 1 つも残っていない（2 つ目以降の欄を読んでいない）"
    eu = "eurostat.gbard_eu.space_pc_gbard.a.cty"
    vals = [store.lookup(eu, p, r) for r in reg.series[eu].region_codes for p in store.periods(eu, r)]
    assert all(re.fullmatch(r"-?\d+\.\d{2}", x.value) for x in vals), "Eurostat の割合が小数 2 桁の表記でない（末尾の 0 が落ちている）"
    assert any(x.status for x in vals) and any(x.value.endswith("0") for x in vals)
    for s in ss:
        if s.dataset != "us_budget":
            continue
        ps = store.periods(s.series_id, "USA")
        xs = [store.lookup(s.series_id, p, "USA") for p in ps]
        assert all(re.fullmatch(r"FY\d{4}", p) for p in ps) and all(re.fullmatch(r"-?\d+", x.value) for x in xs), s.series_id
        edition = {x.vintage for x in xs}
        assert len(edition) == 1 and re.fullmatch(r"FY \d{4} Budget", next(iter(edition))), edition
        fy = int(next(iter(edition))[3:7])           # 版の年度（FY 2027 Budget）＝実績はその 2 年前まで（その先は見込み）
        assert int(ps[-1][2:]) <= fy - 2, f"{s.series_id}: 見込みの年度が入っている（最終 {ps[-1]}・版 {fy}）"
    une = "eurostat.eu.unemployment_rate.m.cty"
    assert any(store.lookup(une, p, r).status for r in reg.series[une].region_codes for p in store.periods(une, r)), \
        "Eurostat の失業率に状態の印が残っていない"


def _fake_refresh_case(d: Path, before: dict, after: dict, *, accept=(), raises: bool = False, restore_partial: bool = True):
    """取込前の値 before・取込が書く値 after（どちらも {系列: {(国, 期): 値}}）で見張りを 1 回流す → (結果, 取込後の置き場の中身, 表示)。"""
    import shutil
    from polyarchy_values import revision
    vals = d / "values"
    shutil.rmtree(vals, ignore_errors=True)

    def put(sid, rows):
        write_values(vals, sid, [ValueRecord(sid, p, r, v, "", "v", "2026-01-01", {}) for (r, p), v in rows.items()])
    vals.mkdir(parents=True)
    for sid, rows in before.items():
        put(sid, rows)
        os.utime(vals / f"{sid}.jsonl", (1_000_000_000, 1_000_000_000))      # 書き換えの有無を更新時刻で見る＝前の値は昔の時刻にしておく

    def run() -> bool:
        for sid, rows in after.items():
            put(sid, rows)
        if raises:
            raise RuntimeError("取込が途中で止まった")
        return len(after) == len(sids)
    sids = sorted(set(before) | set(after))
    groups: dict = {}
    for sid in sids:
        groups.setdefault(tuple(sid.split(".")[:2]), []).append(sid)
    out: list[str] = []
    res = None
    try:
        res = revision.guarded_ingest(groups=groups, values_dir=vals, backup_root=d / "backup", run=run, accept_loss=accept,
                                      restore_partial=restore_partial, say=out.append)
    except RuntimeError:
        assert raises
    now = {sid: {(r.region, r.period): r.value for r in ValueStore(vals)._load(sid).values()} for sid in sids}
    return res, now, "\n".join(out)


def test_revision_guard() -> None:
    """取込の前後の見張り（B60）。2026-12-20 に、取得元の新しい版で国の値がまとまって消え・全部 0 になり、どのゲートも気づかなかった。"""
    from polyarchy_values import revision
    old = {"o.a.x": {("JPN", "2020"): "10", ("JPN", "2021"): "11", ("NZL", "2019"): "5", ("NZL", "2020"): "6", ("NZL", "2021"): "7"},
           "o.b.x": {("JPN", "2020"): "0.1", ("JPN", "2021"): "0.2"}}

    def new(a=None, b=None):
        return {"o.a.x": {**old["o.a.x"], **(a or {})}, "o.b.x": {**old["o.b.x"], **(b or {})}}
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        # ふつうの更新（新しい年・小さな改定・丸めで 1 つだけ 0）は通す
        ok = new({("JPN", "2022"): "12", ("JPN", "2021"): "11.5"}, {("JPN", "2021"): "0.0"})
        res, now, _ = _fake_refresh_case(d, old, ok)
        assert res.ok and not res.blocked and now == ok, res
        # あった値が消えた＝その dataset だけ取込前に戻して止める（ほかの dataset の更新は残す）
        gone = new(b={("JPN", "2022"): "0.3"})
        gone["o.a.x"] = {k: v for k, v in gone["o.a.x"].items() if k != ("NZL", "2019")}
        res, now, out = _fake_refresh_case(d, old, gone)
        assert not res.ok and res.blocked == {("o", "a")} and now["o.a.x"] == old["o.a.x"] and now["o.b.x"] == gone["o.b.x"], (res, now)
        assert "NZL" in out and "o:a" in out and "--accept-loss a" in out, out
        kept = {(r.region, r.period): r.value for r in ValueStore(res.snapshot.dir / "after")._load("o.a.x").values()}
        assert kept == gone["o.a.x"], "止めた dataset の新しい値が、調べるための控えに残っていない"
        # もう一度流しても、また止まる（1 回目で値が置き換わって 2 回目に素通りしない）
        res, now, _ = _fake_refresh_case(d, now, gone)
        assert res.blocked == {("o", "a")}
        # 国の値が全部 0 になった＝止める／2 期しか無い国・前から全部 0 の国では止めない
        zero = new({("NZL", "2019"): "0", ("NZL", "2020"): "0.0", ("NZL", "2021"): "0"})
        assert _fake_refresh_case(d, old, zero)[0].blocked == {("o", "a")}
        assert _fake_refresh_case(d, zero, zero)[0].ok
        assert _fake_refresh_case(d, old, new(b={("JPN", "2020"): "0", ("JPN", "2021"): "0"}))[0].ok
        # 大きく動いた値は知らせるだけ
        res, now, out = _fake_refresh_case(d, old, new({("JPN", "2021"): "1100"}))
        assert res.ok and now["o.a.x"][("JPN", "2021")] == "1100" and any(f.kind == "moved" for f in res.findings) and "JPN" in out
        # 原典を確かめて認めた dataset だけ通す（別の dataset を認めても通らない）
        assert _fake_refresh_case(d, old, gone, accept=("a",))[1]["o.a.x"] == gone["o.a.x"]
        assert _fake_refresh_case(d, old, gone, accept=("b",))[0].blocked == {("o", "a")}
        # 一部の系列だけ取れた dataset は戻す（版を混ぜない）・全部取れなかった dataset はそのまま・初めて入る系列は消して戻す
        two = {"o.a.x": {("JPN", "2020"): "1"}, "o.a.y": {("JPN", "2020"): "2"}}
        res, now, out = _fake_refresh_case(d, two, {"o.a.x": {("JPN", "2020"): "9"}})
        assert not res.ok and res.partial == {("o", "a")} and now == two and "o.a.y" in out, (res, now)
        res, now, _ = _fake_refresh_case(d, {"o.a.y": two["o.a.y"], "o.a.z": two["o.a.y"]}, {"o.a.x": {("JPN", "2020"): "9"}})
        assert res.partial == {("o", "a")} and now["o.a.x"] == {}, now
        res, now, _ = _fake_refresh_case(d, two, {"o.a.x": {("JPN", "2020"): "9"}}, restore_partial=False)
        assert not res.partial and now["o.a.x"] == {("JPN", "2020"): "9"}
        # 取込が途中で止まっても、半分だけ新しい dataset を残さない
        assert _fake_refresh_case(d, two, {"o.a.x": {("JPN", "2020"): "9"}}, raises=True)[1] == two
        # 控えから手で戻す。別の置き場の控えは使わない
        res, now, _ = _fake_refresh_case(d, old, ok)
        assert now != old and revision.Snapshot.open(res.snapshot.dir, d / "values").restore() == 2
        assert {(r.region, r.period): r.value for r in ValueStore(d / "values")._load("o.a.x").values()} == old["o.a.x"]
        assert _raises(lambda: revision.Snapshot.open(res.snapshot.dir, d / "other"), ValueError)
        assert _raises(lambda: revision.Snapshot.open(d / "values", d / "values"), ValueError)


def test_refresh_is_guarded() -> None:
    """定型更新が見張りを通る（素の取込に戻っていない）＝止まったら終了コード 1・登録簿は戻した後の値から作り直す。"""
    import contextlib
    import io
    import types
    from intlstats.ops import refresh
    sid = "oecd.pdb.gdp_per_hour.a.cty"
    reg = default_registry()
    sid = sid if sid in reg.series else next(s.series_id for s in reg.series.values() if s.dataset == "pdb")
    saved = {n: getattr(refresh, n) for n in ("VALUES_DIR", "BACKUP_DIR", "run_ingest", "regenerate", "subprocess")}
    with tempfile.TemporaryDirectory() as t:
        d = Path(t)
        rec = [ValueRecord(sid, p, "JPN", "1", "", "v", "2026-01-01", {}) for p in ("2020", "2021")]
        seen = []
        try:
            refresh.VALUES_DIR, refresh.BACKUP_DIR = d / "values", d / "backup"
            refresh.subprocess = types.SimpleNamespace(run=lambda *a, **k: None)      # 検査の出力に本物の差分を混ぜない
            refresh.run_ingest = lambda plan: write_values(d / "values", sid, rec[:1]) == 1
            refresh.regenerate = lambda: seen.append(ValueStore(d / "values").count(sid))
            for args, code, left in (([], 1, 2), (["--accept-loss", "pdb"], 0, 1)):
                for q in (d / "values").glob("*.jsonl"):
                    q.unlink()
                write_values(d / "values", sid, rec)
                os.utime(d / "values" / f"{sid}.jsonl", (1_000_000_000, 1_000_000_000))
                saved_plan, refresh.build_plan = refresh.build_plan, lambda targets: {"intl": [sid]}
                try:
                    with contextlib.redirect_stderr(io.StringIO()):
                        rc = refresh.main(["--dataset", "pdb", "--no-gates", *args])
                finally:
                    refresh.build_plan = saved_plan
                assert rc == code and ValueStore(d / "values").count(sid) == left, (args, rc)
            assert seen == [2, 1], seen
        finally:
            for n, v in saved.items():
                setattr(refresh, n, v)


def test_sdbs_requests_are_shared() -> None:
    """OECD の企業統計は、指標ごとに 1 本の URL を全系列で共有する（系列ごとに取ると 66 回＝1 時間 60 件の制限を超えて版が混ざる）。"""
    from intlstats.ingest.intl import oecd_url
    ss = [s for s in default_registry().series.values() if s.dataset == "sdbs"]
    by = {}
    for s in ss:
        by.setdefault(s.measure, set()).add(oecd_url(s.accessor))
        key = s.accessor["key"].split(".")
        f = s.accessor["filter"]
        assert key[2] == f["MEASURE"] and f["ACTIVITY"] in key[3].split("+") and f["SIZE_CLASS"] in key[4].split("+"), s.series_id
    assert len(ss) == 66 and len(by) == 4 and all(len(u) == 1 for u in by.values()), {m: len(u) for m, u in by.items()}


def test_withheld() -> None:
    """取得元の明らかな誤りの保留（B60・案 3）。OECD の企業統計の新しい版が、ニュージーランドの事業部門計の企業数を 25 年分 0 社と載せた。"""
    from intlstats.ingest.intl import oecd_select
    from intlstats.serving.mcp_server import IntlStatsService
    reg = default_registry()
    held = {(s.series_id, c): w for s in reg.series.values() for c, w in (s.accessor.get("withheld") or {}).items()}
    sizes = ("allsize", "emp1_9", "emp10_19", "emp20_49", "emp50_249", "emp250plus")
    allowed = {
        **{(f"enterprises.bizecon_exfin-{z}", "NZL"): None for z in sizes},
        ("enterprises.total-allsize", "COL"): "2016..2016",
        **{(f"enterprises.{a}-emp250plus", "JPN"): "2011..2011" for a in ("total", "bizecon_exfin", "mfg")},
        **{(f"{m}.mfg-emp250plus", "MLT"): "2008..2020" for m in ("enterprises", "persons_employed", "value_added_factor_cost")},
        ("enterprises.total-emp10_19", "TUR"): "2000..2001",
        **{(f"persons_employed.{a}-emp10_19", "TUR"): "2000..2001" for a in ("total", "bizecon_exfin", "mfg")},
        ("value_added_factor_cost.mfg-emp10_19", "TUR"): "2000..2008",
    }
    assert {(f"oecd.sdbs.{k}.a.cty", c): p for (k, c), p in allowed.items()} == {k: w.get("periods") for k, w in held.items()}, \
        "保留の一覧が決めた範囲（国・系列・期）と違う＝足すときは運営者が決めてからこの検査も直す"
    for (sid, c), w in held.items():
        assert c in reg.series[sid].region_codes and w["value"] and w["reason"] and re.fullmatch(r"\d{4}-\d{2}-\d{2}", w["checked"]), (sid, w)
    sid = "oecd.sdbs.enterprises.bizecon_exfin-allsize.a.cty"
    s, other = reg.series[sid], reg.series["oecd.sdbs.enterprises.mfg-allsize.a.cty"]

    def row(x, c, y, v):
        return {"REF_AREA": c, "TIME_PERIOD": y, "OBS_VALUE": v, "OBS_STATUS": "A", **x.accessor["filter"]}
    src = [("NZL", "2023", "0"), ("NZL", "2024", "0.0"), ("NZL", "2022", "120000"), ("JPN", "2021", "0"), ("CAN", "2021", "5")]
    took = [(r["REF_AREA"], r["OBS_VALUE"]) for r, _ in oecd_select(s, [row(s, *x) for x in src])]
    assert took == [("NZL", "120000"), ("JPN", "0"), ("CAN", "5")], f"保留は宣言した国の宣言した値だけ {took}"
    assert len(oecd_select(other, [row(other, *x) for x in src])) == 5, "保留を宣言していない系列の 0 まで落とした"
    # 引いたときの答え＝「ない」と理由（単年・範囲・パネル）。値が入っている国・保留でない国の案内は変わらない
    with tempfile.TemporaryDirectory() as t:
        write_values(Path(t), sid, [ValueRecord(sid, "2021", "CAN", "5", "", "v", "2026-01-01", {})])
        svc = IntlStatsService(reg, ValueStore(Path(t)), capture=lambda r: None, log=logging.getLogger("t.intlstats"))
        for per in ("2024", "2020..2024"):
            r = svc.lookup_statistic(sid, per, "NZL")
            assert r["found"] is False and r["reason"] == "not_published" and "保留" in r["hint"] and "2026-12-20" in r["hint"], r
            assert "保留" not in svc.lookup_statistic(sid, per, "DEU")["hint"]
        e = svc.lookup_panel("2024", [sid], None, {}, "NZL")["errors"]
        assert e and "保留" in e[0]["hint"], e
        assert svc.lookup_statistic(sid, "2021", "CAN")["found"]
        write_values(Path(t), sid, [ValueRecord(sid, "2022", "NZL", "120000", "", "v", "2026-01-01", {})])
        svc = IntlStatsService(reg, ValueStore(Path(t)), capture=lambda r: None, log=logging.getLogger("t.intlstats"))
        assert svc.lookup_statistic(sid, "2022", "NZL")["found"], "取得元が直した値まで隠している"
    store = ValueStore()
    need(store, sid)
    left = [(a, v.period) for (a, c), w in held.items() for v in store._load(a).values()
            if v.region == c and float(v.value) == float(w["value"])]
    assert not left, f"保留した値が値ストアに入っている {left[:3]}"


def test_withheld_periods() -> None:
    """期を限った保留（B60）＝宣言した期の宣言した値だけを飛ばし、ほかの年に値がある国でも、その期を引くと理由を返す。
    あわせて、取得元の値のまま返すが区分の中身が違う期（日本の 2011 年の 50〜249 人）には、値と一緒に読み方を返す。"""
    from intlstats.ingest.intl import oecd_select
    from intlstats.serving.mcp_server import IntlStatsService
    reg = default_registry()
    big, mid = (f"oecd.sdbs.enterprises.total-{z}.a.cty" for z in ("emp250plus", "emp50_249"))
    s = reg.series[big]
    src = [("JPN", "2011", "0"), ("JPN", "2016", "0"), ("JPN", "2011", "7"), ("USA", "2011", "0")]
    took = [(r["REF_AREA"], r["TIME_PERIOD"], r["OBS_VALUE"]) for r, _ in oecd_select(
        s, [{"REF_AREA": c, "TIME_PERIOD": y, "OBS_VALUE": v, "OBS_STATUS": "G", **s.accessor["filter"]} for c, y, v in src])]
    assert took == src[1:], f"保留は宣言した期の宣言した値だけ {took}"
    with tempfile.TemporaryDirectory() as t:
        for sid in (big, mid):
            write_values(Path(t), sid, [ValueRecord(sid, y, c, "5", "", "v", "2026-01-01", {}) for c in ("JPN", "USA") for y in ("2011", "2016", "2021")
                                        if (sid, c, y) != (big, "JPN", "2011")])
        svc = IntlStatsService(reg, ValueStore(Path(t)), capture=lambda r: None, log=logging.getLogger("t.intlstats"))
        for per in ("2011", "2010..2012"):                          # 提供範囲の外でも「範囲の外」ではなく保留と返す
            r = svc.lookup_statistic(big, per, "JPN")
            assert not r["found"] and r["reason"] == "not_published" and "保留" in r["hint"] and "2011" in r["hint"], r
        r = svc.lookup_statistic(big, "2005", "JPN")
        assert r["reason"] == "out_of_range" and "保留" not in r["hint"], r
        r = svc.lookup_statistic(big, "2011..2021", "JPN")          # 値のある年と一緒に引いたときも、抜けた年の理由を返す
        assert r["count"] == 2 and "保留" in r["note_period"], r
        assert "note_period" not in svc.lookup_statistic(big, "2016..2021", "JPN") and "note_period" not in svc.lookup_statistic(big, "2011..2021", "USA")
        for per in ("2011", "2011..2021"):
            r = svc.lookup_statistic(mid, per, "JPN")
            assert r["found"] and "250 人以上" in r["note_period"], r
        assert "note_period" not in svc.lookup_statistic(mid, "2016", "JPN") and "note_period" not in svc.lookup_statistic(mid, "2011", "USA")
        r = svc.lookup_panel("2011..2021", [big, mid], None, {}, "JPN")
        assert "保留" in r["series"][big]["note_period"] and "250 人以上" in r["series"][mid]["note_period"], r
        r = svc.lookup_panel("2011..2021", [big, mid], None, {}, "JPN", verbose=False)
        assert set(r["note_period"]) == {big, mid}, r
    noted = {(x.series_id, c, n["periods"]) for x in reg.series.values() for c, n in (x.accessor.get("period_notes") or {}).items()}
    assert noted == {(f"oecd.sdbs.enterprises.{a}-emp50_249.a.cty", "JPN", "2011..2011") for a in ("total", "bizecon_exfin", "mfg")}, noted


def test_suppressed_is_not_a_value() -> None:
    """OECD の印 Q（Missing value; suppressed）＝値が無い。値の欄の 0 を「0 社」「0 人」と返さない（B60）。"""
    from intlstats.ingest.intl import oecd_select
    from intlstats.serving.mcp_server import IntlStatsService
    reg = default_registry()

    def took(s, *cells):
        rows = [{"REF_AREA": "JPN", "TIME_PERIOD": str(2001 + i), "OBS_VALUE": v, **s.accessor["filter"],
                 **{c: "" for c in s.accessor.get("flag_columns") or []}, **flags} for i, (v, flags) in enumerate(cells)]
        return [(r["TIME_PERIOD"], st[:1]) for r, st in oecd_select(s, rows)]
    s = reg.series["oecd.sdbs.persons_employed.total-emp1_9.a.cty"]
    cells = [("0", {"OBS_STATUS": x}) for x in ("Q", "A", "U", "I")] + [("5", {"OBS_STATUS": "Q"}), ("5", {"OBS_STATUS": "U"}), ("0.0", {"OBS_STATUS": "U"})]
    assert took(s, *cells) == [("2002", ""), ("2004", "I"), ("2006", "U")], took(s, *cells)      # U は 0 だけ採らない・0 でない値は印つきで採る
    # U の 0 を採らないのは、宣言した dataset だけ（ほかの表では取得元が出した 0 かもしれない）
    declared = {x.dataset for x in reg.series.values() if x.accessor.get("zero_is_missing")}
    assert declared == {"sdbs"} and all(x.accessor.get("zero_is_missing") == ["U"] for x in reg.series.values() if x.dataset == "sdbs"), declared
    pdb = next(x for x in reg.series.values() if x.dataset == "pdb")
    assert took(pdb, ("0", {"OBS_STATUS": "U"})) == [("2001", "U")]
    multi = next(x for x in reg.series.values() if len(x.accessor.get("flag_columns") or []) > 1)
    second = multi.accessor["flag_columns"][1]
    assert took(multi, ("0", {"OBS_STATUS": "D", second: "Q"}), ("1", {"OBS_STATUS": "D"})) == [("2002", "D")], "2 つ目の印の欄の秘匿を見ていない"
    # 全部の年が秘匿の国に「取得元に収録されていない」と言い切らない
    with tempfile.TemporaryDirectory() as t:
        write_values(Path(t), s.series_id, [ValueRecord(s.series_id, "2021", "JPN", "5", "", "v", "2026-01-01", {})])
        svc = IntlStatsService(reg, ValueStore(Path(t)), capture=lambda r: None, log=logging.getLogger("t.intlstats"))
        for per in ("2013", "2012..2014"):
            r = svc.lookup_statistic(s.series_id, per, "ISR")
            assert r["reason"] == "not_published" and "秘匿" in r["hint"], r
    store = ValueStore()
    need(store, s.series_id)
    left = [(x.series_id, v.region, v.period) for x in reg.series.values() if x.accessor.get("type") == "oecd_sdmx"
            for v in store._load(x.series_id).values() if "Q" in v.status.split("／")]
    assert not left, f"秘匿の値が値ストアに入っている {len(left)} 件 {left[:3]}"
    left = [(x.series_id, v.region, v.period) for x in reg.series.values() if x.dataset == "sdbs"
            for v in store._load(x.series_id).values() if v.status.startswith("U") and float(v.value) == 0]
    assert not left, f"「信頼性が低い」の印の 0 が値ストアに入っている {len(left)} 件 {left[:3]}"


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
    ("取込の読み方（Eurostat は原文の文字列と印・OECD は指定した欄の印・OMB は決まらなければ止まる）", test_ingest_readers),
    ("実データ：宇宙の予算（どの国にも値・印と通貨コード・末尾の 0・見込みを採らない）", test_space_budget_data),
    ("取込の前後の見張り（消失と全部 0 は戻して止める・一部だけの取得は戻す・認めた dataset だけ通す）", test_revision_guard),
    ("定型更新が見張りを通る（止まったら 1・登録簿は戻した後の値から）", test_refresh_is_guarded),
    ("OECD の企業統計の取得は指標ごとに 1 回", test_sdbs_requests_are_shared),
    ("取得元の明らかな誤りの保留（宣言した国の宣言した値だけ・理由を返す・直れば自動で入る）", test_withheld),
    ("期を限った保留と、区分の中身が違う期の読み方（単年・範囲・パネル）", test_withheld_periods),
    ("OECD が秘匿とした行と、企業統計の「信頼性が低い」の印の 0 は値として採らない（ほかの印の 0 は採る）", test_suppressed_is_not_a_value),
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
