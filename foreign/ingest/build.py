"""
断片化：原本（data/raw）→ 検索の単位（data/cache/units.jsonl）と文書ごとの結果（documents.jsonl）。

    python -m foreign.ingest.build        # 先に python -m foreign.ingest.collect

切り方は 1 通り（2026-12-06 の手元の実測と同じ＝開発計画 §10.3）：
- 文字の掃除＝制御文字・ゼロ幅空白・私用領域の飾り字を捨てる／NBSP→空白／U+2011→ハイフン／空白の連なりを 1 つに。
- 行末のハイフンの結合＝「語-␤小文字」はつなぐ（独語 festge-␤legt → festgelegt）。続きが大文字ならハイフンを残す。
  語は変えない（訳さない・要約しない・綴りを直さない）＝改行で切れた語を元に戻すだけ。
- PDF＝頁をまたがない。頁の中のブロックを MAX_CHARS まで詰める。長いブロックは文の切れ目で割る。
- HTML（EUR-Lex）＝段落を順に MAX_CHARS まで詰める（段落の通し番号の範囲と、場所の見出しを持つ）。
頁の柱（頁頭の文書番号など）は外さない（外す規則を文書ごとに作らない）。

断片の id は uuid5（文書の id・頁か段落の範囲・その中の順番）＝取り込み直しても同じ id。
帰属（国・機関・文書名・発行日・言語・利用条件）は目録（sources.py）の値をそのまま刻む＝本文から推し量らない。
"""
import argparse
import json
import re
import sys
import uuid

from foreign.core import config
from foreign.core.paths import CACHE_DIR, DOCUMENTS as DOCUMENTS_OUT, MANIFEST, RAW_DIR, UNITS
from foreign.ingest.extract import eurlex_paragraphs, pdf_pages
from foreign.ingest.sources import BY_ISSUER, DOCUMENTS, Document, check
from polyarchy_common.taxonomy import TAGS

NS = uuid.UUID("6f0d3c1e-5d5b-4a59-9a55-0f6b7c1d2e57")
_DROP = re.compile("[\x00-\x08\x0b-\x1f​﻿-]")
_HYPHEN_JOIN = re.compile(r"([A-Za-zÀ-ÿ])-[ \t]*\n[ \t]*([a-zß-ÿ])")
# 言語の確かめ（目録の言語と本文が食い違っていないか）＝ごく頻出の語の数を比べるだけ（言語を推定して刻むのではない）
_STOP = {"en": {"the", "and", "of", "to", "in", "for", "shall", "that"},
         "de": {"der", "die", "und", "das", "für", "von", "mit", "den", "werden"}}


def clean(text: str) -> str:
    t = _DROP.sub("", text).replace(" ", " ").replace("‑", "-")
    t = _HYPHEN_JOIN.sub(r"\1\2", t)
    return re.sub(r"\s+", " ", t).strip()


def split_long(text: str, limit: int) -> list[str]:
    if len(text) <= limit:
        return [text]
    parts, cur = [], ""
    for sent in re.split(r"(?<=[.!?;:])\s+", text):
        while len(sent) > limit:            # 切れ目の無い長い行は字数で割る
            parts.append(sent[:limit])
            sent = sent[limit:]
        if cur and len(cur) + 1 + len(sent) > limit:
            parts.append(cur)
            cur = sent
        else:
            cur = f"{cur} {sent}".strip()
    if cur:
        parts.append(cur)
    return parts


def pack(units: list[tuple[int, str]], limit: int):
    """(番号, 文字) の列を limit まで詰める。返すのは (最初の番号, 最後の番号, 文字)。"""
    cur, lo, hi = "", None, None
    for no, text in units:
        for piece in split_long(text, limit):
            if cur and len(cur) + 1 + len(piece) > limit:
                yield lo, hi, cur
                cur, lo = "", None
            cur = f"{cur} {piece}".strip()
            lo = no if lo is None else lo
            hi = no
    if cur:
        yield lo, hi, cur


def base_of(doc: Document) -> dict:
    """文書の帰属（目録の値）＝全断片に同じものを刻む。"""
    iss = BY_ISSUER[doc.issuer]
    return {
        "corpus": config.CORPUS, "layer": "公開", "doc_id": doc.doc_id,
        "country": iss.country, "intl_org": iss.intl_org, "org": iss.code, "org_name": iss.name,
        "title": doc.title, "date": doc.date, "date_int": int(doc.date.replace("-", "")),
        "doc_kind": doc.doc_kind, "lang": doc.lang, "source_url": doc.source_url,
        "path": f"{doc.doc_id}/{doc.file}", "policy_tags": [TAGS[t] for t in doc.tags],
        "license": iss.license, "license_terms": iss.license_terms,
    }


