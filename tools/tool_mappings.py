from haystack.tools import tool

from tools.cli_tool import run_cli
# from tools.content_generation_tool import content_generation_pipeline
from tools.sqlite_tool import run_query
from tools.crawl_web_page import search_web, crawl_web_pages


AGENT_TOOLS = {
    "run_query": tool(run_query),
    "run_cli": tool(run_cli),
    "search_web": tool(search_web),
    "crawl_web_pages": tool(crawl_web_pages),
    # "content_generation_pipeline": tool(content_generation_pipeline),
}
