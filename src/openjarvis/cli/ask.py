"""``jarvis ask`` — send a query to the assistant."""

from __future__ import annotations

import base64
import json as json_mod
import logging
import sys
import time
import uuid
from collections.abc import Callable
from threading import Lock

import click
from rich.console import Console
from rich.table import Table

from openjarvis.cli._banner import print_banner
from openjarvis.cli._tool_names import resolve_tool_names
from openjarvis.cli.hints import hint_no_engine
from openjarvis.core.config import JarvisConfig, load_config
from openjarvis.core.events import EventBus, EventType
from openjarvis.core.types import Message, Role
from openjarvis.engine import (
    EngineConnectionError,
    EngineContextLengthError,
    discover_engines,
    discover_models,
    get_engine,
)
from openjarvis.intelligence import (
    merge_discovered_models,
    register_builtin_models,
)
from openjarvis.telemetry.instrumented_engine import InstrumentedEngine
from openjarvis.telemetry.store import TelemetryStore

logger = logging.getLogger(__name__)

# Engines that run inference on this machine. Used by the image privacy guard
# below: a screenshot is sensitive and OpenJarvis is local-first, so sending
# one to a non-local engine warrants a warning first. Module-level so it can be
# asserted against directly -- an engine missing from here produces a false
# "your image is leaving this machine" warning.
LOCAL_ENGINES = {
    "afm",
    "apple_fm",
    "exo",
    "gemma_cpp",
    "llamacpp",
    "nexa",
    "ollama",
    "sglang",
    "uzu",
    "vllm",
}


def _resolve_research_model(model_name: str | None, config: JarvisConfig | None) -> str:
    """Pick the planner model for ``jarvis ask --research``.

    Mirrors the server's ``_resolve_planner_config`` order: explicit ``-m``,
    then ``[deep_research].model``, then the config default model, and only
    then the legacy ``gemma4:31b`` fallback. Before this the CLI jumped
    straight to the legacy fallback, which 404s on any install that never
    pulled gemma4.
    """
    from openjarvis.agents.research_loop import DEFAULT_PLANNER_MODEL

    candidates = [model_name]
    if config is not None:
        candidates += [config.deep_research.model, config.intelligence.default_model]
    return next((m for m in candidates if m), DEFAULT_PLANNER_MODEL)


