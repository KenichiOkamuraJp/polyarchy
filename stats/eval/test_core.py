"""stats.core の単体テスト（ネットワーク不要）：期間表記の厳密解釈・時間コード変換・レジストリ検証。
実行（リポジトリ root）：  python -m stats.eval.test_core
値ストアに依存する検査（数表の恒等式など）は代表系列の値が無いと SKIP を印字して数える。release.sh は
STATS_TEST_STRICT=1 で呼ぶ＝スキップが 1 つでもあれば FAIL（データの復元漏れ・代表系列の改名で検査が黙って外れない）。
"""
import os

from stats.core.periods import convert, matches_freq, parse
from stats.core.registry import Registry, Series, default_registry


def main() -> int:
    ok = True
    n_checks = 0   # 検査の数（下の個別の検査が使う n_chk とは別の名前）
    def chk(cond, msg):
        nonlocal ok, n_checks
        print(("  ✓ " if cond else "  ✗ ") + msg)
        ok &= bool(cond)
        n_checks += 1
    print("=== stats.core 単体テスト ===")
    chk(parse("2024").freq == "a" and parse("FY2024").freq == "fy", "暦年/年度の解釈")
    chk(parse("2024Q1").freq == "q" and parse("FY2024Q1").freq == "fq" and parse("FY2024H2").freq == "h", "四半期/年度四半期/半期")
    chk(parse("2024-03").freq == "m" and parse("2024-13") is None and parse("2024-03-31E").freq == "d", "月/日（不正月は None）")
    chk(parse("2024年") is None and parse("FY24") is None and parse(" 2024 ").freq == "a", "表記外は None・前後空白のみ許容")
    chk(matches_freq("2024", "irr") and not matches_freq("2024", "fy") and not matches_freq("FY2024", "a"), "freq 厳密一致")
    chk(convert("estat_hojin_fy", "19600") == "FY1960" and convert("estat_hojin_fy", "1960") is None, "法企 年度コード")
    chk(convert("estat_hojin_fq", "19542") == "FY1954Q1" and convert("estat_hojin_fq", "20251") == "FY2024Q4", "法企 四半期コード（1-3月は前年度Q4）")
    chk(convert("estat_cpi_time", "2026000707") == "2026-07" and convert("estat_cpi_time", "2025100000") == "FY2025"
        and convert("estat_cpi_time", "2025000000") == "2025" and convert("estat_cpi_time", "2025000708") is None, "CPI/労調 時間コード")
    reg = default_registry()
    chk(len(reg.series) >= 500, f"既定レジストリ読込 {len(reg.series)} 系列（2026-08 時点 528・大量欠落を検知するため下限 500）")
    chk(all(not s.violations() for s in reg.series.values()), "全系列が契約検証を通る")
    # B23（2026-11-01）：登録簿は重複の多い欄を共有の表（series_shared.json）に寄せ、読むときに展開する＝系列の定義は不変
    import shutil
    import tempfile
    from pathlib import Path as _P
    from stats.core.paths import REGISTRY_PATH
    from stats.core.registry import shared_path
    from stats.ingest import seed_registry as _seed
    _tmp = _P(tempfile.mkdtemp())
    try:
        import contextlib
        import io as _io
        with contextlib.redirect_stdout(_io.StringIO()):
            built = _seed.main(_tmp / "series.jsonl")
        back = Registry.load(_tmp / "series.jsonl")
        chk(isinstance(built, list) and [s.series_id for s in built] == list(back.series)
            and all(back.series[s.series_id] == s for s in built),
            f"B23 書き出して読み戻した全系列が書き出す前と同じ（{len(back.series)} 系列・順序も）")
        chk(isinstance(built, list) and list(reg.series) == [s.series_id for s in built] and all(reg.series[s.series_id] == s for s in built),
            "B23 git の登録簿が seed_registry の出力と同じ（定義を変えたのに作り直していない、を検知）")
        mb = REGISTRY_PATH.stat().st_size / 1e6
        chk(mb < 25 and shared_path(REGISTRY_PATH).exists(), f"B23 登録簿 {mb:.1f} MB＜25 MB（GitHub の警告 50 MB）・共有の表がある")

        def _fails(mut) -> bool:
            d = _P(tempfile.mkdtemp())
            try:
                shutil.copy2(_tmp / "series.jsonl", d / "series.jsonl")
                shutil.copy2(shared_path(_tmp / "series.jsonl"), shared_path(d / "series.jsonl"))
                mut(d)
                try:
                    Registry.load(d / "series.jsonl")
                except ValueError:
                    return True
                return False
            finally:
                shutil.rmtree(d, ignore_errors=True)

        def _bump(d):  # 共有の表を 1 字変える＝登録簿の行と組が食い違う
            p = shared_path(d / "series.jsonl")
            p.write_text(p.read_text(encoding="utf-8").replace("。", "．", 1), encoding="utf-8")

        def _oob(d):   # 番号が表の外
            p = d / "series.jsonl"
            lines = p.read_text(encoding="utf-8").splitlines(True)
            i = next(k for k, ln in enumerate(lines) if '"notes@"' in ln)
            import json as _json
            row = _json.loads(lines[i]); row["notes@"] = 10 ** 6; lines[i] = _json.dumps(row, ensure_ascii=False) + "\n"
            p.write_text("".join(lines), encoding="utf-8")
        chk(_fails(lambda d: shared_path(d / "series.jsonl").unlink()) and _fails(_bump) and _fails(_oob),
            "B23 共有の表が無い・組が食い違う・番号が表の外＝黙って読まずにエラー")
    finally:
        shutil.rmtree(_tmp, ignore_errors=True)
    bad = Series(series_id="Mof.hojin.x.fy", title="t", org="mof", source_url="https://x", accessor={"type": "estat"}, freq="fy")
    chk(any("命名規則" in e for e in bad.violations()), "命名規則違反を検出")
    bad2 = Series(series_id="ipss.pop.x.a", title="t", org="ipss", source_url="https://x", accessor={"type": "ipss_xlsx"}, freq="a", kind="projection")
    chk(any("projection" in e for e in bad2.violations()), "projection の必須欄欠落を検出")
    # 発見層ゴールデン（stats-v1 基線・2026-08-21）：拡充で系列が増えても基線の代表系列が limit 内から押し出されないこと
    import json
    from stats.core.paths import DATA_DIR
    gold = [json.loads(l) for l in (DATA_DIR / "eval" / "find_golden.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    # ファミリー畳み（段 2）：既定は細分を畳み全体系列を残す／industry・size 指定で展開
    rows, fams, total = reg.search_collapsed("売上高")
    chk(total >= 60 and len(fams) == 1 and fams[0]["id_pattern"] == "mof.hojin.sales.{industry}-{size}.fy"
        and all(s.dims in ("allexfin-allsize", "") for s in rows), "『売上高』＝細分を 1 ファミリーに畳み series は全体系列のみ")
    chk(fams[0]["series_count"] + len(rows) == total and any("allsize" in c["sizes"] and "capu10m" in c["sizes"] for c in fams[0]["combinations"]),
        "ファミリーの series_count＋series 行＝total・combinations に全規模＋規模 4 区分（Tier 2）")
    rows2, fams2, _ = reg.search_collapsed("売上高", industry="mfg_food")
    chk(len(rows2) == 5 and not fams2 and {reg.split_dims(s.dims)[1] for s in rows2} == {"allsize", "cap1b", "cap100m-1b", "cap10m-100m", "capu10m"},
        "industry 指定＝畳まず行で返す（全規模＋4 区分）")
    rows3, fams3, total3 = reg.search_collapsed("売上高", size="cap1b", limit=100)
    chk(total3 >= 62 and len(rows3) == total3 and not fams3 and all(reg.split_dims(s.dims)[1] == "cap1b" for s in rows3),
        "size 指定＝畳まず行で返す（Tier 2 後は業種 62 × cap1b）")
    _, fams4, _ = reg.search_collapsed("労働分配率")
    chk(not fams4, "細分が閾値（3）以下なら畳まない（労働分配率＝派生・規模 3 区分）")
    # 第 7 弾 段 A（2026-08-22・要件源＝利用側プロジェクト ドッグフーディング）：偽の「ない」を返さない
    # S-1 複数語クエリ＝空白区切りの AND（以前はクエリ丸ごとの部分一致で常に 0 件）
    chk(reg.search("固定資本減耗 民間", dataset="sna2020")[1] > 0 and reg.search("法人企業統計 売上高 製造業")[1] > 0,
        "S-1 複数語クエリが AND で当たる（固定資本減耗 民間／法人企業統計 売上高 製造業）")
    th = reg.token_hits("固定資本減耗 雇用者報酬 純付加価値", dataset="sna2020")
    chk(th["固定資本減耗"] > 0 and th["雇用者報酬"] > 0 and th["純付加価値"] == 0, "S-1 0 件診断＝語ごとの単独該当数（純付加価値は本当に未収録＝0）")
    chk(reg.search("介護報酬 診療報酬")[1] == 0 and not any(reg.token_hits("介護報酬 診療報酬").values()), "S-1 本当に無い語は 0 件のまま（推測で返さない）")
    # S-4 融合複合語＝英数字と和字の境界で分割（第 9 弾・2026-08-29：「実質GDP」が 0 件で利用者が ESRI へ出た実ログ）
    chk(reg.tokenize("実質GDP") == ["実質", "GDP"] and reg.tokenize("GDPギャップ") == ["GDP", "ギャップ"]
        and reg.tokenize("e-Stat") == ["e-Stat"] and reg.tokenize("実質GDP 四半期") == ["実質", "GDP", "四半期"],
        "S-4 tokenize＝融合複合語を境界で分割・ASCII 内の記号（e-Stat）は分割しない")
    chk(reg.search("実質GDP")[1] > 0 and any(s.series_id == "cao.qe2020.gdp_real.sa.q" for s in reg.search("実質GDP")[0]),
        "S-4 「実質GDP」が QE 実質系列に当たる（2026-08-28 実ログの 0 件を再現させない）")
    chk(any(s.series_id == "boj.gap.output_gap.q" for s in reg.search("GDPギャップ")[0]),
        "S-4 「GDPギャップ」（内閣府の呼称）が日銀 需給ギャップに当たる")
    # 第 9 弾 発見層の畳み軸の一般化（2026-08-29）：variant 軸（qe2020）と freq 軸（cao_gap）
    vrows, vfams, vtotal = reg.search_collapsed("実質GDP", limit=20)
    chk(any(s.series_id == "cao.qe2020.gdp_real.sa.q" for s in vrows)
        and not any(s.dataset == "qe2020" and s.measure == "private_consumption_real" for s in vrows)
        and any(f.get("axis") == "variant" and f.get("variant") == "real" for f in vfams),
        "variant 畳み＝GDP は行に残り・需要項目は variant カードへ（実質GDP）")
    vf = next(f for f in vfams if f.get("variant") == "real")
    chk(vf["id_pattern"] == "cao.qe2020.{item}_real.sa.q" and any(it["slug"] == "private_consumption" for it in vf["items"])
        and vf["series_count"] == len(vf["items"]),
        "variant カード＝id_pattern・items 語彙・series_count が整合")
    ds_seen = {s.dataset for s in vrows}
    chk("sna2020" in ds_seen,
        "variant 畳みで qe2020 の独占が解け、年次 SNA が top20 に戻る（劣化対策の目的）")
    frows, ffams, _ = reg.search_collapsed("GDPギャップ", limit=20)
    chk(any(s.series_id == "cao.cao_gap.gdp_gap.q" for s in frows)
        and not any(s.series_id in ("cao.cao_gap.gdp_gap.a", "cao.cao_gap.gdp_gap.fy") for s in frows),
        "freq 畳み＝最も細かい四半期を行に残す（利用側が見落とした .q が構造的に前へ）")
    ff = next(f for f in ffams if f.get("axis") == "freq" and f.get("measure") == "gdp_gap")
    chk(ff["kept"] == "cao.cao_gap.gdp_gap.q" and {x["freq"] for x in ff["freqs"]} == {"q", "a", "fy"}
        and ff["id_pattern"] == "cao.cao_gap.gdp_gap.{freq}",
        "freq カード＝kept・freqs（全周期の series_id）・id_pattern")
    erows, efams, _ = reg.search_collapsed("GDPギャップ", limit=50, freq="a")
    chk(any(s.series_id == "cao.cao_gap.gdp_gap.a" for s in erows) and not any(f.get("axis") == "freq" for f in efams),
        "freq 指定＝freq 軸は畳まず行で返す（escape hatch）")
    chk(any(s.series_id == "cao.qe2020.gdp_real_qoq.sa.q" for s in reg.search_collapsed("実質GDP前期比", limit=20)[0]),
        "variant 単独系列（gdp_real_qoq）は畳まれず行のまま")
    # S-5 英字の大小無視（2026-08-29 利用側指摘：年次 SNA の表題は「実質国内総生産」＝ローマ字 GDP は id の gdp にしか無い）
    jp_rows = reg.search_collapsed("実質GDP", limit=20)[0]
    chk(any(s.series_id == "cao.sna2020.gdp_real.fy" for s in jp_rows) and any(s.series_id == "cao.sna2020.gdp_real.a" for s in jp_rows),
        "S-5 「実質GDP」に年次 SNA 実質GDP本体（fy・a）が行で出る（casefold）")
    chk(reg.search("gdpデフレーター")[1] > 0 and reg.search("GDPデフレーター")[1] == reg.search("gdpデフレーター")[1],
        "S-5 英字の大小で該当数が変わらない")
    chk(ff["series_count"] == len(ff["freqs"]) - 1 and any(x.get("kept_in_series") for x in ff["freqs"]),
        "freq カード＝series_count は畳んだ数（kept は kept_in_series で明示）")
    # S-2 目録の measures／units は全件（以前は [:40]／[:6] で value_added 等 6 件・sna2020 26 件が黙って消えていた）
    cat = {d["dataset"]: d for d in reg.catalog()}
    miss = {ds: sorted({x.measure for x in reg.series.values() if x.dataset == ds and x.measure} - set(cat[ds]["measures"])) for ds in cat}
    chk(not any(miss.values()), f"S-2 目録の measures ⊇ レジストリの measure 集合（全 dataset）{ {k: v for k, v in miss.items() if v} }")
    chk("value_added" in cat["hojin"]["measures"] and "tangible_fixed_assets" in cat["hojin"]["measures"] and "stock.land" in cat["sna2020"]["measures"],
        "S-2 value_added・tangible_fixed_assets・stock.land が目録に出る")
    chk(all(set(cat[ds]["units"]) == {x.unit for x in reg.series.values() if x.dataset == ds and x.unit} for ds in cat), "S-2 目録の units も全件")
    # S-3 unknown_series の診断＝measure はあるが dims の組合せが無いとき、収録済みの組合せを返す
    cov = reg.diagnose_unknown("mof.hojin.sales.nosuch_industry-cap1b.fy")
    chk(cov and cov["measure"] == "sales" and cov["requested_dims"] == "nosuch_industry-cap1b" and any("allexfin" in c["industries"] for c in cov["combinations"]),
        "S-3 measure 収録済み＋dims 不一致＝coverage.combinations を返す")
    chk(reg.diagnose_unknown("mof.hojin.nosuch_measure.allexfin-allsize.fy") is None and reg.diagnose_unknown("xx") is None, "S-3 measure 自体が無ければ None")
    # S-3 の ID の分解は登録済みの形に合わせる（2026-10-09＝位置で切っていたため 929 系列で黙って効かなかった）
    cov_f = reg.diagnose_unknown("boj.fof.stock.assets_total.nosuch.fy")
    cov_t = reg.diagnose_unknown("soumu.tokitsu.net_assets.nosuch.fy.pref")
    chk(cov_f and cov_f["measure"] == "stock.assets_total" and cov_f["requested_dims"] == "nosuch", "S-3 点を含む measure（fof の stock.*）も診断できる")
    chk(cov_t and cov_t["measure"] == "net_assets" and cov_t["requested_dims"] == "nosuch", "S-3 地域の接尾辞つきの ID（tokitsu の .fy.pref）も診断できる")
    rt = [x.series_id for x in reg.series.values() if reg.split_id(x.series_id) != (x.org, x.dataset, x.measure, x.dims, x.freq)]
    chk(not rt, f"split_id：登録済みの全系列が自分の欄に分かれる（食い違い {rt[:3] or 'なし'}）")
    # ファミリーカードの並び：dataset 固有の語彙を持つ dims は dim_order にも原表の順がある（2026-10-09＝fof_jgb の保有者が字順だった）
    from stats.core.dim_vocab import dim_label as _dl, dim_order as _do
    _no_order = sorted({x.dataset for x in reg.series.values() if x.dims and not x.dataset.startswith("hojin")
                        for a in [reg.split_dims(x.dims)[0]] if _dl("industry", a, x.dataset) != a and a not in _do("industry", x.dataset)})
    chk(not _no_order, f"dims に固有の語彙がある dataset は dim_order に並びがある（欠け {_no_order or 'なし'}）")
    # §5.4 利用者が「残してほしい」と明記した注記（付加価値は定義値を直接引く・合成しない）
    from stats.core.hojin_vocab import HOJIN_ANALYSIS_NOTES
    chk("定義値" in HOJIN_ANALYSIS_NOTES["value_added"] and "合成しない" in HOJIN_ANALYSIS_NOTES["value_added"]
        and "analysis_notes" in cat["hojin"] and cat["hojin"]["analysis_notes"]["value_added"] == HOJIN_ANALYSIS_NOTES["value_added"],
        "analysis_notes.value_added＝『定義値を直接引く・合成しない』が目録に載る（利用側プロジェクト §5.4）")
    # 段 B：land／fixed_assets／total_assets／net_assets が業種×規模の全セルにある（D-3）
    for meas in ("land", "fixed_assets", "total_assets", "net_assets"):
        n = sum(1 for x in reg.series.values() if x.dataset == "hojin" and x.measure == meas)
        chk(n >= 306 and reg.get(f"mof.hojin.{meas}.mfg_food-cap1b.fy") is not None, f"段 B {meas}＝業種×規模 {n} 系列（mfg_food-cap1b あり）")
    # 第 8 弾 第 1 便（2026-08-24）：制度部門別勘定の恒等式が閉じる（値ストアがあるときだけ）＋注記
    from stats.core.values import ValueStore as _VS
    _vs = _VS()

    def _v(sid, p):
        r = _vs.lookup(sid, p, "JP")
        return float(r.value) if r else None

    def _v_r(sid, p, region):
        r = _vs.lookup(sid, p, region)
        return int(r.value) if r else None

    skipped: list[str] = []
    def need(sid):
        """値ストア依存のブロックの前提（代表系列の値がある）。無ければ SKIP を印字して数える＝黙って飛ばさない。"""
        if _vs.has_data(sid):
            return True
        skipped.append(sid)
        print(f"  - SKIP 値ストア依存の検査（{sid} の値が無い）")
        return False
    if need("cao.sna_sector.saving_net.nfc.fy"):
        bad = []
        for slug in ("nfc", "fin", "gg", "hh", "npish"):
            for y in ("FY2024", "FY2015", "FY2000"):
                parts = [_v(f"cao.sna_sector.{m}.{slug}.fy", y) for m in ("saving_net", "capital_transfers_received", "capital_transfers_paid", "gross_fixed_capital_formation")]
                cfc, nl = _v(f"cao.sna2020.cfc_sector.{slug}.fy", y), _v(f"cao.sna2020.net_lending.{slug}.fy", y)
                inv = _v(f"cao.sna_sector.inventory_change.{slug}.fy", y) or 0
                land = _v(f"cao.sna_sector.land_purchase_net.{slug}.fy", y) or 0
                if None in parts or cfc is None or nl is None:
                    bad.append(f"{slug}/{y}:欠"); continue
                sv, ctr, ctp, gfcf = parts
                if abs(sv + ctr - ctp - (gfcf - cfc + inv + land) - nl) > 0.6:
                    bad.append(f"{slug}/{y}")
        chk(not bad, f"F-2 資本勘定の恒等式（純貸出＝貯蓄純＋資本移転受−払−(総固定資本形成−固定資本減耗＋在庫変動＋土地購入純)）が 5 部門×3 年で付表 18 と一致{bad[:4]}")
        bad = [f"{slug}/{y}" for slug in ("nfc", "fin", "gg", "hh", "npish") for y in ("2023", "2010")
               if abs((_v(f"cao.sna_sector_bs.assets_total.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.nonfinancial_assets.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.financial_assets.{slug}.a", y) or 0)) > 0.6
               or abs((_v(f"cao.sna_sector_bs.assets_total.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.liabilities.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.net_worth.{slug}.a", y) or 0)) > 0.6]
        chk(not bad, f"F-3 BS の恒等式（非金融＋金融＝期末資産＝負債＋正味資産）が 5 部門×2 年で成立{bad[:4]}")
    # 第 12 弾 第 2 便（2026-10-02）：期の定義の宣言（stats.core.period_basis）。新しい dataset は宣言するか理由つきで未宣言に載せる
    from stats.core.period_basis import basis_of as _pb_basis, is_covered as _pb_covered, label_of as _pb_label
    regd = [s2 for s2 in reg.series.values() if s2.status == "registered"]
    miss = sorted({s2.dataset for s2 in regd if not _pb_covered(s2.dataset)})
    chk(not miss, f"第12弾 期の定義：登録済みの全 dataset が宣言済み・measure 規則・理由つき未宣言のいずれか{miss}")
    bad = sorted({f"{s2.dataset}/{s2.freq}" for s2 in regd if _pb_basis(s2.dataset, s2.measure, s2.freq) and not _pb_label(s2.dataset, s2.measure, s2.freq)})
    chk(not bad, f"第12弾 期の定義：宣言が周期と組み合う（表示名が引ける）{bad}")
    chk(_pb_label("sna_sector_bs", "net_worth", "a") == "暦年末" and _pb_label("fof", "stock.assets_total", "fy") == "年度末"
        and _pb_label("fof", "flow.assets_total", "fy") == "年度（期中）" and _pb_label("roudou", "unemployment_rate", "m") is None,
        "第12弾 期の定義：代表例（SNA の BS＝暦年末・資金循環ストック＝年度末・フロー＝期中・労調＝未宣言）")
    # 第 12 弾 第 6 便（2026-10-02）：社会資本ストック推計＝部門の『全国』行（都道府県ファイル）＝全国ファイルの部門の値・沖縄の復帰前は値なし・粗≧純
    if need("cao.infra_stock.net_stock.total.fy"):
        bad = [f"{sec}/{m}/{y}" for sec in ("roads", "sewerage", "water_supply") for m in ("net_stock", "gross_stock")
               for y in ("FY1980", "FY2020")
               if _v(f"cao.infra_stock.{m}.{sec}.fy", y) is None or _v(f"cao.infra_stock.{m}.{sec}.fy", y) != _v(f"cao.infra_stock_pref.{m}.{sec}.fy.pref", y)]
        bad += [f"粗<純/{y}" for y in ("FY1953", "FY2020") if (_v("cao.infra_stock.gross_stock.total.fy", y) or 0) < (_v("cao.infra_stock.net_stock.total.fy", y) or 1e18)]
        ok_okinawa = _v_r("cao.infra_stock_pref.net_stock.total16.fy.pref", "FY1971", "47") is None and _v_r("cao.infra_stock_pref.net_stock.total16.fy.pref", "FY1972", "47") is not None
        n47 = sum(1 for i in range(1, 48) if _v_r("cao.infra_stock_pref.net_stock.total16.fy.pref", "FY2020", f"{i:02d}") is not None)
        chk(not bad and ok_okinawa and n47 == 47, f"第12弾 社会資本ストック：部門の全国行＝全国ファイル・粗≧純・沖縄は 1972 年度から・47 都道府県{bad}{n47}")
    # 第 12 弾 第 5 便（2026-10-02）：純計（財政統計 第16表）・社会保障財源（第14表）・国債の保有者別（資金循環の細目）＋財政統計の単位の整合
    if need("mof.zaisei.junkei_net_total.revenue.fy"):
        bad = []
        for side in ("revenue", "expenditure"):
            for y in ("FY1987", "FY2008", "FY2024"):
                g = {m: _v(f"mof.zaisei.junkei_{m}.{side}.fy", y) for m in ("general_account", "special_accounts", "gross_total", "duplication", "net_of_duplication")}
                if None in g.values() or abs(g["gross_total"] - g["general_account"] - g["special_accounts"]) > 1 or abs(g["net_of_duplication"] - g["gross_total"] + g["duplication"]) > 1:
                    bad.append(f"{side}/{y}")
        chk(not bad, f"第12弾 純計（第16表）：合計＝一般会計＋特別会計・差引額＝合計−重複額（±1）{bad}")
        # 単位の整合（2026-10-02 に第1表の単位表示『円』の誤りをこの突き合わせで検出＝正しくは千円）
        bad = [y for y in ("FY1990", "FY2010", "FY2023")
               if _v("mof.zaisei.expenditure_total.settled.fy", y) != _v("mof.zaisei.expenditure_total_major.settled.fy", y)
               or abs(_v("mof.zaisei.expenditure_total.settled.fy", y) / 1000 - _v("mof.zaisei.junkei_general_account.expenditure.fy", y)) > 1
               or abs(_v("mof.zaisei.revenue_total.settled.fy", y) / 1000 - _v("mof.zaisei.revenue_total_major.settled.fy", y)) > 1]
        units = {reg.series[sid].unit for sid in ("mof.zaisei.expenditure_total.settled.fy", "mof.zaisei.expenditure_total_major.settled.fy")}
        chk(not bad and units == {"千円"}, f"第12弾 財政統計の単位：第1表（千円）＝第20表（千円）・第1表÷1000＝第16表／第4表（百万円・±1）{bad}{units}")
    if need("ipss.shaho_fin.total.total.fy"):
        def _sf(m, y):
            return _v(f"ipss.shaho_fin.{m}.total.fy", y)
        bad = [y for y in ("FY1951", "FY1990", "FY2023", "FY2024")
               if abs(_sf("total", y) - _sf("contributions", y) - _sf("tax", y) - _sf("capital_income", y) - _sf("other", y)) > 2
               or abs(_sf("contributions", y) - _sf("contributions_insured", y) - _sf("contributions_employer", y)) > 1
               or abs(_sf("tax", y) - _sf("tax_state", y) - _sf("tax_other_public", y)) > 1]
        chk(not bad, f"第12弾 社会保障財源：合計＝保険料＋公費＋資産収入＋その他・保険料＝被保険者＋事業主・公費＝国庫＋他の公費（億円の丸め）{bad}")
    if need("boj.fof_jgb.jgb_holdings.total.fy"):
        bad = [y for y in ("FY1979", "FY2000", "FY2024") if _v("boj.fof_jgb.jgb_holdings.total.fy", y) != _v("boj.fof_jgb.jgb_outstanding.total.fy", y)]
        chk(not bad, f"第12弾 国債・財投債：保有（資産）の合計＝発行残高（負債）の合計（資金循環の恒等式）{bad}")
    # 第 12 弾 第 4 便（2026-10-02）：統一的な基準による財務書類（都道府県）。原表の中で常に成り立つ関係だけを固定する
    # （資産合計＝負債合計＋純資産合計は原表自体が外れる団体・年度がある＝FY2024 福井県 全体 等＝固定しない・注記に事実）
    if need("soumu.tokitsu.net_assets.general.fy.pref"):
        def _t(m, b, fy, p):
            return _v_r(f"soumu.tokitsu.{m}.{b}.fy.pref", f"FY{fy}", p)
        bad, n_chk = [], 0
        for b in ("general", "whole", "consolidated"):
            for fy in (2016, 2020, 2024):
                for p in (f"{i:02d}" for i in range(1, 48)):
                    a_ = _t("assets_total", b, fy, p)
                    if a_ is None:
                        continue
                    n_chk += 1
                    if a_ != _t("liabilities_net_assets_total", b, fy, p):
                        bad.append(f"A=負債及び純資産/{b}/{fy}/{p}")
                    if _t("net_assets", b, fy, p) != _t("nw_closing", b, fy, p):
                        bad.append(f"BS=NW/{b}/{fy}/{p}")
                    nc, nn = _t("net_cost", b, fy, p), _t("nw_net_cost", b, fy, p)
                    if nc is not None and nn is not None and abs(nc + nn) > 1:
                        bad.append(f"PL=NW/{b}/{fy}/{p}")
                    cc, cd = _t("cf_cash_closing", b, fy, p), _t("cash_deposits", b, fy, p)
                    if cc is not None and cd is not None and abs(cc - cd) > 1:
                        bad.append(f"CF=BS/{b}/{fy}/{p}")
        chk(not bad and n_chk > 300, f"第12弾 統一的な基準：資産合計＝負債及び純資産合計・BS 純資産＝NW 期末・純行政コスト PL＝NW・期末現金預金 CF＝BS（±1・{n_chk} 組）{bad[:4]}")
        cov = {fy: sum(1 for p in (f"{i:02d}" for i in range(1, 48)) if _t("assets_total", "general", fy, p) is not None) for fy in (2016, 2017, 2018, 2024)}
        chk(cov == {2016: 40, 2017: 46, 2018: 47, 2024: 47} and _t("net_assets", "general", 2016, "13") is None,
            f"第12弾 統一的な基準：収録団体数（FY2016 は 40＝H28 版 39＋H29 版の前年度シート 1・東京都は無い）{cov}")
    # 第 12 弾 第 3 便（2026-10-02）：国の財務書類＝貸借の恒等式・増減計算書の式・期首＝前期末（百万円の丸めで ±2）
    if need("mof.zaimu_shorui.net_assets.national.fy"):
        def _z(m, k, fy):
            return _v(f"mof.zaimu_shorui.{m}.{k}.fy", f"FY{fy}")
        bad = []
        for k, yrs in (("national", range(2017, 2025)), ("consolidated", range(2019, 2025))):
            for y in yrs:
                a_, l_, n_ = _z("assets_total", k, y), _z("liabilities_total", k, y), _z("net_assets", k, y)
                if None in (a_, l_, n_) or abs(a_ - l_ - n_) > 2:
                    bad.append(f"BS/{k}/{y}")
                    continue
                parts = [_z(m, k, y) or 0 for m in ("nw_opening", "nw_operating_costs", "nw_financing", "nw_revaluation", "nw_fx_translation",
                                                     "nw_pension_deposit_change", "nw_consolidation_scope", "nw_other")]
                if abs(sum(parts) - (_z("nw_closing", k, y) or 1e18)) > 2 or _z("nw_closing", k, y) != n_:
                    bad.append(f"NW/{k}/{y}")
                if _z("operating_costs_total", k, y) != -(_z("nw_operating_costs", k, y) or 0):
                    bad.append(f"PL/{k}/{y}")
                if y > yrs[0] and _z("nw_opening", k, y) != _z("nw_closing", k, y - 1):
                    bad.append(f"期首/{k}/{y}")
        chk(not bad, f"第12弾 国の財務書類：資産＝負債＋資産・負債差額／増減計算書の式・期末＝BS／業務費用＝増減計算書のⅡ／期首＝前期末（±2）{bad[:4]}")
        # FY2024 の一般会計・特別会計は 2026-12-26 の取込から（それまでの Excel は暗号化＝未収録）。連結・翌年版の前年度列で埋めず、自分の年版の本年度列から採る
        rec = _vs.lookup("mof.zaimu_shorui.net_assets.national.fy", "FY2024", "JP")
        acc = rec.accessor if rec else {}
        chk(acc.get("file") == "fy2024/national/fy2024gassan.xlsx" and acc.get("col") == "本会計年度"
            and _z("net_assets", "national", 2024) != _z("net_assets", "consolidated", 2024),
            f"第12弾 国の財務書類：FY2024 の一般会計・特別会計は FY2024 版の本会計年度列＝連結で埋めていない（{acc.get('file')}・{acc.get('col')}）")
    # 第 12 弾 第 1 便（2026-10-02）：公的企業の BS・一般政府の部門別（付表 3・付表 6）
    if need("cao.sna_sector_bs.net_worth.nfc_public.a"):
        bad = [f"{slug}/{y}" for slug in ("nfc_public", "fin_public") for y in ("2024", "2010", "1994")
               if abs((_v(f"cao.sna_sector_bs.assets_total.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.nonfinancial_assets.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.financial_assets.{slug}.a", y) or 0)) > 0.6
               or abs((_v(f"cao.sna_sector_bs.assets_total.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.liabilities.{slug}.a", y) or 0) - (_v(f"cao.sna_sector_bs.net_worth.{slug}.a", y) or 0)) > 0.6]
        chk(not bad, f"第12弾 公的企業 2 部門の BS 恒等式（非金融＋金融＝期末資産＝負債＋正味資産）{bad[:4]}")
        chk(all(abs((_v("cao.sna_sector_bs.fixed_assets.nfc_public.a", y) or -1) - (_v("cao.sna_fcs.total.nfc_public.a", y) or -2)) < 0.05 for y in ("2024", "1994")),
            "第12弾 公的非金融企業の固定資産（si13）＝固定資本ストックマトリックスの公的非金融法人（別表と一致）")
    if need("cao.sna_gg_bs.financial_assets.total.a"):
        from stats.ingest.seed_registry import GG_ACC_ROWS, GG_BS_ROWS
        subs = ("cg", "lg", "ssf")
        bad = []
        for meas, _t, _l, _o, by_sub in GG_BS_ROWS:
            for y in ("2024", "2010", "1995"):
                tot = _v(f"cao.sna_gg_bs.{meas}.total.a", y)
                if not by_sub or tot is None:
                    continue
                parts = [_v(f"cao.sna_gg_bs.{meas}.{s2}.a", y) for s2 in subs]
                if None in parts or abs(tot - sum(parts)) > 0.15:
                    bad.append(f"{meas}/{y}")
        chk(not bad, f"第12弾 付表 3：合計＝中央＋地方＋社会保障基金（単純和・部門別がある項目×3 年）{bad[:4]}")
        bad = [f"{m}/{y}" for m, m2 in (("nonfinancial_assets", "nonfinancial_assets"), ("fixed_assets", "fixed_assets"),
                                         ("financial_assets", "financial_assets"), ("currency_deposits_assets", "currency_deposits"),
                                         ("assets_total", "assets_total"), ("liabilities", "liabilities"), ("borrowing", "borrowing"),
                                         ("debt_securities_liabilities", "debt_securities_liabilities"), ("net_worth", "net_worth"))
               for y in ("2024", "2010", "1994")
               if _v(f"cao.sna_gg_bs.{m}.total.a", y) is None or abs(_v(f"cao.sna_gg_bs.{m}.total.a", y) - (_v(f"cao.sna_sector_bs.{m2}.gg.a", y) or 0)) > 0.05]
        chk(not bad, f"第12弾 付表 3 の合計＝制度部門別 BS の一般政府（si3）{bad[:4]}")
        g = [s2 for s2 in reg.series.values() if s2.dataset == "sna_gg_bs" and s2.status == "guide"]
        chk(len(g) == 18 and all(s2.dims in subs and s2.accessor.get("guide", {}).get("why") for s2 in g),
            f"第12弾 付表 3：部門別に推計されていない 6 項目×3 部門は guide（原典で非推計）{len(g)}")
        bad = []
        for meas, *_r in GG_ACC_ROWS:
            for y in ("FY2024", "FY2010", "FY1994"):
                tot = _v(f"cao.sna_gg.{meas}.total.fy", y)
                parts = [_v(f"cao.sna_gg.{meas}.{s2}.fy", y) for s2 in subs]
                if tot is None or None in parts or abs(tot - sum(parts)) > 0.15:
                    bad.append(f"{meas}/{y}")
        chk(not bad, f"第12弾 付表 6：合計＝中央＋地方＋社会保障基金（全項目×3 年）{bad[:4]}")
        bad = [f"{m}/{y}" for m in ("taxes_on_production_imports_received", "subsidies_paid", "property_income_received", "property_income_paid",
                                    "current_taxes_received", "social_benefits_paid", "disposable_income_gross", "final_consumption", "saving_net",
                                    "gross_fixed_capital_formation", "land_purchase_net")
               for y in ("FY2024", "FY2010", "FY1994")
               if abs((_v(f"cao.sna_gg.{m}.total.fy", y) or 0) - (_v(f"cao.sna_sector.{m}.gg.fy", y) or 1e9)) > 0.05]
        bad += [f"capital_transfers_{k}/{y}" for k in ("received", "paid") for y in ("FY2024", "FY2010", "FY1994")
                if abs((_v(f"cao.sna_gg.capital_transfers_{k}.total.fy", y) or 0) - (_v(f"cao.sna_gg.intra_gg_capital_transfers_{k}.total.fy", y) or 0)
                       - (_v(f"cao.sna_sector.capital_transfers_{k}.gg.fy", y) or 1e9)) > 0.15]
        bad += [f"net_lending/{y}" for y in ("FY2024", "FY2010", "FY1994")
                if abs((_v("cao.sna_gg.net_lending.total.fy", y) or 0) - (_v("cao.sna2020.net_lending.gg.fy", y) or 1e9)) > 0.05]
        chk(not bad, f"第12弾 付表 6 の合計＝制度部門別勘定の一般政府（資本移転は一般政府内を相殺した値）・純貸出＝付表 18{bad[:4]}")
        bad = [f"{s2}/{y}" for s2 in subs + ("total",) for y in ("FY2024", "FY2010", "FY1994")
               if abs(sum((_v(f"cao.sna_gg.{m}.{s2}.fy", y) or 0) * k for m, k in (("net_lending", 1), ("interest_paid_pre_fisim", 1), ("interest_received_pre_fisim", -1)))
                      - (_v(f"cao.sna_gg.primary_balance.{s2}.fy", y) or 1e9)) > 0.15]
        chk(not bad, f"第12弾 付表 6：PB＝純貸出＋支払利子（FISIM 調整前）−受取利子（FISIM 調整前）＝原表の注 4{bad[:4]}")
    # 第 8 弾 第 2 便（2026-08-24）：資金循環／固定資本ストック／雇用形態／社会保障給付費の恒等式
    if need("boj.fof.stock.assets_total.hh.fy"):
        bad = []
        for sec in ("nfc", "fin", "gg", "hh", "npish", "row"):
            for kind in ("stock", "flow"):
                for y in ("FY2024", "FY2010"):
                    tot = _v(f"boj.fof.{kind}.assets_total.{sec}.fy", y)
                    if tot is None:
                        continue
                    parts = [_v(f"boj.fof.{kind}.assets_{m}.{sec}.fy", y) for m in
                             ("currency_deposits", "loans", "debt_securities", "equity_investment_trusts", "insurance_pension",
                              "financial_derivatives", "deposits_with_banks", "trade_credit", "accounts_receivable_payable",
                              "portfolio_investment_abroad", "direct_investment_abroad", "other_external_claims",
                              "fiscal_loan_deposits", "foreign_reserves", "other")]
                    if abs(tot - sum(x for x in parts if x is not None)) > 1:
                        bad.append(f"{sec}/{kind}/{y}")
        chk(not bad, f"F-1 資金循環：assets_total ＝ 資産側の各項目の和（6 部門×ストック/フロー×2 年）{bad[:4]}")
        # 2026-08-24 利用側から「assets_total と liabilities_total が同値＝欠陥」と報告があったが、**原典の定義**（balancing を負債側に計上）。
        # 欠陥でないことと、balancing を除いた負債の和が取れることを、両方ゲートで固定して再報告を止める。
        LI = ("loans", "debt_securities", "equity_investment_trusts", "financial_derivatives", "insurance_pension", "deposits_with_banks",
              "trade_credit", "accounts_receivable_payable", "other_external_claims", "other", "currency_deposits", "fiscal_loan_deposits",
              "portfolio_investment_abroad", "direct_investment_abroad")  # `_memo`（再掲＝外貨準備）は足さない
        bad = []
        for sec in ("nfc", "fin", "gg", "hh", "npish", "row"):
            for kind, bal in (("flow", "net_lending"), ("stock", "net_financial_assets")):
                for y in ("FY2024", "FY2010", "FY1990"):
                    tot = _v(f"boj.fof.{kind}.liabilities_total.{sec}.fy", y)
                    if tot is None:
                        continue
                    if abs(tot - sum(_v(f"boj.fof.{kind}.liabilities_{m}.{sec}.fy", y) or 0 for m in LI) - (_v(f"boj.fof.{kind}.liabilities_{bal}.{sec}.fy", y) or 0)) > 1:
                        bad.append(f"{sec}/{kind}/{y}")
        chk(not bad, f"F-1 資金循環：liabilities_total ＝ Σ負債項目 ＋ balancing（資金過不足／金融資産負債差額）{bad[:4]}")
        bad = [f"{sec}/{kind}" for sec in ("nfc", "fin", "gg", "hh", "npish", "row") for kind in ("stock", "flow")
               if abs((_v(f"boj.fof.{kind}.assets_total.{sec}.fy", "FY2024") or 0) - (_v(f"boj.fof.{kind}.liabilities_total.{sec}.fy", "FY2024") or 0)) > 0.5]
        chk(not bad, f"F-1 資金循環：assets_total ＝ liabilities_total は**原典の定義**（balancing を負債側に計上）＝欠陥ではない{bad[:4]}")
        # 再掲項目は `_memo` 接尾辞で機械判別できる（利用側が「合計に足さない」を規則で扱えるように・2026-08-24）
        memo = {s2.measure for s2 in reg.series.values() if s2.dataset == "fof" and s2.measure.endswith("_memo")}
        chk(memo == {"stock.liabilities_foreign_reserves_memo", "flow.liabilities_foreign_reserves_memo"},
            f"F-1 資金循環：再掲項目は `_memo` 接尾辞のみ（外貨準備）＝合計から除く対象が機械で分かる {sorted(memo)}")
        chk(all(m.split(".", 1)[1][len("liabilities_"):].removesuffix("_memo") not in LI for m in memo),
            "F-1 資金循環：`_memo` の項目が合計の構成要素（LI）に含まれていない")
        nlf = [_v(f"cao.sna2020.net_lending_financial.{s2}.fy", "FY2024") for s2 in ("nfc", "fin", "gg", "hh", "npish", "row")]
        chk(all(x is not None for x in nlf) and abs(sum(nlf)) < 0.6, "付表 18 の２．（金融勘定側）＝6 部門の和が 0（資金循環の恒等式）")
    if need("cao.sna_fcs.total.total.a"):
        bad = [y for y in ("2024", "2010", "1994")
               if abs((_v("cao.sna_fcs.total.total.a", y) or 0) - sum(_v(f"cao.sna_fcs.total.{s2}.a", y) or 0 for s2 in ("nfc", "fin", "gg", "hh", "npish"))) > 0.6
               or abs((_v("cao.sna_fcs.total.nfc.a", y) or 0) - (_v("cao.sna_fcs.total.nfc_private.a", y) or 0) - (_v("cao.sna_fcs.total.nfc_public.a", y) or 0)) > 0.6]
        chk(not bad, f"F-4 固定資本ストック：一国計＝Σ制度部門・非金融法人＝民間＋公的{bad}")
        chk(abs((_v("cao.sna_fcs.total.total.a", "2024") or 0) - (_v("cao.sna2020.stock.fixed_assets.total.a", "2024") or 0)) < 0.6,
            "F-4 固定資本ストックの一国計＝ストック編 付表（cao.sna2020.stock.fixed_assets.total）＝別表と一致")
    if need("soumu.roudou_emp.regular.total.q"):
        bad = [q for q in ("2024Q4", "2015Q1", "2002Q1")
               if abs((_v("soumu.roudou_emp.employees_ex_officers.total.q", q) or 0) - (_v("soumu.roudou_emp.regular.total.q", q) or 0) - (_v("soumu.roudou_emp.nonregular.total.q", q) or 0)) > 1.5]
        chk(not bad, f"F-6 労調：役員を除く雇用者＝正規＋非正規（万人の丸めで ±1）{bad}")
    if need("ipss.shaho.benefits.total.fy"):
        bad = [y for y in ("FY2024", "FY2023", "FY2010", "FY1990")
               if abs((_v("ipss.shaho.benefits.total.fy", y) or 0) - sum(_v(f"ipss.shaho.benefits.{m}.fy", y) or 0 for m in ("medical", "pension", "welfare_other"))) > 1.5]
        chk(not bad, f"F-7 社会保障給付費：合計＝医療＋年金＋福祉その他（介護は再掲＝足さない）{bad}")
    # 年版ごとに表の番号が変わる e-Stat の統計（B61・2026-12-20）＝新しい年版の見つけ方（通信なし・表題は e-Stat の実物）
    from stats.ops import estat_edition as _ee
    def _tb(i, name, title):
        return {"@id": i, "STATISTICS_NAME": name, "TITLE": {"@no": "4", "$": title}}
    _t8 = "時系列表 社会保障給付費の部門別推移 {}年度－金額，構成割合（時系列表第8表～第11表）"
    _r5, _r6, _old6 = (_tb("5", "社会保障費用統計 令和5年度社会保障費用統計", _t8.format("1964～2023")),
                       _tb("6", "社会保障費用統計 令和6年度社会保障費用統計", _t8.format("1964～2024")),
                       _tb("60", "社会保障費用統計 令和6年度社会保障費用統計", _t8.format("1950～1963")))
    _all = [_r5, _r6, _old6, _tb("61", "社会保障費用統計 令和6年度社会保障費用統計", "時系列表 機能別社会保障給付費の推移－金額（時系列表第13表）")]
    chk([x["@id"] for x in _ee.newer([_r5], _all, {"5"})] == ["6"] and _ee.newer([_r6], _all, {"6"}) == [] and _ee.newer([_r5], _all, {"5", "6"}) == [],
        "B61 e-Stat の新しい年版：同じ表の新しい版だけを見つける（期間の始まりが違う表・別の表・登録済みの表は拾わない）")
    chk((_ee.edition_of("令和元年度"), _ee.edition_of("平成２年国勢調査基準"), _ee.edition_of("2025年基準消費者物価指数"), _ee.edition_of("人口（2015年～2020年）"),
         _ee.edition_of("労働力調査 基本集計 月次")) == (2019, 1990, 2025, 2020, 0), "B61 版の読み方：元号・全角・西暦・期間の終わり・年が無ければ 0（対象外）")
    _ax = {"tab": {"901": "金額"}, "cat01": {"1": "合計", "6": "公費負担_国庫負担"}}
    chk(_ee.same_codes(_ax, _ax, [{"type": "estat", "cdTab": "901", "cdCat01": "6"}]) == []
        and len(_ee.same_codes(_ax, {**_ax, "cat01": {"1": "合計", "6": "資産収入"}}, [{"cdTab": "901", "cdCat01": "6"}])) == 1,
        "B61 切り替えの条件：使っている分類のコードの名前が新旧で同じ（違えば止まる）")
    chk(all({i for s in reg.series.values() if (s.org, s.dataset) == k for i in _ee.ids_of(s.accessor)} == {_ee.current(k[1])["statsDataId"]} for k in _ee.MANAGED),
        "B61 登録簿の表の番号＝edition_<dataset>.json")
    chk("営業純益" in HOJIN_ANALYSIS_NOTES["value_added_identity"] and "相殺されて消える" in HOJIN_ANALYSIS_NOTES["value_added_identity"],
        "analysis_notes.value_added_identity＝営業純益＝営業利益−支払利息等（支払利息の二重計上を防ぐ・2026-08-24 利用側の実例）")
    from stats.core.dataset_notes import GAP_ANALYSIS_NOTES
    chk("employment_assumption" in GAP_ANALYSIS_NOTES and "vs_oecd" in GAP_ANALYSIS_NOTES,
        "analysis_notes（boj.gap）＝潜在成長率の就業者前提・OECD 成長会計と並べるときの注意")
    # 範囲（2026-12-06・配布 B2）：統計参照DB は日本の公的統計だけ＝国際機関・外国政府の統計は海外統計DB（別のサービス）へ移した。
    # 国別の地域の粒度（cty）・海外の機関・`scope`（jp／intl の区別）は持たない。STAN と JSNA の一致の検査は海外統計DB の test_core の側
    from stats.core.dim_vocab import dim_label
    from stats.core.licenses import LICENSES as _LICENSES
    from stats.core.registry import ORG_NAMES, REGION_LEVELS
    from stats.core.values import ValueStore
    vs = ValueStore()
    _abroad = ("imf", "oecd", "wb", "bls", "eurostat")
    _left = [s.series_id for s in reg.series.values() if s.region_level == "cty" or s.org in _abroad or s.series_id.endswith(".cty")]
    chk(not _left and "cty" not in REGION_LEVELS and not set(_abroad) & set(ORG_NAMES),
        f"範囲＝国別の系列・海外の機関の系列が登録簿に無い（残り {len(_left)}）・地域の粒度と機関名の語彙にも無い")
    try:
        reg.search("付加価値", scope="jp"); _scope_refused = False
    except TypeError:
        _scope_refused = True
    _p0 = reg.get("mof.hojin.sales.allexfin-allsize.fy").payload()
    chk(_scope_refused and "scope" not in _p0 and all("scope" not in d_ for d_ in reg.catalog()),
        "範囲＝`scope` の絞り込みと欄は無い（検索は受け付けない・系列の payload と目録の行に出ない）")
    _accessor_types = {s.accessor.get("type", "") for s in reg.series.values()}
    chk(not _accessor_types & {"oecd_sdmx", "imf_dm", "wb_api", "bls_api", "eurostat_api"} and not set(_abroad) & set(_LICENSES),
        "範囲＝海外の取得元の型・海外の機関のライセンスの行が残っていない")
    chk(dim_label("industry", "mfg_food", "sna_activity") == "食料品", "dim_label は dataset ごとの語彙（sna_activity）")
    # 段 3 品質メタ：断層表の機械適用（典拠＝原典注記・制度文書）
    def kinds(sid):
        return [(b["period"], b["kind"]) for b in reg.get(sid).breaks]
    chk(("FY2021", "accounting") in kinds("mof.hojin.sales.wholesale-allsize.fy") and ("FY2021", "accounting") in kinds("mof.hojin.cogs.mfg_food-allsize.fy")
        and ("FY2021", "accounting") in kinds("mof.hojin.sga.allexfin-cap1b.fy"), "FY2021 accounting（収益認識）が売上高・売上原価・販管費に付く")
    chk(not any(k == "accounting" for _, k in kinds("mof.hojin.employees_avg.allexfin-allsize.fy"))
        and not any(k == "accounting" for _, k in kinds("mof.hojin.operating_profit.allexfin-allsize.fy")),
        "従業員数・営業利益（水準は不変）には accounting 断層が付かない")
    chk(("FY2012", "population") in kinds("mof.hojin.tangible_fixed_assets.allexfin-allsize.fy"), "FY2012 population が有形固定資産に付く")
    chk(("FY2009", "classification") in kinds("mof.hojin.sales.mfg_food-allsize.fy") and ("FY2009", "classification") not in kinds("mof.hojin.sales.mfg_textile_h20-allsize.fy")
        and not any(k == "classification" for _, k in kinds("mof.hojin.sales.mfg_general_machinery-allsize.fy")),
        "FY2009 classification は FY2009 を跨ぐ業種細分のみ（H20 系列・FY2009 開始系列には付かない）")
    chk(reg.get("mof.hojin.sales.mfg_food-allsize.fy").usable_from == "FY2004" and reg.get("mof.hojin.sales.wholesale-allsize.fy").usable_from == "FY2009"
        and reg.get("mof.hojin.sales.allexfin-allsize.fy").usable_from == "FY1960", "usable_from＝製造業内訳 FY2004・非製造業内訳 FY2009・全産業 first_period")
    chk(("FY2004", "classification") in kinds("mof.hojin.employees_avg.mfg_electrical-allsize.fy") and ("FY2004", "classification") not in kinds("mof.hojin.sales.wholesale-allsize.fy"),
        "FY2004 classification は製造業内訳のみ")
    chk(("FY2007", "accounting") in kinds("mof.hojin.officer_bonus.allexfin-allsize.fy"), "役員賞与に FY2007 accounting（利益処分→費用項目・財務省 846 号 §8 注）")
    chk(("FY1975", "classification") in kinds("mof.hojin.sales.mfg_food-allsize.fy") and ("FY1975", "classification") not in kinds("mof.hojin.sales.mfg_wood-allsize.fy"),
        "FY1975 classification は FY1975 を跨ぐ業種細分のみ（財務省 846 号 §9⑹）")
    chk(("FY2007", "coverage") in kinds("mof.hojin.value_added.wholesale-cap1b.fy"), "付加価値に FY2007 定義変更（846 号 §8 算式）")
    chk(all("未確認" not in b.get("source", "") for s in reg.series.values() for b in s.breaks), "断層の典拠に『未確認』が残っていない")
    # 改善 3：quality.json（生成物）＝標本の薄さは上位集計に対する相対散らばりで判定（景気変動を標本誤差と取り違えない）
    from stats.ops.series_quality import QUALITY_PATH
    qj = json.loads(QUALITY_PATH.read_text(encoding="utf-8")) if QUALITY_PATH.exists() else {}
    chk(len(qj) >= 6000, f"quality.json 読込 {len(qj)} 系列")
    chk("volatile" in qj.get("mof.hojin.operating_profit.ict-cap10m-100m.fy", {}).get("flags", [])
        and "volatile" not in qj.get("mof.hojin.operating_profit.mfg-allsize.fy", {}).get("flags", []),
        "volatile＝情報通信×中小の営業利益には立ち・製造業全規模には立たない（相対散らばり）")
    chk("small_cell" in qj.get("mof.hojin.sales.fishery-cap1b.fy", {}).get("flags", []) and qj["mof.hojin.sales.fishery-cap1b.fy"]["population_latest"] < 100,
        "small_cell＝母集団法人数<100 社（漁業×10億以上）")
    b21 = next(b for b in reg.get("mof.hojin.sales.wholesale-allsize.fy").breaks if b["period"] == "FY2021")
    chk(b21.get("affects_from") == "FY2018" and b21.get("affects_to") == "FY2022", "収益認識の断層に影響幅 FY2018〜FY2022")
    chk(all(s.first_period <= b["period"] for s in reg.series.values() for b in s.breaks), "断層は系列の収録開始以降のみ")
    lost = []
    # 判定は**行ベースのみ**＝must_keep が limit 内の series 行に残る＋（打切り語）非 hojin 行数が基線以上。
    # total は判定に使わない（golden の count/truncated_at_baseline は記録用）。理由＝発見層の修正は
    # 「照合を弱める方向のみ」（S-1 AND・S-4 複合語分割・S-5 casefold）＝total の単調増加が正であり、
    # total を固定すると正しい改善を FAIL にしてしまう（2026-08-29 利用側の問いに対する明文化）。
    for g in gold:
        top = reg.search_collapsed(g["query"], limit=g["limit"])[0]  # 実際の応答形（畳んだ後の series 行）で検証
        got = {s.series_id for s in top}
        lost += [f'{g["query"]}:{sid}' for sid in g["must_keep"] if sid not in got]
        if g.get("min_non_hojin") is not None:  # 基線で打切り済みの語＝hojin 以外の件数が基線を下回らない
            n = sum(1 for s in top if s.dataset != "hojin")
            if n < g["min_non_hojin"]:
                lost.append(f'{g["query"]}:非hojin {n}<{g["min_non_hojin"]}')
    chk(gold and not lost, f"発見層ゴールデン {len(gold)} 語：must_keep が limit 内に残る・打切り語は非 hojin 件数が基線以上" + (f"（欠落 {lost[:5]}）" if lost else ""))
    # 発見層 品質 100 問（第 9 弾 発展・2026-08-29）＝「この語で引いたら到達できるか」。TDD の回路：
    # 新規は status=todo で追加（FAIL 可）→ 直したら pass に昇格 → **pass の脱落はここで FAIL**（不退転）。
    # 詳細レポートは python -m stats.eval.find_quality
    from stats.eval.find_quality import check as fq_check, load_entries as fq_load
    fq = fq_load()
    fq_results = {e["id"]: fq_check(reg, e)[0] for e in fq}
    fq_regressed = [e["id"] for e in fq if e.get("status") == "pass" and not fq_results[e["id"]]]
    n_fq_ok = sum(fq_results.values())
    chk(len(fq) >= 200 and not fq_regressed,
        f"発見層 品質 {len(fq)} 問：到達 {n_fq_ok}（{100.0 * n_fq_ok / len(fq):.1f}%）・pass 不退転"
        + (f"（脱落 {fq_regressed[:5]}）" if fq_regressed else f"・todo {len(fq) - n_fq_ok} は改善対象"))
    # dataset 引数の語彙（第 11 弾 第 5 便・2026-09-15）＝series_id の 2 番目の要素の集合。実利用ログの `mof.hojin`・`法人企業統計` は語彙外＝入口で hint
    _ds = reg.dataset_ids()
    chk({"hojin", "cpi2025", "maikin", "sna2020"} <= _ds and "mof.hojin" not in _ds and "法人企業統計" not in _ds,
        f"dataset 語彙 {len(_ds)} 件（hojin/cpi2025/maikin/sna2020 を含み・org 付きや和名は含まない）")
    # 捕捉ログ→品質問題の候補抽出（stats.ops.quality_candidates・2026-08-29）：純関数 candidates_from の規則
    from stats.ops.quality_candidates import candidates_from
    _evs = [
        {"tool": "find_statistics", "query": "茶柱指数", "total": 0, "result_count": 0, "ts": "t1"},
        {"tool": "lookup_statistic", "series_id": "soumu.cpi2020.cpi_all.m", "found": True, "ts": "t2"},
        {"tool": "find_statistics", "query": "存在しないテストクエリ", "total": 0, "result_count": 0, "ts": "t3"},
        {"tool": "find_statistics", "query": "売上高", "total": 300, "result_count": 20, "ts": "t4"},
        {"tool": "find_statistics", "query": "経常利益 製造業 非製造業", "total": 10, "result_count": 0, "family_count": 1, "collapsed": 10, "ts": "t5"},
    ]
    _cands = candidates_from(_evs)
    chk([c["query"] for c in _cands] == ["茶柱指数"]
        and _cands[0]["targets"] == ["soumu.cpi2020.cpi_all.m"] and _cands[0]["status"] == "todo"
        and _cands[0]["source"] == "usage-log",
        "quality_candidates＝0 件は草稿・直後 lookup を target 添付・テスト語は除外・既存の問（売上高）は重複排除")
    chk(all(c["query"] != "経常利益 製造業 非製造業" for c in _cands),
        "quality_candidates＝カードに畳まれた検索（result_count 0・collapsed 10・total 10）は打切りでも 0 件でもない＝草稿にしない")
    r2 = Registry(); r2.register(reg.get("mof.hojin.sales.allexfin-allsize.fy"))
    try:
        r2.register(reg.get("mof.hojin.sales.allexfin-allsize.fy")); chk(False, "重複登録の拒否")
    except ValueError:
        chk(True, "重複登録の拒否")
    from stats.ingest._base import SourceError, _col_index, _col_letter, assert_unique, is_numeric
    from stats.core.values import ValueRecord
    chk(all(is_numeric(x) for x in ("0", "12", "-3.5", "+7", "0.25", ".5", "1e3", "-2.5E-2", " 42 ")), "ingest 数値判定：数値（負・小数・指数）を通す")
    chk(not any(is_numeric(x) for x in ("-", "…", "...", "--", "x", "X", "", "1,234", "12-3", "3.", "1.2.3", "***", "－")),
        "ingest 数値判定：非数値記号（-・…・x・--）を値にしない（e-Stat の '$' も同じ判定）")
    def _vr(period, region, value):
        return ValueRecord(series_id="t.x.y.a", period=period, region=region, value=value, status="", vintage="", retrieved_at="", accessor={})
    assert_unique([_vr("2024", "JP", "1"), _vr("2024", "JP", "1"), _vr("2024", "13", "2")])
    try:
        assert_unique([_vr("2024", "JP", "1"), _vr("2024", "JP", "2")]); chk(False, "ingest 重複検査")
    except SourceError:
        chk(True, "ingest 重複検査：同一 (period, region) の別値はエラー・同値／別地域は許す")
    chk(_col_index("A") == 1 and _col_index("Z") == 26 and _col_index("AA") == 27 and _col_letter(0) == "A" and _col_letter(26) == "AA"
        and all(_col_index(_col_letter(i)) == i + 1 for i in range(0, 800)), "ingest 列記号⇄列番号の往復")
    # ---- ingest 純関数（ネットワーク不要・原典の読み方の要石） ----
    from stats.core.periods import from_wareki_date, from_wareki_fy
    chk(from_wareki_date("S49.9.24") == "1974-09-24" and from_wareki_date("H10.4.1") == "1998-04-01" and from_wareki_date("R8.7.31") == "2026-07-31"
        and from_wareki_date("令和8年7月31日") == "2026-07-31" and from_wareki_date("Ｒ元.5.1") == "2019-05-01", "和暦日付 'S49.9.24'→ISO（漢字/全角/元年も）")
    chk(from_wareki_date("R8.2.30") is None and from_wareki_date("2024-01-01") is None and from_wareki_date("") is None and from_wareki_date("X8.1.1") is None,
        "和暦日付：不正日・表記外・語彙外元号は None")
    chk(from_wareki_fy("令和8年度") == "FY2026" and from_wareki_fy("平成元年度") == "FY1989" and from_wareki_fy("令和 8 年度") == "FY2026"
        and from_wareki_fy("Ｓ60年度") == "FY1985", "和暦年度→FY（年度必須）")
    chk(from_wareki_fy("R6") is None and from_wareki_fy("令和8年") is None and from_wareki_fy("2026年度") is None, "和暦年度：「年度」無し・「年」・西暦は None")
    chk(from_wareki_fy("Ｓ60", require_suffix=False) == "FY1985" and from_wareki_fy("Ｈ元", require_suffix=False) == "FY1989"
        and from_wareki_fy("昭和42", require_suffix=False) == "FY1967" and from_wareki_fy("令和6年度", require_suffix=False) == "FY2024"
        and from_wareki_fy("令和8年", require_suffix=False) is None, "和暦年度（require_suffix=False）：シート名 'Ｓ60'・'Ｈ元' も受ける")
    from stats.ingest.boj_flat import period_of
    chk(period_of("yyyymm", "202407") == "2024-07" and period_of("yyyy", "2024") == "2024" and period_of("yyyyqq", "202403") == "2024Q3",
        "boj_flat 期間コード yyyymm/yyyy/yyyyqq")
    chk(period_of("yyyymm", "202413") is None and period_of("yyyyqq", "202405") is None and period_of("yyyy", "20240") is None,
        "boj_flat 期間コード：範囲外は None")
    from stats.ingest._base import _decimals, cell_text, _pick_row
    chk(_decimals("#,##0.0") == 1 and _decimals("#,##0") == 0 and _decimals("0.00_ ") == 2 and _decimals("General") is None and _decimals("") is None,
        "ingest 表示書式→小数桁（General/空は None）")
    chk(cell_text(534706.19999999995, "#,##0.0") == "534706.2" and cell_text(1.005, "0.00") == "1.01" and cell_text(2.5, "0") == "3"
        and cell_text(-0.04, "0.0") == "0" and cell_text("12", "0") is None and cell_text(1.5, "General") is None,
        "ingest セル値→公表どおりの表示文字列（四捨五入・-0 は 0・文字列/General は None）")
    labels = {1: "国内総生産", 2: "民間最終消費支出", 3: "国内総生産（支出側）", 4: "民間最終消費支出"}
    chk(_pick_row(labels, "国内 総生産") == 1 and _pick_row(labels, "民間最終消費支出", 2) == 4, "ingest 行ラベル：正規化完全一致を優先・occurrence 指定")
    try:
        _pick_row(labels, "民間最終消費支出"); chk(False, "ingest 行ラベル：複数行はエラー")
    except SourceError:
        chk(True, "ingest 行ラベル：複数行はエラー（黙って選ばない）")
    try:
        _pick_row(labels, "雇用者報酬"); chk(False, "ingest 行ラベル：0行はエラー")
    except SourceError:
        chk(True, "ingest 行ラベル：0行はエラー")
    from stats.ingest.mof_zaisei import sheet_to_fy, cell_str
    chk(sheet_to_fy("Ｓ60") == "FY1985" and sheet_to_fy("Ｈ元") == "FY1989" and sheet_to_fy("R6") == "FY2024" and sheet_to_fy("昭和42") == "FY1967"
        and sheet_to_fy("令和6") == "FY2024" and sheet_to_fy("明治元") == "FY1868", "mof_zaisei シート名→年度（漢字/半角/全角/元年）")
    chk(sheet_to_fy("参考") is None and sheet_to_fy("R") is None and sheet_to_fy("令和123") is None, "mof_zaisei シート名：表記外は None")
    chk(cell_str("1,234") == "1234" and cell_str(1234) == "1234" and cell_str(12.0) == "12" and cell_str(12.5) == "12.5"
        and cell_str("－") is None and cell_str(True) is None and cell_str(None) is None, "mof_zaisei セル→文字列（桁区切り除去・整数化・非数値は None）")
    # mof_zaisei year_sheets（第19表(2)・第20表）：手元に原本があるときだけ、解析が 1 つに確定して値ストアと一致することを固定する
    # （原本 cache/ は S3 に上げない＝データ復元だけのクローンでは省略・STRICT のスキップには数えない）
    import glob as _glob
    from pathlib import Path as _P
    from stats.ingest.mof_zaisei import ingest_year_sheets as _iys
    _zs = [x for x in reg.series.values() if x.accessor.get("type") == "mof_zaisei" and x.accessor.get("layout") == "year_sheets"]
    _raw = {f: sorted(_glob.glob(str(DATA_DIR / "cache" / "mof" / "*" / f))) for f in {x.accessor["file"] for x in _zs}}
    if _zs and all(_raw.values()):
        import openpyxl as _ox
        _wbs, _errs, _n = {}, [], 0
        for x in _zs:
            cp = _P(_raw[x.accessor["file"]][-1]).resolve()
            wb = _wbs.setdefault(cp, _ox.load_workbook(cp, data_only=True))
            try:
                recs = _iys(x, wb, cp, "test")
                for r in recs:
                    _n += 1
                    got = _vs.lookup(x.series_id, r.period, "JP")
                    if got is None or got.value != r.value:
                        _errs.append(f"{x.series_id}/{r.period}")
                # 逆向きも＝値ストアにあって解析に無い期（解析が黙って期を落とす）を拾う
                lost = sorted(set(_vs.all_periods(x.series_id)) - {r.period for r in recs})
                _errs += [f"{x.series_id}/{p}（解析に無い）" for p in lost]
            except Exception as e:  # noqa: BLE001
                _errs.append(f"{x.series_id}: {e}")
        chk(not _errs and _n > 0, f"mof_zaisei year_sheets：原本の解析が 1 つに確定し値ストアと双方向で一致（{len(_zs)} 系列・{_n} 値）{_errs[:3]}")
    else:
        print("  - （mof_zaisei year_sheets の原本が手元に無い＝原本との照合は省略）")
    from stats.ingest.soumu_hakusho import wareki_fy, _val
    chk(wareki_fy("令和8年度") == "FY2026" and wareki_fy("平成26年度") == "FY2014" and wareki_fy("令和元年度") == "FY2019" and wareki_fy("令和 8 年度") == "FY2026",
        "soumu_hakusho 和暦年度→FY")
    chk(wareki_fy("令和8年") is None and wareki_fy("2026年度") is None and wareki_fy("") is None, "soumu_hakusho 和暦年度：表記外は None")
    chk(_val("1,234") == "1234" and _val("△ 63") == "-63" and _val("−") is None and _val("") is None and _val("12.5") == "12.5", "soumu_hakusho 値（桁区切り・△→負号・'−' は値なし）")
    from stats.ingest.pdf_hakusho import HakushoParseError, depua, parse_entry_exit
    pua = lambda t: "".join(chr(0x3EDC + int(c)) if c.isdigit() else (chr(0x3EDA) if c == "." else c) for c in t)  # noqa: E731
    toks = ["x", "年度"] + [pua(y) for y in ("81", "82")] + ["開業率", pua("7.2"), pua("6.4"), "廃業率", pua("3.7"), pua("5.8")] \
           + [pua(y) for y in ("99", "00", "01")] + [pua(v) for v in ("4.4", "4.9", "4.4", "4.0", "4.0", "4.4")] + ["12 表", "表題"]
    chk(parse_entry_exit(toks) == [("FY1981", "7.2", "3.7"), ("FY1982", "6.4", "5.8"), ("FY1999", "4.4", "4.0"), ("FY2000", "4.9", "4.0"), ("FY2001", "4.4", "4.4")],
        "pdf_hakusho PUA 写像＋ブロック（年 k → 開業率 k → 廃業率 k・2 ブロック目以降はラベル無し・2 桁年は 50 境界で 19xx/20xx）")
    chk(depua(pua("12.5")) == "12.5", "pdf_hakusho PUA 写像（U+3EDC..＝0..9・U+3EDA＝.）")
    try:
        parse_entry_exit(["年度", pua("81"), pua("82"), pua("7.2")]); chk(False, "pdf_hakusho 率の個数不足はエラー")
    except HakushoParseError:
        chk(True, "pdf_hakusho 率の個数が年の 2 倍でなければエラー（黙って選ばない）")
    from stats.ingest.pdf_shunto import parse_large, parse_sme, ShuntoParseError
    t_large = ["x", "社", "円", "％", "社", "円", "％", "y", "社", "円", "％", "社", "円", "％", "総平均", "19,752", "5.37", "19,195", "5.39", "z"]
    chk(parse_large(t_large) == ["19,752", "5.37", "19,195", "5.39"], "pdf_shunto 大手：2回目の [社,円,％]×2 の直後の数値4つ")
    try:
        parse_large(["社", "円", "％", "社", "円", "％", "1", "2", "3", "4"]); chk(False, "pdf_shunto 大手：1回しか無ければエラー")
    except ShuntoParseError:
        chk(True, "pdf_shunto 大手：[社,円,％]×2 が1回しか無ければエラー")
    nums = [str(i) for i in range(1, 15)]
    t_sme = ["…", "そ", "の", "他", "非", "製", "造", "業"] + ["(1)", "(2)"] + nums + ["end"]
    chk(parse_sme(t_sme) == ["11", "12", "13", "14"], "pdf_shunto 中小：『その他非製造業』（縦書き分割）後の括弧なし数値 [10:14]")
    try:
        parse_sme(["その他非製造業"] + nums[:5]); chk(False, "pdf_shunto 中小：14 個揃わなければエラー")
    except ShuntoParseError:
        chk(True, "pdf_shunto 中小：数値が 14 個揃わなければエラー")
    # 第 9 弾 段 3：QE 公表回の発見（年次索引の決定論パース）と評価照合の独立 CSV パーサ
    from stats.ops.qe_update import csv_value, edition_of_dir, label_of_dir, parse_toukei
    chk(edition_of_dir("qe262") == "2621" and edition_of_dir("qe262_2") == "2622" and edition_of_dir("qe261_2") == "2612",
        "qe_update 公表回コード（1次=qe{YY}{Q}・2次=qe{YY}{Q}_2）")
    chk(label_of_dir("qe262") == "2026年4-6月期 1次速報" and label_of_dir("qe264") == "2026年10-12月期 1次速報",
        "qe_update 公表回の名称（年はデータの年＝20YY）")
    try:
        edition_of_dir("qe265"); chk(False, "qe_update 表記外ディレクトリはエラー")
    except Exception:
        chk(True, "qe_update 表記外ディレクトリ（四半期 5）はエラー＝黙って選ばない")
    toukei = ('<a href="/jp/sna/data/data_list/sokuhou/files/2026/qe262/gdemenuja.html">x</a>'
              '<a href="/jp/sna/data/data_list/sokuhou/files/2026/qe261_2/gdemenuja.html">y</a>'
              '<a href="/jp/sna/data/data_list/sokuhou/files/2026/qe262/gdemenuja.html">重複</a>')
    rel = parse_toukei(toukei)
    chk([r["edition"] for r in rel] == ["2612", "2621"] and rel[-1]["dir"] == "qe262" and rel[-1]["year"] == "2026",
        "qe_update parse_toukei＝重複除去・edition 昇順・最新が末尾")
    qe_csv = ("t\ne\n"
              ',国内総生産(支出側),財貨・サービス,,\n,,純輸出,輸出,輸入\n_\n_\n_\n'
              '1994/ 1- 3.,"521,943.6 ",1.0,2.0,3.0\n 4- 6.,"523,000.0 ",,4.0,\n1995/ 1- 3.,9.9,,,\n')
    chk(csv_value(qe_csv, "1994Q1", "国内総生産(支出側)") == "521943.6"
        and csv_value(qe_csv, "1994Q2", "国内総生産(支出側)") == "523000.0"
        and csv_value(qe_csv, "1994Q2", "財貨・サービス", "輸出") == "4.0"
        and csv_value(qe_csv, "1994Q2", "財貨・サービス", "輸入") is None
        and csv_value(qe_csv, "1995Q1", "国内総生産(支出側)") == "9.9",
        "qe_update csv_value＝独立パーサ（引用符・桁区切り・年キャリー・空欄は None）")

    # 2026-10-06 運用側からの依頼（stats 定型更新で踏んだ 3 件）
    # ① 政府経済見通し＝dataset ごとに対応する版だけと比べる（mitoshi＝閣議決定・mitoshi_mid＝年央試算）。両方の版を要求すると常に「更新あり」
    from stats.ops.freshness import carry_pending, mitoshi_changed
    info = {"mitoshi": {"edition": "2026-01-23"}, "shisan": {"edition": "2026-07-30"}}
    chk(mitoshi_changed("mitoshi", ["2026-01-23 閣議決定（令和8年度の経済見通しと経済財政運営の基本的態度）"], info) is False
        and mitoshi_changed("shisan", ["2026-07-30 年央試算（令和8年度）"], info) is False,
        "freshness mitoshi：収録の版が取得元の最新と一致＝更新なし（閣議決定・年央試算それぞれ）")
    chk(mitoshi_changed("mitoshi", ["2026-01-23 閣議決定（…）"], {**info, "mitoshi": {"edition": "2027-01-22"}}) is True
        and mitoshi_changed("shisan", ["2026-07-30 年央試算（…）"], {**info, "mitoshi": {"edition": "2027-01-22"}}) is False,
        "freshness mitoshi：閣議決定の新版は mitoshi だけを更新ありにする（年央試算の側は動かない）")
    # ② 取込待ち＝検知した日を残し、その日以降に取り込まれる（値の retrieved_at が追いつく）まで消さない
    chk(carry_pending(None, True, "2026-09-01", "2026-10-05") == "2026-10-05", "取込待ち：変化を検知した日から")
    chk(carry_pending("2026-10-05", False, "2026-09-01", "2026-10-06") == "2026-10-05", "取込待ち：翌日の差分が無くても残る（日次の差分で消えない）")
    chk(carry_pending("2026-10-05", False, "2026-10-05", "2026-10-06") is None
        and carry_pending("2026-10-05", True, "2026-10-07", "2026-10-07") is None, "取込待ち：検知の日以降に取り込めば消える")
    chk(carry_pending("2026-10-05", False, "2026-09-01", "2026-10-06", stateless=True) is None,
        "取込待ち：収録と取得元を直接比べる型（QE・見通し 等）は今の比較だけで決める（誤検知が残り続けない）")
    chk(carry_pending("2026-10-05", None, "2026-09-01", "2026-10-06") == "2026-10-05"
        and carry_pending("2026-10-05", None, "2026-09-01", "2026-10-06", stateless=True) == "2026-10-05",
        "取込待ち：probe 失敗（changed=None）の日は前回の状態を持ち越す")
    from stats.ops.freshness import _jst_date
    # 更新の配線の網羅（2026-10-09）：registered（派生でない）の全 accessor.type が refresh の再取込か理由つきの除外の
    # どちらかに載り、freshness の probe が unsupported を出さない（取得元を足して配線を忘れると、更新したつもりで古いまま
    # ＝esri_xlsx_yearsheets の 439 系列が漏れていた）。ingest モジュールが TYPES を持つなら、その type を扱うこと。
    import importlib
    from stats.ops.freshness import EXCLUDED_TYPES, build_probes
    from stats.ops.refresh import TYPE_TO_MODULE
    reg_types = {s.accessor.get("type", "") for s in reg.series.values() if s.status == "registered" and not s.is_derived}
    unwired = sorted(reg_types - set(TYPE_TO_MODULE) - set(EXCLUDED_TYPES))
    chk(not unwired, f"refresh の配線の網羅：registered の type は TYPE_TO_MODULE か除外表に載る（未配線 {unwired or 'なし'}）")
    mis = sorted(t for t, m in TYPE_TO_MODULE.items()
                 if (ty := getattr(importlib.import_module(f"stats.ingest.{m}"), "TYPES", None)) and t not in ty)
    chk(not mis, f"refresh の配線先の ingest が その type を扱う（食い違い {mis or 'なし'}）")
    # 取込の前後の見張り（B60・振る舞いの細部は共有の部品を使う intlstats の test_core）：定型更新が見張りを通り、消失は取込前に戻して 1・
    # 四半期速報は公表回（qe_edition.json）も一緒に戻る・寄与度が丸めで 0.0 になる更新では止まらない
    import contextlib as _cl
    import io as _io
    import os as _os
    import tempfile as _tf
    import types as _ty
    from pathlib import Path as _Path
    from polyarchy_values.values import ValueRecord as _VR, write_values as _wv
    from stats.ops import qe_update as _qe, refresh as _rf
    _sid = next(s.series_id for s in reg.series.values() if s.dataset == "qe2020" and s.status == "registered" and not s.is_derived)
    _keep = {n: getattr(_rf, n) for n in ("VALUES_DIR", "BACKUP_DIR", "run_ingest", "regenerate", "build_plan", "subprocess")}
    _keep_qe = (_qe.EDITION_PATH, _qe.ensure_latest)
    with _tf.TemporaryDirectory() as _t:
        _v, _ed, _got = _Path(_t) / "values", _Path(_t) / "qe_edition.json", []
        _rows = lambda vals: [_VR(_sid, f"2025Q{i}", "JP", x, "", "", "2026-01-01", {}) for i, x in enumerate(vals, 1)]
        try:
            _rf.VALUES_DIR, _rf.BACKUP_DIR, _rf.regenerate = _v, _Path(_t) / "backup", lambda: None
            _rf.build_plan = lambda targets: {"esri": [_sid]}
            _rf.subprocess = _ty.SimpleNamespace(run=lambda *a, **k: None)      # 検査の出力に本物の差分を混ぜない
            _qe.EDITION_PATH = _ed
            _qe.ensure_latest = lambda: bool(_ed.write_text("new"))
            for _new in (("0.1", "0.0", "0.3"), ("0.1", "0.2")):          # 丸めの 0／1 期が消えた
                _ed.write_text("old")
                _wv(_v, _sid, _rows(("0.1", "0.2", "0.3")))
                _os.utime(_v / f"{_sid}.jsonl", (1_000_000_000, 1_000_000_000))
                _rf.run_ingest = lambda plan: _wv(_v, _sid, _rows(_new)) > 0
                with _cl.redirect_stderr(_io.StringIO()):
                    _rc = _rf.main(["--dataset", "qe2020", "--no-gates"])
                _got.append((_rc, _ed.read_text(), [x.value for x in ValueStore(_v)._load(_sid).values()]))
        finally:
            for _n, _x in _keep.items():
                setattr(_rf, _n, _x)
            _qe.EDITION_PATH, _qe.ensure_latest = _keep_qe
    chk(_got == [(0, "new", ["0.1", "0.0", "0.3"]), (1, "old", ["0.1", "0.2", "0.3"])],
        f"B60 定型更新の見張り：丸めの 0 では止まらない・値が消えたら値と公表回を取込前に戻して 1（{_got if len(_got) < 2 or _got[1][0] != 1 else 'ok'}）")
    unsup = sorted(k for k, pr in build_probes(reg).items() if pr["kind"] == "unsupported")
    chk(not unsup, f"freshness の probe の網羅：unsupported を出さない（{unsup or 'なし'}）")
    # 原典の確認先（2026-11-09）：registered の全 accessor.type が「原票の URL を組み立てる」か「理由つきで出さない」の
    # どちらか一方に載り（取得元を足して配線を忘れると、その系列だけ黙ってリンクが出ない）、組み立てに使う取込の URL の写しが
    # 取込のモジュールの定数と同じ（サーバは取込を import しない＝写しを持つ）。規則の単体：欄が欠ければ出さない（推測しない）。
    from stats.core import source_file as sf
    both = sorted(sf.LINKED_TYPES & set(sf.UNLINKED_TYPES))
    unlinked = sorted(reg_types - sf.LINKED_TYPES - set(sf.UNLINKED_TYPES))
    chk(not unlinked and not both, f"原票のリンクの網羅：registered の type は組み立てか除外のどちらか一方（未配線 {unlinked or 'なし'}・両方 {both or 'なし'}）")
    drift = sorted(f"{m}.{attr}" for (m, attr), mine in sf.COPIED_FROM_INGEST.items()
                   if getattr(importlib.import_module(f"stats.ingest.{m}"), attr, None) != mine)
    chk(not drift, f"原票のリンク：取込の URL の写しが取込の定数と同じ（食い違い {drift or 'なし'}）")
    f = sf.source_file_url
    chk(f({"type": "estat", "statsDataId": "0003060791", "cdTab": "1"}) == "https://www.e-stat.go.jp/dbview?sid=0003060791"
        and f({"type": "estat"}) is None
        and f({"type": "maikin_csv", "statInfId": "000032189776"}) == importlib.import_module("stats.ingest.maikin").url_of("000032189776")
        and f({"type": "esri_xlsx", "file": "kakuhou/files/2024/tables/2024i4_jp.xlsx"})
        == "https://www.esri.cao.go.jp/jp/sna/data/data_list/kakuhou/files/2024/tables/2024i4_jp.xlsx"
        and f({"type": "mof_zaimu_xlsx", "file": "fy2020/national/fy2020gassan.xlsx"})
        == importlib.import_module("stats.ingest.mof_zaimu").url_of("national", 2020)
        and f({"type": "soumu_hakusho", "edition": "r03(2021)", "file": "s-128-4.csv"})
        == "https://www.soumu.go.jp/menu_seisaku/hakusyo/chihou/r03data/2021data/csv/s-128-4.csv"
        and f({"type": "cao_mitoshi_pdf", "file": "r080123mitoshi.pdf", "page": 5})
        == "https://www5.cao.go.jp/keizai1/mitoshi/r080123mitoshi.pdf#page=5"
        and f({"type": "pdf_hakusho_sme", "url": "https://example.go.jp/a.pdf", "page": 28}) == "https://example.go.jp/a.pdf#page=28"
        and f({"type": "mof_csv", "file": "jgbcm.csv"}) == importlib.import_module("stats.ingest.mof").JGB_CUR,
        "原票のリンク：型ごとの組み立て（e-Stat の API の表は表の画面・PDF は値の載った頁）")
    chk(f(None) is None and f({}) is None and f({"type": "esri_xlsx"}) is None
        and f({"type": "esri_qe_csv", "file": "sokuhou/files/2026/{QDIR}/tables/gaku-mk{Q}.csv"}) is None
        and f({"type": "soumu_hakusho", "edition": "r03", "file": "s-128-4.csv"}) is None
        and f({"type": "mof_csv", "file": "other.csv"}) is None
        and f({"type": "boj_file", "url": "cache/boj/gap.xlsx"}) is None
        and f({"type": "estat_catalog_xlsx", "statInfId": "1"}) is None
        and f({"type": "no_such_type", "url": "https://example.go.jp/x.xlsx"}) is None,
        "原票のリンク：欄が欠ける・ひな型のまま・http(s) でない・API・番号が替わる型・知らない型は出さない（推測しない）")
    # 値を持たない dataset（系列が全部 status=guide）は取込待ちに数えない（2026-12-03）＝再取込するものが無く、値の retrieved_at も付かない
    # ので、数えると消えない。「変化」には出す（案内の見直しの合図）。値を持つ系列が 1 つでもあれば従来どおり（取込前の登録も待ちに残る）
    guide_only = {k for k, pr in build_probes(reg).items() if pr["guide_only"]}
    by_ds: dict = {}
    for s in reg.series.values():
        if not s.is_derived and s.status != "planned":
            by_ds.setdefault(f"{s.org}:{s.dataset}", set()).add(s.status)
    chk(guide_only == {k for k, st in by_ds.items() if st == {"guide"}} and "keidanren:shunto" in guide_only
        and "cao:sna_gg_bs" not in guide_only, f"freshness：guide だけの dataset を見分ける（{sorted(guide_only)}・値を持つ系列と混ざる dataset は含めない）")
    chk(carry_pending("2026-11-17", False, "", "2026-12-03", guide_only=True) is None
        and carry_pending(None, True, "", "2026-12-03", guide_only=True) is None
        and carry_pending(None, True, "", "2026-12-03") == "2026-12-03",
        "取込待ち：guide だけの dataset は数えない（前回までの待ちも消える）・値を持つはずの dataset は未取込でも待ちに残る")
    chk(_jst_date("Fri, 02 Oct 2026 01:37:52 GMT") == "2026-10-02" and _jst_date("Thu, 01 Oct 2026 16:00:00 GMT") == "2026-10-02"
        and _jst_date("") == "", "取込待ち：検知の日は Last-Modified の JST の日付（retrieved_at と同じ物差し）")
    # ③ 時間で壊れない評価問：負例の未来の期は収録の最終期からの相対（@last+N）で書く
    from stats.core.periods import shift
    chk(shift("2026Q2", 1) == "2026Q3" and shift("2026Q4", 1) == "2027Q1" and shift("FY2026Q4", 1) == "FY2027Q1"
        and shift("FY2026H2", 1) == "FY2027H1" and shift("FY2026", 1) == "FY2027" and shift("2070", 1) == "2071",
        "periods.shift：四半期・年度四半期・半期・年度・暦年の繰り上がり")
    chk(shift("2026-12", 1) == "2027-01" and shift("2026-10-02", 1) == "2026-10-03" and shift("2026-12-31", 1) == "2027-01-01"
        and shift("2026-03-31E", 1) == "2026-04-01E" and shift("2026年", 1) is None, "periods.shift：月・日（年末の繰り上がり・末残の E は保つ）・表記外は None")
    from stats.eval.exact_match import ROLLING_LOCATORS, _load as _load_eval, resolve_period
    chk(resolve_period("@last+1", "2026Q2") == "2026Q3" and resolve_period("@last+5", "FY2025") == "FY2030"
        and resolve_period("2026Q3", "2026Q2") == "2026Q3" and resolve_period("@last+1", "") is None,
        "評価セット：@last+N を収録の最終期から解決（絶対の期はそのまま・収録なしは None）")
    rolling = [c["id"] for c in _load_eval("exact_match.jsonl")
               if ((c.get("source_locator") or {}).get("type"), (c.get("source_locator") or {}).get("file")) in ROLLING_LOCATORS]
    chk(not rolling, f"正例が「当月分」など中身が入れ替わるファイルを参照しない（{rolling or 'なし'}）")
    # B58（2026-12-05）：値ストアは値を抱え込まない。目録 1 回で全系列の値（約 160 万件）を読んで持ち続け、サービスのメモリが
    # 0.15 GB → 2.6 GB になっていた。①値があるか・期の両端は値を抱えずに答える ②抱える値の件数に上限（古い順に手放す・答えは同じ）
    from polyarchy_values.values import MAX_HELD_RECORDS, ValueRecord as _VR, ValueStore as _PVS, write_values as _wv
    _d = _P(tempfile.mkdtemp())
    try:
        def _recs(sid, rows):
            return [_VR(series_id=sid, period=p_, region=r_, value=v_, status="", vintage="v", retrieved_at="2026-01-01",
                        accessor={"cell": f"{r_}/{p_}"}) for p_, r_, v_ in rows]
        _wv(_d, "t.a", _recs("t.a", [(f"FY{y}", "JP", str(y)) for y in range(2001, 2011)]
                             + [(f"FY{y}", "13", str(-y)) for y in (2005, 2006, 2007)]))                  # 13 件・2 地域
        _wv(_d, "t.m", _recs("t.m", [("2024-03", "JP", "1"), ("2024-11", "JP", "2"), ("2023-12", "JP", "3")]))   # 書いた順が期の順でない
        _wv(_d, "t.b", _recs("t.b", [("2020", "JP", "7"), ("2021", "JP", "8"), ("2022", "JP", "9")]))
        (_d / "t.blank.jsonl").write_text("\n  \n", encoding="utf-8")                                    # 空行だけ＝値なし
        _full = _PVS(_d, default_region="JP", max_records=10**9)                                          # 突き合わせの相手（全部を抱える）
        _st = _PVS(_d, default_region="JP", max_records=12)

        def _ends(store, sid, region):
            ps = store.periods(sid, region)
            return (ps[0], ps[-1]) if ps else None
        chk(_st.has_data("t.a") and _st.has_data("t.m") and not _st.has_data("t.blank") and not _st.has_data("t.none")
            and _st.held_records == 0, "B58 値があるかは、値を抱えずに答える（空行だけのファイル・無いファイルは「無い」）")
        _pairs = [("t.a", None), ("t.a", "JP"), ("t.a", "13"), ("t.a", "27"), ("t.m", None), ("t.blank", None), ("t.none", None)]
        chk(all(_st.period_bounds(sid, r_) == _ends(_full, sid, r_) for sid, r_ in _pairs)
            and _st.period_bounds("t.a", "13") == ("FY2005", "FY2007") and _st.period_bounds("t.m") == ("2023-12", "2024-11")
            and _st.period_bounds("t.a", "27") is None
            and all(_st.last_period(sid) == (_full.all_periods(sid) or [""])[-1] for sid in ("t.a", "t.m", "t.blank", "t.none"))
            and _st.held_records == 0, "B58 期の両端・最後の期は、値を抱えずに答える（全部を読んだ並びの先頭と末尾に一致・地域ごと）")
        _a1 = _st.lookup("t.a", "FY2005", "13"); _n_a = _st.held_records     # 13 件＝上限 12 を超えるが、いま引いた系列は手放さない
        _m1 = _st.lookup("t.m", "2024-11"); _n_m = _st.held_records          # 次の系列を読むと、古い方（t.a）を手放す
        _a2 = _st.lookup("t.a", "FY2010")                                    # 手放した系列は読み直す＝答えは同じ
        chk(_a1 == _full.lookup("t.a", "FY2005", "13") and _n_a == 13 and _m1 == _full.lookup("t.m", "2024-11") and _n_m == 3
            and _a2 == _full.lookup("t.a", "FY2010") and _st.held_records == 13
            and _st.periods("t.a", "13") == _full.periods("t.a", "13") and _st.period_bounds("t.a", "13") == ("FY2005", "FY2007")
            and _st.lookup("t.a", "FY2011") is None and _st.lookup("t.none", "FY2010") is None,
            "B58 抱える値の件数に上限＝超えたら古い系列から手放す・手放した系列は読み直して同じ値を返す（無い期は None のまま）")
        _lru = _PVS(_d, default_region="JP", max_records=16)
        _lru.lookup("t.a", "FY2001"); _lru.lookup("t.m", "2024-03"); _lru.lookup("t.a", "FY2002")   # t.a を引き直す＝t.m の方が古い
        _lru.lookup("t.b", "2020")                                                                  # 19 件＞16 → t.m を手放す
        chk(_lru.held_records == 16 and _lru.held_series == ["t.a", "t.b"] and _lru.lookup("t.m", "2023-12").value == "3",
            "B58 手放すのは、最後に引いたのが最も古い系列から（読んだ順ではない）")
    finally:
        shutil.rmtree(_d, ignore_errors=True)
    import logging as _logging
    from stats.serving.mcp_server import PANEL_LIMIT, PANEL_SERIES_LIMIT, RANGE_LIMIT, StatsService
    _st = ValueStore()
    _svc = StatsService(reg, _st, capture=lambda rec: None, log=_logging.getLogger("stats.test_core"), range_limit=RANGE_LIMIT,
                        panel_limit=PANEL_LIMIT, panel_series_limit=PANEL_SERIES_LIMIT)
    _cat = _svc.list_datasets()
    _svc.list_sources()
    _found = _svc.find_statistics("名目GDP")
    chk(_cat["count"] >= 30 and _found["count"] > 0 and _st.held_records == 0 and _st.max_records == MAX_HELD_RECORDS,
        f"B58 目録（{_cat['count']} 行）・調査主体の一覧・検索は値を 1 件も抱えない（抱える上限の既定 {MAX_HELD_RECORDS:,} 件）")
    if need("cao.sna2020.gdp_nominal.fy"):
        _with = [d_ for d_ in _cat["datasets"] if d_["period_range"]["first"]]
        _bad = []
        # 抜き取り：全部を読んで出した範囲と同じ。範囲は系列の引ける地域の全部を通して出す（一覧の最初の地域だけで出さない）
        _multi = [d_ for d_ in _with if set(d_["region_level"]) - {"national"}][:3]
        _sample = _with[::max(1, len(_with) // 6)] + [d_ for d_ in _multi if d_ not in _with[::max(1, len(_with) // 6)]]
        for d_ in _sample:
            fs, ls = [], []
            for x in reg.series.values():
                if x.org == d_["org"] and x.dataset == d_["dataset"]:
                    for r_ in x.region_codes or ("JP",):
                        ps = vs.periods(x.series_id, r_)
                        if ps:
                            fs.append(ps[0]); ls.append(ps[-1])
            if (d_["period_range"]["first"], d_["period_range"]["last"]) != (min(fs), max(ls)):
                _bad.append(d_["dataset"])
        chk(len(_with) >= 30 and not _bad and vs.held_records <= vs.max_records,
            f"B58 目録の収録期間が、全部の値を読んで出した範囲と同じ（抜き取り {len(_sample)} dataset・地域別を {len(_multi)} つ含む{_bad or ''}）・読んだ後も上限の内")
        _valued = {(x.org, x.dataset) for x in reg.series.values() if _st.has_data(x.series_id)}
        _blank = sorted(f"{d_['org']}:{d_['dataset']}" for d_ in _cat["datasets"]
                        if (d_["org"], d_["dataset"]) in _valued and not d_["period_range"]["first"])
        chk(not _blank, f"値のある dataset の収録期間が空でない（一覧の最初の地域に値が無くても出る{_blank or ''}）")
    strict = os.environ.get("STATS_TEST_STRICT") == "1"
    if strict and skipped:
        print(f"  ✗ STATS_TEST_STRICT=1：値ストア依存の検査のスキップ {len(skipped)} 件（データの復元・代表系列の名前を確かめる）")
        ok = False
    print(f"総合: {'PASS ✅' if ok else 'FAIL ✗'}（検査 {n_checks}・スキップ {len(skipped)}{'・STRICT' if strict else ''}）")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
