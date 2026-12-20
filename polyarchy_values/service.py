"""
「探す・引く」の本体（発見層の応答・参照層の厳密参照・パネル・目録）——どのコーパスでも同じ部分。

各サービスの MCP サーバは、ツールの定義（名前・説明・引数＝1 文字でも変えるとコネクタの作り直し）を自分で持ち、
本体をここへ渡す。ここが決めるのは返り値の形と fail-closed の規則：

- 値は公表どおりの文字列。(期, 地域) の完全一致だけ＝無ければ found=false と reason（unknown_series／period_format／
  out_of_range／region_not_available／not_published／no_values／derived_see_components／guide_only／range_too_wide）。
  近い期・隣の系列・補間値・派生値を返さない。
- 語彙外の絞り込みは入口で有効値を返す（黙って 0 件にしない）。0 件は語ごとの該当数で診断する（近い系列を推測で返さない）。
- 上限を超えたら黙って切らずに range_too_wide。
- 層は公開固定（`layer` の引数を作らない）。

コーパスに固有の案内と規則は、コーパスの側で `ValueService` を継いで宣言する。**上書きしてよい箇所は下の一覧だけ**：

  文言   … SELF_NAME（案内文での自称）・DATASET_QUERY_EXAMPLE・DIMS_AXES_NOTE・ACCOUNTING_BREAKS_WHAT・
           ACCOUNTING_OVERLAP_NOTICE・SAMPLE_SUMMARY_NOTE・CATALOG_EXTRA（目録の応答に足す欄）・sector_hint
  絞り込み … extra_facet_hint（コーパスが足す絞り込み〔Registry.EXTRA_FACETS〕の語彙外の案内）・zero_hit_hint
  参照   … unknown_series_hint・region_hint・beyond_last_hint（found=false の hint に足す案内＝値は含めない）・
           period_basis（期の定義の表示名）・source_file_url（原票の URL）・sample_of（標本の薄さ）

呼び出しをまたいで書き換える状態を持たない（登録簿と値ストアは読むだけ）。
"""
from __future__ import annotations

import json
import re
from typing import Callable, Optional

from polyarchy_values.periods import FREQ_EXAMPLE, Period, hint_for, matches_freq, parse
from polyarchy_values.registry import Registry, Series
from polyarchy_values.values import ValueStore

# 参照層の範囲指定（"開始..終了"）の例（period_format の hint）
RANGE_EXAMPLE = {"a": "2000..2024", "fy": "FY2000..FY2024", "q": "2023Q1..2024Q4", "fq": "FY2023Q1..FY2024Q4",
                 "h": "FY2020H1..FY2024H2", "m": "2023-01..2024-12", "d": "2024-03-01..2024-03-31", "irr": "2000..2021"}

DEFAULT_CITATION = "{org_name}「{stat_name}」{table_title}（{period}）取得 {retrieved_at}"

FILE_FIELDS = ("file_url", "file_urls")


def file_fields(by_url: dict[str, list[str]]) -> dict:
    """{原票の URL: [期, …]}（期の順に入れた dict）→ 出典の欄。1 本なら file_url、期によって違えば file_urls＝[{url, periods}]、無ければ空。"""
    if not by_url:
        return {}
    if len(by_url) == 1:
        return {"file_url": next(iter(by_url))}
    return {"file_urls": [{"url": u, "periods": ps} for u, ps in by_url.items()]}