def _run_research(
    *,
    query_text: str,
    engine,
    model_name: str | None,
    knowledge_db: str | None,
    output_json: bool,
    console: Console,
    config: JarvisConfig | None = None,
) -> None:
    """Run the hybrid-search research loop and print the result to the console.

    Lazy imports keep the cost of this branch off the cold-path of plain
    ``jarvis ask`` calls.
    """
    import re

    from rich.markdown import Markdown
    from rich.theme import Theme

    from openjarvis.agents.research_loop import ResearchAgent
    from openjarvis.connectors.embeddings import OllamaEmbedder
    from openjarvis.connectors.hybrid_search import HybridSearch
    from openjarvis.connectors.store import KnowledgeStore
    from openjarvis.engine.ollama import OllamaEngine

    store_kwargs: dict = {}
    if knowledge_db:
        store_kwargs["db_path"] = knowledge_db
    store = KnowledgeStore(**store_kwargs)

    # Research mode is wired specifically to Ollama: the planner prompt
    # (gemma4:31b) and the function-call schema for search/clarify both
    # assume Ollama's /api/chat tool semantics. Using the engine returned
    # by get_engine() here is a foot-gun — discovery can pick any
    # OpenAI-compatible engine registered on the same port as our own
    # API server. research_router.py hardcodes OllamaEngine() for the
    # same reason; mirror that here so CLI and HTTP behave identically.
    engine = OllamaEngine()

    chunk_count = store._conn.execute(
        "SELECT COUNT(*) FROM knowledge_chunks"
    ).fetchone()[0]
    logger.debug(
        "research: engine=%s.%s db=%s chunks=%d",
        type(engine).__module__,
        type(engine).__name__,
        store._db_path,
        chunk_count,
    )

    embedder = OllamaEmbedder()
    embedder_available = embedder.is_available()
    logger.debug("research: embedder available=%s", embedder_available)
    if not embedder_available:
        console.print(
            "[yellow]Ollama embedder unavailable — falling back to BM25-only "
            "retrieval. Run `ollama pull nomic-embed-text` for hybrid scoring.[/yellow]"
        )
        embedder = None

    planner_model = _resolve_research_model(model_name, config)
    logger.debug("research: planner_model=%s", planner_model)

    # ---- Output styling --------------------------------------------------
    # Two consoles by design: traces and the timing footer go to stderr
    # (so ``jarvis ask --research "..." > out.md`` still gives a clean
    # markdown file), while the rendered synthesis goes to stdout. The
    # ``markdown.code`` theme override is the cyan-citation hack — see
    # ``_style_citations`` below.
    trace = Console(stderr=True, soft_wrap=True, highlight=False)
    answer_console = Console(
        theme=Theme({"markdown.code": "cyan bold not italic"}),
        soft_wrap=True,
        highlight=False,
    )

    def _style_citations(text: str) -> str:
        """Wrap each ``[N]`` in inline code so it renders cyan.

        Rich's Markdown class doesn't expose any hook for styling
        arbitrary text spans, so we cheat: convert the citation tokens
        into inline-code markdown (`[1]` → `` `[1]` ``) and override
        the ``markdown.code`` theme entry above to colour them. Trims
        the implicit monospace background that some terminal themes
        give inline code so the result reads as text, not as code.
        """
        return re.sub(r"(\[\d+\])", r"`\1`", text)

    def _format_search_call(args: dict) -> str:
        q = args.get("query", "") or ""
        extras: list[str] = []
        person = args.get("person")
        if person:
            extras.append(f"person: {person}")
        time_range = args.get("time_range")
        if isinstance(time_range, dict):
            start = time_range.get("start") or ""
            end = time_range.get("end") or ""
            if start or end:
                bounds = f"{start or '…'} → {end or '…'}"
                extras.append(f"when: {bounds}")
        suffix = f" ({', '.join(extras)})" if extras else ""
        return f"'{q}'{suffix}"

    def on_event(event: dict) -> None:
        etype = event.get("type")
        if etype == "search_call":
            args = event.get("arguments", {})
            trace.print(
                f"  [dim]↳ Searching:[/dim] "
                f"[dim italic]{_format_search_call(args)}[/dim italic]"
            )
        elif etype == "search_result":
            n = event.get("num_hits", 0)
            label = "result" if n == 1 else "results"
            trace.print(f"  [dim]↳ Found {n} {label}[/dim]")
        elif etype == "clarify_call":
            q = event.get("question", "") or ""
            trace.print(f"  [dim]↳ Clarifying:[/dim] [dim italic]{q}[/dim italic]")
        # final_answer and clarify_response are handled outside the loop.

    agent = ResearchAgent(
        engine=engine,
        search=HybridSearch(store, embedder),
        model=planner_model,
        on_event=on_event,
    )

    started = time.monotonic()
    from openjarvis.tools.request_context import request_context

    with request_context(
        requester_id="rest:local",
        chat_id="rest:rest:local",
        correlation_id=uuid.uuid4().hex,
    ):
        result = agent.run(query_text)
    elapsed = time.monotonic() - started

    logger.debug(
        "research: iterations=%d tool_calls=%d usage=%s",
        result.iterations,
        len(result.tool_calls),
        result.usage,
    )

    if output_json:
        click.echo(
            json_mod.dumps(
                {
                    "answer": result.answer,
                    "iterations": result.iterations,
                    "usage": result.usage,
                    "tool_calls": [
                        {
                            "arguments": inv.arguments,
                            "num_results": inv.num_results,
                            "top_titles": inv.top_titles,
                        }
                        for inv in result.tool_calls
                    ],
                },
                indent=2,
            )
        )
        return

    # Visual break between live traces and the synthesis.
    trace.print()

    # Render the synthesis as Markdown with inline citations coloured cyan.
    answer_console.print(Markdown(_style_citations(result.answer)))

    # Footer: how long it took + how many distinct sources the model
    # actually cited. Empty answers (rare; only if the model went silent)
    # skip the footer entirely.
    if result.answer:
        cited = {int(n) for n in re.findall(r"\[(\d+)\]", result.answer)}
        src_word = "source" if len(cited) == 1 else "sources"
        # Report the model and engine that actually served the query rather
        # than hardcoding: planner_model is the resolved model passed to the
        # agent, and engine_id is the backend's own identifier ("ollama").
        engine_label = getattr(engine, "engine_id", type(engine).__name__)
        trace.print()
        trace.print(
            f"[dim]Deep Research · {elapsed:.1f}s · "
            f"{len(cited)} {src_word} cited · {planner_model} · {engine_label}[/dim]"
        )


def _get_memory_backend(config):
    """Try to instantiate the memory backend.

    Returns None on failure and logs at DEBUG. Callers that *require*
    the backend (e.g. when a memory tool is being instantiated) should
    warn loudly themselves — silent failure of an explicitly-requested
    tool is the hallucination vector.
    """
    try:
        import openjarvis.tools.storage  # noqa: F401
        from openjarvis.core.registry import MemoryRegistry

        key = config.memory.default_backend
        if not MemoryRegistry.contains(key):
            return None

        if key == "sqlite":
            backend = MemoryRegistry.create(
                key,
                db_path=config.memory.db_path,
            )
        else:
            backend = MemoryRegistry.create(key)

        return backend
    except Exception as exc:
        logger.debug("Memory backend unavailable (optional): %s", exc)
        return None


def _get_memory_facts(config):
    """Load facts captured by the automatic memory service."""
    try:
        from openjarvis.memory import load_configured_facts

        return load_configured_facts(config, namespace="rest:local")
    except Exception as exc:
        logger.debug("Automatic memory facts unavailable (optional): %s", exc)
        return []


_MEMORY_TOOLS = frozenset(
    {"retrieval", "memory_store", "memory_search", "memory_index", "memory_retrieve"}
)
_CHANNEL_TOOLS = frozenset({"channel_send", "channel_list", "channel_status"})


