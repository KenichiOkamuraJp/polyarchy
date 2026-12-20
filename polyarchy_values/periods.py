"""
期間表記——厳密一致のための解釈（どのコーパスでも同じ部分）。

表記（利用者入力・値ストア共通）：
    暦年 "2024" / 年度 "FY2024" / 暦年四半期 "2024Q1" / 年度四半期 "FY2024Q1"（4-6月）/
    半期 "FY2024H1" / 月 "2024-03" / 日 "2024-03-31" / 時点(末残) "2024-03-31E"
freq コード： a fy q fq h m d irr
原則：近似しない。表記が系列の freq と合わなければ「合わない」と言うだけ（値は返さない）。

取得元の時間コード（和暦・各機関のコード）から正規表記への変換は取得元に固有＝各コーパスが持つ
（統計参照DB は `stats.core.periods`）。
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Optional

FREQS = ("a", "fy", "q", "fq", "h", "m", "d", "irr")
FREQ_LABEL = {"a": "暦年", "fy": "年度", "q": "四半期（暦年）", "fq": "四半期（年度）", "h": "半期（年度）",
              "m": "月次", "d": "日次", "irr": "不定期（調査年）"}
FREQ_EXAMPLE = {"a": "2024", "fy": "FY2024", "q": "2024Q1", "fq": "FY2024Q1", "h": "FY2024H1",
                "m": "2024-03", "d": "2024-03-31", "irr": "2021"}

_PATTERNS = [
    ("fq", re.compile(r"^FY(\d{4})Q([1-4])$")),
    ("h", re.compile(r"^FY(\d{4})H([12])$")),
    ("fy", re.compile(r"^FY(\d{4})$")),
    ("q", re.compile(r"^(\d{4})Q([1-4])$")),
    ("d", re.compile(r"^(\d{4})-(\d{2})-(\d{2})E?$")),
    ("m", re.compile(r"^(\d{4})-(\d{2})$")),
    ("a", re.compile(r"^(\d{4})$")),
]


@dataclass(frozen=True)
class Period:
    text: str      # 正規表記
    freq: str      # a fy q fq h m d
    year: int
    sub: int = 0   # 四半期/半期/月/日の番号（a fy は 0）

    def sort_key(self) -> tuple:
        return (self.year, self.sub)


def parse(text: str) -> Optional[Period]:
    """表記を厳密に解釈。合わなければ None（推測しない）。"""
    t = (text or "").strip()
    for freq, pat in _PATTERNS:
        m = pat.match(t)
        if not m:
            continue
        g = m.groups()
        if freq in ("a", "fy"):
            return Period(t, freq, int(g[0]))
        if freq in ("q", "fq", "h"):
            return Period(t, freq, int(g[0]), int(g[1]))
        if freq == "m":
            mm = int(g[1])
            if not 1 <= mm <= 12:
                return None
            return Period(t, freq, int(g[0]), mm)
        if freq == "d":
            return Period(t, freq, int(g[0]), int(g[1]) * 100 + int(g[2]))
    return None


def periods_overlap(span: str, lo: Period, hi: Period) -> bool:
    """宣言した期の範囲（"開始..終了"・両端を含む）が lo〜hi と重なるか。宣言の表記が読めなければ例外（黙って外さない）。"""
    a, _, b = span.partition("..")
    start, end = parse(a), parse(b)
    if start is None or end is None:
        raise ValueError(f"期の範囲の表記が読めない: {span!r}")
    return start.sort_key() <= hi.sort_key() and lo.sort_key() <= end.sort_key()


def matches_freq(period_text: str, freq: str) -> bool:
    """利用者の period 表記が系列の freq と一致するか（irr は暦年表記を受ける）。"""
    p = parse(period_text)
    if p is None:
        return False
    if freq == "irr":
        return p.freq == "a"
    return p.freq == freq


def shift(period_text: str, n: int) -> Optional[str]:
    """同じ freq で n 期先の表記（評価セットの @last+N 用＝値の補間には使わない）。表記外は None。"""
    p = parse(period_text)
    if p is None:
        return None
    if p.freq in ("a", "fy"):
        return f"{'FY' if p.freq == 'fy' else ''}{p.year + n}"
    if p.freq in ("q", "fq", "h", "m"):
        per = {"q": 4, "fq": 4, "h": 2, "m": 12}[p.freq]
        y, s = divmod(p.year * per + (p.sub - 1) + n, per)
        return {"q": f"{y}Q{s + 1}", "fq": f"FY{y}Q{s + 1}", "h": f"FY{y}H{s + 1}", "m": f"{y}-{s + 1:02d}"}[p.freq]
    d = dt.date(p.year, p.sub // 100, p.sub % 100) + dt.timedelta(days=n)
    return d.isoformat() + ("E" if p.text.endswith("E") else "")


def hint_for(freq: str) -> str:
    return f"この系列の期間表記は {FREQ_LABEL.get(freq, freq)}＝例 \"{FREQ_EXAMPLE.get(freq, '')}\""
