"""
系列の登録簿（発見層のメタデータ＋参照層の取得手段）——どのコーパスでも同じ部分。

- 系列メタデータは polyarchy_common.metadata_core の共通コア8欄を必ず持つ（corpus＝コーパスが決める・layer="公開"）。
- 分野タグは polyarchy_common.taxonomy.POLICY_TAGS の語彙のみ。
- series_id は `<org>.<dataset>.<measure>[.<dims>].<freq>[.<region_level>]`。dims は `<業種>-<規模>` の 2 つの位置
  （位置の名前は industry／size で固定＝何を置くかは dataset ごと）。
- 値そのものは持たない（`polyarchy_values.values` の値ストア）。派生（仮想）エントリは `components` を持ち値を持たない。
- 登録簿は `series.jsonl`（1行=1系列）。重複の多い欄（断層・注記・ライセンス等）は同じフォルダの `series_shared.json` に
  1 回だけ置き、行は番号で参照する（読むときに展開・組は sha256 で照合）。置き場は引数で受ける。

コーパスに固有のもの（コーパス ID・部門と機関名の語彙・地域の粒度・dims の表示名と並び・dataset の注記・追加の絞り込み）は、
コーパスの側で `Series`／`Registry` を継いで宣言する。**上書きしてよい箇所は下の一覧だけ**（ほかを上書きしない）：

  Series    … CORPUS・ORG_NAMES・SECTORS・REGION_LEVELS・DERIVED（payload に足す導出欄＝同名のプロパティを持つ）・
              欄の既定値（region_codes ほか＝dataclass として宣言し直す）・extra_violations（コーパスが足す検証）
  Registry  … SERIES・AGGREGATE_TOKENS・FREQ_DATASETS・DATASET_NOTES・EXTRA_FACETS・REBUILD_HINT・
              dim_label／dim_order・_match_extra／_rank_extra（追加の絞り込みと並び）・_collapse_extra（追加の畳み軸）・
              _catalog_row（目録の行に欄を足す）・load（置き場の既定値）

検索の部品に、呼び出しをまたいで書き換える状態を足さない（登録の後に作る読み取り専用の索引だけ）。
"""
from __future__ import annotations

import json
import re
import hashlib
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import ClassVar, Optional

from polyarchy_common.metadata_core import PUBLIC_LAYER, validate_payload
from polyarchy_common.taxonomy import is_valid_tag

from polyarchy_values.periods import FREQS

KINDS = ("observation", "projection")

_ID_RE = re.compile(r"^[a-z][a-z0-9]*(\.[a-z0-9][a-z0-9_\-]*){3,5}$")
_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9_\-]*$")



