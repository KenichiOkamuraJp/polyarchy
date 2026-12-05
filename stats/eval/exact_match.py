"""
原典完全一致ゲート（docs/参照粒度設計.md §9）。実プロトコル（stdio）越しに lookup_statistic を叩く。

- 正例 `stats/data/eval/exact_match.jsonl`：value が expected_value と**文字列として一致**し、
  source.accessor が source_locator の各キーと一致（＝原典の同じセルに戻れる）。
- 負例 `stats/data/eval/fail_closed.jsonl`：found=false かつ reason が期待どおり（近似で何かを返さない）。
- 1件でも外れたら FAIL（終了コード 1）。原典の改定で外れた場合は expected を人手で再確認して更新する（自動更新しない）。
- 時間で壊れない作り方（2026-10-06・運用側からの依頼）：
  - 負例で「収録の最終期より先」を問うときは、period を `@last+N`（その系列・地域の収録の最終期から N 期先）で書く。
    絶対の期で書くと、取得元が次の期を公表した日に必ず落ちる＝最終期より先の絶対の期はこのゲートが FAIL にする。
  - 正例は、中身が入れ替わるファイル（ROLLING_LOCATORS＝例：財務省の当月分 CSV）を参照しない（test_core が検査）。

実行部（判定と表示）は共有ライブラリ `polyarchy_values.evalkit.exact_match`（2026-12-05 に切り出し）＝ここは統計参照DB の
評価セット・サーバ・値ストアを渡す入口。

実行（リポジトリ root）：  python -m stats.eval.exact_match
"""
import asyncio

from polyarchy_values import evalkit
from polyarchy_values.evalkit import resolve_period  # noqa: F401（再公開＝test_core が使う）

from stats.core.paths import EVAL_DIR
from stats.core.values import ValueStore
from stats.eval._client import server_params


# 中身が時間で入れ替わるファイル＝正例の source_locator に使わない（月が替わると行が別のファイルへ移り locator が外れる）
ROLLING_LOCATORS = {("mof_csv", "jgbcm.csv")}  # 財務省 国債金利：当月分（前月までは jgbcm_all.csv へ移る）


def _load(name: str) -> list[dict]:
    p = EVAL_DIR / name
    if not p.exists():
        return []
    return evalkit.read_jsonl(p)


async def main() -> int:
    pos, neg = _load("exact_match.jsonl"), _load("fail_closed.jsonl")
    params, _tmp_log = server_params("polyarchy_stats_exact_qlog.jsonl")
    return await evalkit.exact_match(params, pos, neg, ValueStore(), where="stats/data/eval/")


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
