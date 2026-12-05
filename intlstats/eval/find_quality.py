"""
発見層の品質評価＝「この語で引いたら目的の系列に到達できるか」。評価セット＝`intlstats/data/eval/find_quality.jsonl`。

**到達**＝limit 内の series 行に居る、**または**返ってきたファミリーカードから series_id を機械的に組める。
新しい問は status=todo で足し（落ちてよい）、到達したら pass に上げる。**status=pass の問が落ちたら FAIL**。
expect=zero の問＝本当に無い語（照合の弱め過ぎ・収録範囲との同期の検知）。
**評価セットが空なら FAIL**＝系列を移す段で評価問を置いてから配布のゲートに入れる。

実行部（到達の判定と表示）は共有ライブラリ `polyarchy_values.evalkit`。

実行（リポジトリ root）：
    python -m intlstats.eval.find_quality            # レポート（到達率・落ちた語の内訳）
    python -m intlstats.eval.find_quality --verbose  # 全エントリの成否
"""
import argparse

from polyarchy_values import evalkit

from intlstats.core.paths import EVAL_DIR
from intlstats.core.registry import default_registry

QUALITY_PATH = EVAL_DIR / "find_quality.jsonl"


def load_entries() -> list[dict]:
    return evalkit.read_jsonl(QUALITY_PATH) if QUALITY_PATH.exists() else []


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="発見層の品質評価（到達率）")
    ap.add_argument("--verbose", action="store_true", help="全エントリの成否を表示")
    a = ap.parse_args(argv)
    return evalkit.find_quality(default_registry(), load_entries(), verbose=a.verbose,
                                where="intlstats/data/eval/find_quality.jsonl")


if __name__ == "__main__":
    raise SystemExit(main())