@dataclass(frozen=True)
class Series:
    """統計系列（＝1つの指標×調査主体×粒度×基準）。値は持たない。"""
    series_id: str
    title: str
    org: str
    source_url: str
    date: str = ""                 # 系列の最終更新日（取込の vintage）YYYY-MM-DD
    date_int: Optional[int] = None
    lang: str = "ja"
    policy_tags: tuple[str, ...] = ()
    unit: str = ""
    granularity: str = ""          # 表示用（年度・月次 …）
    region_level: str = ""         # "" 全国のみ／pref／city／cty
    accessor: dict = field(default_factory=dict)   # 取得手段の雛形（§6。period/region を除く）
    notes: str = ""
    # --- 拡張（§7） ---
    sector: str = ""
    kind: str = "observation"
    dataset: str = ""
    measure: str = ""
    dims: str = ""
    freq: str = ""
    basis: str = ""
    seasonal_adjustment: bool = False
    region_codes: tuple[str, ...] = ()  # 既定値はコーパスが決める（dataclass として宣言し直す）
    first_period: str = ""
    last_period: str = ""
    stat_name: str = ""
    table_id: str = ""
    table_title: str = ""
    org_name: str = ""
    projection_by: str = ""
    edition: str = ""
    scenario: str = ""
    superseded_by: str = ""
    supersedes: str = ""
    components: tuple[str, ...] = ()
    citation_template: str = ""
    period_converter: str = ""     # 取得元の時間コード→正規表記の変換器名（コーパスの側の変換器の表）
    status: str = "registered"     # registered / planned（取込未実装）/ guide（値を持たず読み方だけ案内＝再配布条件により発見層のみ）
    license: dict = field(default_factory=dict)   # 再配布・商用利用条件：{"grade": "◎|○|△", "terms": 規約名, "url": 規約URL, "note": 条件}
    # --- 品質メタ（第 6 弾 段 3・データ拡充計画.md §4a）---
    # breaks：時系列の断層。各要素 {"period": 断層が入る最初の期（制度上の適用期）, "kind": classification|population|accounting|coverage,
    #   任意 "affects_from"/"affects_to": 影響が及びうる幅（早期適用〜移行完了。無ければ period の 1 期のみ）,
    #   "label": 何が起きたか, "treatment": separate_series|level_shift|exclude_ratio|note_only, "note": 使い方, "source": 典拠}
    #   kind＝断層の性質（利用側が機械判定するための語彙）：
    #   classification＝分類改定（別系列に分けるのが原則）／population＝母集団・標本推計の変更（水準補正で接続可）／
    #   accounting＝会計基準・企業形態の変更（売上と原価の対応が変わる＝**比率は期間を跨いで比較不可**・補正不能）／
    #   coverage＝表章範囲・区分の新設（注記のみ）。根拠は原典注記・制度文書（データからの推定は入れない）。
    breaks: tuple[dict, ...] = ()
    # usable_from：分類改定に由来する「連続利用できる最初の期」（空＝first_period と同じ）。会計断層は usable_from を動かさず breaks で伝える。
    usable_from: str = ""

    # --- コーパスが宣言する語彙（欄ではない） ---
    CORPUS: ClassVar[str] = ""                    # コーパス ID（payload の corpus）
    ORG_NAMES: ClassVar[dict] = {}                # org コード → 表示名（org_name が空のときに使う）
    SECTORS: ClassVar[tuple] = ()                 # sector の語彙（完全一致）
    REGION_LEVELS: ClassVar[tuple] = ("",)        # region_level の語彙（"" ＝全域のみ）
    DERIVED: ClassVar[tuple] = ()                 # payload に足す導出欄（同名のプロパティ＝保存しない）

    @property
    def is_derived(self) -> bool:
        return bool(self.components)

    def payload(self) -> dict:
        """共通コア＋拡張の payload（発見層に載せる形）。"""
        d = asdict(self)
        for k in self.DERIVED:
            d[k] = getattr(self, k)
        d["policy_tags"] = list(self.policy_tags)
        d["region_codes"] = list(self.region_codes)
        d["components"] = list(self.components)
        d["breaks"] = [dict(b) for b in self.breaks]
        d.update({"corpus": self.CORPUS, "layer": PUBLIC_LAYER,
                  "org_name": self.org_name or self.ORG_NAMES.get(self.org, self.org)})
        return d

    def violations(self) -> list[str]:
        errs = validate_payload(self.payload())
        errs += [f"policy_tags: 語彙外 {t!r}" for t in self.policy_tags if not is_valid_tag(t)]
        if not self.series_id:
            errs.append("series_id: 空")
        elif not _ID_RE.match(self.series_id):
            errs.append(f"series_id: 命名規則違反 {self.series_id!r}")
        else:
            parts = self.series_id.split(".")
            if parts[0] != self.org:
                errs.append(f"series_id: 先頭 {parts[0]!r} が org {self.org!r} と不一致")
            if self.freq and self.freq not in parts:
                errs.append(f"series_id: freq {self.freq!r} が含まれない")
        if self.sector and self.sector not in self.SECTORS:
            errs.append(f"sector: 語彙外 {self.sector!r}")
        if self.kind not in KINDS:
            errs.append(f"kind: 語彙外 {self.kind!r}")
        if self.freq and self.freq not in FREQS:
            errs.append(f"freq: 語彙外 {self.freq!r}")
        if self.region_level not in self.REGION_LEVELS:
            errs.append(f"region_level: 語彙外 {self.region_level!r}")
        if self.kind == "projection" and not (self.projection_by and self.edition):
            errs.append("kind=projection には projection_by と edition が必須")
        if not self.is_derived and not self.accessor.get("type"):
            errs.append("accessor.type が必要（派生エントリ以外）")
        if self.license and self.license.get("grade") not in ("◎", "○", "△"):
            errs.append(f"license.grade は ◎/○/△ のいずれか（{self.license.get('grade')!r}）")
        for c in self.components:
            if not _ID_RE.match(c):
                errs.append(f"components: 命名規則違反 {c!r}")
        return errs + self.extra_violations()

    def extra_violations(self) -> list[str]:
        """コーパスが足す検証（例：地域コードの形）。既定は「なし」。"""
        return []


# B23（2026-11-01）：登録簿の重複の多い欄は共有の表（series_shared.json）に 1 回だけ置き、行には番号（"<欄>@": i）を残す。
#   断層・注記・ライセンスなどが系列ごとに書き写されて 43 MB（GitHub の警告 50 MB の手前）になっていた。読むときに展開する
#   ＝Series は以前と同じ（共有の値は同じオブジェクトを指す＝書き換えない前提・登録簿の値をその場で変えるコードは無い）。
#   組の取り違え（片方だけ作り直す等）は、登録簿の先頭のコメント行に書いた共有の表の sha256 で止める（黙って読まない）。
SHARED_FIELDS = ("breaks", "notes", "license", "citation_template", "table_title", "stat_name", "source_url")
SHARED_HEADER = "# shared-sha256:"


