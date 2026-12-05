"""
発見層の品質評価＝「この語で引いたら目的の系列に到達できるか」100 問（第 9 弾 発展・2026-08-29）。

recommendations のアンカー率に相当する検索品質の定点。**到達**の定義＝limit 内の series 行に居る、
**または**返ってきたファミリーカードから series_id を機械的に組める（＝往復なしで lookup に進める）。
ファミリー畳み（dims／variant／freq 軸）後の実応答形で判定する。

TDD の回路（evalセット＝data/eval/find_quality.jsonl）：
- 新規エントリは **status=todo** で追加する＝FAIL してよい（RED）。発見層を直して到達したら **pass に昇格**（GREEN）。
- **status=pass のエントリが落ちたらゲート FAIL**（不退転）＝test_core が検証（ゲートは従来どおり 3 本）。
- 判定は行・カードベース。total（該当総数）は使わない＝発見層の修正は「照合を弱める方向のみ」で total は単調増加が正。

エントリ形式：{id, query, facets{freq/dataset/…}, limit(=20), targets[series_id…]（全て到達で成功）,
              expect: "reachable"（既定）|"zero"（本当に無い語＝total 0 を期待）, status: pass|todo, note, added, source}

expect=zero の役割（2026-08-29 の問い「不要では？」への答え・残す）：
(1) **逆方向のブレーキ**＝発見層の修正は常に「照合を弱める＝当たりを増やす」方向（S-1/S-4/S-5・別名追記）で、到達問は全てその圧力側。
    漢字複合語の分割や別名の書き過ぎで「介護報酬」が雇用者報酬に当たるような**捏造側の劣化**を検知できるのは 0 件問だけ。
(2) **収録範囲との同期**＝未収録の統計を取り込むとその 0 件問が FAIL する＝到達問への書き換えを強制（評価が実態から乖離しない）。
0 件問が落ちたら 3 択を人が判定する：取り込んだ（→到達問に書き換え）／正当な notes 追記で当たった（→エントリ更新か語の調整）／
照合の弱め過ぎ（→修正を戻す）。なお lookup 層の fail-closed 契約そのものは exact_match の負例（fail_closed.jsonl）が守る＝役割が違う。

実行部（到達の判定と表示）は共有ライブラリ `polyarchy_values.evalkit`（2026-12-05 に切り出し）＝ここは統計参照DB の評価セットと
登録簿を渡す入口。

実行（リポジトリ root）：
    python -m stats.eval.find_quality            # レポート（到達率・落ちた語の内訳）
    python -m stats.eval.find_quality --verbose  # 全エントリの成否
終了コード：0＝pass エントリ全て到達／1＝pass エントリに脱落あり（todo の FAIL は exit に影響しない）。
"""
import argparse

from polyarchy_values import evalkit
from polyarchy_values.evalkit import check, family_member_ids  # noqa: F401（再公開＝test_core が使う）

from stats.core.paths import EVAL_DIR
from stats.core.registry import default_registry

QUALITY_PATH = EVAL_DIR / "find_quality.jsonl"


def load_entries() -> list[dict]:
    return evalkit.read_jsonl(QUALITY_PATH)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="発見層の品質評価（到達率）")
    ap.add_argument("--verbose", action="store_true", help="全エントリの成否を表示")
    a = ap.parse_args(argv)
    return evalkit.find_quality(default_registry(), load_entries(), verbose=a.verbose, where="data/eval/find_quality.jsonl")


if __name__ == "__main__":
    raise SystemExit(main())
