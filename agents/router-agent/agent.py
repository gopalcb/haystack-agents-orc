from services.haystack_factory import (
    ChatTurn,
    DEFAULT_MODEL_KEY,
    create_agent,
    create_pipeline,
    load_agent_profile,
    load_registered_agent_tools,
    reset_conversation_tool,
)


PROFILE = load_agent_profile("router-agent")
MODEL_KEY = PROFILE.get("model_key", DEFAULT_MODEL_KEY)

pipeline = create_pipeline(
    components={
        "turn": ChatTurn(),
        "agent": create_agent(
            model_key=MODEL_KEY,
            context_filenames=PROFILE["context_files"],
            tool_list=load_registered_agent_tools(),
            exit_conditions=["text", reset_conversation_tool.name, "playwright_agent"],
        ),
    },
    connections=[("turn.messages", "agent.messages")],
)