class ValueService:
    LAYER = "公開（固定）"

    # --- コーパスが宣言する文言 ---
    SELF_NAME = "本サービス"                 # 案内文での自称（「〜は読み取った値を保証しません」）
    DATASET_QUERY_EXAMPLE = ""               # dataset の語彙外の案内に添える検索語の例
    DIMS_AXES_NOTE = "dataset ごとの軸"      # dims の組合せの案内（どの dataset が何の軸か）
    ACCOUNTING_BREAKS_WHAT = "壊れるのは比率の前後比較。"   # 会計基準の断層で何が壊れるか（パネルの caution_note）
    ACCOUNTING_OVERLAP_NOTICE = ("範囲は会計断層の適用点を含まないが、早期適用等の影響幅（affects_from〜affects_to）と重なる＝"
                                 "一部に影響が入りうる。比率比較では脚注を付ける")
    SAMPLE_SUMMARY_NOTE = "sample_caution の系列は標本が薄い＝単年の値で語らず数年平均か上位集計で見る"
    CATALOG_EXTRA: dict = {}                 # 目録の応答に足す欄（sectors の後）

    def __init__(self, registry: Registry, store: ValueStore, *, capture: Callable[[dict], None], log,
                 range_limit: int = 100, panel_limit: int = 2500, panel_series_limit: int = 200):
        self.registry = registry
        self.store = store
        self._capture = capture
        self.log = log
        self.range_limit = range_limit                # lookup_statistic の範囲指定の 1 応答の値数上限
        self.panel_limit = panel_limit                # lookup_panel の 1 応答の値数上限
        self.panel_series_limit = panel_series_limit  # lookup_panel の系列数上限

    # ------------------------------------------------------------------ コーパスが継ぐ箇所（既定は「案内なし」）

    def sector_hint(self) -> str:
        """sector の語彙外の案内（有効値の一覧）。"""
        return "sector は次のいずれか（完全一致）＝" + "／".join(self.registry.SERIES.SECTORS) + "。"

    def extra_facet_hint(self, extra: dict) -> Optional[str]:
        """コーパスが足す絞り込みの語彙外の案内（語彙内なら None）。"""
        return None

    def zero_hit_hint(self, org: Optional[str], extra: dict) -> str:
        """0 件の診断に足す案内（無ければ空）。"""
        return ""

    def unknown_series_hint(self, series_id: str) -> str:
        """unknown_series の hint に足す案内（ID の形など・無ければ空）。"""
        return ""

    def region_hint(self, s: Series, region: str) -> Optional[str]:
        """region_not_available の hint を差し替える案内（無ければ None＝提供地域の一覧）。"""
        return None

    def no_region_values_hint(self, s: Series, region: str) -> Optional[str]:
        """提供地域なのに値が 1 つも無いときの hint を差し替える案内（無ければ None＝取得元に収録なし）。値は含めない。"""
        return None

    def withheld_hint(self, s: Series, region: str, lo: Period, hi: Period) -> Optional[str]:
        """lo〜hi に、誤りと見て保留している期があるときの案内（無ければ None）。値は含めない。"""
        return None

    def period_note(self, s: Series, region: str, lo: Period, hi: Period) -> Optional[str]:
        """lo〜hi に、値は返すが読み方に注意が要る期があるときの案内（無ければ None）。値と一緒に返す。"""
        return None

    def _note_period(self, s: Series, region: str, lo: Period, hi: Period) -> dict:
        notes = [n for n in (self.withheld_hint(s, region, lo, hi), self.period_note(s, region, lo, hi)) if n]
        return {"note_period": " ".join(notes)} if notes else {}

    def beyond_last_hint(self, s: Series) -> str:
        """提供範囲より先の期を問われたときに足す案内（無ければ空）。値は含めない。"""
        return ""

    def period_basis(self, s: Series) -> Optional[str]:
        """期の定義の表示名（例『暦年末』）。宣言が無ければ None（判定に使わない）。"""
        return None

    def source_file_url(self, accessor: Optional[dict]) -> Optional[str]:
        """値の取得記録 → 原票の URL（作れなければ None）。"""
        return None

    def sample_of(self, series_id: str) -> Optional[dict]:
        """標本の薄さ（データから計算した系列自身の性質・note つき）。無ければ None。"""
        return None

    # ------------------------------------------------------------------ 発見層

    def dataset_hint(self, dataset: str) -> str:
        ex = self.DATASET_QUERY_EXAMPLE
        return (f"dataset={dataset!r} は存在しない。dataset は series_id の 2 番目の要素（完全一致・list_datasets の dataset 欄）＝"
                + "／".join(sorted(self.registry.dataset_ids())) + "。統計名で探すなら query に入れる"
                + (f"（例 query=\"{ex}\"）" if ex else "") + "。")

    def find_statistics(self, query: str = "", *, tags: Optional[list[str]] = None, org: Optional[str] = None,
                        sector: Optional[str] = None, kind: Optional[str] = None, freq: Optional[str] = None,
                        dataset: Optional[str] = None, industry: Optional[str] = None, size: Optional[str] = None,
                        limit: int = 20, **extra) -> dict:
        """発見層：系列を探す。extra＝コーパスが足す絞り込み（Registry.EXTRA_FACETS）。"""
        registry, store, log = self.registry, self.store, self.log
        limit = max(1, min(int(limit or 20), 50))
        bad = self.extra_facet_hint(extra)
        if bad:
            return {"count": 0, "total": 0, "truncated": False, "layer": self.LAYER, "series": [], "hint": bad}
        # sector は完全一致の語彙（registry 検証で語彙外は系列側に存在し得ない）＝語彙外指定は決定的に 0 件。
        # フィルタとして回さず入口で有効値一覧を返す（実利用で「労働」「物価」の空振りが続いた）。
        if sector and sector not in registry.SERIES.SECTORS:
            return {"count": 0, "total": 0, "truncated": False, "layer": self.LAYER, "series": [],
                    "hint": self.sector_hint()}
        # dataset も完全一致の語彙＝sector と同型で、語彙外は入口で有効値一覧を返す（無言の 0 件にしない）。
        if dataset and dataset not in registry.dataset_ids():
            return {"count": 0, "total": 0, "truncated": False, "layer": self.LAYER, "series": [],
                    "hint": self.dataset_hint(dataset)}
        found, families, total = registry.search_collapsed(query, tags=tags, org=org, sector=sector, kind=kind, freq=freq,
                                                           dataset=dataset, industry=industry, size=size, limit=limit, **extra)
        n_coll = sum(f["series_count"] for f in families)
        log.info("発見層: query=%r tags=%s org=%s sector=%s dataset=%s industry=%s size=%s → %d/%d件（カード %d・畳み %d）",
                 query, tags, org, sector, dataset, industry, size, len(found), total, len(families), n_coll)
        # 捕捉＝result_count は series 行の数。ファミリーカードに畳まれた分は family_count／collapsed に別記する
        # （畳まれて 0 行になった検索が週次レポート・triage で「0 件」に数えられていた＝利用者はカードで到達している）。
        self._capture({"tool": "find_statistics", "query": query, "tags": tags, "org": org, "sector": sector,
                       "kind": kind, "freq": freq, "dataset": dataset, "industry": industry, "size": size, **extra,
                       "result_count": len(found), "family_count": len(families), "collapsed": n_coll, "total": total, "source": "mcp"})
        out = []
        for s in found:
            p = s.payload()
            p["last_period"] = p.get("last_period") or store.last_period(s.series_id)   # 値を抱えない入口（行ごとに値を全部読まない）
            p["has_values"] = store.has_data(s.series_id)
            p["period_example"] = FREQ_EXAMPLE.get(s.freq, "")
            if p.get("breaks"):  # 発見層では簡約（全文は lookup の quality）
                p["breaks"] = [{"period": b["period"], "kind": b["kind"], "treatment": b["treatment"], "label": b["label"]} for b in p["breaks"]]
            out.append(p)
        res = {"count": len(out), "total": total, "truncated": total > len(out) + n_coll, "layer": self.LAYER, "series": out}
        if families:
            res["families"] = families
            res["applied_filter"] = (f"family collapse: {n_coll} 系列を {len(families)} 枚のファミリーカードに畳んだ"
                                     "（dims 軸＝全体系列・variant 軸＝GDP・freq 軸＝最も細かい周期を series 行に残す。"
                                     "展開は industry／size／freq を指定。variant はカードの items＋id_pattern から series_id を直接組める）")
        if res["truncated"]:
            res["hint"] = (f"該当 {total} 件のうち series {len(out)} 件＋ファミリー {n_coll} 件（全体系列が先・細分は後）。"
                           "dataset／industry／size／freq で絞るか limit（≤50）を上げてください。")
        if total == 0 and query.strip():
            # 0 件の診断：語ごとの単独該当数。「語を減らせば当たる 0」と「本当に無い 0」を区別できるようにする。
            facets = {"tags": tags, "org": org, "sector": sector, "kind": kind, "freq": freq, "dataset": dataset,
                      "industry": industry, "size": size, **extra}
            th = registry.token_hits(query, **facets)
            res["matched_tokens"] = th
            alive = [t for t, n in th.items() if n]
            used = {k: v for k, v in facets.items() if v}
            # 絞り込み（dataset/org/…）を外した単独該当数（絞り込み後だけだと「語はあるが絞り込みで落ちた」が「本当に無い」に見える）
            th0 = registry.token_hits(query) if used else th
            if used:
                res["matched_tokens_unfiltered"] = th0
            alive0 = [t for t, n in th0.items() if n]
            if len(th) > 1 and alive:
                res["hint"] = ("語の AND で 0 件。単独なら該当する語＝" + "・".join(f"{t}({th[t]})" for t in alive)
                               + "。語を減らして再検索してください（近い系列を推測では返しません）。")
            elif used and alive0:
                res["hint"] = ("語は収録されているが絞り込み " + "・".join(f"{k}={v}" for k, v in used.items())
                               + " では 0 件（絞り込みを外すと " + "・".join(f"{t}({th0[t]})" for t in alive0)
                               + "）。絞り込みを外すか dataset を変えて再検索してください。")
            else:
                res["hint"] = "どの語も収録系列に当たりません（本当に未収録の可能性が高い）。list_datasets で目録を確認してください。"
            more = self.zero_hit_hint(org, extra)
            if more:
                res["hint"] = res.get("hint", "") + more
        return res

    # ------------------------------------------------------------------ 品質メタ

    def _quality(self, s: Series, periods: Optional[list[str]] = None) -> dict:
        """品質メタ：usable_from＝分類改定由来の連続利用開始期／breaks＝断層（kind で性質を区別）。
        periods を渡すと範囲内に入る断層を breaks_in_range に抜き出す（比率系の断層は利用側が機械的に除外できる）。"""
        sample = self.sample_of(s.series_id)
        if not s.breaks and (not s.usable_from or s.usable_from == s.first_period) and not sample:
            return {}  # 断層なし・usable_from が first_period と同じ・標本注意なし＝載せない（ノイズにしない）
        q = {"usable_from": s.usable_from or s.first_period, "breaks": [dict(b) for b in s.breaks]}
        if sample:
            q["sample"] = sample
        if periods:
            lo, hi = periods[0], periods[-1]
            inr = [b for b in s.breaks if lo < b["period"] <= hi]
            q["breaks_in_range"] = [b["period"] for b in inr]
            # 幅（affects_from..affects_to）が範囲と重なるが、適用点は範囲外＝早期適用等の部分的な影響
            aff = [b for b in s.breaks if b not in inr and b.get("affects_from")
                   and b["affects_from"] <= hi and b.get("affects_to", b["period"]) >= lo]
            q["breaks_affecting_range"] = [{"period": b["period"], "affects_from": b["affects_from"], "affects_to": b.get("affects_to", b["period"])} for b in aff]
            acc = [b for b in inr if b["kind"] == "accounting"]
            if acc:
                q["caution"] = ("範囲内に会計基準の断層（kind=accounting）の適用点。壊れるのは " + (acc[0].get("affected") or "比率の前後比較")
                                + "。不変＝" + (acc[0].get("invariant") or "（定義参照）"))
            elif any(b["kind"] == "accounting" for b in aff):
                q["notice"] = self.ACCOUNTING_OVERLAP_NOTICE
        return q

    # ------------------------------------------------------------------ 参照層

    def lookup_statistic(self, series_id: str, period: str, region: str) -> dict:
        """参照層：値の厳密参照（ログ・捕捉つき）。"""
        r = self._lookup_core(series_id, period, region)
        rec = {"tool": "lookup_statistic", "series_id": series_id, "period": period, "region": region, "source": "mcp"}
        if r.get("found"):
            self.log.info("参照層: %s period=%s region=%s → found=true%s", series_id, period, region,
                          f"（範囲 {r['count']} 値）" if "count" in r else "")
            self._capture({**rec, "found": True, **({"range_count": r["count"]} if "count" in r else {})})
        else:
            self.log.info("参照層: %s period=%s region=%s → found=false（%s）", series_id, period, region, r.get("reason"))
            self._capture({**rec, "found": False, "reason": r.get("reason")})
        return r

    def _lookup_core(self, series_id: str, period: str, region: str) -> dict:
        """lookup_statistic の本体（ログ・捕捉なし＝lookup_panel からも系列ごとに呼ぶ）。"""
        registry, store = self.registry, self.store
        s = registry.get(series_id)

        def nf(reason: str, **extra) -> dict:
            return {"found": False, "reason": reason, "series_id": series_id, "period": period, "region": region,
                    "note": "該当データはありません。近似値・補間値・派生計算値は返しません。", **extra}

        if s is None:
            cov = registry.diagnose_unknown(series_id)
            if cov:  # measure は収録済みで dims の組合せだけが無い＝収録済みの組合せを返す
                return nf("unknown_series", coverage=cov,
                          hint=f"measure {cov['measure']!r} は収録済みだが dims {cov['requested_dims']!r} の系列は無い。"
                               f"収録済みの dims の組合せ（{self.DIMS_AXES_NOTE}）は coverage.combinations"
                               "（ここに無い組合せは未収録＝近似しない）。")
            hint = "find_statistics で系列の存在を確認してください。"
            hint += self.unknown_series_hint(series_id)
            return nf("unknown_series", hint=hint)
        if s.is_derived:
            return nf("derived_see_components", hint="派生値は計算しません。構成系列を lookup してください。",
                      components=list(s.components), definition=s.notes)
        if s.status == "guide":
            # guide.why があるもの＝原典がこの組合せを推計・公表していない。原典を読んでも値は無い＝読み方ではなく理由を返す。
            # reason は既存の not_published（範囲内だが公表値がない）＝guide_only（再配布条件）とは別。
            # guide.reason があればそれを案内文の理由に使う。無ければ再配布条件。
            not_in_source = bool(s.accessor.get("guide", {}).get("why"))
            return nf("not_published" if not_in_source else "guide_only", hint=("この組合せは原典で推計・公表されていません（guide.why）。値は存在しない＝近い項目・按分で埋めない。"
                                          "引ける項目は guide.where。") if not_in_source else
                                         (f"この系列は値を保持しません（{s.accessor.get('guide', {}).get('reason') or '取得元の再配布条件により発見層のみ'}）。"
                                          f"guide に従って原典を読んでください。{self.SELF_NAME} は読み取った値を保証しません＝原典で確認すること。"),
                      guide={**s.accessor.get("guide", {}), "unit": s.unit, "period_format": hint_for(s.freq),
                             "source_url": s.source_url, "notes": s.notes, "license": s.license})
        is_range = ".." in period
        if is_range:
            lo_t, _, hi_t = period.partition("..")
            lo_t, hi_t = lo_t.strip(), hi_t.strip()
            if not (matches_freq(lo_t, s.freq) and matches_freq(hi_t, s.freq)):
                return nf("period_format", hint=f"{hint_for(s.freq)}。範囲指定は \"開始..終了\"＝例 \"{RANGE_EXAMPLE.get(s.freq, '')}\"")
            lo, hi = parse(lo_t), parse(hi_t)
            if lo.sort_key() > hi.sort_key():
                return nf("period_format", hint="範囲は \"開始..終了\" の順（開始 ≤ 終了）")
        elif not matches_freq(period, s.freq):
            return nf("period_format", hint=f"{hint_for(s.freq)}。範囲指定は \"開始..終了\"＝例 \"{RANGE_EXAMPLE.get(s.freq, '')}\"")
        if region not in s.region_codes:
            return nf("region_not_available", hint=self.region_hint(s, region) or f"提供地域: {list(s.region_codes)}")
        if not store.has_data(series_id):
            # 未収録の明示＝取得元の URL を返す（accessor の型名では利用者が原典に辿れない）
            return nf("no_values", hint=(f"未収録（status={s.status}＝取得元は特定済み・値は持たない・取込時期は未定）。取得元: {s.source_url}"
                                         if s.status == "planned" else f"取込未実装（status={s.status}）。取得元: {s.source_url}"),
                      status=s.status)
        if is_range:
            ps = store.periods(series_id, region)
            if not ps:
                return nf("not_published", hint=self.no_region_values_hint(s, region)
                          or f"region={region} の値は取得元に収録されていません（提供地域: {list(s.region_codes)}）")
            rng = f"{ps[0]}〜{ps[-1]}"
            hits = [p for p in ps if (pp := parse(p)) is not None and lo.sort_key() <= pp.sort_key() <= hi.sort_key()]
            if not hits:
                if (held := self.withheld_hint(s, region, lo, hi)):
                    return nf("not_published", hint=held)
                return nf("out_of_range", hint=f"提供範囲: {rng}（region={region}）")
            if len(hits) > self.range_limit:
                return nf("range_too_wide", hint=f"該当 {len(hits)} 値 > 上限 {self.range_limit}。範囲を狭めて複数回に分けてください（提供範囲: {rng}）",
                          available=len(hits), limit=self.range_limit)
            vals = [store.lookup(series_id, p, region) for p in hits]
            rows, vintages, retrieved, any_proj = [], set(), "", False
            files: dict[str, list[str]] = {}   # 原票の URL → その URL に載っている期（期の順）
            for v in vals:
                if (fu := self.source_file_url(v.accessor)):
                    files.setdefault(fu, []).append(v.period)
                k = v.kind or s.kind
                row = {"period": v.period, "value": v.value}
                if v.status:
                    row["status"] = v.status
                if k == "projection":
                    row["kind"] = "projection"; any_proj = True
                rows.append(row)
                vintages.add(v.vintage); retrieved = max(retrieved, v.retrieved_at)
            src = {
                "org": s.org, "org_name": s.org_name, "stat_name": s.stat_name, "table_id": s.table_id,
                "table_title": s.table_title, "basis": s.basis, "url": s.source_url, **file_fields(files),
                "vintage": "・".join(sorted(v for v in vintages if v)), "retrieved_at": retrieved,
                "license": s.license,
                "citation": (s.citation_template or DEFAULT_CITATION)
                            .format(org_name=s.org_name, stat_name=s.stat_name, table_title=s.table_title, item=s.title,
                                    period=period, retrieved_at=retrieved),
                "note": "出典は系列単位。原典セル位置のアクセサが要るときは単一 period で lookup する。",
            }
            return {"found": True, "series_id": series_id, "title": s.title, "period": period, "region": region,
                    "count": len(rows), "values": rows, "unit": s.unit,
                    **({"period_basis": pb} if (pb := self.period_basis(s)) else {}),
                    "layer": self.LAYER, "source": src,
                    **({"quality": q} if (q := self._quality(s, [r["period"] for r in rows])) else {}),
                    "note": "収録がある期のみ（欠測期は補間せず含まれない）。値は公表どおりの文字列。",
                    **self._note_period(s, region, lo, hi),
                    **({"note_projection": "kind=projection の値は推計・予測値（観測値ではない）"} if any_proj else {})}
        v = store.lookup(series_id, period, region)
        if v is None:
            ps = store.periods(series_id, region)
            if not ps:
                return nf("not_published", hint=self.no_region_values_hint(s, region)
                          or f"region={region} の値は取得元に収録されていません（提供地域: {list(s.region_codes)}）")
            rng = f"{ps[0]}〜{ps[-1]}"
            p_in = parse(period)
            if p_in is not None and (held := self.withheld_hint(s, region, p_in, p_in)):
                return nf("not_published", hint=held)
            reason = "out_of_range"
            hint = f"提供範囲: {rng}（region={region}）"
            if ps and p_in is not None:
                first, last = parse(ps[0]), parse(ps[-1])
                if first and last and first.sort_key() <= p_in.sort_key() <= last.sort_key():
                    reason = "not_published"  # 範囲内だが公表値がない（欠測・秘匿・未公表）
                elif last and p_in.sort_key() > last.sort_key() and s.kind == "observation":
                    hint += self.beyond_last_hint(s)   # 提供範囲より先の期＝コーパスが案内を足す（値は含めない）
            return nf(reason, hint=hint)
        src = {
            "org": s.org, "org_name": s.org_name, "stat_name": s.stat_name, "table_id": s.table_id,
            "table_title": s.table_title, "basis": s.basis, "accessor": v.accessor, "url": s.source_url,
            **file_fields({fu: [v.period]} if (fu := self.source_file_url(v.accessor)) else {}),
            "published_at": v.published_at, "vintage": v.vintage, "retrieved_at": v.retrieved_at,
            "license": s.license,
            "citation": (s.citation_template or DEFAULT_CITATION)
                        .format(org_name=s.org_name, stat_name=s.stat_name, table_title=s.table_title, item=s.title,
                                period=period, retrieved_at=v.retrieved_at),
        }
        kind = v.kind or s.kind
        return {"found": True, "series_id": series_id, "title": s.title, "period": period, "region": region,
                "value": v.value, "unit": s.unit, "kind": kind, "status": v.status, "vintage": v.vintage,
                **({"period_basis": pb} if (pb := self.period_basis(s)) else {}),
                "layer": self.LAYER, "source": src,
                **({"quality": q} if (q := self._quality(s)) else {}),
                **(self._note_period(s, region, p_one, p_one) if (p_one := parse(period)) is not None else {}),
                **({"projection_by": s.projection_by or s.org_name, "edition": s.edition or v.vintage, "scenario": s.scenario,
                    "note_projection": "推計・予測値（観測値ではない）"} if kind == "projection" else {})}

    # ------------------------------------------------------------------ 参照層（パネル）

    def lookup_panel(self, period: str, series_ids: Optional[list[str]], id_pattern: Optional[str],
                     dims: Optional[dict], region: str, verbose: bool = True) -> dict:
        """複数の系列を 1 回で参照する。lookup_statistic を系列ごとに繰り返すのと同じ値・同じ fail-closed。"""
        registry, log = self.registry, self.log
        rec = {"tool": "lookup_panel", "period": period, "region": region, "source": "mcp",
               "n_ids": len(series_ids or []), "id_pattern": id_pattern, "dims": dims}
        ids: list[str] = list(series_ids or [])
        dim_errors: list[dict] = []
        if id_pattern:
            more, dim_errors = self._expand_pattern(id_pattern, dims or {})
            ids += more
        seen: set[str] = set()
        ids = [i for i in ids if not (i in seen or seen.add(i))]
        if not ids:
            # 展開 0 件でも診断（dim_errors・収録済みの組合せ）を捨てない
            self._capture({**rec, "found": False, "reason": "no_series", "n_errors": len(dim_errors)})
            res = {"found": False, "reason": "no_series", "period": period, "region": region, "errors": dim_errors}
            if not (series_ids or id_pattern):
                res["hint"] = "series_ids か id_pattern（＋dims）を指定してください。id_pattern は find_statistics の families が返します。"
            elif id_pattern:
                cov = self._pattern_coverage(id_pattern, dims or {})
                if cov:
                    res["coverage"] = cov
                    res["hint"] = ("id_pattern の measure は収録済みだが、指定した dims の組合せに系列が無い。"
                                   "収録済みの組合せは coverage（ここに無い組合せは未収録＝近似しない）。errors に無い slug の一覧。")
                else:
                    res["hint"] = ("id_pattern に合致する登録系列が無い（measure 名か ID の形を確認）。"
                                   "収録済みの measure は list_datasets の measures、id_pattern は find_statistics の families。")
            return res
        if len(ids) > self.panel_series_limit:
            self._capture({**rec, "found": False, "reason": "range_too_wide", "n_series": len(ids)})
            return {"found": False, "reason": "range_too_wide", "period": period, "region": region, "requested_series": len(ids),
                    "limit_series": self.panel_series_limit, "hint": "系列数が上限を超えています。dims を絞るか分割して呼んでください。"}
        values: dict[str, dict] = {}       # {series_id: {period: value}}（pandas の DataFrame.from_dict にそのまま渡せる）
        cell_flags: dict[str, dict] = {}   # status／kind=projection が付くセルだけ {series_id: {period: {...}}}
        n_values = 0
        meta: dict[str, dict] = {}
        errors: list[dict] = list(dim_errors)
        sources: dict[str, dict] = {}        # 出典の共通部分（表ごとに 1 回）
        breaks_catalog: dict[str, dict] = {}  # 断層の定義（period|kind|label ごとに 1 回）
        for sid in ids:
            r = self._lookup_core(sid, period, region)
            if not r.get("found"):
                errors.append({"series_id": sid, "reason": r.get("reason"), **({"hint": r["hint"]} if r.get("hint") else {})})
                continue
            rows = r["values"] if "values" in r else [{"period": r["period"], "value": r["value"],
                                                      **({"status": r["status"]} if r.get("status") else {}),
                                                      **({"kind": "projection"} if r.get("kind") == "projection" else {})}]
            values[sid] = {row["period"]: row["value"] for row in rows}
            n_values += len(rows)
            fl = {row["period"]: {k: row[k] for k in ("status", "kind") if k in row} for row in rows if "status" in row or "kind" in row}
            if fl:
                cell_flags[sid] = fl
            src = dict(r["source"])
            skey = str(src.get("table_id") or src.get("url"))
            reg_s = registry.get(sid)
            tmpl = (reg_s.citation_template if reg_s and reg_s.citation_template else DEFAULT_CITATION)
            tmpl = tmpl.replace("{org_name}", src.get("org_name", "")).replace("{stat_name}", src.get("stat_name", "")).replace("{table_title}", src.get("table_title", ""))
            sources.setdefault(skey, {k: v for k, v in src.items()
                                      if k not in ("citation", "vintage", "retrieved_at", "accessor", *FILE_FIELDS)})
            sources[skey].setdefault("citation_template", tmpl)
            # 系列側は表と異なる要素だけ持つ（citation の全文反復が応答の 15% を占めていた）
            per = {"ref": skey, "vintage": src.get("vintage"), "retrieved_at": src.get("retrieved_at"),
                   **{k: src[k] for k in FILE_FIELDS if k in src}}
            if sources[skey]["citation_template"] != tmpl:
                per["citation"] = src.get("citation")
            m = {"title": r["title"], "unit": r["unit"], "source": per}
            if r.get("note_period"):
                m["note_period"] = r["note_period"]
            if r.get("quality"):
                q = dict(r["quality"])
                refs = []
                for b in q.get("breaks", []):
                    bk = f"{b['period']}|{b['kind']}"
                    breaks_catalog.setdefault(bk, b)
                    refs.append(bk)
                q["breaks"] = refs  # 定義は breaks_catalog に 1 回
                for flag in ("caution", "notice"):
                    if flag in q:
                        q[flag] = True  # 本文は quality_summary に 1 回
                if "sample" in q:
                    q["sample"] = {k: v for k, v in q["sample"].items() if k != "note"}  # 本文は quality_summary に 1 回
                m["quality"] = q
            meta[sid] = m
        if n_values > self.panel_limit:
            self._capture({**rec, "found": False, "reason": "range_too_wide", "n_series": len(ids), "available": n_values})
            return {"found": False, "reason": "range_too_wide", "period": period, "region": region, "available": n_values,
                    "limit": self.panel_limit, "series_count": len(ids),
                    "hint": f"該当 {n_values} 値 > 上限 {self.panel_limit}。期間か系列を分割して複数回に分けてください（黙って切り捨てません）。"}
        # 出典の vintage/retrieved_at は表内で一様なら sources へ（系列側から消す）
        for skey in sources:
            members = [m for m in meta.values() if m["source"]["ref"] == skey]
            for k in ("vintage", "retrieved_at"):
                vals = {m["source"].get(k) for m in members}
                if len(vals) == 1:
                    sources[skey][k] = vals.pop()
                    for m in members:
                        m["source"].pop(k, None)
            # 原票のリンクも表内で全系列が同じなら sources へ 1 回（欄の無い系列が混じれば系列側に残す）
            files = {json.dumps({k: m["source"].get(k) for k in FILE_FIELDS}, ensure_ascii=False) for m in members}
            if len(files) == 1 and any(k in members[0]["source"] for k in FILE_FIELDS):
                for k in FILE_FIELDS:
                    if k in members[0]["source"]:
                        sources[skey][k] = members[0]["source"][k]
                for m in members:
                    for k in FILE_FIELDS:
                        m["source"].pop(k, None)
        # 品質メタは署名でグループ化（同じ usable_from・breaks・caution の系列は 1 定義）。sample は系列固有なので series 側に残す
        quality_groups: dict[str, dict] = {}
        sig_to_gid: dict[str, str] = {}
        for sid, m in meta.items():
            q = m.pop("quality", None)
            if not q:
                continue
            sample = q.pop("sample", None)
            if sample:
                m["sample"] = sample
            sig = json.dumps(q, ensure_ascii=False, sort_keys=True)
            gid = sig_to_gid.get(sig)
            if gid is None:
                gid = f"q{len(quality_groups) + 1}"
                sig_to_gid[sig] = gid
                quality_groups[gid] = q
            m["quality"] = gid
        # パネル全体の品質サマリ
        def _q(m: dict) -> dict:
            return quality_groups.get(m.get("quality", ""), {})
        caution = [sid for sid, m in meta.items() if _q(m).get("caution")]
        notice = [sid for sid, m in meta.items() if _q(m).get("notice")]
        by_period: dict[str, int] = {}
        for m in meta.values():
            for pp in _q(m).get("breaks_in_range", []):
                by_period[pp] = by_period.get(pp, 0) + 1
        usable = [_q(m)["usable_from"] for m in meta.values() if _q(m).get("usable_from")]
        sample_caution = [sid for sid, m in meta.items() if m.get("sample")]
        summary = {"series_with_values": len(meta), "series_with_errors": len(errors),
                   "caution": caution, "notice": notice, "breaks_by_period": dict(sorted(by_period.items())),
                   "sample_caution": sample_caution,
                   **({"sample_note": self.SAMPLE_SUMMARY_NOTE} if sample_caution else {}),
                   **({"usable_from_max": max(usable)} if usable else {})}
        # 期の定義（暦年末・年度末・特定日現在・期中）の混在を警告。未宣言の系列は判定に使わず名前を出す
        basis_groups: dict[str, list[str]] = {}
        undeclared: list[str] = []
        for sid in meta:
            ms = registry.get(sid)
            lab = self.period_basis(ms) if ms else None
            if lab:
                basis_groups.setdefault(lab, []).append(sid)
            else:
                undeclared.append(sid)
        if basis_groups:
            summary["period_basis"] = {k: len(v) for k, v in basis_groups.items()}
        if len(basis_groups) > 1:
            summary["period_basis_by_series"] = basis_groups
            summary["period_basis_warning"] = ("同じ期の表記でも値の時点が違う系列が混ざっている（" + "／".join(basis_groups) + "）。"
                                               "期末残高と期中の値、暦年末と特定日の値は同じ年の値として並べない＝表や図では期の定義を注記する"
                                               f"（{self.SELF_NAME} は時点を換算しない）。")
        if undeclared:
            summary["period_basis_undeclared"] = undeclared
            summary["period_basis_undeclared_note"] = "期の定義を宣言していない系列（原典で時点を確かめていない）＝period_basis の判定に含めていない。時点は原典で確認する"
        if caution:
            by_measure: dict[str, int] = {}
            for sid in caution:
                ms = registry.get(sid)
                by_measure[ms.measure if ms else "?"] = by_measure.get(ms.measure if ms else "?", 0) + 1
            summary["caution_by_measure"] = by_measure
            inv = next((b.get("invariant") for b in breaks_catalog.values() if b.get("kind") == "accounting" and b.get("invariant")), "")
            summary["caution_note"] = (f"{len(caution)} 系列が会計基準の断層（kind=accounting）の適用点を範囲内に含む。"
                                       + self.ACCOUNTING_BREAKS_WHAT
                                       + (f"不変＝{inv}。" if inv else "") + "比率を使うなら breaks_by_period の期で窓を切る")
        elif notice:
            summary["notice_note"] = f"{len(notice)} 系列が会計断層の影響幅（早期適用等）と重なる＝規模間・業種間の比率比較では脚注を付ける"
        found = n_values > 0
        log.info("参照層(パネル): %d 系列 period=%s region=%s → %d 値・エラー %d", len(ids), period, region, n_values, len(errors))
        self._capture({**rec, "found": found, "n_series": len(ids), "range_count": n_values, "n_errors": len(errors)})
        if verbose:
            body = {"series": meta}
        else:
            units: dict[str, list[str]] = {}
            q_of: dict[str, list[str]] = {}
            for sid, m in meta.items():
                units.setdefault(m["unit"], []).append(sid)
                if m.get("quality"):
                    q_of.setdefault(m["quality"], []).append(sid)
            noted = {sid: m["note_period"] for sid, m in meta.items() if m.get("note_period")}
            body = {"units": units, "quality_of": q_of, **({"note_period": noted} if noted else {}),
                    "verbose_note": "verbose=false：series（title・出典差分・sample の数値）は省略。必要なら verbose=true で同じ引数を呼ぶ"}
        return {"found": found, "period": period, "region": region, "series_count": len(ids), "count": n_values,
                "values": values, **({"cell_flags": cell_flags} if cell_flags else {}),
                **body, "sources": sources, "quality_groups": quality_groups, "breaks_catalog": breaks_catalog,
                "errors": errors, "quality_summary": summary, "layer": self.LAYER,
                "note": "収録がある期のみ（欠測期は補間せず含まれない）。値は公表どおりの文字列。出典は系列単位（セル位置は単一 period の lookup_statistic）。",
                **({"reason": "no_values_in_panel", "hint": "全系列が errors（reason を参照）"} if not found else {})}

    def _pattern_coverage(self, pattern: str, dims: dict) -> list[dict]:
        """id_pattern の measure が収録済みなら、その収録済み組合せ（Registry.coverage_of）を返す。ID の分解は登録済みの系列の形に
        合わせる（Registry.split_id＝点を含む measure・地域の接尾辞も切れる）。{measure} は dims の measure を順に当てる。"""
        registry = self.registry
        cands = [pattern.replace("{measure}", m) for m in (dims.get("measure") or [])] if "{measure}" in pattern else [pattern]
        out = []
        for c in cands:
            parsed = registry.split_id(re.sub(r"\{[a-z_]+\}", "X", c))
            if parsed is None:
                continue
            org, dataset, meas, _dims, freq = parsed
            cov = registry.coverage_of(org, dataset, meas, freq)
            if cov:
                out.append(cov)
        return out

    def _expand_pattern(self, pattern: str, dims: dict) -> tuple[list[str], list[dict]]:
        """id_pattern の {industry}/{size}/{measure} 等（任意の {名前}）を dims の slug で展開し、**登録済みの系列 ID だけ**返す
        （無い組合せは作らない）。dims に無い位置は登録系列に合致する全 slug。返り値＝(ids, dims の誤 slug の一覧)。"""
        keys = re.findall(r"\{([a-z_]+)\}", pattern)
        if not keys:
            return [pattern], []
        rx_src = "^" + re.escape(pattern) + "$"
        for k in keys:
            # industry 等の先頭トークンは `-` を含まない（業種スラグは `_` 区切り）。size は cap100m-1b のように `-` を含む
            cls = r"[a-z0-9_]" if k in ("industry", "measure", "dataset", "org") else r"[a-z0-9_\-]"
            rx_src = rx_src.replace(re.escape("{" + k + "}"), rf"(?P<{k}>{cls}+)")
        rx = re.compile(rx_src)
        out, seen_slugs = [], {k: set() for k in keys}
        for sid in self.registry.series:
            m = rx.match(sid)
            if not m:
                continue
            for k in keys:
                seen_slugs[k].add(m.group(k))
            if all((not dims.get(k)) or m.group(k) in set(dims[k]) for k in keys):
                out.append(sid)
        bad = [{"dim": k, "slug": v, "reason": "unknown_series", "hint": f"この id_pattern で {k}={v!r} の登録系列は無い（この measure の収録済み組合せは coverage／find_statistics の families）"}
               for k in keys for v in (dims.get(k) or []) if v not in seen_slugs[k]]
        return sorted(out), bad

    # ------------------------------------------------------------------ 目録

    def list_datasets(self, sector: Optional[str] = None, org: Optional[str] = None, **extra) -> dict:
        """目録（dataset 単位の集約）。extra＝コーパスが足す絞り込み（目録の行の同名の欄と完全一致）。"""
        registry, store = self.registry, self.store
        sectors = registry.SERIES.SECTORS
        # sector・追加の絞り込みの語彙外は入口で有効値を返す（find_statistics と同じ＝黙って 0 件にしない）。
        # 読み替えはしない。捕捉ログには残す（空振りの手がかり）
        bad = self.sector_hint() if sector and sector not in sectors else self.extra_facet_hint(extra)
        if bad:
            self._capture({"tool": "list_datasets", "sector": sector, "org": org, **extra, "result_count": 0,
                           "reason": "bad_argument", "source": "mcp"})
            return {"count": 0, "datasets": [], "hint": bad, "sectors": list(sectors), **self.CATALOG_EXTRA}
        rows = []
        for d in registry.catalog():
            if sector and sector not in d["sector"]:
                continue
            if org and d["org"] != org:
                continue
            if any(v and d[k] != v for k, v in extra.items()):
                continue
            firsts, lasts = [], []
            for x in registry.series.values():
                if x.org != d["org"] or x.dataset != d["dataset"] or not store.has_data(x.series_id):
                    continue
                # 全系列をなめる＝値を抱えない入口で両端だけ取る（`periods` は系列の値を全部読んで抱える）。
                # 範囲は系列の引ける地域の全部を通して出す＝一覧の最初の地域だけで出すと、その地域に値が無い系列で空になり、
                # 値がある系列でもその地域の範囲しか出ない（地域の一覧が無い系列は既定の地域）
                for region in x.region_codes or (store.default_region,):
                    ends = store.period_bounds(x.series_id, region)
                    if ends:
                        firsts.append(ends[0]); lasts.append(ends[1])
            d["period_range"] = {"first": min(firsts) if firsts else "", "last": max(lasts) if lasts else "",
                                 "note": "値ストアの実範囲（系列・地域により異なる。粒度が混在する dataset は表記が混ざる）"}
            rows.append(d)
        self._capture({"tool": "list_datasets", "sector": sector, "org": org, **extra, "result_count": len(rows), "source": "mcp"})
        return {"count": len(rows), "datasets": rows,
                "sectors": list(sectors), **self.CATALOG_EXTRA,
                "note": "目録。値は lookup_statistic（完全一致のみ）。派生（derived）は値を持たず構成系列を返す。"}

    def list_sources(self) -> dict:
        """登録済みの調査主体コード（org）ごとの系列数・値ありの系列数。"""
        counts: dict[str, dict] = {}
        for s in self.registry.series.values():
            c = counts.setdefault(s.org, {"code": s.org, "org_name": s.org_name or s.org, "series_count": 0, "with_values": 0})
            c["series_count"] += 1
            if self.store.has_data(s.series_id):
                c["with_values"] += 1
        # 一覧の呼び出しも 1 行残す＝一覧だけ引いて先へ進まなかった利用は、欲しい情報が収録に無かった手がかり
        self._capture({"tool": "list_sources", "result_count": len(counts), "source": "mcp"})
        return {"sources": sorted(counts.values(), key=lambda x: x["code"]),
                "note": "層は常に公開固定。値の参照は lookup_statistic（完全一致のみ）。"}
