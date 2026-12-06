"""
箱へ運ぶ束：海外政策文書DB のコレクションを Qdrant のスナップショットで書き出し、検索に要るファイル（BM25 の語彙）と
一緒に 1 つのフォルダにまとめる。復元はその逆。

    python -m foreign.ops.bundle export                      # data/bundle/<collection>/ に書き出す（前回の束と中身が同じなら何もしない）
    python -m foreign.ops.bundle export --force              # 中身が同じでも作り直す
    python -m foreign.ops.bundle restore --url http://127.0.0.1:6350 [--as 別名]   # 束から復元
    python -m foreign.ops.bundle restore --if-changed --url ...   # 束が前回の復元から変わったか、コレクションが欠けたときだけ（箱の bootstrap）

なぜスナップショットか：手元の索引は専用の Qdrant（qdrant-foreign）に入っている。政策主張DB の箱へのデータ同期は
Qdrant のストレージのフォルダごとの S3 ミラー（--delete）なので、そこに混ぜると配布のたびに消える。束は S3
`data/foreign/bundle/` に置き（upload_to_s3.sh）、箱では専用の Qdrant（qdrant-foreign.service・:6350・同じ版）に
bootstrap が束の変わったときだけ復元する（restore --if-changed）。

束に入れるのは索引と語彙だけ：収録の一覧（主体・文書・利用条件）は索引の payload から組み立てる＝目録や解析結果の
ファイルを箱へ運ばない（索引と別のファイルが食い違う余地を作らない）。

中身が同じなら書き出さない：スナップショットは中身が同じでもバイトが毎回変わる＝束の目印の sha256 が毎回変わり、
配布のたびに上りと箱の復元が走る。目印に索引の中身の指紋（content_sha256＝設定・全点の id・payload・ベクトル）を入れ、
指紋・語彙・Qdrant の版が前回の束と同じで、束のファイルが目印と合うときは束に手を触れない（ファイルの時刻も変えない）。
"""
import argparse
import hashlib
import json
import shutil
import sys
import urllib.request
from pathlib import Path

from qdrant_client import QdrantClient

from foreign.core import config
from foreign.core.paths import DATA_DIR

