from haystack.components.agents import Agent

from services.haystack_factory import (
    ChatTurn,
    DEFAULT_MODEL_KEY,
    create_pipeline,
    create_registered_agent,
    load_agent_profile,
)


PROFILE = load_agent_profile("logs-cleanup-agent")
MODEL_KEY = PROFILE.get("model_key", DEFAULT_MODEL_KEY)


def build_agent() -> Agent:
    """Build the standalone logs-cleanup-agent from its TOML profile."""
    return create_registered_agent("logs-cleanup-agent", PROFILE)


pipeline = create_pipeline(
    components={
        "turn": ChatTurn(),
        "agent": build_agent(),
    },
    connections=[("turn.messages", "agent.messages")],
)