def shared_path(path: Path) -> Path:
    """登録簿に対応する共有の表のパス（同じフォルダの <名前>_shared.json）。"""
    return path.with_name(path.stem + "_shared.json")


def _load_shared(path: Path, want_sha: str, rebuild_hint: str) -> dict:
    sp = shared_path(path)
    if not sp.exists():
        raise ValueError(f"共有の表が無い: {sp.name}（登録簿の行が番号で参照している）")
    raw = sp.read_bytes()
    got = hashlib.sha256(raw).hexdigest()
    if not want_sha or got != want_sha:
        raise ValueError(f"共有の表 {sp.name} の sha256 が登録簿の先頭の行と違う（{got[:12]} ≠ {want_sha[:12] or '記載なし'}）"
                         "＝片方だけ作り直した？ " + rebuild_hint)
    return json.loads(raw.decode("utf-8"))["fields"]


def _expand(d: dict, shared: dict) -> dict:
    out = {}
    for k, v in d.items():
        if k.endswith("@"):
            f = k[:-1]
            table = shared.get(f)
            if f not in SHARED_FIELDS or table is None or not isinstance(v, int) or not 0 <= v < len(table):
                raise ValueError(f"共有の表の参照が不正: {k}={v!r}")
            out[f] = table[v]
        else:
            out[k] = v
    return out


def _from_dict(d: dict, series_cls: type = Series) -> Series:
    d = dict(d)
    for k in ("policy_tags", "region_codes", "components", "breaks"):
        if k in d and isinstance(d[k], list):
            d[k] = tuple(d[k])
    for k in series_cls.DERIVED:
        d.pop(k, None)  # payload の導出欄（ほかの欄から決まる）＝保存形に混ざっていても無視
    known = {f for f in series_cls.__dataclass_fields__}
    extra = set(d) - known
    if extra:
        raise ValueError(f"未知の欄 {sorted(extra)}（series_id={d.get('series_id')}）")
    return series_cls(**d)


