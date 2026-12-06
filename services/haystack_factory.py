import json
import logging
from pathlib import Path
import re
from typing import Any

from haystack import Pipeline, component, tracing
from haystack.components.agents import Agent
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.dataclasses import ChatMessage
from haystack.logging import configure_logging
from haystack.tools import AgentTool, Tool, tool
from haystack.tracing.logging_tracer import LoggingTracer
from haystack.utils import Secret

from .local_model_runner import BASE_URL, MODELS_DIR

configure_logging(propagate=False)
logging.getLogger("haystack").setLevel(logging.INFO)
tracing.tracer.is_content_tracing_enabled = True
tracing.enable_tracing(LoggingTracer())


MODELS = {
    "Qwen3.5-9B-4bit": {
        "API_KEY": "mlx",
        "DIR": str(MODELS_DIR),
        "API_BASE_URL": BASE_URL,
        "TOOL_CHOICE": "auto",
    },
    "Qwen3.5-4B-MLX-4bit": {
        "API_KEY": "mlx",
        "DIR": str(MODELS_DIR),
        "API_BASE_URL": BASE_URL,
        "TOOL_CHOICE": "auto",
    },
}

TOOL_CHOICE = "auto"
TIMEOUT = 60.0

DEFAULT_MAX_STEPS = 15
DEFAULT_TCL = 1

CONTEXT_BASE_PATH = Path(__file__).resolve().parents[1] / "system-context"
_FRONTMATTER = re.compile(r"\A---[ \t]*\n.*?^---[ \t]*(?:\n|$)", re.MULTILINE | re.DOTALL)

# In-memory session store: session_id -> list[ChatMessage]
SESSIONS: dict[str, list[ChatMessage]] = {}


def load_system_context(context_filenames: list[str]) -> str:
    """Read Markdown instructions, excluding any leading frontmatter."""
    sections = []
    for filename in context_filenames:
        content = (CONTEXT_BASE_PATH / filename).read_text(encoding="utf-8-sig")
        sections.append(_FRONTMATTER.sub("", content, count=1).strip())

    return "\n\n---\n\n".join(section for section in sections if section)


def get_model_context_window(model_key: str) -> int | None:
    """Read the context limit from the local model configuration."""
    config_path = Path(MODELS[model_key]["DIR"]) / model_key / "config.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None

    if isinstance(config, dict):
        for section in (config.get("text_config"), config):
            if isinstance(section, dict):
                limit = section.get("max_position_embeddings")
                if type(limit) is int and limit > 0:
                    return limit

    return None


def serialize_result(result: dict[str, Any]) -> str:
    serializable: dict[str, Any] = {}

    for key, value in result.items():
        if isinstance(value, list):
            for item in value:
                serializable[key] = item.to_dict() if hasattr(item, "to_dict") else item
        elif hasattr(value, "to_dict"):
            serializable[key] = value.to_dict()
        else:
            serializable[key] = value

    return json.dumps(serializable, default=str)


def build_chat_generator(model_key: str, generation_kwargs: dict = None) -> OpenAIChatGenerator:
    cfg = MODELS[model_key]

    if generation_kwargs is None:
        generation_kwargs = {
            "tool_choice": cfg["TOOL_CHOICE"]
        }

    chat_generator = OpenAIChatGenerator(
        model=f"{cfg['DIR']}/{model_key}",
        api_base_url=cfg["API_BASE_URL"],
        api_key=Secret.from_token(cfg["API_KEY"]),
        generation_kwargs=generation_kwargs,
        timeout=TIMEOUT
    )

    return chat_generator


def create_agent(
    model_key: str,
    context_filenames: list[str],
    tool_list: list[Tool],
    gen_kwargs: dict = None,
    *,
    exit_conditions: list[str] | None = None,
) -> Agent:
    cfg = MODELS[model_key]

    if gen_kwargs is None:
        gen_kwargs = {
            "tool_choice": cfg["TOOL_CHOICE"]
        }

    agent = Agent(
        chat_generator=OpenAIChatGenerator(
            model=f"{cfg['DIR']}/{model_key}",
            api_base_url=cfg["API_BASE_URL"],
            api_key=Secret.from_token(cfg["API_KEY"]),
            generation_kwargs=gen_kwargs,
        ),
        tools=tool_list,
        system_prompt=load_system_context(context_filenames),
        exit_conditions=exit_conditions,
        max_agent_steps=DEFAULT_MAX_STEPS,
        tool_concurrency_limit=DEFAULT_TCL,
    )

    return agent


def create_agent_as_tool(tool_name: str, tool_description: str, agent: Agent) -> AgentTool:
    agent_tool = AgentTool(
        agent=agent,
        name=tool_name,
        description=tool_description,
    )

    return agent_tool


def run_turn(agent: Agent, session_id: str, user_message: str, use_history: bool = True) -> str:
    from .sqlite_database import upsert

    history = SESSIONS.get(session_id, []) if use_history else []
    turn_messages = [*history, ChatMessage.from_user(user_message)]

    result = agent.run(messages=turn_messages)
    SESSIONS[session_id] = result.get("messages", turn_messages)

    upsert(
        table="chat_messages",
        records={
            "session_id": session_id,
            "user_message": user_message,
            "agent_output": serialize_result(result),
        }
    )

    last_msg = result.get("last_message")
    return last_msg.text if last_msg and last_msg.text else ""


def create_pipeline(components: dict, connections: list) -> Pipeline:
    """
    pipe = Pipeline()
    pipe.add_component("context_loader", create_component("context_loader"))
    pipe.add_component("prompt", prompt_builder)
    pipe.add_component("agent", agent)

    # Wire sockets: context_loader.context -> prompt.context -> agent.messages
    pipe.connect("context_loader.context", "prompt.context")
    pipe.connect("prompt.prompt", "agent.messages")
    """
    pipeline = Pipeline()

    for name, instance in components.items():
        pipeline.add_component(instance=instance, name=name)

    for sender, receiver in connections:
        pipeline.connect(sender, receiver)

    return pipeline


@component
class ChatTurn:
    """Prepare the messages for the next agent turn."""

    @component.output_types(messages=list[ChatMessage])
    def run(self, message: str, history: list[ChatMessage] | None = None) -> dict[str, list[ChatMessage]]:
        return {"messages": [*(history or []), ChatMessage.from_user(message)]}


RESET_RESPONSE = "Conversation reset."


def request_conversation_reset() -> str:
    """Clear conversation history when the user asks to start a new conversation."""
    return RESET_RESPONSE


reset_conversation_tool = tool(request_conversation_reset, name="reset_conversation")
