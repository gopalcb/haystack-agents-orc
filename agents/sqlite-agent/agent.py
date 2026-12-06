from haystack.components.agents import Agent

from services.haystack_factory import (
    ChatTurn,
    DEFAULT_MODEL_KEY,
    create_pipeline,
    create_registered_agent,
    load_agent_profile,
)


PROFILE = load_agent_profile("sqlite-agent")
MODEL_KEY = PROFILE.get("model_key", DEFAULT_MODEL_KEY)


def build_agent() -> Agent:
    """Build the stand-alone SQLite specialist from the same profile as the router."""
    return create_registered_agent("sqlite-agent", PROFILE)


pipeline = create_pipeline(
    components={
        "turn": ChatTurn(),
        "agent": build_agent(),
    },
    connections=[("turn.messages", "agent.messages")],
)
