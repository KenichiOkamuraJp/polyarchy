"""
取込の前後の見張り＝値がまとまって消えた・0 に置き換わった更新を、黙って採らない（B60・2026-12-20）。

値のファイルは git の外＝定型更新の最後に人が見る `git diff` に値の変化は出ず、評価問は決まった数か所しか見ない。取得元の新しい版で
ある国の値が全年 0 になり、別の系列がまとまって消えたとき、どのゲートも通った。そこで定型更新（各サービスの `ops/refresh`）の取込を
`guarded_ingest` で包む：

1. 取込の前に、対象の系列の値のファイルを控える（`<backup_root>/<日時>/before/`）
2. 取込を流す（中身は呼び出し側）
3. 前後を系列 × 国で比べる：
   - `lost`   … 前にあった (期, 国) の値が 1 つでも消えた            → **止める**
   - `zeroed` … 0 でない値があった国の値が、全部 0 になった（3 期以上） → **止める**
   - `moved`  … 2 倍を超えて・半分未満に動いた（符号の反転を含む）      → 知らせるだけ（増減率・寄与度では正しく起きる）
4. 止める＝その dataset を**取込前の値に戻す**（新しい値は `<日時>/after/` に残す＝調べるため）。戻さずに失敗だけ返すと、
   もう一度流したときに差が消えて素通りする。原典を確かめて採るときは、dataset を名指しして（`accept_loss`）流し直す
5. `restore_partial=True` なら、一部の系列だけ取れた dataset も戻す（同じ dataset の中で版を混ぜない）。取込が例外で止まったときも同じ

値の換算・補間・良し悪しの判断はしない。どの取得元を対象にするか・終了コードは呼び出し側が決める。
"""
from __future__ import annotations

import datetime as dt
import json
import shutil
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional

Group = tuple[str, str]                  # (機関, dataset)
Rows = dict[str, dict[str, str]]         # 国 → {期: 値}
MIN_ZEROED_PERIODS = 3
MANIFEST = "manifest.json"
BLOCKING = ("lost", "zeroed")
LABEL = {"lost": "前にあった値が消えた", "zeroed": "0 でない値があった国の値が、全部 0 になった", "moved": "2 倍超・半分未満に動いた（知らせるだけ）"}


@dataclass(frozen=True)
class Finding:
    kind: str            # lost / zeroed / moved
    series_id: str
    region: str
    count: int           # 当たった期の数
    example: str         # 最後の期の「期 前 → 後」


