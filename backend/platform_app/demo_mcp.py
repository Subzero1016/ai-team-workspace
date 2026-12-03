"""In-process Streamable HTTP tutorial. No shell, accounts or filesystem access."""

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations


def service():
    server = FastMCP("协作台只读教学", stateless_http=True, json_response=True)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    def count_words(text: str) -> str:
        """统计文字长度，返回字符数。"""
        return str(len(text))

    return server.streamable_http_app()
