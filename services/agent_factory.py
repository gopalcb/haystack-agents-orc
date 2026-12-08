from asyncio import to_thread
from contextvars import ContextVar
from dataclasses import dataclass, field
from importlib import import_module
import json
import logging
from pathlib import Path
from typing import Any

from haystack import Pipeline, component
from haystack.components.agents import Agent
from haystack.components.agents.state import State
from haystack.components.generators.chat import OpenAIChatGenerator
from haystack.core.serialization import default_from_dict, default_to_dict
from haystack.dataclasses import ChatMessage
from haystack.tools import ComponentTool, Tool, tool
from haystack.tools.agent_tool import agent_result_to_string
from haystack.utils import Secret

from tools.tool_mappings import AGENT_TOOLS
from config import AGENTS_DIR, DEFAULT_MODEL_KEY, load_appconfig, resolve_config_key


logger = logging.getLogger(f"[agent_factory]")

TOOL_CHOICE = "auto"
TIMEOUT = 60.0

DEFAULT_MAX_STEPS = 15
DEFAULT_TCL = 1
SESSION_STATE_SCHEMA = {"session_id": {"type": str}}

@dataclass
class AgentProfile:
    id: str  # unique agent id or name
    context: str  # system prompt, skills
    description: str = ""
    model_key: str = DEFAULT_MODEL_KEY
    api_base_url: str | None = None
    generation_kwargs: dict[str, Any] = field(default_factory=dict)
    timeout: float = TIMEOUT
    max_agent_steps: int = DEFAULT_MAX_STEPS
    tools: list[str] = field(default_factory=list)
    workflow: bool = False


