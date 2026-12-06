from haystack.components.agents import Agent
from haystack.tools import tool

from services.haystack_factory import ChatTurn, create_agent, create_pipeline, reset_conversation_tool
from tools.sqlite_tool import run_query


MODEL_KEY = "Qwen3.5-4B-MLX-4bit"


def build_agent() -> Agent:
    """Create a logs cleanup agent for a standalone pipeline or router tool."""
    return create_agent(
        model_key=MODEL_KEY,
        context_filenames=["logs-cleanup-instructions.md"],
        tool_list=[tool(run_query), reset_conversation_tool],
        exit_conditions=["text", reset_conversation_tool.name],
    )


pipeline = create_pipeline(
    components={
        "turn": ChatTurn(),
        "agent": build_agent(),
    },
    connections=[("turn.messages", "agent.messages")],
)
