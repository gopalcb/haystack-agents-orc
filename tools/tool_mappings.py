from haystack.tools import tool

from tools.cli_tool import run_cli
from tools.content_generation_tool import content_generation_pipeline
from tools.sqlite_tool import run_query


AGENT_TOOLS = {
    "run_query": tool(run_query),
    "run_cli": tool(run_cli),
    "content_generation_pipeline": tool(content_generation_pipeline),
}