def units_of(doc: Document) -> tuple[list[dict], dict]:
    path = RAW_DIR / doc.doc_id / doc.file
    base = base_of(doc)
    out, stat = [], {"pages": 0, "paragraphs": 0, "chars": 0}

    def emit(where: str, seq: int, text: str, **loc):
        if len(text) < config.MIN_CHARS:
            return
        out.append({"id": str(uuid.uuid5(NS, f"{doc.doc_id}|{where}|{seq}")), **base, **loc,
                    "text": text, "chars": len(text)})

    if doc.fmt == "pdf":
        for page, blocks in pdf_pages(path):
            stat["pages"] += 1
            cleaned = [(i, t) for i, t in ((i, clean(b)) for i, b in enumerate(blocks)) if t]
            stat["chars"] += sum(len(t) for _, t in cleaned)
            for seq, (_, _, text) in enumerate(pack(cleaned, config.MAX_CHARS)):
                emit(f"p{page}", seq, text, page=page)
    else:
        paras, section = [], {}
        for no, text, sec in eurlex_paragraphs(path):
            stat["paragraphs"] += 1
            t = clean(text)
            if t:
                paras.append((no, t))
                section[no] = sec
                stat["chars"] += len(t)
        for seq, (lo, hi, text) in enumerate(pack(paras, config.MAX_CHARS)):
            secs = list(dict.fromkeys(section[n] for n in range(lo, hi + 1) if n in section))
            emit("para", seq, text, para_start=lo, para_end=hi,
                 section=secs[0] if len(secs) == 1 else f"{secs[0]} – {secs[-1]}")
    for u in out:                        # 一覧（収録している文書）が索引だけから作れるように、文書の大きさと経緯も刻む
        u.update(doc_pages=stat["pages"], doc_paragraphs=stat["paragraphs"], doc_note=doc.note)
    words = re.findall(r"[^\W\d_]+", " ".join(u["text"] for u in out).lower())
    share = {lang: sum(w in stop for w in words) / max(1, len(words)) for lang, stop in _STOP.items()}
    stat.update(chunks=len(out), avg_chars=sum(u["chars"] for u in out) // max(1, len(out)),
                max_chars=max((u["chars"] for u in out), default=0),
                stopword_share={k: round(v, 3) for k, v in share.items()},
                replacement_chars=sum(u["text"].count("�") for u in out))
    return out, stat


def main() -> int:
    argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter).parse_args()
    if errs := check():
        print("[build] 目録の違反:", *errs, sep="\n  ", file=sys.stderr)
        return 1
    have = {r["doc_id"] for r in map(json.loads, MANIFEST.open(encoding="utf-8"))} if MANIFEST.exists() else set()
    lacking = [d.doc_id for d in DOCUMENTS if d.doc_id not in have]
    if lacking:
        print(f"[build] 原本が無い文書: {lacking}（先に python -m foreign.ingest.collect）", file=sys.stderr)
        return 1
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    bad, total = [], 0
    with UNITS.open("w", encoding="utf-8") as fu, DOCUMENTS_OUT.open("w", encoding="utf-8") as fd:
        print(f"{'文書':16}{'形':>5}{'頁/段落':>8}{'字':>9}{'断片':>6}{'平均':>6}{'最大':>6}  言語（頻出語の割合）")
        for doc in DOCUMENTS:
            units, stat = units_of(doc)
            for u in units:
                fu.write(json.dumps(u, ensure_ascii=False) + "\n")
            fd.write(json.dumps({**base_of(doc), "note": doc.note, "format": doc.fmt, **stat}, ensure_ascii=False) + "\n")
            total += len(units)
            share = stat["stopword_share"]
            top = max(share, key=share.get)
            if doc.lang in share and top != doc.lang:
                bad.append(f"{doc.doc_id}: 目録の言語 {doc.lang} と本文（{top} の語が多い）が食い違う")
            if not units:
                bad.append(f"{doc.doc_id}: 断片が 0（文字が取れていない）")
            if stat["replacement_chars"]:
                bad.append(f"{doc.doc_id}: 化けた文字（U+FFFD）が {stat['replacement_chars']} 個")
            print(f"{doc.doc_id:16}{doc.fmt[:4]:>5}{stat['pages'] or stat['paragraphs']:>8}{stat['chars']:>9,}"
                  f"{stat['chunks']:>6}{stat['avg_chars']:>6}{stat['max_chars']:>6}  {doc.lang} {share}")
    print(f"[build] {len(DOCUMENTS)} 文書・{total} 断片 → {UNITS}")
    for b in bad:
        print("  ✗", b, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
