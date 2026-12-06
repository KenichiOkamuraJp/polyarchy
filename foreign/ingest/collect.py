"""
収集：目録（sources.DOCUMENTS）の原本を data/raw/<文書の id>/ に置き、原本の目録（manifest.jsonl）を書く。

    python -m foreign.ingest.collect                    # 手元に無い原本だけ取りに行く（あるものは取り直さない）
    python -m foreign.ingest.collect --offline          # 通信しない（手元の原本から目録だけ作り直す）
    python -m foreign.ingest.collect --from <フォルダ>  # 別の置き場（<フォルダ>/<文書の id>/<ファイル名>）から写す（通信しない）
    python -m foreign.ingest.collect --only us_eo14369  # 1 文書だけ

取得の作法（ほかのサービスと同じ）：curl の名乗りのまま・同じホストへは REQUEST_INTERVAL 秒以上あける・
200 以外／WAF のチャレンジ（HTTP 202・x-amzn-waf-action）／中身が期待の形でない（PDF でない・本文の無い HTML）ときは
**取らずに止め、そのホストへはこの実行の間は送らない**（ブラウザを装わない・チャレンジを解かない・ログインしない）。
取れなかった文書は最後に一覧にする＝運営者がブラウザで保存して --from で入れるかを決める。
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

from foreign.core.paths import MANIFEST, RAW_DIR
from foreign.ingest.sources import DOCUMENTS, REQUEST_INTERVAL, Document, check

JST = timezone(timedelta(hours=9))
_last: dict[str, float] = {}     # ホスト → 前の要求の時刻
_blocked: dict[str, str] = {}    # 取れなかったホスト → 理由（この実行の間は送らない）


def looks_right(doc: Document, body: bytes) -> bool:
    """中身が期待の形か（ボット判定のページ・エラーページを原本として保存しないため）。"""
    if doc.fmt == "pdf":
        return body[:5] == b"%PDF-"
    return len(re.findall(rb"<p[ >]", body)) > 50   # 本文の段落がある HTML


def fetch(url: str) -> tuple[bytes | None, str]:
    """取得（curl）。(本文, 取れなかった理由)。"""
    host = urlparse(url).hostname or ""
    if host in _blocked:
        return None, _blocked[host]
    wait = REQUEST_INTERVAL - (time.time() - _last.get(host, 0.0))
    if wait > 0:
        time.sleep(wait)
    r = subprocess.run(["curl", "-s", "-L", "--max-time", "120", "-D", "-", "-w", "\n%{http_code}", url],
                       capture_output=True)
    _last[host] = time.time()
    out, _, code = r.stdout.rpartition(b"\n")
    head = b""
    while out.startswith(b"HTTP/"):          # -L でたどると応答のヘッダが続けて並ぶ＝最後の応答のヘッダまで外す
        h, sep, rest = out.partition(b"\r\n\r\n")
        if not sep:
            break
        head, out = h, rest
    code = code.decode(errors="replace").strip()
    if code == "202" or re.search(rb"(?im)^x-amzn-waf-action:", head):
        _blocked[host] = f"WAF のチャレンジ（HTTP {code}）＝解かない"
    elif code != "200":
        _blocked[host] = f"HTTP {code}"
    return (out, "") if host not in _blocked else (None, _blocked[host])


def record(doc: Document, path: Path, origin: str) -> dict:
    body = path.read_bytes()
    return {"doc_id": doc.doc_id, "file": doc.file, "source_url": doc.source_url, "bytes": len(body),
            "sha256": hashlib.sha256(body).hexdigest(),
            "retrieved_at": datetime.fromtimestamp(path.stat().st_mtime, JST).isoformat(timespec="seconds"),
            "origin": origin}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="通信しない")
    ap.add_argument("--from", dest="src", default=None, help="別の置き場から原本を写す（通信しない）")
    ap.add_argument("--only", action="append", default=None, help="この文書だけ（繰り返し可）")
    ap.add_argument("--raw-dir", default=str(RAW_DIR), help="原本の置き場（既定＝foreign/data/raw）")
    args = ap.parse_args()
    if errs := check():
        print("[collect] 目録の違反:", *errs, sep="\n  ", file=sys.stderr)
        return 1
    raw = Path(args.raw_dir)
    manifest = raw / MANIFEST.name
    old = {}
    if manifest.exists():
        old = {r["doc_id"]: r for r in map(json.loads, manifest.open(encoding="utf-8"))}
    rows, missing = [], []
    for doc in DOCUMENTS:
        if args.only and doc.doc_id not in args.only:
            if doc.doc_id in old:
                rows.append(old[doc.doc_id])
            continue
        path = raw / doc.doc_id / doc.file
        origin = old.get(doc.doc_id, {}).get("origin", "手元")
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            if args.src:
                src = Path(args.src) / doc.doc_id / doc.file
                if not src.exists() or not looks_right(doc, src.read_bytes()):
                    missing.append((doc, f"{src} が無いか、期待の形でない"))
                    continue
                shutil.copy2(src, path)      # 取得した時刻（更新時刻）を保つ
                origin = "写し（--from）"
            elif args.offline:
                missing.append((doc, "通信なし（--offline）"))
                continue
            else:
                body, why = fetch(doc.source_url)
                if body is not None and not looks_right(doc, body):
                    host = urlparse(doc.source_url).hostname or ""
                    _blocked[host] = why = "中身が期待の形でない（ボット判定・エラーのページの疑い）＝保存しない"
                    body = None
                if body is None:
                    missing.append((doc, why))
                    continue
                path.write_bytes(body)
                origin = "取得"
                print(f"[collect] 取得 {doc.doc_id}: {len(body):,} バイト")
        elif not looks_right(doc, path.read_bytes()):
            missing.append((doc, f"手元の {path} が期待の形でない"))
            continue
        rows.append(record(doc, path, origin))
    raw.mkdir(parents=True, exist_ok=True)
    with manifest.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"[collect] 原本 {len(rows)}/{len(DOCUMENTS)} 本・{sum(r['bytes'] for r in rows):,} バイト → {manifest}")
    for doc, why in missing:
        print(f"[collect] ★ 無い {doc.doc_id}: {why}（{doc.source_url}）", file=sys.stderr)
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
