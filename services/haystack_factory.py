from asyncio import to_thread
from contextvars import ContextVar
from importlib import import_module
import json
import logging
from pathlib import Path
import re
import tomllib
from typing import Any

from haystack import Pipeline, component, tracing
from haystack.components.agents import Agent
from haystack.components.agents.state import State
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.core.serialization import default_from_dict, default_to_dict
from haystack.dataclasses import ChatMessage
from haystack.hooks import Hook, hook
from haystack.tools import AgentTool, ComponentTool, Tool, tool
from haystack.tools.agent_tool import agent_result_to_string
from haystack.utils import Secret

from tools.cli_tool import run_cli
from tools.sqlite_tool import run_query

from .chat_activity import publish_model_prompt
from .local_model_runner import BASE_URL, MODELS_DIR
from .model_settings import ModelConfig, load_config

logger = logging.getLogger(f"haystack.{__name__}")


TOOL_CHOICE = "auto"
TIMEOUT = 60.0

DEFAULT_MAX_STEPS = 15
DEFAULT_TCL = 1
DEFAULT_MODEL_KEY = "Qwen3.5-4B-MLX-4bit"
active_model: ContextVar[tuple[str, str] | None] = ContextVar("active_model", default=None)

AGENTS_PATH = Path(__file__).resolve().parents[1] / "agents"

DELEGATION_PARAMETERS = {
    "type": "object",
    "properties": {
        "messages": {
            "type": "array",
            "description": "Exactly one user message containing the delegated task.",
            "minItems": 1,
            "maxItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "role": {"type": "string", "enum": ["user"]},
                    "content": {"type": "string"},
                },
                "required": ["role", "content"],
            },
        },
    },
    "required": ["messages"],
}
_FRONTMATTER = re.compile(r"\A---[ \t]*\n.*?^---[ \t]*(?:\n|$)", re.MULTILINE | re.DOTALL)

# In-memory session store: session_id -> list[ChatMessage]
SESSIONS: dict[str, list[ChatMessage]] = {}


def agent_directory(agent_id: str) -> Path:
    """Resolve a single agent directory within the project's agents directory."""
    directory = (AGENTS_PATH / agent_id).resolve()
    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", agent_id) or directory != AGENTS_PATH / agent_id:
        raise ValueError("Invalid agent directory")

    return directory


def load_system_context(context_filenames: list[str], agent_id: str) -> str:
    """Read Markdown instructions, excluding any leading frontmatter."""
    directory = agent_directory(agent_id)
    sections = []
    for filename in context_filenames:
        try:
            path = (directory / filename).resolve()
            if not path.is_relative_to(directory):
                raise ValueError("Context file must be inside its agent directory")

            content = path.read_text(encoding="utf-8-sig")

        except (OSError, ValueError):
            logger.exception("Could not load system context %s", filename)
            raise

        sections.append(_FRONTMATTER.sub("", content, count=1).strip())

    logger.debug("Loaded %d system context file(s)", len(sections))

    return "\n\n---\n\n".join(section for section in sections if section)


def get_model_context_window(model_key: str) -> int | None:
    """Read the configured server limit or the local model metadata."""
    config = load_config()
    if config is not None and config.runner.context_window is not None:
        return config.runner.context_window

    config_path = MODELS_DIR / model_key / "config.json"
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


def model_generation(reasoning: str) -> dict:
    if reasoning in {"On", "Off"}:
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": reasoning == "On"}}}

    return {}


def model_endpoint(model_key: str, config: ModelConfig | None) -> tuple[str, str]:
    if config is not None:
        return config.api_model, config.runner.api_base_url

    return str(MODELS_DIR / model_key), BASE_URL