def _build_tools(
    tool_names: list[str],
    config,
    engine,
    model_name: str,
    *,
    channel=None,
):
    """Instantiate tool objects from names.

    ``channel`` is an optional :class:`BaseChannel` used by ``channel_*``
    tools. Threading it through here mirrors how memory backends are
    injected; without it, channel tools have no backend and fail at
    runtime.

    Emits a WARNING when a memory tool is requested but no backend is
    available, and when a channel tool is requested but no channel is
    provided — these are the failure modes that silently cascade into
    hallucinated or dropped replies downstream.
    """
    from openjarvis.core.registry import ToolRegistry

    tools = []
    for name in tool_names:
        name = name.strip()
        if not name:
            continue
        if not ToolRegistry.contains(name):
            continue
        tool_cls = ToolRegistry.get(name)
        # Instantiate with appropriate arguments
        if name in _MEMORY_TOOLS:
            backend = _get_memory_backend(config)
            if backend is None:
                logger.warning(
                    "Tool %r was requested but no memory backend is "
                    "available (default=%r). The tool will load but "
                    "return no results — downstream agents may answer "
                    "without grounding.",
                    name,
                    getattr(config.memory, "default_backend", "?"),
                )
            tools.append(tool_cls(backend=backend))
        elif name in _CHANNEL_TOOLS:
            if channel is None:
                logger.warning(
                    "Tool %r was requested but no channel was injected. "
                    "The tool will load but every call will fail with "
                    "'No channel backend configured'.",
                    name,
                )
            tools.append(tool_cls(channel=channel))
        elif name == "llm":
            tools.append(tool_cls(engine=engine, model=model_name))
        elif name in {"file_read", "file_write", "apply_patch", "browser_screenshot"}:
            from openjarvis.tools._paths import file_tool_kwargs

            tools.append(tool_cls(**file_tool_kwargs(name, config)))
        else:
            tools.append(tool_cls())
    return tools


def _make_confirm_callback(yes: bool) -> Callable[[str], bool] | None:
    """Return an approval callback only for explicit approval or a terminal."""
    if yes:
        return lambda prompt: True
    if not (sys.stdin and sys.stdin.isatty() and sys.stderr and sys.stderr.isatty()):
        return None

    prompt_lock = Lock()

    def confirm(prompt: str) -> bool:
        # Parallel agent calls and nested skill steps share this terminal.
        with prompt_lock:
            return click.confirm(prompt, default=False, err=True)

    return confirm


