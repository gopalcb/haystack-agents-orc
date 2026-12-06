from importlib import import_module
import json
import logging
from pathlib import Path

from haystack.tools import Tool

from services.haystack_factory import (
    ChatTurn,
    create_agent,
    create_agent_as_tool,
    create_pipeline,
    reset_conversation_tool,
)


MODEL_KEY = "Qwen3.5-4B-MLX-4bit"
REGISTRY_PATH = Path(__file__).resolve().parents[2] / "agent-registry.json"
logger = logging.getLogger(f"haystack.{__name__}")


def load_agent_tools() -> list[Tool]:
    """Wrap each registered specialist as a tool for the router."""
    try:
        registry = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))

    except (OSError, ValueError):
        logger.exception("Could not read the agent registry at %s", REGISTRY_PATH)
        raise

    tools = [reset_conversation_tool]
    for agent_id, entry in registry.items():
        try:
            specialist = import_module(entry["module"]).build_agent()
            tools.append(create_agent_as_tool(agent_id.replace("-", "_"), entry["description"], specialist))

        except Exception:
            logger.exception("Could not register specialist %s", agent_id)
            raise

        logger.info("Router registered specialist %s", agent_id)

    return tools


pipeline = create_pipeline(
    components={
        "turn": ChatTurn(),
        "agent": create_agent(
            model_key=MODEL_KEY,
            context_filenames=["router-agent-instructions.md"],
            tool_list=load_agent_tools(),
            exit_conditions=["text", reset_conversation_tool.name],
        ),
    },
    connections=[("turn.messages", "agent.messages")],
)
