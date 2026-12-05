"""
原典完全一致ゲート。実プロトコル（stdio）越しに lookup_statistic を叩く。

- 正例 `intlstats/data/eval/exact_match.jsonl`：value が expected_value と**文字列として一致**し、source.accessor が
  source_locator の各キーと一致（＝原典の同じセルに戻れる）。**各問に region（国）を書く**（既定の国は無い）。
- 負例 `intlstats/data/eval/fail_closed.jsonl`：found=false かつ reason が期待どおり（近似で何かを返さない）。
- 1件でも外れたら FAIL（終了コード 1）。原典の改定で外れた場合は expected を人手で再確認して更新する（自動更新しない）。
- 負例で「収録の最終期より先」を問うときは period を `@last+N` で書く（絶対の期は、取得元が次の期を公表した日に落ちる）。
- **評価セットが空なら FAIL**＝系列を移す段（docs/海外統計DB_開発計画.md §3 の段 2）で評価問を置いてから配布のゲートに入れる。

実行部（判定と表示）は共有ライブラリ `polyarchy_values.evalkit.exact_match`。

実行（リポジトリ root）：  python -m intlstats.eval.exact_match
"""
import asyncio

from polyarchy_values import evalkit

from intlstats.core.paths import EVAL_DIR
from intlstats.core.values import ValueStore
from intlstats.eval._client import server_params


def _load(name: str) -> list[dict]:
    p = EVAL_DIR / name
    if not p.exists():
        return []
    return evalkit.read_jsonl(p)


async def main() -> int:
    pos, neg = _load("exact_match.jsonl"), _load("fail_closed.jsonl")
    params, _tmp_log = server_params("polyarchy_intlstats_exact_qlog.jsonl")
    return await evalkit.exact_match(params, pos, neg, ValueStore(), where="intlstats/data/eval/")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