def _run_agent(
    agent_name: str,
    query_text: str,
    engine,
    model_name: str,
    tool_names: list[str],
    config,
    bus: EventBus,
    temperature: float,
    max_tokens: int,
    capability_policy=None,
    rate_limiter=None,
    memory_files_config=None,
    no_context: bool = False,
    *,
    yes: bool = False,
):
    """Instantiate and run an agent, returning the AgentResult."""
    # Import agents to trigger registration
    import openjarvis.agents  # noqa: F401
    from openjarvis.agents._stubs import AgentContext
    from openjarvis.core.registry import AgentRegistry

    if not AgentRegistry.contains(agent_name):
        raise click.ClickException(
            f"Unknown agent: {agent_name}. Available: {', '.join(AgentRegistry.keys())}"
        )

    agent_cls = AgentRegistry.get(agent_name)
    accepts_tools = getattr(agent_cls, "accepts_tools", False)
    confirm_callback = _make_confirm_callback(yes)

    # Build tools — local registry tools + MCP server tools from config
    # (#461 — MCP tools were silently dropped because ask.py only used
    # ToolRegistry).
    tools = []
    if tool_names:
        # Trigger tool registration
        import openjarvis.tools  # noqa: F401

        tools = _build_tools(tool_names, config, engine, model_name)

    # MCP tools from config.tools.mcp.servers. Loaded regardless of
    # tool_names — if the caller passed --tools, the loader filters MCP
    # tools to those names; otherwise every MCP tool is included.
    from openjarvis.mcp.loader import load_mcp_tools_from_config

    mcp_tools, mcp_clients = load_mcp_tools_from_config(
        config.tools.mcp,
        allowed_names=set(tool_names) if tool_names else None,
        config_dir=config._config_dir,
    )
    if mcp_tools:
        # Dedup against registry tools by spec.name — first occurrence wins
        # so a registry tool always takes precedence over an MCP tool with
        # the same name (avoids the "two tools with the same name" footgun
        # the verdict flagged).
        existing = {t.spec.name for t in tools}
        for t in mcp_tools:
            if t.spec.name not in existing:
                tools.append(t)
                existing.add(t.spec.name)

    skill_manager = None
    skill_catalog_xml = None
    skill_few_shot_examples: list[str] = []
    skill_tools_added = False
    if accepts_tools and config.skills.enabled:
        try:
            from pathlib import Path

            from openjarvis.skills.manager import SkillManager
            from openjarvis.tools._stubs import ToolExecutor

            pipeline_executor = ToolExecutor(
                tools,
                bus,
                capability_policy=capability_policy,
                agent_id=getattr(agent_cls, "agent_id", agent_name),
                interactive=confirm_callback is not None,
                confirm_callback=confirm_callback,
            )
            skill_manager = SkillManager(
                bus,
                capability_policy=capability_policy,
            )
            skill_paths = [Path(config.skills.skills_dir).expanduser()]
            workspace_skills = Path("./skills")
            if workspace_skills.exists():
                skill_paths.insert(0, workspace_skills)
            skill_manager.discover(paths=skill_paths)
            skill_manager.set_tool_executor(pipeline_executor)

            existing = {tool.spec.name for tool in tools}
            for skill_tool in skill_manager.get_skill_tools(
                tool_executor=pipeline_executor,
            ):
                if skill_tool.spec.name not in existing:
                    tools.append(skill_tool)
                    existing.add(skill_tool.spec.name)
                    skill_tools_added = True

            if skill_tools_added:
                skill_catalog_xml = skill_manager.get_catalog_xml()
                skill_few_shot_examples = skill_manager.get_few_shot_examples()
        except Exception as exc:
            logger.warning("Failed to initialize skills: %s", exc)

    # Build agent with appropriate kwargs
    agent_kwargs = {
        "bus": bus,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if accepts_tools:
        agent_kwargs["tools"] = tools
        agent_kwargs["max_turns"] = config.agent.max_turns
        agent_kwargs["interactive"] = confirm_callback is not None
        agent_kwargs["confirm_callback"] = confirm_callback
        agent_kwargs["agent_id"] = agent_name
        if capability_policy is not None:
            agent_kwargs["capability_policy"] = capability_policy
        if rate_limiter is not None:
            agent_kwargs["rate_limiter"] = rate_limiter

    from openjarvis.security.runtime import agent_security_kwargs

    agent_kwargs.update(
        agent_security_kwargs(
            agent_cls,
            capability_policy=capability_policy,
            rate_limiter=rate_limiter,
            agent_id=agent_name,
        )
    )

    # Wire the SystemPromptBuilder so SOUL.md / MEMORY.md / USER.md persona
    # files actually reach the model. Only passed to agents whose __init__
    # explicitly accepts a `prompt_builder` kwarg. Agents with specialized
    # prompt machinery opt in by naming and forwarding the parameter.
    import inspect as _inspect

    if "prompt_builder" in _inspect.signature(agent_cls.__init__).parameters:
        from openjarvis.prompt.builder import SystemPromptBuilder

        agent_kwargs["prompt_builder"] = SystemPromptBuilder(
            agent_template=config.agent.default_system_prompt or "",
            memory_files_config=memory_files_config or config.memory_files,
            system_prompt_config=config.system_prompt,
            skill_catalog_xml=skill_catalog_xml,
            skill_few_shot_examples=skill_few_shot_examples,
            include_private_persona=True,
        )

    agent = agent_cls(engine, model_name, **agent_kwargs)
    from openjarvis.security.runtime import wire_agent_security

    wire_agent_security(
        agent,
        bus=bus,
        capability_policy=capability_policy,
        rate_limiter=rate_limiter,
        agent_id=agent_name,
    )
    # Hold MCP transports alive for the agent's lifetime — without this
    # reference they'd be garbage-collected when this function returns
    # and the underlying HTTP connections would close mid-execution (#461
    # adversarial review caught this).
    if mcp_clients:
        agent._mcp_clients = mcp_clients
    if skill_manager is not None:
        agent._skill_manager = skill_manager
    ctx = AgentContext()

    # Inject memory context into conversation if available
    if not no_context and config.agent.context_from_memory:
        try:
            from openjarvis.tools.storage.context import ContextConfig, inject_context

            backend = _get_memory_backend(config)
            facts = _get_memory_facts(config)
            if backend is not None or facts:
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=config.memory.context_max_tokens,
                )
                context_messages = inject_context(
                    query_text,
                    [],
                    backend,
                    config=ctx_cfg,
                    facts=facts,
                    namespace="rest:local",
                )
                for msg in context_messages:
                    ctx.conversation.add(msg)
        except Exception as exc:
            logger.warning("Failed to inject memory context for agent: %s", exc)

    trace_store = None
    if config.traces.enabled:
        try:
            from openjarvis.traces.store import TraceStore

            trace_store = TraceStore(config.traces.db_path)
        except Exception as exc:
            logger.warning("Failed to initialize TraceStore: %s", exc)

    try:
        from openjarvis.tools.request_context import request_context

        try:
            from openjarvis.server.explicit_memory import (
                get_explicit_memory_action,
                get_explicit_memory_fact,
                is_explicit_memory_write_command,
            )

            explicit_memory_action = get_explicit_memory_action(query_text)
            explicit_memory_write = is_explicit_memory_write_command(query_text)
            explicit_memory_fact = get_explicit_memory_fact(query_text)
        except Exception:
            explicit_memory_write = False
            explicit_memory_action = ""
            explicit_memory_fact = ""

        with request_context(
            requester_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id=uuid.uuid4().hex,
            explicit_memory_write=explicit_memory_write,
            explicit_memory_action=explicit_memory_action,
            explicit_memory_fact=explicit_memory_fact,
        ):
            if trace_store is not None:
                from openjarvis.traces.collector import TraceCollector

                return TraceCollector(agent, store=trace_store, bus=bus).run(
                    query_text,
                    context=ctx,
                )
            return agent.run(query_text, context=ctx)
    finally:
        if trace_store is not None:
            trace_store.close()


