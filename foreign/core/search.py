"""
検索サービス：search（ハイブリッド検索→リランク）と、収録している主体と文書の一覧（決定論の参照）。

部品は共有ライブラリ polyarchy_retrieval（BM25・RRF・Qdrant ストア・モデル）。本モジュールが持つのは海外政策文書DB の
固有部分＝絞り込みの意味（国・国際機関・発行機関・期間・言語・文書種別・分野タグ）と、返り値の帰属。

層は公開固定（引数に layer を持たない）。返す断片には毎回、国（または国際機関のコード）・発行機関・文書名・発行日・
文書種別・言語・頁（HTML の文書は場所の見出しと段落の範囲）・原文 URL・利用条件を付ける。帰属は取込のときに目録
（foreign/ingest/sources.py）から刻んだ値で、本文から推し量らない。抜粋は原文のまま（翻訳・要約をしない）。

収録の一覧・絞り込みに使える値（vocabulary）は**索引の中身から**作る（目録のファイルを別に運ばない＝検索できるものと
一覧が食い違わない）。
"""
from collections import defaultdict
from dataclasses import dataclass, field

from qdrant_client import models

from foreign.core import config
from polyarchy_common.logsetup import get_logger
from polyarchy_common.taxonomy import POLICY_TAGS
from polyarchy_retrieval.bm25 import BM25Index, QdrantBM25
from polyarchy_retrieval.hybrid import HybridSearcher
from polyarchy_retrieval.models import HF_EMBEDDING_MODELS, RERANKERS
from polyarchy_retrieval.qdrant import QdrantCorpusStore

log = get_logger("polyarchy.foreign.search")

# 文書種別ごとの注記（返り値の notes に置く＝ツールの説明文を変えずに足せる）
KIND_NOTES = {"法案": "提案の段階の文書（成立した法令の本文ではない）。"}
LIST_DOCS_MAX = 50   # 一覧で 1 つの主体から返す文書の数の上限（新しい順）
# 絞り込みの引数 → 断片の欄
FACETS = (("countries", "country"), ("intl_orgs", "intl_org"), ("orgs", "org"), ("langs", "lang"),
          ("doc_kinds", "doc_kind"), ("policy_tags", "policy_tags"))


@dataclass(frozen=True)
class ForeignFilter:
    countries: tuple[str, ...] = ()
    intl_orgs: tuple[str, ...] = ()
    orgs: tuple[str, ...] = ()
    date_from: int | None = None
    date_to: int | None = None
    langs: tuple[str, ...] = ()
    doc_kinds: tuple[str, ...] = ()
    policy_tags: tuple[str, ...] = ()
    layers: tuple[str, ...] = config.DEFAULT_LAYERS

    def _facets(self):
        """国と国際機関のほかの絞り込み（欄 → 値）。国と国際機関は「どちらかに当たる」で 1 つの条件にする（_where）。"""
        return [(key, getattr(self, arg)) for arg, key in FACETS
                if getattr(self, arg) and arg not in ("countries", "intl_orgs")]

    def qdrant(self) -> models.Filter:
        any_of = lambda key, vals: models.FieldCondition(key=key, match=models.MatchAny(any=list(vals)))  # noqa: E731
        must = [any_of("layer", self.layers)]
        # 国と国際機関を両方渡したら「その国か、その機関」（米国と EU を比べる問＝両方の文書を返す。両方を満たす文書は無い）
        where = [any_of(key, vals) for key, vals in (("country", self.countries), ("intl_org", self.intl_orgs)) if vals]
        if len(where) == 1:
            must.append(where[0])
        elif where:
            must.append(models.Filter(should=where))
        for key, vals in self._facets():
            must.append(any_of(key, vals))
        if self.date_from is not None or self.date_to is not None:
            must.append(models.FieldCondition(key="date_int", range=models.Range(gte=self.date_from, lte=self.date_to)))
        return models.Filter(must=must)

    def matches(self, m: dict) -> bool:
        if m.get("layer") not in self.layers:
            return False
        if (self.countries or self.intl_orgs) and m.get("country") not in self.countries \
                and m.get("intl_org") not in self.intl_orgs:
            return False
        for key, vals in self._facets():
            have = m.get(key)
            if not (set(have) & set(vals) if isinstance(have, list) else have in vals):
                return False
        di = m.get("date_int")
        if self.date_from is not None and not (isinstance(di, int) and di >= self.date_from):
            return False
        if self.date_to is not None and not (isinstance(di, int) and di <= self.date_to):
            return False
        return True


