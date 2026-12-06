import json
import logging
from pathlib import Path
import re
from typing import Any

from haystack import Pipeline, component
from haystack.components.agents import Agent
from haystack.components.agents.state import State
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.dataclasses import ChatMessage
from haystack.hooks import hook
from haystack.tools import AgentTool, Tool, tool
from haystack.utils import Secret

from .chat_activity import publish_model_prompt
from .local_model_runner import BASE_URL, MODELS_DIR

logger = logging.getLogger(f"haystack.{__name__}")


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
        try:
            content = (CONTEXT_BASE_PATH / filename).read_text(encoding="utf-8-sig")

        except (OSError, UnicodeError):
            logger.exception("Could not load system context %s", filename)
            raise

        sections.append(_FRONTMATTER.sub("", content, count=1).strip())

    logger.debug("Loaded %d system context file(s)", len(sections))

    return "\n\n---\n\n".join(section for section in sections if section)


def get_model_context_window(model_key: str) -> int | None:
    """Read the context limit from the local model configuration."""
    config_path = Path(MODELS[model_key]["DIR"]) / model_key / "config.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        logger.warning("Could not read the context limit for %s (%s)", model_key, type(error).__name__)

        return None

    if isinstance(config, dict):
        for section in (config.get("text_config"), config):
            if isinstance(section, dict):
                limit = section.get("max_position_embeddings")
                if type(limit) is int and limit > 0:
                    return limit

    logger.debug("Model %s has no context limit in its configuration", model_key)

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
    logger.debug("Configured chat generator for %s", model_key)

    return chat_generator


@hook
def show_model_prompt(state: State) -> None:
    """Expose the pending model input to an active terminal observer."""
    publish_model_prompt(state.data["messages"])


@hook
def log_pending_tool_calls(state: State) -> None:
    """Log requested tool names before execution."""
    for call in state.data["messages"][-1].tool_calls:
        logger.info("Agent requested tool %s", call.tool_name)


@hook
def log_tool_failures(state: State) -> None:
    """Record tool invocation failures without logging the result contents."""
    for message in reversed(state.data["messages"]):
        if not message.is_from("tool"):
            break

        for result in message.tool_call_results:
            if result.error:
                logger.warning("Agent tool %s failed", result.origin.tool_name)


def create_agent(
    model_key: str,
    context_filenames: list[str],
    tool_list: list[Tool],
    gen_kwargs: dict = None,
    exit_conditions: list[str] | None = None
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
        hooks={
            "before_llm": [show_model_prompt],
            "before_tool": [log_pending_tool_calls],
            "after_tool": [log_tool_failures],
        },
    )
    logger.debug("Configured agent for %s with %d tool(s)", model_key, len(tool_list))

    return agent


def create_agent_as_tool(tool_name: str, tool_description: str, agent: Agent) -> AgentTool:
    agent_tool = AgentTool(
        agent=agent,
        name=tool_name,
        description=tool_description,
    )
    logger.debug("Wrapped agent as tool %s", tool_name)

    return agent_tool


def run_turn(agent: Agent, session_id: str, user_message: str, use_history: bool = True) -> str:
    from .sqlite_database import upsert

    history = SESSIONS.get(session_id, []) if use_history else []
    turn_messages = [*history, ChatMessage.from_user(user_message)]

    logger.debug("Running direct agent turn with %d history message(s)", len(history))
    try:
        result = agent.run(messages=turn_messages)

    except Exception:
        logger.exception("Direct agent turn failed")
        raise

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
    logger.debug("Stored direct agent turn")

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

    logger.debug("Built pipeline with %d component(s) and %d connection(s)", len(components), len(connections))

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
