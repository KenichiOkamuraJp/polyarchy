"""BM25 の語の分け方（語彙・クエリの両側で同じものを使う）。

- `tokenize_ja` … 日本語の分かち書き。fugashi（MeCab, ローカル/無料）＝リランカーと同じ日本語形態素。辞書は unidic-lite。**既定**。
- `tokenize_simple` … 空白と記号で分けて小文字にする。語を空白で区切る言語（英語・独語など）の文書むけ
  （2026-12-06・海外政策文書DB の M1。日本語の文書のコーパスには使わない＝日本語は 1 続きが 1 語になる）。

どちらを使うかは名前（`TOKENIZERS` のキー）で各コーパスが決め、取込（語彙）と検索（クエリ）で同じ名前を渡す。
"""
import re
import threading

# Tagger はスレッドごとに持つ（2026-10-14）。待受はツールを同時に別のスレッドで動かすことがある＝MeCab の解析器は
# 同時に呼ばれる前提ではない（docs/性能と同時実行_開発計画.md 段 3）。辞書の読み込みは 1 つ数十 ms。
# ★Tagger はスレッドが終わっても辞書の写し（mmap）を手放さない（2026-12-02・B52）＝使い捨てのスレッドで呼ぶと写しが溜まる。
#   待受はツールのスレッドを持ち続ける（mcp_http.offload_tools）＝写しの数は同時の数で止まる。短命のプロセス（評価・stdio）は放置。
_LOCAL = threading.local()


def _tagger():
    """fugashi Tagger を遅延生成（スレッドごとに 1 回だけロード）。"""
    t = getattr(_LOCAL, "tagger", None)
    if t is None:
        import fugashi
        t = _LOCAL.tagger = fugashi.Tagger()
    return t


def tokenize_ja(text: str) -> list[str]:
    """日本語を形態素の表層形に分割（空白のみのトークンは除外）。BM25 用。"""
    return [w.surface for w in _tagger()(text) if w.surface.strip()]


_WORD = re.compile(r"[^\W_]+")


def tokenize_simple(text: str) -> list[str]:
    """小文字にして、文字と数字の並びで分ける（空白・記号・下線は区切り）。BM25 用。

    語幹に戻す処理・不要語を捨てる処理はしない（言語ごとの辞書を持ち込まない）。辞書を読まない＝スレッドごとの状態を持たない。
    """
    return _WORD.findall(text.lower())


# 名前 → 語の分け方。語彙サイドカーに名前を残し、検索の側の名前と照合する（bm25.QdrantBM25）。
TOKENIZERS: dict[str, callable] = {
    "ja": tokenize_ja,
    "simple": tokenize_simple,
}


def get_tokenizer(name: str):
    """名前から語の分け方を引く（知らない名前は止める＝黙って別の分け方にしない）。"""
    if name not in TOKENIZERS:
        raise ValueError(f"知らない語の分け方です: {name!r}（使えるのは {sorted(TOKENIZERS)}）")
    return TOKENIZERS[name]
