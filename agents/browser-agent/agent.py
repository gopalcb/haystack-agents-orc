# import json
# import logging
# import uuid

# from haystack.dataclasses import ChatMessage

# from config import ROOT_DIR
# from services.agent_factory import create_agent, create_pipeline, load_agent_context

# from . import browser


# logger = logging.getLogger("[agent_runtime]")


# def run_article_pipeline(agent_id: str, directory: str, context: dict) -> dict:
#     profile = {
#         "id": agent_id,
#         **load_agent_context(directory),
#     }
#     pipeline = create_pipeline({"agent": create_agent(profile, [])}, [])
#     message = ChatMessage.from_user(json.dumps(context, ensure_ascii=False))

#     return pipeline.run({"messages": [message]})["agent"]


# def content_generation_pipeline(query: str, session_id: str, brief: str = "") -> dict[str, str]:
#     search_results = browser.run_web_crawling_workflow(query, session_id)
#     context = {"query": query, "brief": brief, "search_results": search_results}

#     logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Writing the researched article")
#     result = run_article_pipeline("browser-agent", "browser-agent", context)

#     article = (result["last_message"].text or "").strip()
#     if result["exit_reason"] != "text" or not article:
#         logger.info("[frontier-log] ▪︎ BROWSER_AGENT: Failed generating article")
#         raise ValueError("The browser agent did not produce a complete article")

#     destination = ROOT_DIR / "articles" / session_id / f"article-{uuid.uuid4().hex}.md"
#     path = browser.write_markdown(article + "\n", destination)

#     return {"article_path": str(path)}