@dataclass
class Hit:
    score: float
    meta: dict
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        m = self.meta
        out = {
            "country": m["country"], "intl_org": m["intl_org"], "org": m["org"], "org_name": m["org_name"],
            "doc_id": m["doc_id"], "title": m["title"], "date": m["date"], "doc_kind": m["doc_kind"], "lang": m["lang"],
        }
        if m.get("page"):
            out["page"] = m["page"]
            out["source_url"] = f"{m['source_url']}#page={m['page']}"
        else:                                 # 頁の無い文書（HTML）＝場所の見出しと、段落の通し番号の範囲
            out["section"] = m.get("section", "")
            out["paragraphs"] = [m.get("para_start"), m.get("para_end")]
            out["source_url"] = m["source_url"]
        out.update(text=m["body"], policy_tags=m.get("policy_tags", []),
                   license={"grade": m["license"], "terms": m["license_terms"]},
                   score=round(self.score, 4), notes=self.notes)
        return out


def notes_for(m: dict) -> list[str]:
    return [KIND_NOTES[m["doc_kind"]]] if m.get("doc_kind") in KIND_NOTES else []


class ForeignSearch:
    def __init__(self, collection: str = config.COLLECTION, url: str = config.QDRANT_URL):
        self.collection = collection
        self.store = QdrantCorpusStore({collection: collection}, url=url)
        g = self.store.get_all(collection)
        self.text = dict(zip(g["ids"], g["documents"]))
        self.meta = dict(zip(g["ids"], g["metadatas"]))
        try:
            sparse = QdrantBM25(self.store, collection, config.VOCAB_DIR / f"{collection}_vocab.json.gz",
                                tokenizer=config.BM25_TOKENIZER)
        except FileNotFoundError as e:
            # 語彙サイドカーの無いコレクション（層ゲートの一時コレクション等）＝in-memory 版。本番で出たら索引の復元漏れ
            log.warning("BM25 語彙が無いため in-memory 版で代替（絞り込みの候補の取り方が本番と違う）: %s", e)
            sparse = BM25Index(g["ids"], g["documents"], [m.get("path", "") for m in g["metadatas"]],
                               tokenizer=config.BM25_TOKENIZER)
        self.searcher = HybridSearcher(self.store, collection, sparse, self.meta, config.HYBRID_KV,
                                       config.HYBRID_KB, widen=config.FILTER_WIDEN, exact=config.QDRANT_EXACT)
        self.embed = HF_EMBEDDING_MODELS[config.EMBEDDING]()
        self.rerank = RERANKERS[config.RERANKER]()
        self._coverage = self._build_coverage()
        log.info("海外政策文書DB 検索の初期化: %s %d 点・%d 主体", collection, len(self.meta), len(self._coverage))

    @property
    def count(self) -> int:
        return len(self.meta)

    def search(self, query: str, flt: ForeignFilter | None = None, top_k: int = config.TOP_K) -> list[Hit]:
        flt = flt or ForeignFilter()
        qemb = self.embed.get_query_embedding(query)
        ids = self.searcher.fused_ids(qemb, query, flt.qdrant(), flt.matches, needs_post=False)[: config.POOL_K]
        if not ids:
            return []
        scores = self.rerank(query, [self.text[i] for i in ids])
        ranked = sorted(zip(ids, scores), key=lambda x: x[1], reverse=True)
        out = []
        for cid, s in ranked:
            m = self.meta[cid]
            if m.get("layer") not in config.DEFAULT_LAYERS:  # 境界の二重の守り（公開固定）
                continue
            out.append(Hit(float(s), m, notes=notes_for(m)))
            if len(out) >= top_k:
                break
        return out

    # ── 収録の一覧（索引の中身から） ─────────────────────────────────────────
    def _build_coverage(self) -> dict:
        docs: dict[str, dict] = {}
        chunks: dict[str, int] = defaultdict(int)
        for m in self.meta.values():
            if m.get("layer") not in config.DEFAULT_LAYERS:
                continue
            chunks[m["doc_id"]] += 1
            docs.setdefault(m["doc_id"], m)
        orgs: dict[str, dict] = {}
        for did, m in docs.items():
            o = orgs.setdefault(m["org"], {
                "org": m["org"], "name": m["org_name"], "country": m["country"], "intl_org": m["intl_org"],
                "license": {"grade": m["license"], "terms": m["license_terms"]}, "docs": []})
            d = {"doc_id": did, "title": m["title"], "date": m["date"], "doc_kind": m["doc_kind"], "lang": m["lang"],
                 "policy_tags": m.get("policy_tags", []), "source_url": m["source_url"], "chunks": chunks[did]}
            d.update({"pages": m["doc_pages"]} if m.get("doc_pages") else {"paragraphs": m.get("doc_paragraphs", 0)})
            if m.get("doc_note"):
                d["note"] = m["doc_note"]
            o["docs"].append(d)
        for o in orgs.values():
            o["docs"].sort(key=lambda d: (d["date"], d["doc_id"]), reverse=True)
            dates = sorted(d["date"] for d in o["docs"] if d["date"])
            o.update(documents=len(o["docs"]), period=[dates[0], dates[-1]] if dates else [],
                     languages=sorted({d["lang"] for d in o["docs"]}),
                     doc_kinds=sorted({d["doc_kind"] for d in o["docs"]}))
        return dict(sorted(orgs.items(), key=lambda kv: (kv[1]["country"] or "~" + kv[1]["intl_org"], kv[0])))

    def coverage(self) -> dict:
        return self._coverage

    def vocabulary(self) -> dict:
        """絞り込みに使える値＝収録のあるものだけ（分野タグも、付いている文書があるものだけ）。"""
        c = self._coverage.values()
        docs = [d for o in c for d in o["docs"]]
        tags = {t for d in docs for t in d["policy_tags"]}
        return {
            "countries": sorted({o["country"] for o in c if o["country"]}),
            "intl_orgs": sorted({o["intl_org"] for o in c if o["intl_org"]}),
            "orgs": list(self._coverage),
            "langs": sorted({d["lang"] for d in docs}),
            "doc_kinds": sorted({d["doc_kind"] for d in docs}),
            "policy_tags": [t for t in POLICY_TAGS if t in tags],
        }

    def not_held(self, **given) -> dict:
        """絞り込みに渡された値のうち、収録に無いもの（引数名 → 値の列）。空＝全部ある。"""
        vocab = self.vocabulary()
        return {arg: bad for arg, vals in given.items() if (bad := [v for v in vals if v not in vocab[arg]])}

    def list_orgs(self, countries=(), intl_orgs=(), orgs=()) -> list[dict]:
        out = []
        for o in self._coverage.values():
            if ((countries or intl_orgs) and o["country"] not in countries and o["intl_org"] not in intl_orgs) \
                    or (orgs and o["org"] not in orgs):
                continue
            item = {k: v for k, v in o.items() if k != "docs"}
            item["docs"] = o["docs"][:LIST_DOCS_MAX]
            if len(o["docs"]) > LIST_DOCS_MAX:
                item["docs_omitted"] = len(o["docs"]) - LIST_DOCS_MAX
            out.append(item)
        return out

    def coverage_note(self) -> str:
        # コードも添える＝説明文に国・機関を列挙しない（足すたびにツールの定義が変わる）ので、絞り込みの値はここと vocabulary で知らせる。
        parts = [f"{o['name']}（{o['country'] or o['intl_org']}・{o['org']}・{o['documents']} 文書・"
                 f"{o['period'][0][:4]}〜{o['period'][-1][:4]}・{'/'.join(o['languages'])}）"
                 for o in self._coverage.values() if o["period"]]
        return ("該当なし。収録＝" + "・".join(parts) + "の公開の政策文書（発行した主体の正本・原語のまま）。"
                "上の主体以外の国・国際機関の文書は未収録＝ほかの国の文書や第三者の訳・写しで補っていない。"
                "日本の主体の文書は政策主張DB（search_policy_docs）、日本の審議会の資料と議事録は審議会議事録DB"
                "（search_deliberations）。成立した法令の本文と、議会の公聴会・議事録は収録しない。")
