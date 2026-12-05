"""
ゲート共通のクライアント部品：stdio 越しに stats.serving.mcp_server へ接続するパラメータと、ツール結果の payload 取り出し。
mcp_smoke／exact_match が共用する（アサーションは各ゲートに置く）。部品そのものは共有ライブラリ `polyarchy_values.evalkit`
（2026-12-05 に切り出し）＝ここは統計参照DB のサーバ・捕捉ログの env 名を載せた入口。
"""
from __future__ import annotations

from pathlib import Path

from mcp import StdioServerParameters

from polyarchy_values.evalkit import payload  # noqa: F401（再公開＝各ゲートが使う）
from polyarchy_values.evalkit import server_params as _server_params

from stats.core.paths import ROOT_DIR


def server_params(query_log_name: str) -> tuple[StdioServerParameters, Path]:
    """サーバ起動パラメータ（cwd=リポ root・捕捉ログは一時ファイルへ）。返り値：(params, 捕捉ログのパス)。"""
    return _server_params("stats.serving.mcp_server", cwd=ROOT_DIR, query_log_env="STATS_QUERY_LOG", query_log_name=query_log_name)