@dataclass
class Registry:
    series: dict[str, Series] = field(default_factory=dict)

    # --- コーパスが宣言するもの（欄ではない＝注釈を付けない） ---
    SERIES = Series                    # 系列の型（コーパスの語彙を載せたもの）
    DATASET_NOTES = {}                 # dataset → 分析の定石（目録の analysis_notes・カードの案内）
    EXTRA_FACETS = ()                  # search に足す絞り込みの名前（_match_extra が意味を持つ）
    REBUILD_HINT = "登録簿と共有の表を両方作り直す"   # 組の取り違えで止まったときの案内（作り直すコマンド）

    def dim_label(self, position: str, slug: str, dataset: str = "") -> str:
        """dims トークンの表示名（position＝industry／size）。語彙はコーパスが持つ＝既定はスラグのまま。"""
        return slug

    def dim_order(self, position: str, dataset: str = "") -> dict[str, int]:
        """カードの並び（原典の表の順）。語彙はコーパスが持つ＝既定は順なし（スラグの順）。"""
        return {}

    def _match_extra(self, s: Series, extra: dict) -> bool:
        """EXTRA_FACETS の絞り込み（コーパスが足す）。"""
        return True

    def _rank_extra(self, s: Series) -> tuple:
        """並びの追加のキー（旧基準の降格の後・series_id の前）。"""
        return ()

    def _collapse_extra(self, hits: list[Series], collapsed: set[str], families: list[dict]) -> None:
        """追加の畳み軸（dims 軸の後・freq 軸の前）。畳んだ系列 ID を collapsed に、カードを families に足す。"""

    def register(self, s: Series) -> None:
        self._agg_pos = None
        self._id_shapes = None
        errs = s.violations()
        if errs:
            raise ValueError(f"系列 {s.series_id!r} は共通契約違反: {errs}")
        if s.series_id in self.series:
            raise ValueError(f"系列 {s.series_id!r} は重複")
        self.series[s.series_id] = s

    def get(self, series_id: str) -> Optional[Series]:
        return self.series.get(series_id)

    # dims の語彙で「集計区分」を表す語＝並び順で上位に置く（業種・規模とも全体＝0 段、細分ほど後ろ）。
    # コーパスの語彙に全体を表す語がほかにあれば足す（統計参照DB＝allexfin・allsize ほか）。
    AGGREGATE_TOKENS = frozenset({"", "all", "total"})

    @staticmethod
    def split_dims(dims: str) -> tuple[str, str]:
        """dims `<業種>-<規模>` を最初の `-` で分割（業種スラグは `_` 区切りで `-` を含まない）。1 トークンなら (dims, "")。"""
        a, _, b = (dims or "").partition("-")
        return a, b

    def find(self, query: str = "", *, tags: Optional[list[str]] = None,
             org: Optional[str] = None, sector: Optional[str] = None,
             kind: Optional[str] = None, freq: Optional[str] = None,
             dataset: Optional[str] = None, industry: Optional[str] = None,
             size: Optional[str] = None, limit: int = 20, **extra) -> list[Series]:
        """発見層の検索（部分一致・ファセット絞り込み）。search() の先頭 limit 件。"""
        return self.search(query, tags=tags, org=org, sector=sector, kind=kind, freq=freq,
                           dataset=dataset, industry=industry, size=size, limit=limit, **extra)[0]

    @staticmethod
    def tokenize(query: str) -> list[str]:
        """発見層のクエリを語に分ける＝空白（全角含む）・読点・中黒で区切り、さらに**英数字と和字の境界**で切る
        （第 9 弾 S-4・2026-08-29：「実質GDP」「GDPギャップ」等の融合複合語が単一トークンの部分一致に失敗し 0 件になっていた。
        分割後の AND は融合語の部分一致より常に弱い述語＝該当が減ることはない）。正規化はしない（決定的・原典の表記のまま）。"""
        import re
        raw = [t for t in re.split(r"[\s\u3000、,，・/／]+", (query or "").strip()) if t]
        out: list[str] = []
        for t in raw:
            parts = re.findall(r"[0-9A-Za-z._%-]+|[^0-9A-Za-z._%-]+", t)
            for p in (parts if len(parts) > 1 else [t]):
                if p not in out:
                    out.append(p)
        return out

    def token_hits(self, query: str, **facets) -> dict[str, int]:
        """語ごとの**単独**該当数（同じファセットで）。0 件応答の診断用＝「語を減らせば当たる 0」と「本当に無い 0」を利用者が区別できる。"""
        return {t: self.search(t, limit=0, **facets)[1] for t in self.tokenize(query)}

    def search(self, query: str = "", *, tags: Optional[list[str]] = None,
               org: Optional[str] = None, sector: Optional[str] = None,
               kind: Optional[str] = None, freq: Optional[str] = None,
               dataset: Optional[str] = None, industry: Optional[str] = None,
               size: Optional[str] = None, limit: int = 20, **extra) -> tuple[list[Series], int]:
        """発見層の検索＝(先頭 limit 件, 該当総数)。並びは決定的：
        ① dims の集計度（業種・規模とも全体＝先、細分ほど後。第 6 弾で系列が 1,000 超になっても全体系列が押し出されないため。
           同じ dataset に全体/細分の区別が無い dims は影響しない）
        ② query が表題・measure・系列IDに当たるもの → notes/表名だけに当たるもの
        ③ 旧基準の dataset（superseded 系列を含む）は後 ④ コーパスが足す並び（_rank_extra＝統計参照DB は国内が国際比較より先）
        ⑤ series_id。industry/size は dims `<業種>-<規模>` の各トークンへの完全一致フィルタ。**extra＝コーパスが足す絞り込み
        （EXTRA_FACETS に宣言した名前だけ＝ほかは TypeError）。"""
        unknown = set(extra) - set(self.EXTRA_FACETS)
        if unknown:
            raise TypeError(f"search() got an unexpected keyword argument {sorted(unknown)[0]!r}")
        tokens = [t.casefold() for t in self.tokenize(query)]  # 照合は大小無視（表示用の語は tokenize が正）
        hits: list[tuple[tuple, Series]] = []
        for s in self.series.values():
            if org and s.org != org:
                continue
            if dataset and s.dataset != dataset:
                continue
            if sector and s.sector != sector:
                continue
            if kind and s.kind != kind:
                continue
            if freq and s.freq != freq:
                continue
            if tags and not set(tags) & set(s.policy_tags):
                continue
            if extra and not self._match_extra(s, extra):
                continue
            ind, sz = self.split_dims(s.dims)
            if industry and ind != industry:
                continue
            if size and sz != size:
                continue
            if tokens:
                # 空白区切りの語の AND（2026-08-22 S-1：クエリ丸ごとの部分一致だと複数語が常に 0 件＝偽の「ない」）。
                # 英字は大小を区別しない（casefold＝決定的。第 9 弾 S-5・2026-08-29：「GDP」が series_id の gdp_real に
                # 当たらず、表題が「実質国内総生産」の年次 SNA 実質GDPが「実質GDP」で引けなかった）。
                primary = " ".join([s.title, s.series_id, s.measure]).casefold()
                secondary = " ".join([s.notes, s.stat_name, s.table_title]).casefold()
                if all(t in primary for t in tokens):
                    strength = 0
                elif all(t in primary or t in secondary for t in tokens):
                    strength = 1
                else:
                    continue
            else:
                strength = 0
            # 旧基準（superseded 系列を含む dataset＝68SNA/93SNA 等）は同順位で最後尾群（2026-08-29 find_quality「純貸出」＝
            # sna2000 が ID 昇順で現行 sna2020 より前に並び top20 を占有していた）。dataset 単位で判定する＝
            # 後継の無い行（不突合 等）も一緒に下がり、将来の基準改定（新 dataset）でも自動で効く。
            hits.append(((self._specificity(s), strength, s.dataset in self._legacy_datasets(), *self._rank_extra(s), s.series_id), s))
        hits.sort(key=lambda x: x[0])
        return [s for _, s in hits[:limit]], len(hits)

    FAMILY_THRESHOLD = 3  # 同一 dataset+measure+freq の細分がこれを超えたら 1 枚のファミリーカードに畳む

    def coverage_of(self, org: str, dataset: str, measure: str, freq: str) -> Optional[dict]:
        """ある measure の**収録済み dims の組合せ**（S-3・2026-08-22）。unknown_series の診断用＝
        「measure 自体が無い」と「measure はあるが dims の組合せが無い」を区別し、後者は収録済みの組合せを返す。無ければ None。
        dims の位置の意味と並びは dataset ごと（self.dim_order）。"""
        members = [x for x in self.series.values() if x.org == org and x.dataset == dataset and x.measure == measure and x.freq == freq]
        if not members:
            return None
        INDUSTRY_ORDER, SIZE_ORDER = self.dim_order("industry", dataset), self.dim_order("size", dataset)
        ind_sizes: dict[str, set[str]] = {}
        for m in members:
            a, b = self.split_dims(m.dims)
            ind_sizes.setdefault(a, set()).add(b)
        by_sizes: dict[tuple[str, ...], list[str]] = {}
        for a in sorted(ind_sizes, key=lambda x: (INDUSTRY_ORDER.get(x, 10**6), x)):
            key = tuple(sorted(ind_sizes[a], key=lambda x: (SIZE_ORDER.get(x, 10**6), x)))
            by_sizes.setdefault(key, []).append(a)
        combos = [{"sizes": [k for k in key if k], "industries": v} for key, v in by_sizes.items()]
        return {"measure": measure, "series_count": len(members), "combinations": combos}

    def split_id(self, series_id: str) -> Optional[tuple[str, str, str, str, str]]:
        """系列 ID を (org, dataset, measure, dims, freq) に分ける。位置で切らず、同じ org.dataset に**登録済みの系列の形**に合わせる
        （measure は最長一致＝点を含む measure〔fof・sna の stock.*〕も切れる。末尾は登録済みの `.<freq>[.<region_level>]`＝
        地域の接尾辞〔tokitsu の .pref・国際の .cty〕も切れる）。登録済みの形に合わなければ None。2026-10-09＝位置で切っていたため
        929 系列（17 dataset）で S-3 の診断が黙って効かなかった。"""
        shapes = getattr(self, "_id_shapes", None)
        if shapes is None:
            shapes = {}
            for x in self.series.values():
                prefix = f"{x.org}.{x.dataset}.{x.measure}."
                tail = x.series_id[len(prefix):] if x.series_id.startswith(prefix) else None
                if tail is None:
                    continue
                suffix = tail[len(x.dims):] if x.dims and tail.startswith(x.dims) else "." + tail
                shapes.setdefault((x.org, x.dataset), {}).setdefault(x.measure, {})[suffix] = x.freq
            self._id_shapes = shapes
        parts = series_id.split(".")
        if len(parts) < 3:
            return None
        org, dataset = parts[0], parts[1]
        rest = series_id[len(org) + len(dataset) + 2:]
        measures = shapes.get((org, dataset), {})
        for m in sorted(measures, key=len, reverse=True):
            if not rest.startswith(m + "."):
                continue
            tail = rest[len(m):]   # ".<dims>.<freq>[.<region>]" か ".<freq>[.<region>]"
            for suffix in sorted(measures[m], key=len, reverse=True):
                if tail.endswith(suffix):
                    return org, dataset, m, tail[1:len(tail) - len(suffix)], measures[m][suffix]
        return None

    def diagnose_unknown(self, series_id: str) -> Optional[dict]:
        """unknown_series の診断。登録済みの形（split_id）で measure が収録済みと分かり、dims だけが無いなら coverage を返す。"""
        parsed = self.split_id(series_id)
        if parsed is None or not parsed[3]:
            return None
        org, dataset, measure, dims, freq = parsed
        cov = self.coverage_of(org, dataset, measure, freq)
        if cov is None:
            return None
        cov["requested_dims"] = dims
        return cov

    # 畳み軸の宣言：dataset ごとに増殖軸が違う＝dims（下の汎用畳み・全 dataset）・freq（同一指標の周期違い＝FREQ_DATASETS に
    # 宣言した dataset）・コーパスが足す軸（_collapse_extra＝統計参照DB は四半期速報の {item}×{variant} の直積）。
    FREQ_DATASETS = ()
    FREQ_GRANULAR = {f: i for i, f in enumerate(("d", "m", "q", "fq", "h", "fy", "a", "irr"))}  # 細かい順（行に残す優先）

    def search_collapsed(self, query: str = "", *, limit: int = 20, **facets) -> tuple[list[Series], list[dict], int]:
        """発見層の応答形＝(series 行, families, 該当総数)。畳み軸は dataset ごとに宣言（増殖軸が違うため）：
        **dims 軸（既定・全 dataset）**：industry/size の指定が無いとき、同一 dataset+measure+freq の細分（dims に細分トークン）が
        FAMILY_THRESHOLD を超えたら 1 枚のファミリーカード（id_pattern＋dims 語彙）に畳む。全体系列（全産業・全規模）は行に残す。
        **コーパスが足す軸（_collapse_extra）**：dims 軸の後に呼ぶ。**freq 軸（FREQ_DATASETS）**：同一指標の周期違いを畳み、
        最も細かい周期を行に残す。
        **畳まない**：industry/size 指定（dims 軸）・freq 指定（freq 軸）＝細分が欲しいという意思表示。
        limit は series 行に効く（families は件数が少ないので全部返す）。"""
        expand = bool(facets.get("industry") or facets.get("size"))
        hits, total = self.search(query, limit=10**9, **facets)
        if expand:
            return hits[:limit], [], total
        groups: dict[tuple[str, str, str], list[Series]] = {}
        for s in hits:
            if self._specificity(s) > 0:
                groups.setdefault((s.dataset, s.measure, s.freq), []).append(s)
        collapsed: set[str] = set()
        families: list[dict] = []
        for key, members in groups.items():
            if len(members) <= self.FAMILY_THRESHOLD:
                continue
            collapsed.update(m.series_id for m in members)
            families.append(self._family_card(members))
        self._collapse_extra(hits, collapsed, families)
        # freq 軸（FREQ_DATASETS）：同一 (measure, dims) の周期違いを畳む。最も細かい周期を行に残す。
        if not facets.get("freq"):
            fgroups: dict[tuple[str, str, str], list[Series]] = {}
            for s in hits:
                if s.dataset not in self.FREQ_DATASETS or s.series_id in collapsed:
                    continue
                fgroups.setdefault((s.dataset, s.measure, s.dims), []).append(s)
            for fkey, fmembers in fgroups.items():
                if len(fmembers) < 2:
                    continue
                fmembers.sort(key=lambda s: self.FREQ_GRANULAR.get(s.freq, 10**6))
                keep, rest = fmembers[0], fmembers[1:]
                collapsed.update(s.series_id for s in rest)
                families.append(self._freq_card(keep, rest))
        rows = [s for s in hits if s.series_id not in collapsed]
        return rows[:limit], families, total


    def _freq_card(self, keep: "Series", rest: list["Series"]) -> dict:
        # freqs は kept（series 行に残した周期）も含む全周期の一覧。series_count は**カードに畳んだ系列数（kept を除く）**＝
        # 応答の truncated 計算（series 行数＋畳み数＝total）と整合させるため（2026-08-29 利用側指摘でカウントの意味を明記）。
        freqs = [{"freq": s.freq, "series_id": s.series_id, "granularity": s.granularity, "first_period": s.first_period,
                  **({"kept_in_series": True} if s.series_id == keep.series_id else {})}
                 for s in [keep] + rest]
        pattern = keep.series_id.rsplit(".", 1)[0] + ".{freq}"
        return {
            "kind": "series_family", "axis": "freq", "dataset": keep.dataset, "org": keep.org,
            "measure": keep.measure, "unit": keep.unit, "stat_name": keep.stat_name,
            "id_pattern": pattern, "series_count": len(rest), "kept": keep.series_id, "freqs": freqs,
            "applied_filter": f"family collapse(freq): 同一指標の周期違い {len(freqs)} 系列 → 行 1（最も細かい {keep.freq}）＋畳み {len(rest)}",
            "usage_hint": ("series_count＝カードに畳んだ系列数（kept_in_series の行は series 側に残っているため含まない）。"
                           "各周期の値は freqs の series_id で lookup_statistic を呼ぶ。"
                           "特定の周期だけ一覧したいときは find_statistics に freq=a 等を指定する（畳まずに返す）。"),
        }

    def _family_card(self, members: list[Series]) -> dict:
        m0 = members[0]
        INDUSTRY_ORDER, SIZE_ORDER = self.dim_order("industry", m0.dataset), self.dim_order("size", m0.dataset)
        inds: dict[str, str] = {}
        sizes: set[str] = set()
        for m in members:
            a, b = self.split_dims(m.dims)
            if a not in inds or (m.first_period and m.first_period < inds[a]):
                inds[a] = m.first_period
            if b:
                sizes.add(b)
        ind_list = [{"slug": a, "label": self.dim_label("industry", a, m0.dataset), "first_period": inds[a]}
                    for a in sorted(inds, key=lambda x: (INDUSTRY_ORDER.get(x, 10**6), x))]
        size_list = [{"slug": b, "label": self.dim_label("size", b, m0.dataset)} for b in sorted(sizes, key=lambda x: (SIZE_ORDER.get(x, 10**6), x))]
        # 収録済みの組合せ（全組合せがあるとは限らない＝業種×全規模＋全産業×規模 など）を規模集合ごとにまとめて明示
        by_sizes: dict[tuple[str, ...], list[str]] = {}
        ind_sizes: dict[str, set[str]] = {}
        for m in members:
            a, b = self.split_dims(m.dims)
            ind_sizes.setdefault(a, set()).add(b)
        for a in sorted(ind_sizes, key=lambda x: (INDUSTRY_ORDER.get(x, 10**6), x)):
            key = tuple(sorted(ind_sizes[a], key=lambda x: (SIZE_ORDER.get(x, 10**6), x)))
            by_sizes.setdefault(key, []).append(a)
        combos = [{"sizes": list(k), "industries": v} for k, v in by_sizes.items()] if sizes else []
        pattern = m0.series_id.replace(f".{m0.dims}.", ".{industry}-{size}." if sizes else ".{industry}.", 1)
        return {
            "kind": "series_family", "dataset": m0.dataset, "org": m0.org, "measure": m0.measure, "freq": m0.freq,
            "unit": m0.unit, "stat_name": m0.stat_name, "id_pattern": pattern, "series_count": len(members),
            "dims": {"industry": ind_list, **({"size": size_list} if size_list else {})},
            **({"combinations": combos, "combinations_note": "収録済みの業種×規模の組合せ。ここに無い組合せは unknown_series"} if combos else {}),
            "applied_filter": f"family collapse: 細分 {len(members)} 系列 → 1 ファミリー（全体系列は series 行に残す）",
            "usage_hint": ("細分の値は id_pattern に dims の slug を埋めた series_id で lookup_statistic を呼ぶ"
                           "（例 " + pattern.replace("{industry}", ind_list[0]["slug"] if ind_list else "x").replace("{size}", size_list[0]["slug"] if size_list else "") + "）。"
                           "細分を系列一覧で見たいときは find_statistics に industry=<slug> または size=<slug> を指定する（畳まずに返す）。"
                           "first_period より前は値なし（found=false）。"
                           + (f"分析の定石（定義・分類の違い・接続しない軸）は list_datasets の {m0.dataset} の analysis_notes。" if m0.dataset in self.DATASET_NOTES else "")),
        }

    def _legacy_datasets(self) -> set:
        """superseded_by を持つ系列を 1 本でも含む dataset（＝旧基準）。並びの降格に使う。"""
        cache = getattr(self, "_legacy_ds", None)
        if cache is None:
            cache = {x.dataset for x in self.series.values() if x.superseded_by}
            self._legacy_ds = cache
        return cache

    def _specificity(self, s: Series) -> int:
        """dims の細分度＝業種・規模の各位置で「細分トークン」を持つ数。ただし**同じ dataset に集計トークンを持つ系列がある位置だけ**
        数える（qe2020 の `sa` のように語彙に全体/細分の区別が無い dims は 0＝並び順に影響しない）。"""
        cache = getattr(self, "_agg_pos", None)
        if cache is None:
            cache = {}
            for x in self.series.values():
                a, b = self.split_dims(x.dims)
                pos = cache.setdefault(x.dataset, [False, False])
                pos[0] |= a in self.AGGREGATE_TOKENS
                pos[1] |= b in self.AGGREGATE_TOKENS
            self._agg_pos = cache
        a, b = self.split_dims(s.dims)
        pos = cache.get(s.dataset, [False, False])
        return sum(1 for t, has_agg in ((a, pos[0]), (b, pos[1])) if has_agg and t not in self.AGGREGATE_TOKENS)

    def dataset_ids(self) -> frozenset:
        """登録済み dataset（series_id の 2 番目の要素）の集合＝find_statistics の dataset 引数の語彙（語彙外は入口で hint）。"""
        cache = getattr(self, "_dataset_ids", None)
        if cache is None:
            cache = frozenset(s.dataset for s in self.series.values() if s.dataset)
            self._dataset_ids = cache
        return cache

    def _catalog_row(self, org: str, ds: str, ss: list[Series]) -> dict:
        """目録の 1 行（1 dataset）。コーパスが欄を足すならここを継ぐ。"""
        ss_sorted = sorted(ss, key=lambda x: x.series_id)
        freqs = sorted({x.freq for x in ss if x.freq})
        return {
            "dataset": ds, "org": org, "org_name": ss[0].org_name or ss[0].ORG_NAMES.get(org, org),
            "stat_name": max((x.stat_name for x in ss), key=len, default=""),
            "sector": sorted({x.sector for x in ss if x.sector}),
            "series_count": len(ss),
            "with_status": {"registered": sum(1 for x in ss if x.status == "registered" and not x.is_derived),
                            "derived": sum(1 for x in ss if x.is_derived),
                            "planned": sum(1 for x in ss if x.status == "planned"),
                            "guide": sum(1 for x in ss if x.status == "guide")},
            "kind": sorted({x.kind for x in ss}),
            "freq": freqs, "granularity": sorted({x.granularity for x in ss if x.granularity}),
            "region_level": sorted({x.region_level or "national" for x in ss}),
            "units": sorted({x.unit for x in ss if x.unit}),  # 全件（目録は「無いことの根拠」に使われる＝黙って切らない）
            "basis": sorted({x.basis for x in ss if x.basis}),
            "policy_tags": sorted({t for x in ss for t in x.policy_tags}),
            "example_series": [x.series_id for x in ss_sorted[:4]],
            "license": next((x.license for x in ss if x.license), {}),
            **({"analysis_notes": self.DATASET_NOTES[ds]} if ds in self.DATASET_NOTES else {}),
            "measures": sorted({x.measure for x in ss if x.measure}),  # 全件（黙って切らない）
            "source_url": ss[0].source_url,
        }

    def catalog(self) -> list[dict]:
        """目録＝dataset 単位の集約（発見層の入口）。値の範囲は values 側で足す。"""
        groups: dict[tuple[str, str], list[Series]] = {}
        for s in self.series.values():
            groups.setdefault((s.org, s.dataset), []).append(s)
        out = [self._catalog_row(org, ds, ss) for (org, ds), ss in groups.items()]
        return sorted(out, key=lambda d: (d["sector"][0] if d["sector"] else "", d["org"], d["dataset"]))

    @classmethod
    def write(cls, path: Path, series: list[Series], *, command: str, definition: str) -> None:
        """登録簿（series.jsonl）と共有の表（series_shared.json）を**組で**書く（片方だけ作り直さない＝load が sha256 で照合する）。
        書く前に全系列を登録して検証する（違反・重複があれば例外＝何も書かない）。command＝作り直すコマンド・definition＝定義の
        正のファイル（どちらも先頭のコメント行に残す＝生成物を手で直さないための案内）。重複の多い欄（SHARED_FIELDS）は共有の表に
        1 回だけ置き、行には番号を残す（空の値は行にそのまま）。payload のうち、ほかから決まる欄（corpus・layer・date_int・
        コーパスの導出欄）は保存しない。"""
        reg = cls()
        for s in series:
            reg.register(s)
        path.parent.mkdir(parents=True, exist_ok=True)
        tables: dict[str, list] = {k: [] for k in SHARED_FIELDS}
        index: dict[str, dict[str, int]] = {k: {} for k in SHARED_FIELDS}
        rows = []
        for s in series:
            d = s.payload()
            for k in ("corpus", "layer", "date_int", *s.DERIVED):
                d.pop(k, None)
            row = {}
            for k, v in d.items():
                if k in SHARED_FIELDS and v not in ("", {}, [], ()):
                    key = json.dumps(v, ensure_ascii=False, sort_keys=True)
                    if key not in index[k]:
                        index[k][key] = len(tables[k])
                        tables[k].append(v)
                    row[k + "@"] = index[k][key]
                else:
                    row[k] = v
            rows.append(row)
        shared_text = json.dumps({"generated_by": f"{command}（series.jsonl と組で作る・片方だけ直さない）",
                                  "fields": tables}, ensure_ascii=False, indent=1) + "\n"
        shared_path(path).write_text(shared_text, encoding="utf-8")
        sha = hashlib.sha256(shared_text.encode("utf-8")).hexdigest()
        with path.open("w", encoding="utf-8") as f:
            f.write(f"# 生成物: {command}（定義は {definition} が正）\n")
            f.write(f"{SHARED_HEADER} {sha}（{shared_path(path).name}＝断層・注記・ライセンスなどの共有の表・行の \"<欄>@\" は表の番号）\n")
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")

    @classmethod
    def load(cls, path: Path) -> "Registry":
        reg = cls()
        if not path.exists():
            return reg
        shared: Optional[dict] = None
        want_sha = ""
        with path.open(encoding="utf-8") as f:
            for ln, line in enumerate(f, 1):
                line = line.strip()
                if line.startswith(SHARED_HEADER):
                    m = re.search(r"[0-9a-f]{64}", line)
                    want_sha = m.group(0) if m else ""
                if not line or line.startswith("#"):
                    continue
                try:
                    d = json.loads(line)
                    if any(k.endswith("@") for k in d):
                        if shared is None:
                            shared = _load_shared(path, want_sha, cls.REBUILD_HINT)
                        d = _expand(d, shared)
                    reg.register(_from_dict(d, cls.SERIES))
                except Exception as e:  # noqa: BLE001
                    raise ValueError(f"{path}:{ln}: {e}") from e
        return reg