def _print_profile(
    bus: EventBus,
    wall_seconds: float,
    engine_name: str,
    model_name: str,
    console: Console,
    complexity_result=None,
) -> None:
    """Print an inference telemetry profile table from EventBus history."""
    # Collect all INFERENCE_END events (agents may fire multiple)
    inf_events = [e for e in bus.history if e.event_type == EventType.INFERENCE_END]
    if not inf_events:
        console.print("[dim]No inference telemetry recorded.[/dim]")
        return

    total_calls = len(inf_events)

    # Aggregate across all inference calls
    total_latency = sum(e.data.get("latency", 0.0) for e in inf_events)
    total_tokens = sum(
        e.data.get("usage", {}).get("completion_tokens", 0)
        or e.data.get("completion_tokens", 0)
        for e in inf_events
    )
    total_prompt = sum(
        e.data.get("usage", {}).get("prompt_tokens", 0) for e in inf_events
    )
    total_energy = sum(e.data.get("energy_joules", 0.0) for e in inf_events)
    avg_power = 0.0
    power_vals = [
        e.data.get("power_watts", 0.0)
        for e in inf_events
        if e.data.get("power_watts", 0.0) > 0
    ]
    if power_vals:
        avg_power = sum(power_vals) / len(power_vals)

    throughput = total_tokens / total_latency if total_latency > 0 else 0.0
    energy_per_tok = total_energy / total_tokens if total_tokens > 0 else 0.0
    tpw = throughput / avg_power if avg_power > 0 else 0.0
    tok_per_j = total_tokens / total_energy if total_energy > 0 else 0.0

    last = inf_events[-1].data
    ttft = last.get("ttft", 0.0)
    prefill_lat = last.get("prefill_latency_seconds", 0.0)
    decode_lat = last.get("decode_latency_seconds", 0.0)
    prefill_e = sum(e.data.get("prefill_energy_joules", 0.0) for e in inf_events)
    decode_e = sum(e.data.get("decode_energy_joules", 0.0) for e in inf_events)
    gpu_util = last.get("gpu_utilization_pct", 0.0)
    gpu_mem = last.get("gpu_memory_used_gb", 0.0)
    gpu_temp = last.get("gpu_temperature_c", 0.0)
    mean_itl = last.get("mean_itl_ms", 0.0)
    e_method = last.get("energy_method", "")
    e_vendor = last.get("energy_vendor", "")

    # Build the profile table
    table = Table(
        title=f"Inference Profile  ({engine_name} / {model_name})",
        show_header=True,
        header_style="bold bright_white",
        border_style="bright_blue",
        title_style="bold cyan",
    )
    table.add_column("Metric", style="cyan", no_wrap=True)
    table.add_column("Value", justify="right", style="green")

    def _row(label: str, val: str) -> None:
        table.add_row(label, val)

    if complexity_result is not None:
        _row("Complexity score", f"{complexity_result.score:.3f}")
        _row("Complexity tier", complexity_result.tier)
        _row("Suggested max tokens", str(complexity_result.suggested_max_tokens))
        _row("", "")  # separator

    _row("Wall time", f"{wall_seconds:.3f} s")
    _row("Inference calls", str(total_calls))
    _row("Total latency", f"{total_latency:.3f} s")
    if ttft > 0:
        _row("TTFT", f"{ttft * 1000:.1f} ms")
    if prefill_lat > 0:
        _row("Prefill latency", f"{prefill_lat * 1000:.1f} ms")
    if decode_lat > 0:
        _row("Decode latency", f"{decode_lat:.3f} s")
    if mean_itl > 0:
        _row("Mean ITL", f"{mean_itl:.2f} ms")
    _row("Prompt tokens", str(total_prompt))
    _row("Completion tokens", str(total_tokens))
    _row("Throughput", f"{throughput:.1f} tok/s")

    if total_energy > 0:
        _row("", "")  # separator
        _row("Energy", f"{total_energy:.4f} J")
        if prefill_e > 0:
            _row("  Prefill energy", f"{prefill_e:.4f} J")
        if decode_e > 0:
            _row("  Decode energy", f"{decode_e:.4f} J")
        _row("Energy / output token", f"{energy_per_tok:.6f} J")
        _row("Tokens / joule", f"{tok_per_j:.1f}")
        _row("Throughput / watt", f"{tpw:.2f} tok/s/W")
        if avg_power > 0:
            _row("Avg power draw", f"{avg_power:.1f} W")
        if e_vendor:
            _row("Energy vendor", e_vendor)
        if e_method:
            _row("Energy method", e_method)

    if gpu_util > 0 or gpu_mem > 0 or gpu_temp > 0:
        _row("", "")  # separator
        if gpu_util > 0:
            _row("GPU utilization", f"{gpu_util:.1f} %")
        if gpu_mem > 0:
            _row("GPU memory used", f"{gpu_mem:.2f} GB")
        if gpu_temp > 0:
            _row("GPU temperature", f"{gpu_temp:.0f} °C")

    console.print()
    console.print(table)