DELEGATION_PARAMETERS = {
    "type": "object",
    "properties": {
        "messages": {
            "type": "array",
            "description": "User message containing the delegated task.",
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


@component
class ChatTurn:
    # Prepare the messages for the next agent turn
    @component.output_types(messages=list[ChatMessage])
    def run(self, message: str, history: list[ChatMessage] = []) -> dict[str, list[ChatMessage]]:
        return {"messages": [*(history), ChatMessage.from_user(message)]}


@component
class RegisteredAgent:
    # Predefined agent registration
    def __init__(self, agent_id: str, profile: dict[str, Any]) -> None:
        self.agent_id = agent_id
        self.profile = profile

    def _task(self, messages: list[ChatMessage]) -> str:
        if len(messages) != 1 or not messages[0].is_from("user") or not messages[0].text:
            raise ValueError("A specialist requires one user message with the task")

        msg = messages[0].text
        logger.info(f"[frontier-log] ▪︎ {self.agent_id.upper()} - Task message: {msg}")
        return msg

    @component.output_types(last_message=ChatMessage, exit_reason=str)
    def run(self, messages: list[ChatMessage], state: State | None = None) -> dict[str, Any]:
        task = self._task(messages)
        if self.profile.get("workflow"):
            workflow = import_module(f"agents.{self.agent_id}.agent")

            logger.info(f"[frontier-log] ▪︎ {self.agent_id.upper()} - Run task: {task}")
            return workflow.run_workflow(task, self.profile)

        logger.info(f"[frontier-log] ▪︎ {self.agent_id.upper()} - Run task: {task}")
        agent = create_agent(self.profile, list(AGENT_TOOLS.values()), SESSION_STATE_SCHEMA)
        session_id = state.get("session_id") if state is not None else None

        return agent.run(messages=messages, session_id=session_id)

    @component.output_types(last_message=ChatMessage, exit_reason=str)
    async def run_async(self, messages: list[ChatMessage], state: State | None = None) -> dict[str, Any]:
        logger.info(f"[frontier-log] ▪︎ {self.agent_id.upper()} - Run async task: {messages}")

        if self.profile.get("workflow"):
            logger.info(f"[frontier-log] ▪︎ {self.agent_id.upper()} - Assign to thread")
            return await to_thread(self.run, messages, state)

        self._task(messages)
        logger.info(f"[frontier-log] ▪︎ {self.agent_id.upper()} - Creating runtime agent - Context: {messages}")
        agent = create_agent(self.profile, list(AGENT_TOOLS.values()), SESSION_STATE_SCHEMA)
        session_id = state.get("session_id") if state is not None else None

        return await agent.run_async(messages=messages, session_id=session_id)


def load_agent_profiles() -> dict:
    agents_json_path = AGENTS_DIR / "agents.json"
    profiles = json.loads(agents_json_path.read_text(encoding="utf-8-sig").strip())
    return {profile["id"]: profile for profile in profiles}


def load_markdown_files(file_dir: Path) -> str:
    """Read all Markdown files in the agent's documents directory."""
    if not file_dir.is_dir():
        return ""

    md_files = sorted(
        (path for path in file_dir.iterdir() if path.is_file() and path.suffix.lower() == ".md"),
        key=lambda p: p.name,
    )

    sections = [
        f"## {path.name}\n\n{path.read_text(encoding='utf-8-sig').strip()}"
        for path in md_files
    ]
    
    return "\n\n---\n\n".join(s for s in sections if s.strip())


def load_agent_context(agent_id: str) -> dict[str, Any]:
    agent_dir = (AGENTS_DIR / agent_id).resolve()
    agent_documents_dir = (agent_dir / "documents").resolve()
    agent_skills_dir = (agent_dir / "skills").resolve()

    documents = load_markdown_files(agent_documents_dir)
    skills = load_markdown_files(agent_skills_dir)

    return {"documents": documents, "skills": skills}


def build_context(profile: dict[str, Any]) -> str:
    parts = [
        profile.get("context", "").strip(),
        f"# Documents\n\n{profile['documents']}" if profile.get("documents") else "",
        f"# Skills\n\n{profile['skills']}" if profile.get("skills") else "",
    ]
    return "\n\n---\n\n".join(p for p in parts if p)


def build_agent_tools() -> dict[str, Tool]:
    tools = AGENT_TOOLS.copy()
    agent_mappings = load_agent_profiles()

    for agent_id, raw_profile in agent_mappings.items():
        # if agent_id == "main-agent":
        #     continue

        enriched_profile = {**raw_profile, **load_agent_context(raw_profile.get("directory", agent_id))}

        tools[agent_id] = ComponentTool(
            component=RegisteredAgent(agent_id, enriched_profile),
            name=agent_id,
            description=enriched_profile.get("description", ""),
            parameters=DELEGATION_PARAMETERS,
            outputs_to_string={"handler": agent_result_to_string},
        )

    return tools


def load_agent_tools() -> list[Tool]:
    tools = []
    logger.info(f"[frontier-log] ▪︎ Loading agent context and tools...")

    agent_mappings = load_agent_profiles()
    for agent_id, profile in agent_mappings.items():
        agent_context = load_agent_context(agent_id)
        profile = {**profile, **agent_context}

        tools.append(ComponentTool(
            component=RegisteredAgent(agent_id, profile),
            name=agent_id,
            description=profile["description"],
            parameters=DELEGATION_PARAMETERS,
            outputs_to_string={"handler": agent_result_to_string}
        ))

    return tools


def create_chat_generator(profile: dict[str, Any], generation_kwargs: dict | None = None) -> OpenAIChatGenerator:
    route = load_appconfig()["active_llm_api"]
    profile_url = profile.get("api_base_url")
    api_base_url = profile_url or route["api_base_url"]
    route_model = route.get("model") if not profile_url else None
    model = profile.get("model_key") or route_model or DEFAULT_MODEL_KEY

    key_reference = profile.get("api_key")
    if not key_reference and api_base_url.rstrip("/") == route["api_base_url"].rstrip("/"):
        key_reference = route.get("api_key")

    api_key = resolve_config_key(key_reference or "mlx")
    if not api_key:
        raise ValueError("The configured model API key could not be resolved")

    logger.info(f"[frontier-log] ▪︎ API base url: {api_base_url}")
    logger.info(f"[frontier-log] ▪︎ LLM Model: {model}")

    return OpenAIChatGenerator(
        model=model,
        api_base_url=api_base_url,
        api_key=Secret.from_token(api_key),
        generation_kwargs=generation_kwargs or {},
        timeout=profile.get("timeout", TIMEOUT)
    )


def create_agent(profile: dict[str, Any], tools: list[Tool], state_schema: dict | None = None) -> Agent:
    """Create an Agent from a registry profile."""
    context = build_context(profile)
    max_agent_steps = profile.get("max_agent_steps", DEFAULT_MAX_STEPS)
    exit_conditions = ["text"]

    logger.info("[frontier-log] ▪︎ Creating agent: %s", profile["id"].upper())

    return Agent(
        chat_generator=create_chat_generator(profile, {"tool_choice": TOOL_CHOICE} if tools else {}),
        tools=tools,
        system_prompt=context,
        state_schema=state_schema,
        exit_conditions=exit_conditions,
        max_agent_steps=max_agent_steps,
        tool_concurrency_limit=DEFAULT_TCL,
        hooks=None
    )


def create_pipeline(components: dict, connections: list) -> Pipeline:
    pipeline = Pipeline()

    for name, instance in components.items():
        pipeline.add_component(instance=instance, name=name)

    for sender, receiver in connections:
        pipeline.connect(sender, receiver)

    return pipeline


def main_agent_pipeline() -> Pipeline:
    profile = load_agent_profiles()["main_agent"]
    main_agent_profile = {
        **profile,
        **load_agent_context(profile["directory"])
    }

    agent = create_agent(
        main_agent_profile,
        list(build_agent_tools().values()),
        state_schema=SESSION_STATE_SCHEMA,
    )

    logger.info("[frontier-log] ▪︎ Creating main-agent pipeline")
    pipe = Pipeline()
    pipe.add_component("message_builder", ChatTurn())
    pipe.add_component("agent", agent)
    pipe.connect("message_builder.messages", "agent.messages")

    logger.info("[frontier-log] ▪︎ MAIN_AGENT: Warming up main-agent workflow...")
    pipe.warm_up()  # Warm up and return pipeline
    return pipe