BUNDLE_DIR = DATA_DIR / "bundle"


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _plain(o):
    """pydantic のモデル・dict・list を JSON に書ける形へ（指紋のため）。"""
    if hasattr(o, "model_dump"):
        return _plain(o.model_dump(mode="json"))
    if isinstance(o, dict):
        return {str(k): _plain(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_plain(v) for v in o]
    if hasattr(o, "indices") and hasattr(o, "values"):  # 疎ベクトル
        return {"indices": list(o.indices), "values": list(o.values)}
    return o


def content_fingerprint(qc, collection: str) -> str:
    """索引の中身の指紋＝コレクションの設定（ベクトルの型・payload の索引の型）と、全点の id・payload・ベクトル。
    スナップショットのバイトと違い、中身が同じなら毎回同じ。"""
    info = qc.get_collection(collection)
    schema = {k: {f: x for f, x in _plain(v).items() if f != "points"} for k, v in (info.payload_schema or {}).items()}
    per: dict[str, str] = {}
    offset = None
    while True:
        pts, offset = qc.scroll(collection, limit=1000, offset=offset, with_payload=True, with_vectors=True)
        for p in pts:
            per[str(p.id)] = hashlib.sha256(json.dumps({"p": _plain(p.payload), "v": _plain(p.vector)}, sort_keys=True,
                                                       ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        if offset is None:
            break
    h = hashlib.sha256(json.dumps({"params": _plain(info.config.params), "schema": schema}, sort_keys=True).encode())
    for k in sorted(per):
        h.update(f"{k}:{per[k]}\n".encode())
    return h.hexdigest()


def _unchanged(out: Path, collection: str, content: str, version: str, sources: dict[str, Path]) -> bool:
    """前回の束が今の中身と同じで、束のファイルが目印と合う（欠け・壊れが無い）か。"""
    try:
        meta = json.loads((out / "bundle.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    files = meta.get("files") or {}
    if (meta.get("collection"), meta.get("content_sha256"), meta.get("qdrant_version")) != (collection, content, version):
        return False
    if set(files) != set(sources) | {"collection.snapshot"}:
        return False
    if any(_sha(src) != files[name]["sha256"] for name, src in sources.items()):
        return False
    return all((out / n).is_file() and _sha(out / n) == f["sha256"] for n, f in files.items())


def export(collection: str, url: str, force: bool = False) -> Path:
    out = BUNDLE_DIR / collection
    qc = QdrantClient(url=url, timeout=600)
    vocab = config.VOCAB_DIR / f"{collection}_vocab.json.gz"
    import gzip
    n_docs = json.load(gzip.open(vocab, "rt", encoding="utf-8"))["params"]["n_docs"]
    n_points = qc.count(collection, exact=True).count
    if n_docs != n_points:  # 語彙が索引と同じ時点のものでない＝運ぶと箱の検索の重みがずれる
        raise SystemExit(f"[bundle] 語彙の n_docs {n_docs} と索引の点 {n_points} が違う＝書き出さない（取り込みをやり直す）")
    content = content_fingerprint(qc, collection)
    version = json.load(urllib.request.urlopen(f"{url}/"))["version"]
    sources = {"vocab.json.gz": vocab}
    if not force and _unchanged(out, collection, content, version, sources):
        print(f"[bundle] 索引・語彙が前回の束と同じ（{collection} {n_points} 点）＝書き出さない"
              f"（束はそのまま＝上りも箱の復元も起きない・作り直すなら --force）")
        return out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    snap = qc.create_snapshot(collection, wait=True)
    dest = out / "collection.snapshot"
    urllib.request.urlretrieve(f"{url}/collections/{collection}/snapshots/{snap.name}", dest)
    qc.delete_snapshot(collection, snap.name, wait=True)  # Qdrant 側の作業用の写しは消す
    for name, src in sources.items():
        shutil.copy2(src, out / name)
    meta = {"collection": collection, "points": qc.count(collection, exact=True).count,
            "qdrant_version": version, "content_sha256": content,
            "files": {p.name: {"bytes": p.stat().st_size, "sha256": _sha(p)} for p in sorted(out.iterdir())}}
    (out / "bundle.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[bundle] 書き出し {collection}: {meta['points']} 点 → {out}"
          f"（{sum(f['bytes'] for f in meta['files'].values()) / 1e6:.1f} MB）")
    return out


def _restored_mark(bundle: Path) -> Path:
    return bundle.parent / f".restored_{bundle.name}"


def restore(bundle: Path, url: str, as_name: str | None, if_changed: bool = False) -> int:
    meta = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    sig = _sha(bundle / "bundle.json")
    if if_changed and as_name is None:
        mark = _restored_mark(bundle)
        try:
            n = QdrantClient(url=url).count(meta["collection"], exact=True).count
        except Exception:
            n = -1
        if mark.exists() and mark.read_text().strip() == sig and n == meta["points"]:
            print(f"[bundle] 束は前回の復元から変わっていない（{meta['collection']} {n} 点）＝何もしない")
            return 0
    for name, f in meta["files"].items():
        if _sha(bundle / name) != f["sha256"]:
            print(f"[bundle] sha256 が合わない: {name}", file=sys.stderr)
            return 1
    target = as_name or meta["collection"]
    ver = json.load(urllib.request.urlopen(f"{url}/"))["version"]
    if ver != meta["qdrant_version"]:
        print(f"[bundle] Qdrant の版が違う（束 {meta['qdrant_version']}・復元先 {ver}）＝中止", file=sys.stderr)
        return 1
    import requests
    with (bundle / "collection.snapshot").open("rb") as f:
        r = requests.post(f"{url}/collections/{target}/snapshots/upload?priority=snapshot&wait=true",
                          files={"snapshot": ("collection.snapshot", f)}, timeout=1800)
    r.raise_for_status()
    n = QdrantClient(url=url).count(target, exact=True).count
    vocab = config.VOCAB_DIR / f"{target}_vocab.json.gz"
    vocab.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(bundle / "vocab.json.gz", vocab)
    print(f"[bundle] 復元 {target}: {n} 点（束 {meta['points']} 点）")
    if n == meta["points"] and as_name is None:
        _restored_mark(bundle).write_text(sig)
    return 0 if n == meta["points"] else 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["export", "restore"])
    ap.add_argument("--collection", default=config.COLLECTION)
    ap.add_argument("--url", default=config.QDRANT_URL)
    ap.add_argument("--bundle", default=None, help="restore の束のフォルダ（省略＝data/bundle/<collection>）")
    ap.add_argument("--as", dest="as_name", default=None, help="restore で別名のコレクションに復元（試験用）")
    ap.add_argument("--if-changed", action="store_true", help="restore を束が変わったか欠けたときだけ行う")
    ap.add_argument("--force", action="store_true", help="export で、中身が前回の束と同じでも作り直す")
    a = ap.parse_args()
    if a.cmd == "export":
        export(a.collection, a.url, a.force)
        return 0
    return restore(Path(a.bundle) if a.bundle else BUNDLE_DIR / a.collection, a.url, a.as_name, a.if_changed)


if __name__ == "__main__":
    sys.exit(main())