@click.command()
@click.argument("query", nargs=-1, required=True)
@click.option("-m", "--model", "model_name", default=None, help="Model to use.")
@click.option("-e", "--engine", "engine_key", default=None, help="Engine backend.")
@click.option(
    "-t",
    "--temperature",
    default=None,
    type=float,
    help="Sampling temperature (default: from config).",
)
@click.option(
    "--max-tokens",
    default=None,
    type=int,
    help="Max tokens to generate (default: from config).",
)
@click.option("--json", "output_json", is_flag=True, help="Output raw JSON result.")
@click.option("--no-stream", is_flag=True, help="Disable streaming (sync mode).")
@click.option(
    "--no-context",
    is_flag=True,
    help="Skip automatic recall of indexed documents and saved facts.",
)
@click.option(
    "--yes",
    "-y",
    is_flag=True,
    default=False,
    help="Auto-approve tools that require confirmation in agent mode.",
)
@click.option(
    "-a",
    "--agent",
    "agent_name",
    default=None,
    help=(
        "Agent to use (simple, orchestrator, ...). "
        "When omitted, falls back to ``agent.default_agent`` from config. "
        "Pass ``--agent ''`` to force direct-to-engine mode (no agent)."
    ),
)
@click.option(
    "--tools",
    "tool_names",
    default=None,
    help="Comma-separated tool names to enable (e.g. calculator,think).",
)
@click.option(
    "--profile",
    "enable_profile",
    is_flag=True,
    help="Print inference telemetry profile (latency, tokens, energy, IPW).",
)
@click.option(
    "--research",
    "research_mode",
    is_flag=True,
    help=(
        "Route the query through the hybrid-search research agent over the "
        "personal knowledge store (BM25 + dense embeddings, max 5 tool calls)."
    ),
)
@click.option(
    "--knowledge-db",
    "knowledge_db",
    default=None,
    help=(
        "Override the KnowledgeStore path used by --research "
        "(default: ~/.openjarvis/knowledge.db)."
    ),
)
@click.option(
    "-i",
    "--image",
    "image_paths",
    multiple=True,
    type=click.Path(exists=True, dir_okay=False),
    help="Image file for a vision model (e.g. gemma3). Repeatable.",
)
@click.option(
    "-S",
    "--screen",
    "capture_screen",
    is_flag=True,
    help="Capture the current screen and send it to the vision model.",
)
@click.option(
    "--persona",
    "persona_name",
    default=None,
    help=(
        "Named persona dir under ~/.openjarvis/personas/<name>/ "
        "(overrides config). Pass 'none' to disable all persona files."
    ),
)
@click.option(
    "--route",
    "--router-policy",
    "router_policy",
    default=None,
    help=(
        "Routing policy to select model (e.g. heuristic, learned). Overrides config."
    ),
)
@click.pass_context
def ask(
    ctx: click.Context,
    query: tuple[str, ...],
    model_name: str | None,
    engine_key: str | None,
    temperature: float,
    max_tokens: int,
    output_json: bool,
    no_stream: bool,
    no_context: bool,
    yes: bool,
    agent_name: str | None,
    tool_names: str | None,
    enable_profile: bool,
    research_mode: bool,
    knowledge_db: str | None,
    persona_name: str | None,
    image_paths: tuple[str, ...] = (),
    capture_screen: bool = False,
    router_policy: str | None = None,
) -> None:
    """Ask Jarvis a question."""
    from openjarvis.core.credentials import inject_credentials

    inject_credentials()
    from openjarvis.tools.request_context import (
        set_chat_id,
        set_correlation_id,
        set_requester_id,
    )

    set_requester_id("rest:local")
    set_chat_id("rest:rest:local")
    set_correlation_id(uuid.uuid4().hex)
    quiet = (ctx.obj or {}).get("quiet", False) or output_json
    print_banner(quiet=quiet)
    console = Console(stderr=True)
    query_text = " ".join(query)

    # Vision: collect base64 images from --image files and/or --screen.
    image_b64: list[str] = []
    for _img_path in image_paths:
        try:
            with open(_img_path, "rb") as _fh:
                image_b64.append(base64.b64encode(_fh.read()).decode("ascii"))
        except OSError as exc:
            console.print(f"[red]Could not read image {_img_path}: {exc}[/red]")
            sys.exit(1)
    if capture_screen:
        try:
            from openjarvis.cli._screen import capture_screen_to_temp

            _shot = capture_screen_to_temp()
            with open(_shot, "rb") as _fh:
                image_b64.append(base64.b64encode(_fh.read()).decode("ascii"))
            logger.debug("Captured screen to %s", _shot)
        except Exception as exc:  # noqa: BLE001
            console.print(f"[red]Screen capture failed:[/red] {exc}")
            sys.exit(1)

    wall_start = time.monotonic() if enable_profile else None

    # Load config
    config = load_config()

    # Resolve effective MemoryFilesConfig with --persona override
    import dataclasses as _dc

    effective_mf = (
        _dc.replace(config.memory_files, persona_name=persona_name)
        if persona_name is not None
        else config.memory_files
    )

    # Honor `agent.default_agent` from config when --agent was not explicitly
    # passed. Pass `--agent ""` to opt out and use direct-to-engine mode.
    # Without this fallback, `[agent].default_system_prompt` and the
    # SOUL.md / MEMORY.md / USER.md persona system are silently bypassed for
    # the most common command (`jarvis ask "..."`).
    agent_explicitly_set = agent_name is not None
    if agent_name is None:
        configured_default = (config.agent.default_agent or "").strip()
        if configured_default:
            agent_name = configured_default

    # Vision flows only through direct-to-engine mode. If an image/screenshot
    # was supplied without an explicit --agent, route to direct mode so the
    # picture reaches the model; if an agent was explicitly requested, say
    # plainly that the image is being skipped rather than dropping it silently.
    if image_b64:
        if not agent_explicitly_set:
            agent_name = ""
        else:
            console.print(
                "[yellow]Note:[/yellow] --image/--screen only works in direct "
                "mode; the image is ignored with --agent set. Re-run with "
                '`--agent ""` to use vision.'
            )

    # Track whether the user explicitly set --max-tokens
    user_set_max_tokens = max_tokens is not None

    # Fall back to config values for generation params
    if temperature is None:
        temperature = config.intelligence.temperature
    if max_tokens is None:
        max_tokens = config.intelligence.max_tokens

    # Run complexity analysis on the query
    from openjarvis.learning.routing.complexity import (
        ComplexityResult,
        adjust_tokens_for_model,
        score_complexity,
    )

    complexity_result: ComplexityResult = score_complexity(query_text)
    logger.debug(
        "Complexity analysis: score=%.3f tier=%s suggested_max_tokens=%d",
        complexity_result.score,
        complexity_result.tier,
        complexity_result.suggested_max_tokens,
    )

    # Set up telemetry
    bus = EventBus(record_history=True)
    telem_store: TelemetryStore | None = None
    if config.telemetry.enabled:
        try:
            telem_store = TelemetryStore(config.telemetry.db_path)
            telem_store.subscribe_to_bus(bus)
        except Exception as exc:
            logger.debug("Failed to initialize telemetry store: %s", exc)

    # Discover engines
    register_builtin_models()

    effective_engine_key = engine_key or config.intelligence.preferred_engine or None
    # Pass the model we intend to run so engine selection can skip an engine
    # that can't actually serve it (e.g. the cloud fallback when the local
    # engine is down but only a non-OpenAI key is set — see #532). This is the
    # -m flag or the configured default; when neither is set we leave it None
    # and a model is chosen per-engine below.
    selection_model = model_name or config.intelligence.default_model or None
    resolved = get_engine(config, effective_engine_key, model=selection_model)
    if resolved is None:
        console.print(
            "[red bold]No inference engine available.[/red bold]\n\n"
            "Make sure an engine is running:\n"
            "  [cyan]ollama serve[/cyan]          — start Ollama\n"
            "  [cyan]vllm serve <model>[/cyan]    — start vLLM\n"
            "  [cyan]llama-server -m <gguf>[/cyan] — start llama.cpp\n\n"
            "Or set OPENAI_API_KEY / ANTHROPIC_API_KEY for cloud inference.\n\n"
            "[dim]To use a remote engine:[/dim]\n"
            "  [cyan]jarvis config set engine.ollama.host http://<remote-ip>:11434[/cyan]\n"
            "  [dim]or[/dim] [cyan]export OLLAMA_HOST=http://<remote-ip>:11434[/cyan]"
        )
        sys.exit(1)

    engine_name, engine = resolved

    # ------------------------------------------------------------------
    # Research mode — hybrid search + agentic loop over the knowledge store
    # ------------------------------------------------------------------
    if research_mode:
        _run_research(
            query_text=query_text,
            engine=engine,
            model_name=model_name,
            knowledge_db=knowledge_db,
            output_json=output_json,
            console=console,
            config=config,
        )
        return

    # Apply security guardrails
    from openjarvis.security import setup_security

    sec = setup_security(config, engine, bus)
    engine = sec.engine

    # Wrap engine with InstrumentedEngine for telemetry (energy + GPU metrics)
    energy_monitor = None
    want_energy = config.telemetry.gpu_metrics or enable_profile
    if want_energy:
        try:
            from openjarvis.telemetry.energy_monitor import create_energy_monitor

            energy_monitor = create_energy_monitor(
                prefer_vendor=config.telemetry.energy_vendor or None,
                allow_estimates=config.telemetry.allow_energy_estimates,
            )
        except Exception as exc:
            logger.debug("Failed to create energy monitor: %s", exc)
    engine = InstrumentedEngine(engine, bus, energy_monitor=energy_monitor)

    # Discover models and merge into registry
    all_engines = discover_engines(config)
    all_models = discover_models(all_engines)
    for ek, model_ids in all_models.items():
        merge_discovered_models(ek, model_ids)

    # Resolve model via learning router policy or config fallback chain
    if model_name is None:
        effective_router_policy = router_policy
        if not effective_router_policy and getattr(config.learning, "enabled", False):
            effective_router_policy = getattr(config.learning.routing, "policy", "")

        if effective_router_policy:
            try:
                from openjarvis.core.registry import RouterPolicyRegistry
                from openjarvis.learning import ensure_registered
                from openjarvis.learning.routing.router import build_routing_context

                ensure_registered()
                configured_default = config.intelligence.default_model
                configured_fallback = config.intelligence.fallback_model
                engine_models = all_models.get(engine_name, [])
                available_models = set(engine_models)
                # A configured fallback may belong to another engine.
                candidates = list(
                    dict.fromkeys(
                        [
                            m
                            for m in [
                                configured_default,
                                *engine_models,
                                configured_fallback,
                            ]
                            if m and m in available_models
                        ]
                    )
                )
                if candidates and RouterPolicyRegistry.contains(
                    effective_router_policy
                ):
                    preferred_model = (
                        configured_default
                        if configured_default in available_models
                        else candidates[0]
                    )
                    fallback_model = (
                        configured_fallback
                        if configured_fallback in available_models
                        else candidates[0]
                    )
                    policy = RouterPolicyRegistry.create(
                        effective_router_policy,
                        available_models=candidates,
                        default_model=preferred_model,
                        fallback_model=fallback_model,
                    )
                    routing_context = build_routing_context(
                        query_text,
                        model=preferred_model,
                    )
                    selected = policy.select_model(routing_context)
                    if selected in candidates:
                        logger.info(
                            "Router (%s) selected model %s for query",
                            effective_router_policy,
                            selected,
                        )
                        model_name = selected
            except Exception as exc:
                logger.debug(
                    "Failed to route model via %s: %s",
                    effective_router_policy,
                    exc,
                )

        if model_name is None:
            model_name = config.intelligence.default_model
    if not model_name:
        # Try first available from engine
        engine_models = all_models.get(engine_name, [])
        if engine_models:
            model_name = engine_models[0]
    if not model_name:
        model_name = config.intelligence.fallback_model
    if not model_name:
        console.print("[red]No model available on engine.[/red]")
        sys.exit(1)

    # Apply complexity-suggested token budget when user didn't override.
    # Use at least the config default so we never reduce tokens below what
    # the user would have gotten without the analyzer.
    if not user_set_max_tokens:
        suggested = adjust_tokens_for_model(
            complexity_result.suggested_max_tokens,
            model_name,
        )
        max_tokens = max(suggested, config.intelligence.max_tokens)
        logger.debug(
            "Using complexity-suggested max_tokens=%d (model=%s)",
            max_tokens,
            model_name,
        )

    # Agent mode (treat empty-string `--agent ""` as explicit opt-out)
    if agent_name:
        parsed_tools = resolve_tool_names(
            tool_names,
            getattr(config.tools, "enabled", None),
            getattr(config.agent, "tools", None),
        )
        try:
            result = _run_agent(
                agent_name,
                query_text,
                engine,
                model_name,
                parsed_tools,
                config,
                bus,
                temperature,
                max_tokens,
                capability_policy=sec.capability_policy,
                rate_limiter=getattr(sec, "rate_limiter", None),
                memory_files_config=effective_mf,
                no_context=no_context,
                yes=yes,
            )
        except EngineContextLengthError as exc:
            # Not a reachability problem — pointing the user at server/host
            # config (hint_no_engine) would be misleading here.
            console.print(f"[red]{exc}[/red]")
            sys.exit(1)
        except EngineConnectionError as exc:
            console.print(f"[red]Engine error:[/red] {exc}")
            console.print(hint_no_engine())
            sys.exit(1)

        if output_json:
            click.echo(
                json_mod.dumps(
                    {
                        "content": result.content,
                        "turns": result.turns,
                        "tool_results": [
                            {
                                "tool_name": tr.tool_name,
                                "content": tr.content,
                                "success": tr.success,
                            }
                            for tr in result.tool_results
                        ],
                    },
                    indent=2,
                )
            )
        else:
            click.echo(result.content)

        if enable_profile:
            _print_profile(
                bus,
                time.monotonic() - wall_start,
                engine_name,
                model_name,
                console,
                complexity_result=complexity_result,
            )

        if telem_store is not None:
            try:
                telem_store.close()
            except Exception as exc:
                logger.debug("Error closing telemetry store: %s", exc)
        return

    # Direct-to-engine mode (no agent)
    if image_b64 and engine_name not in LOCAL_ENGINES:
        console.print(
            f"[yellow]Privacy warning:[/yellow] sending {len(image_b64)} "
            f"image(s) to a non-local engine ('{engine_name}'). The image will "
            "leave this machine. Use a local engine (e.g. ollama) to keep "
            "vision on-device."
        )
    messages = [Message(role=Role.USER, content=query_text)]

    # Memory-augmented context injection
    if not no_context and config.agent.context_from_memory:
        try:
            from openjarvis.tools.storage.context import (
                ContextConfig,
                inject_context,
            )

            backend = _get_memory_backend(config)
            facts = _get_memory_facts(config)
            if backend is not None or facts:
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=(config.memory.context_max_tokens),
                )
                messages = inject_context(
                    query_text,
                    messages,
                    backend,
                    config=ctx_cfg,
                    facts=facts,
                    namespace="rest:local",
                )
        except Exception as exc:
            logger.debug("Failed to inject memory context: %s", exc)

    # Vision: attach images to the final user message *after* any context
    # injection (which may rebuild the list). messages_to_dicts() forwards
    # the "images" field to Ollama's /api/chat.
    if image_b64:
        for _m in reversed(messages):
            if _m.role == Role.USER:
                _m.images = image_b64
                break

    # Generate (InstrumentedEngine handles telemetry + energy recording)
    try:
        from openjarvis.tools.request_context import request_context

        try:
            from openjarvis.server.explicit_memory import (
                get_explicit_memory_action,
                get_explicit_memory_fact,
                is_explicit_memory_write_command,
            )

            explicit_memory_action = get_explicit_memory_action(query_text)
            explicit_memory_write = is_explicit_memory_write_command(query_text)
            explicit_memory_fact = get_explicit_memory_fact(query_text)
        except Exception:
            explicit_memory_write = False
            explicit_memory_action = ""
            explicit_memory_fact = ""

        with request_context(
            requester_id="rest:local",
            chat_id="rest:rest:local",
            correlation_id=uuid.uuid4().hex,
            explicit_memory_write=explicit_memory_write,
            explicit_memory_action=explicit_memory_action,
            explicit_memory_fact=explicit_memory_fact,
        ):
            with console.status("[bold green]Generating...[/bold green]"):
                result = engine.generate(
                    messages,
                    model=model_name,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
    except EngineContextLengthError as exc:
        # Not a reachability problem — pointing the user at server/host
        # config (hint_no_engine) would be misleading here.
        console.print(f"[red]{exc}[/red]")
        sys.exit(1)
    except EngineConnectionError as exc:
        console.print(f"[red]Engine error:[/red] {exc}")
        console.print(hint_no_engine())
        sys.exit(1)

    # Output
    if output_json:
        click.echo(json_mod.dumps(result, indent=2))
    else:
        click.echo(result.get("content", ""))

    if enable_profile:
        _print_profile(
            bus,
            time.monotonic() - wall_start,
            engine_name,
            model_name,
            console,
            complexity_result=complexity_result,
        )

    # Cleanup
    if energy_monitor is not None:
        try:
            energy_monitor.close()
        except Exception as exc:
            logger.debug("Error closing energy monitor: %s", exc)
    if telem_store is not None:
        try:
            telem_store.close()
        except Exception as exc:
            logger.debug("Error closing telemetry store: %s", exc)
