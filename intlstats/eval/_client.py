"""
ゲート共通のクライアント部品：stdio 越しに intlstats.serving.mcp_server へ接続するパラメータと、ツール結果の payload 取り出し。
部品そのものは共有ライブラリ `polyarchy_values.evalkit`＝ここは海外統計DB のサーバ・捕捉ログの env 名を載せた入口。
"""
from __future__ import annotations

from pathlib import Path

from mcp import StdioServerParameters

from polyarchy_values.evalkit import payload  # noqa: F401（再公開＝各ゲートが使う）
from polyarchy_values.evalkit import server_params as _server_params

from intlstats.core.paths import ROOT_DIR


def server_params(query_log_name: str) -> tuple[StdioServerParameters, Path]:
    """サーバ起動パラメータ（cwd=リポ root・捕捉ログは一時ファイルへ）。返り値：(params, 捕捉ログのパス)。"""
    return _server_params("intlstats.serving.mcp_server", cwd=ROOT_DIR, query_log_env="INTLSTATS_QUERY_LOG",
                          query_log_name=query_log_name)
