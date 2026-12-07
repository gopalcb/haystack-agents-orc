from haystack.tools import ComponentTool, Tool, tool

from tools.cli_tool import run_cli
from tools.sqlite_tool import run_query


AGENT_TOOLS = {
    "run_query": tool(run_query), 
    "run_cli": tool(run_cli)
}