def build_chat_generator(model_key: str, generation_kwargs: dict = None) -> OpenAIChatGenerator:
    config = load_config()
    selection = active_model.get()
    if selection is None and config is not None:
        selection = (config.model, config.reasoning)

    generation_kwargs = dict(generation_kwargs if generation_kwargs is not None else {"tool_choice": TOOL_CHOICE})
    if selection is not None:
        model_key, reasoning = selection
        generation_kwargs.update(model_generation(reasoning))

    api_model, base_url = model_endpoint(model_key, config)
    chat_generator = OpenAIChatGenerator(
        model=api_model,
        api_base_url=base_url,
        api_key=Secret.from_token("mlx"),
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
    exit_conditions: list[str] | None = None,
    max_agent_steps: int = DEFAULT_MAX_STEPS,
    agent_id: str = "router-agent",
    error_agent: str | None = None
) -> Agent:
    after_tool: list[Hook] = [log_tool_failures]
    state_schema = None
    if error_agent is not None:
        after_tool.append(ErrorDiagnosisHook(error_agent))
        state_schema = {"diagnosis_attempted": {"type": bool}}

    agent = Agent(
        chat_generator=build_chat_generator(model_key, gen_kwargs),
        tools=tool_list,
        system_prompt=load_system_context(context_filenames, agent_id),
        state_schema=state_schema,
        exit_conditions=exit_conditions,
        max_agent_steps=max_agent_steps,
        tool_concurrency_limit=DEFAULT_TCL,
        hooks={
            "before_llm": [show_model_prompt],
            "before_tool": [log_pending_tool_calls],
            "after_tool": after_tool,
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
PROFILE_TOOLS = {"run_query": tool(run_query), "run_cli": tool(run_cli), "reset_conversation": reset_conversation_tool}


def load_agent_profile(agent_id: str) -> dict[str, Any]:
    """Read one TOML profile without opening its prompt files."""
    try:
        directory = agent_directory(agent_id)
        path = (directory / "agent.toml").resolve()
        if not path.is_relative_to(directory):
            raise ValueError("Profile must be inside its agent directory")

        with path.open("rb") as file:
            return tomllib.load(file)

    except (OSError, ValueError):
        logger.exception("Could not read the profile for %s", agent_id)
        raise


def create_registered_agent(agent_id: str, profile: dict[str, Any]) -> Agent:
    """Build a specialist using only the tools assigned in its registry entry."""
    try:
        tool_names = profile.get("tools", [])
        selected_tools = []
        for name in tool_names:
            selected_tools.append(PROFILE_TOOLS[name])

        exit_conditions = ["text"]
        if reset_conversation_tool.name in tool_names:
            exit_conditions.append(reset_conversation_tool.name)

        return create_agent(
            model_key=profile.get("model_key", DEFAULT_MODEL_KEY),
            context_filenames=profile["context_files"],
            tool_list=selected_tools,
            exit_conditions=exit_conditions,
            max_agent_steps=profile.get("max_agent_steps", DEFAULT_MAX_STEPS),
            agent_id=agent_id,
            error_agent=profile.get("error_agent")
        )

    except (OSError, KeyError, TypeError, ValueError):
        logger.exception("Could not build registered specialist %s", agent_id)
        raise


class ErrorDiagnosisHook:
    """Add one private diagnosis to a failed SQLite call per parent run."""

    def __init__(self, agent_id: str) -> None:
        self.agent_id = agent_id

    def _diagnose(self, failure: dict[str, str]) -> str:
        profile = load_agent_profile(self.agent_id)
        if profile.get("tools") or profile.get("routable", True) or profile.get("error_agent"):
            raise ValueError("An error agent must be private, tool-free, and unable to delegate")

        task = json.dumps({"tool": "run_query", "code": failure["code"], "category": failure["category"]})
        tags = {"haystack.tool.name": self.agent_id.replace("-", "_")}
        with tracing.tracer.trace("haystack.agent.step.tool", tags=tags):
            agent = create_registered_agent(self.agent_id, {**profile, "max_agent_steps": 1})
            result = agent.run(messages=[ChatMessage.from_user(task)], generation_kwargs={"max_tokens": 256})
            reply = result["last_message"].text or ""

        return " ".join(reply.split())[:400]

    def run(self, state: State) -> None:
        if state.get("diagnosis_attempted"):
            return

        messages = state.data["messages"]
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if not message.is_from("tool"):
                break

            result = message.tool_call_result
            if result is None or result.origin.tool_name != "run_query" or not isinstance(result.result, str):
                continue

            # Successful reads are JSON arrays and writes are plain text.
            if not result.result.startswith("{"):
                continue

            state.set("diagnosis_attempted", True)
            failure = json.loads(result.result)
            try:
                diagnosis = self._diagnose(failure)
                if diagnosis:
                    failure["diagnosis"] = diagnosis

            except Exception as error:
                logger.warning("Tool diagnosis unavailable (%s)", type(error).__name__)

            messages[index] = ChatMessage.from_tool(
                tool_result=json.dumps(failure), origin=result.origin, error=True, meta=message.meta
            )

            return

    async def run_async(self, state: State) -> None:
        await to_thread(self.run, state)

    def to_dict(self) -> dict[str, Any]:
        return default_to_dict(self, agent_id=self.agent_id)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ErrorDiagnosisHook":
        return default_from_dict(cls, data)


@component
class RegisteredAgent:
    """Adapt a registry profile to a tool without constructing the specialist eagerly."""

    def __init__(self, agent_id: str, profile: dict[str, Any]) -> None:
        self.agent_id = agent_id
        self.profile = profile

    def _task(self, messages: list[ChatMessage]) -> str:
        if len(messages) != 1 or not messages[0].is_from("user") or not messages[0].text:
            raise ValueError("A specialist requires one user message with the task")

        return messages[0].text

    @component.output_types(last_message=ChatMessage, exit_reason=str)
    def run(self, messages: list[ChatMessage]) -> dict[str, Any]:
        task = self._task(messages)
        if self.profile.get("workflow"):
            workflow = import_module(f"agents.{self.agent_id}.agent")

            return workflow.run_workflow(task, self.profile)

        return create_registered_agent(self.agent_id, self.profile).run(messages=messages)

    @component.output_types(last_message=ChatMessage, exit_reason=str)
    async def run_async(self, messages: list[ChatMessage]) -> dict[str, Any]:
        if self.profile.get("workflow"):
            return await to_thread(self.run, messages)

        self._task(messages)

        return await create_registered_agent(self.agent_id, self.profile).run_async(messages=messages)


def load_registered_agent_tools() -> list[Tool]:
    """Expose routing tools whose specialists are built only when called."""
    tools = [reset_conversation_tool]
    for path in sorted(AGENTS_PATH.glob("*/agent.toml")):
        agent_id = path.parent.name
        profile = load_agent_profile(agent_id)
        if not profile.get("routable", True):
            continue

        tools.append(ComponentTool(
            component=RegisteredAgent(agent_id, profile),
            name=agent_id.replace("-", "_"),
            description=profile["description"],
            parameters=DELEGATION_PARAMETERS,
            outputs_to_string={"handler": agent_result_to_string}
        ))
        logger.info("Router registered specialist %s", agent_id)

    return tools
