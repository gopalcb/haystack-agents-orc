from importlib import import_module

from haystack.components.agents.state import State


def content_generation_pipeline(query: str, state: State, brief: str = "") -> dict[str, str]:
    """Search the web, validate the resulting article against its sources, and save it as Markdown."""
    session_id = state.get("session_id")
    if not session_id:
        raise ValueError("Article generation requires an active chat session")

    browser_agent = import_module("agents.browser-agent.agent")

    return browser_agent.content_generation_pipeline(query, session_id, brief)