def read_rows(path: Path) -> Rows:
    """値のファイル → 国ごとの {期: 値}。ファイルが無ければ空。"""
    rows: Rows = {}
    if path.exists():
        with path.open(encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    d = json.loads(line)
                    rows.setdefault(d.get("region", ""), {})[d["period"]] = str(d["value"])
    return rows


def _num(v: str) -> Optional[float]:
    try:
        return float(v.replace(",", ""))
    except ValueError:
        return None


def compare(series_id: str, old: Rows, new: Rows) -> list[Finding]:
    """1 系列の前後を国ごとに比べる。"""
    out = []
    for region, before in sorted(old.items()):
        after = new.get(region, {})
        both = sorted(before.keys() & after.keys())
        lost = sorted(before.keys() - after.keys())
        moved = []
        for p in both:
            a, b = _num(before[p]), _num(after[p])
            if a and b and not 0.5 <= b / a <= 2:
                moved.append(p)
        zeroed = (len(after) >= MIN_ZEROED_PERIODS and all(_num(v) == 0 for v in after.values())
                  and any(_num(v) for v in before.values()))
        for kind, periods in (("lost", lost), ("zeroed", both if zeroed else []), ("moved", moved)):
            if periods:
                p = periods[-1]
                out.append(Finding(kind, series_id, region, len(periods), f"{p}: {before[p]} → {after.get(p, '無し')}"))
    return out


class Snapshot:
    """取込前の値の控え（`<root>/<日時>/`＝`before/`・`after/`・`tied/`・`manifest.json`）。"""

    def __init__(self, directory: Path, values_dir: Path, groups: Mapping[Group, Iterable[str]], tied: Mapping[Group, Mapping[str, str]]):
        self.dir = directory
        self.values_dir = values_dir
        self.groups = {g: list(sids) for g, sids in groups.items()}
        self.tied = {g: dict(files) for g, files in tied.items()}     # 値と組で戻すファイル：控えの名前 → 元の場所
        self._mtime = {sid: self._stamp(sid) for sids in self.groups.values() for sid in sids}

    def _file(self, sid: str) -> Path:
        return self.values_dir / f"{sid}.jsonl"

    def _stamp(self, sid: str) -> Optional[int]:
        p = self._file(sid)
        return p.stat().st_mtime_ns if p.exists() else None

    @classmethod
    def take(cls, root: Path, values_dir: Path, groups: Mapping[Group, Iterable[str]],
             tied: Optional[Mapping[Group, Mapping[Path, bytes]]] = None) -> "Snapshot":
        """対象の系列の値を控える。tied＝dataset と組で戻すファイルの、取込前の中身（例＝四半期速報の公表回）。"""
        base = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        d = root / base
        (d / "before").mkdir(parents=True)
        names: dict[Group, dict[str, str]] = {}
        for g, files in (tied or {}).items():
            for path, body in files.items():
                (d / "tied").mkdir(exist_ok=True)
                (d / "tied" / Path(path).name).write_bytes(body)
                names.setdefault(g, {})[Path(path).name] = str(path)
        snap = cls(d, values_dir, groups, names)
        for sids in snap.groups.values():
            for sid in sids:
                if snap._file(sid).exists():
                    shutil.copy2(snap._file(sid), d / "before" / f"{sid}.jsonl")
        (d / MANIFEST).write_text(json.dumps(
            {"values_dir": str(values_dir.resolve()), "groups": [[*g, sids] for g, sids in snap.groups.items()],
             "tied": [[*g, files] for g, files in names.items()]}, ensure_ascii=False, indent=1), encoding="utf-8")
        return snap

    @classmethod
    def open(cls, directory: Path, values_dir: Path) -> "Snapshot":
        """前に取った控えを開く（手で戻すとき）。控えでない・別の置き場の控えは ValueError。"""
        m = directory / MANIFEST
        if not m.exists():
            raise ValueError(f"控えではない（{MANIFEST} が無い）: {directory}")
        d = json.loads(m.read_text(encoding="utf-8"))
        if d["values_dir"] != str(values_dir.resolve()):
            raise ValueError(f"別の置き場の控え: {d['values_dir']}（いまの置き場 {values_dir.resolve()}）")
        return cls(directory, values_dir, {(o, ds): sids for o, ds, sids in d["groups"]}, {(o, ds): f for o, ds, f in d["tied"]})

    def written(self, group: Group) -> list[str]:
        """控えた後に書き換わった系列（更新時刻で見る）。"""
        return [sid for sid in self.groups[group] if self._stamp(sid) != self._mtime[sid]]

    def compare(self, group: Group) -> list[Finding]:
        return [f for sid in self.written(group)
                for f in compare(sid, read_rows(self.dir / "before" / f"{sid}.jsonl"), read_rows(self._file(sid)))]

    def restore(self, groups: Optional[Iterable[Group]] = None) -> int:
        """控えに戻す（既定は全部）。いまの値は `after/` に残す。控えたときに無かった系列はファイルを外す。返り値＝戻した系列の数。"""
        n = 0
        for g in list(self.groups) if groups is None else list(groups):
            for sid in self.groups[g]:
                cur, old = self._file(sid), self.dir / "before" / f"{sid}.jsonl"
                if cur.exists():
                    (self.dir / "after").mkdir(exist_ok=True)
                    shutil.copy2(cur, self.dir / "after" / cur.name)
                if old.exists():
                    shutil.copy2(old, cur)
                elif cur.exists():
                    cur.unlink()
                n += 1
            for name, path in self.tied.get(g, {}).items():
                shutil.copy2(self.dir / "tied" / name, path)
        return n


@dataclass
class Result:
    ok: bool                                     # 取込が全部成功し、戻した dataset が無い
    snapshot: Snapshot
    blocked: set[Group] = field(default_factory=set)      # 消失・全部 0 で取込前に戻した
    partial: set[Group] = field(default_factory=set)      # 一部の系列しか取れず取込前に戻した
    findings: list[Finding] = field(default_factory=list)


def _report(group: Group, findings: list[Finding], say: Callable[[str], None], limit: int = 12) -> None:
    for kind in LABEL:
        hits = [f for f in findings if f.kind == kind]
        if not hits:
            continue
        say(f"  {group[0]}:{group[1]}  {LABEL[kind]}：系列 × 国 {len(hits)}（値 {sum(f.count for f in hits)}）")
        by_region = Counter(f.region for f in hits)
        for region, n in by_region.most_common(limit):
            f = next(x for x in hits if x.region == region)
            say(f"    {region or '（地域なし）'}：{n} 系列（例 {f.series_id} {f.example}）")
        if len(by_region) > limit:
            say(f"    ほか {len(by_region) - limit} 地域")


def guarded_ingest(*, groups: Mapping[Group, Iterable[str]], values_dir: Path, backup_root: Path, run: Callable[[], bool],
                   accept_loss: Iterable[str] = (), restore_partial: bool = False,
                   tied: Optional[Mapping[Group, Mapping[Path, bytes]]] = None, say: Callable[[str], None] = print) -> Result:
    """取込 run（全成功で True）を見張りつきで流す。accept_loss＝消失・全部 0 を認める dataset のコード名（完全一致）。"""
    snap = Snapshot.take(backup_root, values_dir, groups, tied)
    accepted = set(accept_loss)

    def half_done() -> set[Group]:
        return {g for g, sids in snap.groups.items() if 0 < len(snap.written(g)) < len(sids)} if restore_partial else set()
    try:
        ran = bool(run())
    except BaseException:
        snap.restore(half_done())
        raise
    res = Result(ok=ran, snapshot=snap, partial=half_done())
    for g in sorted(res.partial):
        missing = sorted(set(snap.groups[g]) - set(snap.written(g)))
        say(f"── 一部の系列しか取れなかった＝取込前の値に戻した（版を混ぜない）: {g[0]}:{g[1]}"
            f"（取れなかった {len(missing)}／{len(snap.groups[g])}・例 {missing[0]}）")
    snap.restore(res.partial)
    for g in sorted(set(snap.groups) - res.partial):
        found = snap.compare(g)
        if not found:
            continue
        res.findings += found
        say("── 取込の前後で大きく変わった値")
        _report(g, found, say)
        if any(f.kind in BLOCKING for f in found):
            if g[1] in accepted:
                say(f"  → 認めた（--accept-loss {g[1]}）＝新しい値のまま")
            else:
                res.blocked.add(g)
                say(f"  ✗ {g[0]}:{g[1]} を取込前の値に戻した。新しい値は {snap.dir / 'after'}")
                say(f"    原典を確かめて採るなら、--dataset {g[1]} --accept-loss {g[1]} で流し直す")
    snap.restore(res.blocked)
    if res.blocked or res.partial:
        res.ok = False
    say(f"取込前の値の控え: {snap.dir}（戻すなら --restore <この場所>）")
    return res
