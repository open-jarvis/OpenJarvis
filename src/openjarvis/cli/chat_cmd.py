"""``jarvis chat`` — interactive multi-turn chat REPL."""

from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from typing import Any, List, Optional

import click
from rich.console import Console
from rich.markdown import Markdown
from rich.markup import escape

from openjarvis.cli._runtime_panel import runtime_cli_options
from openjarvis.cli._tool_names import resolve_tool_names
from openjarvis.cli._voice_chat import (
    VOICE_EXIT,
    VoiceSession,
    confirm_by_voice,
    interruption_command,
    listen_hands_free,
    read_voice_input,
    speak,
    speak_stream,
)
from openjarvis.core.config import load_config
from openjarvis.core.events import EventBus
from openjarvis.core.types import Message, Role
from openjarvis.memory import publish_completed_exchange

logger = logging.getLogger(__name__)


def _run_agent_turn(
    agent: Any, pin: Any, user_input: str, context: Any, approvals: Any = None
) -> Any:
    """Run one agent turn with the conversation's pinned snapshot.

    ``approvals`` (a ``UserConfirmation``) scopes the turn as one request: the
    user's first yes covers the rest of it.
    """
    from contextlib import nullcontext

    from openjarvis.snapshot.pin import conversation_turn

    request = approvals.request() if approvals is not None else nullcontext()
    with conversation_turn(pin), request:
        return agent.run(user_input, context=context)


# A spoken approval first waits for the reply so far to finish playing. If
# the speaker makes no progress (no piece starts or ends playing) for this
# long, it is stuck: the approval is denied rather than asked over audio
# that may still be playing, with the barge-in mic still open.
_CONFIRM_STALL_SECONDS = 30.0
# How often waits re-check the stall deadline (and let Ctrl+C in).
_WAIT_POLL_SECONDS = 0.1


def _clock() -> float:
    return time.monotonic()


class TurnCancelled(BaseException):
    """Stops a voice turn's agent at its next streamed token after Ctrl+C.

    A BaseException, like KeyboardInterrupt, so the broad ``except Exception``
    handlers in agents and engines let it through.
    """


class _SpokenReply:
    """Carries one agent turn's streamed answer to the speaker.

    The agent thread feeds :attr:`stream`; sentences go to :attr:`pieces`,
    which the main thread speaks with ``speak_stream``. ``None`` ends it.
    """

    def __init__(self) -> None:
        from openjarvis.engine.streaming import ReplyStream, SentenceChunker

        self.pieces: queue.Queue[Optional[str]] = queue.Queue()
        self.idle = threading.Event()
        self.cancelled = False
        self.worker: Optional[threading.Thread] = None
        self.response: Any = None
        self.error: Optional[BaseException] = None
        self._answered = False
        self._chunker = SentenceChunker(self._emit)
        self.stream = ReplyStream(self._write)
        self._lock = threading.Lock()
        self._speaker_done = False
        self._stalled = False
        self._last_progress = _clock()

    def _write(self, text: str) -> None:
        # Runs under ReplyStream's lock: must not block.
        if self.cancelled:
            raise TurnCancelled
        self._chunker.feed(text)

    def _emit(self, piece: str) -> None:
        from openjarvis.discord_voice.conversation import speakable

        text = speakable(piece)
        if text:
            self.pieces.put_nowait(text)

    def deliver(self, response: Any) -> bool:
        """Record the agent's answer; False if the turn was already cancelled."""
        with self._lock:
            if self.cancelled:
                return False
            self.response, self._answered = response, True
            return True

    def cancel(self) -> bool:
        """Cancel the turn (Ctrl+C); False if the answer had already arrived."""
        with self._lock:
            if self._answered:
                return False
            self.cancelled = True
            return True

    def finish(self, content: Optional[str]) -> None:
        """The agent is done: queue what was not streamed, then the end.

        ``content`` is None when the agent failed or was cancelled; nothing
        more is spoken.
        """
        try:
            if content is not None:
                from openjarvis.cli._voice_chat import _split_for_speech
                from openjarvis.discord_voice.conversation import speakable

                self._chunker.flush()
                rest = speakable(self.stream.remainder(content))
                if rest:
                    for part in _split_for_speech(rest):
                        self.pieces.put_nowait(part)
        finally:
            self.pieces.put_nowait(None)

    def mark_progress(self) -> None:
        """The speaker started or finished playing a piece."""
        self._last_progress = _clock()

    def wait_until_quiet(self) -> bool:
        """Let everything said so far play, then free the speakers and mic.

        Called on the agent thread (the approval callback), so nothing else is
        written meanwhile. A sync point is queued after the text so far; the
        speaker sets ``idle`` only on reaching it, with the barge-in monitor
        closed. Long speech is waited out for as long as pieces keep playing.
        Returns False when the speaker made no progress for
        ``_CONFIRM_STALL_SECONDS``; it is then treated as stuck for the rest
        of the turn (an old sync point could otherwise set ``idle`` early).
        """
        self._chunker.flush()
        with self._lock:
            if self._speaker_done:
                return True
            if self._stalled:
                return False
            self.idle.clear()
            self._last_progress = _clock()
            self.pieces.put_nowait("")
        while not self.idle.wait(_WAIT_POLL_SECONDS):
            if _clock() - self._last_progress > _CONFIRM_STALL_SECONDS:
                with self._lock:
                    if self.idle.is_set():
                        return True
                    self._stalled = True
                return False
        return True

    def speaker_done(self) -> None:
        """The main thread stopped speaking: later confirmations need not wait."""
        with self._lock:
            self._speaker_done = True
            self.idle.set()


def _join_interruptibly(thread: threading.Thread) -> None:
    """Wait for ``thread`` in short steps, so Ctrl+C always gets through."""
    while thread.is_alive():
        thread.join(_WAIT_POLL_SECONDS)


def _finish_previous_turn(previous: Optional[_SpokenReply], console: Any) -> None:
    """Wait for a cancelled turn's agent to stop before the next turn starts.

    A cancelled agent stops at its next streamed token, but a tool or a
    non-streaming engine call it is in finishes first. Ctrl+C ends the wait.
    """
    worker = previous.worker if previous is not None else None
    if worker is None or not worker.is_alive():
        return
    console.print("[dim]Finishing the last answer…[/dim]")
    _join_interruptibly(worker)


def _speak_agent_turn(
    run_turn: Any,
    spoken: _SpokenReply,
    console: Any,
    voice_session: Any,
    *,
    wake_word: Optional[str] = None,
) -> tuple[Any, Optional[str]]:
    """Run ``run_turn`` on a worker thread and speak its answer as it is written.

    Returns ``(response, interrupted_by)``. When the user talks over the reply
    the speaker stops at once, but the agent is still waited for, so its
    answer can be recorded. An agent error is raised here once the speaker has
    stopped. On Ctrl+C speaking stops at once; a finished answer is still
    returned, otherwise the turn is cancelled (the agent stops at its next
    streamed token, and its answer is dropped) and KeyboardInterrupt is
    raised.
    """
    from openjarvis.engine.streaming import stream_reply_to

    started = time.monotonic()

    def work() -> None:
        content: Optional[str] = None
        try:
            with stream_reply_to(spoken.stream):
                response = run_turn()
            logger.info(
                "Agent %.2fs (%s turns)",
                time.monotonic() - started,
                getattr(response, "turns", "?"),
            )
            if spoken.deliver(response):
                content = (
                    response.content if hasattr(response, "content") else str(response)
                )
                # Shown as soon as it is written, while it may still be spoken.
                console.print()
                console.print(Markdown(content))
                console.print()
        except TurnCancelled:
            logger.info("Voice turn cancelled; agent stopped")
        except BaseException as exc:
            if not spoken.cancelled:
                spoken.error = exc
        finally:
            spoken.finish(content)

    worker = threading.Thread(target=work, name="voice-agent-turn", daemon=True)
    spoken.worker = worker
    worker.start()
    heard: Optional[str] = None
    try:
        try:
            heard = speak_stream(
                iter(spoken.pieces.get, None),
                console,
                voice_session,
                interruptible=True,
                wake_word=wake_word,
                idle=spoken.idle,
                started_at=started,
                on_progress=spoken.mark_progress,
            )
        except KeyboardInterrupt:
            # Cancelled before the speaker is marked done, so an approval
            # waiting for it wakes up to a cancelled turn and denies.
            if spoken.cancel():
                raise
            heard = None  # the answer is complete: keep it, just stop speaking
        finally:
            spoken.speaker_done()
        _join_interruptibly(worker)
    except KeyboardInterrupt:
        if spoken.cancel():
            raise
    # Whatever the speaker never reached is dropped.
    while True:
        try:
            spoken.pieces.get_nowait()
        except queue.Empty:
            break
    if spoken.error is not None:
        raise spoken.error
    return spoken.response, heard


def _safe_rich_label(value: object) -> str:
    """Strip terminal controls and escape Rich markup in dynamic labels."""
    from openjarvis.cli._model_switch import sanitize_model_id

    return escape(sanitize_model_id(str(value)))


def _load_mcp_tools(
    config, tool_names: List[str], existing: list, console: Console
) -> tuple[list, list]:
    """Load external MCP tools for chat the same way ``ask``/``serve`` do.

    Returns ``(new_tools, clients)``; callers must keep ``clients`` alive for
    the session and close them on exit.  Never fatal: chat keeps working with
    its built-in tools when an MCP server is unreachable.
    """
    try:
        from openjarvis.mcp.loader import load_mcp_tools_from_config

        mcp_tools, mcp_clients = load_mcp_tools_from_config(
            config.tools.mcp,
            allowed_names=set(tool_names) if tool_names else None,
            config_dir=config._config_dir,
        )
    except Exception as exc:
        console.print(f"[yellow]MCP tools unavailable: {escape(str(exc))}[/yellow]")
        return [], []

    # A built-in tool always wins over an MCP tool with the same name.
    names = {tool.spec.name for tool in existing}
    new_tools = []
    for tool in mcp_tools:
        if tool.spec.name not in names:
            names.add(tool.spec.name)
            new_tools.append(tool)
    return new_tools, mcp_clients


def _close_mcp_clients(clients: list) -> None:
    for client in clients:
        try:
            client.close()
        except Exception as exc:  # best-effort cleanup on exit
            logger.debug("Failed to close MCP client: %s", exc)


def _read_input(prompt: str = "You> ") -> Optional[str]:
    """Read user input with graceful EOF handling."""
    try:
        return input(prompt)
    except (EOFError, KeyboardInterrupt):
        return None


@click.command()
@click.option("-e", "--engine", "engine_key", default=None, help="Engine backend.")
@click.option(
    "-m",
    "--model",
    "model_name",
    default=None,
    help=(
        "Model id. Omit or use ``smart`` for preset: [intelligence] model_chat / "
        "model_short / model_long / model_code, then default_model."
    ),
)
@click.option(
    "--pick-model",
    "pick_model",
    is_flag=True,
    default=False,
    help=(
        "Show the model list before chat. Bare ``jarvis`` already does this on a TTY "
        "unless JARVIS_SKIP_MODEL_PICK=1."
    ),
)
@click.option("-a", "--agent", "agent_name", default=None, help="Agent type.")
@click.option("--tools", default=None, help="Comma-separated tool names.")
@click.option("--system", "system_prompt", default=None, help="Custom system prompt.")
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
    "--voice",
    "voice_mode",
    is_flag=True,
    default=False,
    help="Enable voice I/O: mic input with silence detection + TTS response playback.",
)
@click.option(
    "--hands-free",
    "hands_free",
    is_flag=True,
    default=False,
    help=(
        "Listen continuously (implies --voice): act only on speech that starts "
        "with the wake word, and confirm risky tools by voice."
    ),
)
@click.option(
    "--wake-word",
    "wake_word",
    default="Jarvis",
    show_default=True,
    help="Wake word for --hands-free.",
)
@runtime_cli_options
def chat(
    engine_key: str | None,
    model_name: str | None,
    pick_model: bool,
    agent_name: str | None,
    tools: str | None,
    system_prompt: str | None,
    persona_name: str | None,
    voice_mode: bool,
    hands_free: bool,
    wake_word: str,
    num_ctx: int | None,
    num_gpu: int | None,
    skip_runtime_panel: bool,
) -> None:
    """Start an interactive multi-turn chat session.

    Model: omit ``-m`` to use ``[intelligence] model_chat`` if set, else
    ``default_model``; ``-m smart`` is the same. Use ``--pick-model`` to open the
    engine list first (bare ``jarvis`` does this on a TTY unless
    ``JARVIS_SKIP_MODEL_PICK=1``).

    Commands during chat:
      /quit, /exit  — end session
      /clear        — clear conversation history
      /model        — show current model
      /runtime      — Ollama context + GPU offload for this session
      /help         — show available commands
      /history      — show conversation history

    Pass --voice to use microphone input (silence-detection) and hear responses
    read back via text-to-speech (kokoro local or OpenAI TTS). Pass
    --hands-free to talk without the keyboard: start with the wake word
    ("Jarvis, ...") and say "Jarvis, goodbye" to end the session.

    In both voice modes you can cut a spoken reply off by talking over it:
    Jarvis stops, and what you said becomes the next question ("stop" or
    "never mind" just silences him). Tune or disable this with
    ``[speech] barge_in`` / ``barge_in_threshold``.

    Constant background noise (fans, hum) is learned and ignored while
    listening; see ``[speech] noise_suppression`` / ``noise_margin``.
    """
    console = Console(stderr=True)
    if hands_free:
        voice_mode = True
        if not wake_word.strip():
            raise click.BadParameter("must not be empty", param_hint="--wake-word")

    config = load_config()
    bus = EventBus(record_history=False)
    from openjarvis.activity import attach_activity_recorder

    attach_activity_recorder(bus, "voice" if voice_mode else "chat")

    import dataclasses as _dc

    effective_mf = (
        _dc.replace(config.memory_files, persona_name=persona_name)
        if persona_name is not None
        else config.memory_files
    )

    # Resolve engine
    from openjarvis.engine import get_engine
    from openjarvis.intelligence import register_builtin_models

    register_builtin_models()

    # Give a local engine that is still loading its model a moment.
    resolved = get_engine(config, engine_key, wait=30.0)
    if resolved is None:
        console.print("[red]No inference engine available.[/red]")
        sys.exit(1)

    engine_name, engine = resolved
    from openjarvis.cli._model_switch import (
        interactive_pick_model,
        resolve_chat_cli_model,
        tty_wants_model_picker,
    )

    model = ""
    if tty_wants_model_picker(pick_model):
        console.print(
            "[dim]Pick a model below, or press Enter for config default "
            "(intelligence presets / default_model).[/dim]\n",
        )
        picked = interactive_pick_model(console, engine)
        if picked:
            model = picked
    if not model:
        model = resolve_chat_cli_model(
            console=console,
            config=config,
            engine=engine,
            engine_name=engine_name,
            cli_model=model_name,
            chat_variant="chat",
        )
    if not model:
        console.print("[red]No model available.[/red]")
        sys.exit(1)

    from openjarvis.cli._runtime_panel import (
        ChatRuntimeOptions,
        interactive_pick_runtime_options,
        tty_wants_runtime_panel,
    )

    if engine_name != "ollama" and (num_ctx is not None or num_gpu is not None):
        raise click.UsageError(
            "--num-ctx and --num-gpu are supported only with --engine ollama"
        )
    if engine_name == "ollama" and tty_wants_runtime_panel(skip_runtime_panel):
        runtime_opts = interactive_pick_runtime_options(
            console,
            engine_name=engine_name,
            cli_num_ctx=num_ctx,
            cli_num_gpu=num_gpu,
        )
    elif engine_name == "ollama" and (num_ctx is not None or num_gpu is not None):
        runtime_opts = ChatRuntimeOptions(num_ctx=num_ctx, num_gpu=num_gpu)
    else:
        runtime_opts = ChatRuntimeOptions()
    engine_kwargs = runtime_opts.to_engine_kwargs(engine_name=engine_name)

    # Interactive chat is a first-class tool execution path. Apply the same
    # configured engine guardrails, RBAC, rate limiting, and audit bus as ask,
    # serve, and the SDK before constructing any agent.
    from openjarvis.security import setup_security

    security = setup_security(config, engine, bus)
    engine = security.engine

    # Resolve agent (optional)
    agent = None
    approvals = None
    mcp_clients: list = []
    context = click.get_current_context()
    context.call_on_close(lambda: _close_mcp_clients(mcp_clients))
    agent_key = agent_name or config.agent.default_agent
    if agent_key and agent_key != "none":
        try:
            import openjarvis.agents  # noqa: F401 — trigger registration
            from openjarvis.core.registry import AgentRegistry

            if AgentRegistry.contains(agent_key):
                agent_cls = AgentRegistry.get(agent_key)
                kwargs: dict = {"bus": bus}

                if getattr(agent_cls, "accepts_tools", False):
                    tool_names_list = resolve_tool_names(
                        tools,
                        getattr(config.tools, "enabled", None),
                        getattr(config.agent, "tools", None),
                    )
                    tool_instances = []
                    if tool_names_list:
                        import openjarvis.tools  # noqa: F401 — trigger registration
                        from openjarvis.core.registry import ToolRegistry
                        from openjarvis.tools._stubs import BaseTool

                        for tname in tool_names_list:
                            if ToolRegistry.contains(tname):
                                tcls = ToolRegistry.get(tname)
                                if isinstance(tcls, type) and issubclass(
                                    tcls, BaseTool
                                ):
                                    from openjarvis.tools._paths import file_tool_kwargs

                                    tool_instances.append(
                                        tcls(**file_tool_kwargs(tname, config))
                                    )
                                elif isinstance(tcls, BaseTool):
                                    tool_instances.append(tcls)
                    mcp_tools, mcp_clients = _load_mcp_tools(
                        config, tool_names_list, tool_instances, console
                    )
                    tool_instances.extend(mcp_tools)
                    if tool_instances:
                        kwargs["tools"] = tool_instances
                    kwargs["max_turns"] = config.agent.max_turns

                    def _confirm(prompt: str) -> bool:
                        # Resolved at call time: the voice session is created
                        # after the agent. Voice approval is deny-by-default.
                        if voice_mode and voice_session is not None:
                            # A cancelled turn's agent finishes before the
                            # next turn starts, so this is the asking turn.
                            turn = spoken_turn
                            if turn is None:
                                return confirm_by_voice(prompt, console, voice_session)
                            if turn.cancelled:
                                return False
                            # Let the answer so far finish first: the question
                            # needs the speakers and the mic to itself.
                            if not turn.wait_until_quiet():
                                console.print(
                                    "[yellow]Denied: Jarvis was still speaking, so "
                                    "the question could not be asked safely.[/yellow]"
                                )
                                return False
                            if turn.cancelled:
                                return False
                            approved = confirm_by_voice(prompt, console, voice_session)
                            return approved and not turn.cancelled
                        console.print(
                            f"[yellow]Confirm:[/yellow] {_safe_rich_label(prompt)} "
                            r"\[y/N] ",
                            end="",
                        )
                        ans = input().strip().lower()
                        return ans in ("y", "yes")

                    kwargs["interactive"] = True
                    from openjarvis.tools.user_approval import UserConfirmation

                    def _preapproved(prompt: str) -> None:
                        console.print(
                            "[dim]Already approved for this request: "
                            f"{_safe_rich_label(prompt)}[/dim]"
                        )

                    approvals = UserConfirmation(_confirm, on_preapproved=_preapproved)
                    kwargs["confirm_callback"] = approvals

                from openjarvis.security.runtime import agent_security_kwargs

                kwargs.update(
                    agent_security_kwargs(
                        agent_cls,
                        capability_policy=security.capability_policy,
                        rate_limiter=security.rate_limiter,
                        agent_id=agent_key,
                    )
                )

                import inspect as _inspect

                if (
                    "prompt_builder"
                    in _inspect.signature(agent_cls.__init__).parameters
                ):
                    from openjarvis.prompt.builder import SystemPromptBuilder

                    kwargs["prompt_builder"] = SystemPromptBuilder(
                        agent_template=config.agent.default_system_prompt or "",
                        memory_files_config=effective_mf,
                        system_prompt_config=config.system_prompt,
                    )

                agent = agent_cls(engine, model, **kwargs)
                from openjarvis.security.runtime import wire_agent_security

                wire_agent_security(
                    agent,
                    bus=bus,
                    capability_policy=security.capability_policy,
                    rate_limiter=security.rate_limiter,
                    agent_id=agent_key,
                )
                if agent is not None and engine_kwargs:
                    # Agents like NativeReActAgent do not accept engine_options
                    # in __init__; session opts live on BaseAgent._engine_options.
                    setattr(agent, "_engine_options", dict(engine_kwargs))
                if agent is not None:
                    # Prime the engine's prompt cache while the user types.
                    from openjarvis.agents.warmup import warm_up_in_background

                    warm_up_in_background(agent)
                    try:
                        from openjarvis.snapshot.service import (
                            start_snapshot_service,
                        )

                        start_snapshot_service(config)
                    except Exception as snap_exc:
                        logging.getLogger("openjarvis.snapshot").warning(
                            "snapshot service failed to start: %s",
                            type(snap_exc).__name__,
                        )
        except Exception as exc:
            console.print(
                f"[yellow]Agent '{_safe_rich_label(agent_key)}' failed: "
                f"{escape(str(exc))}[/yellow]"
            )
            # Chat falls back to the bare engine; don't keep MCP servers open.
            _close_mcp_clients(mcp_clients)
            mcp_clients = []

    # Keep voice state outside the core chat path so picker/runtime changes can
    # be layered independently. Loaded speech models live for this session.
    voice_session = VoiceSession(config) if voice_mode else None
    if voice_session is not None and sys.stdin.isatty():
        # Overlap model loading with the user's first utterance instead of
        # paying for it inside the first turn.
        voice_session.warm_up()

    # Print banner
    voice_hint = (
        "  [magenta]Voice mode ON[/magenta] — type normally, or press Enter "
        "to speak; silence stops recording.\n"
        if voice_mode
        else ""
    )
    console.print(
        f"[green bold]OpenJarvis Chat[/green bold]\n"
        f"  Engine: [cyan]{_safe_rich_label(engine_name)}[/cyan]  "
        f"Model: [cyan]{_safe_rich_label(model)}[/cyan]"
        f"  Agent: [cyan]{_safe_rich_label(agent_key or 'direct')}[/cyan]\n"
        f"  Runtime: [cyan]{runtime_opts.summary(engine_name=engine_name)}[/cyan]\n"
        f"{voice_hint}"
        f"  Type /help for commands, /quit to exit.\n",
    )

    # Background-work status banner (disappears after first user message)
    from openjarvis.cli._bg_state import get_status
    from openjarvis.cli._chat_banner import render_startup_banner

    _banner = render_startup_banner(get_status())
    if _banner:
        console.print(f"[dim cyan]{_banner}[/dim cyan]")

    # Completion-notification dispatcher (fires once per task per session)
    from openjarvis.cli._chat_notifications import NotificationDispatcher

    _notifications = NotificationDispatcher(get_status())

    # Automatic long-term memory — extracts durable facts in the background.
    memory_service = None
    try:
        from openjarvis.memory import build_memory_service

        memory_service = build_memory_service(config, engine, model, event_bus=bus)
        if memory_service is not None:
            context.call_on_close(memory_service.stop)
            memory_service.start()
            console.print("[dim]  Memory: active[/dim]")
    except Exception as exc:
        console.print(f"[yellow]Memory service unavailable: {exc}[/yellow]")
        memory_service = None

    # The document backend and automatic fact store are separate persistence
    # mechanisms. Context injection combines both at read time so facts from
    # previous sessions are immediately available without a manual index step.
    memory_backend = None
    if config.agent.context_from_memory:
        from openjarvis.cli.ask import _get_memory_backend

        memory_backend = _get_memory_backend(config)

    # Conversation state
    if not system_prompt:
        from openjarvis.prompt.builder import SystemPromptBuilder

        builder = SystemPromptBuilder(
            agent_template=config.agent.default_system_prompt or "",
            memory_files_config=effective_mf,
            system_prompt_config=config.system_prompt,
        )
        system_prompt = builder.build()

    from openjarvis.snapshot.pin import ConversationPin

    pin = ConversationPin()
    history: List[Message] = []
    if system_prompt:
        history.append(Message(role=Role.SYSTEM, content=system_prompt))

    # What the user said over the last spoken reply (barge-in) is answered
    # next, without waiting for the wake word or the Enter key.
    pending_voice_input: object = None
    # The voice turn whose answer is being spoken (read by the approval
    # callback on the agent's thread).
    spoken_turn: Optional[_SpokenReply] = None

    # REPL loop
    while True:
        for note in _notifications.diff(get_status()):
            console.print(f"[dim cyan]{note}[/dim cyan]")

        if voice_mode:
            assert voice_session is not None
            if pending_voice_input is not None:
                result, pending_voice_input = pending_voice_input, None
            elif hands_free:
                result = listen_hands_free(console, voice_session, wake_word)
            else:
                result = read_voice_input(console, voice_session)
            if result is VOICE_EXIT:
                console.print("\n[dim]Goodbye![/dim]")
                break
            if result is None:
                continue  # nothing heard, loop again
            user_input = result
        else:
            user_input = _read_input()
            if user_input is None:
                console.print("\n[dim]Goodbye![/dim]")
                break
            user_input = user_input.strip()
            if not user_input:
                continue

        # Handle slash commands
        cmd = user_input.lower()
        if cmd in ("/quit", "/exit", "/q"):
            console.print("[dim]Goodbye![/dim]")
            break
        elif cmd == "/clear":
            pin = ConversationPin()
            history = []
            if system_prompt:
                history.append(Message(role=Role.SYSTEM, content=system_prompt))
            console.print("[dim]History cleared.[/dim]")
            continue
        elif cmd == "/model":
            console.print(
                f"Model: [cyan]{_safe_rich_label(model)}[/cyan]  "
                f"Engine: [cyan]{_safe_rich_label(engine_name)}[/cyan]"
            )
            continue
        elif cmd == "/runtime":
            console.print(
                f"Runtime: [cyan]{runtime_opts.summary(engine_name=engine_name)}[/cyan]"
            )
            if engine_kwargs:
                console.print(f"  engine kwargs: {engine_kwargs}")
            continue
        elif cmd == "/help":
            console.print(
                "[bold]Commands:[/bold]\n"
                "  /quit, /exit  — end session\n"
                "  /clear        — clear conversation\n"
                "  /model        — show model info\n"
                "  /runtime      — Ollama context + GPU offload for this session\n"
                "  /history      — show conversation\n"
                "  /help         — this message"
            )
            continue
        elif cmd == "/history":
            if not history:
                console.print("[dim]No history yet.[/dim]")
            else:
                for msg in history:
                    role_str = msg.role if isinstance(msg.role, str) else msg.role.value
                    role = role_str.upper()
                    console.print(f"[bold]{role}:[/bold] {msg.content[:200]}")
            continue

        # Add user message
        history.append(Message(role=Role.USER, content=user_input))

        generation_history = history
        agent_context_message = None
        if config.agent.context_from_memory:
            try:
                from openjarvis.memory import load_configured_facts
                from openjarvis.tools.storage.context import (
                    ContextConfig,
                    inject_context,
                )

                if memory_service is not None and hasattr(memory_service, "list_facts"):
                    facts = memory_service.list_facts()
                else:
                    facts = load_configured_facts(config)
                ctx_cfg = ContextConfig(
                    top_k=config.memory.context_top_k,
                    min_score=config.memory.context_min_score,
                    max_context_tokens=config.memory.context_max_tokens,
                )
                context_messages = inject_context(
                    user_input,
                    [] if agent is not None else history,
                    memory_backend,
                    config=ctx_cfg,
                    facts=facts,
                )
                if agent is not None:
                    if context_messages:
                        agent_context_message = context_messages[0]
                else:
                    generation_history = context_messages
            except Exception:
                logger.debug("Failed to inject memory context", exc_info=True)

        # Generate response even when optional memory context is unavailable.
        try:
            interrupted_by = None
            spoken_while_written = False
            if agent is not None:
                from openjarvis.agents._stubs import AgentContext

                agent_context = AgentContext()
                if agent_context_message is not None:
                    agent_context.conversation.add(agent_context_message)
                for msg in history[:-1]:
                    if msg.role != Role.SYSTEM:
                        agent_context.conversation.add(msg)
                if voice_mode:
                    # Spoken while the agent is still writing it; the
                    # Markdown is printed as soon as the agent is done.
                    assert voice_session is not None
                    _finish_previous_turn(spoken_turn, console)
                    spoken_turn = _SpokenReply()
                    response, interrupted_by = _speak_agent_turn(
                        lambda: _run_agent_turn(
                            agent, pin, user_input, agent_context, approvals
                        ),
                        spoken_turn,
                        console,
                        voice_session,
                        wake_word=wake_word if hands_free else None,
                    )
                    spoken_while_written = True
                else:
                    agent_started = time.monotonic()
                    response = _run_agent_turn(
                        agent, pin, user_input, agent_context, approvals
                    )
                    logger.info(
                        "Agent %.2fs (%s turns)",
                        time.monotonic() - agent_started,
                        getattr(response, "turns", "?"),
                    )
                content = (
                    response.content if hasattr(response, "content") else str(response)
                )
            else:
                result = engine.generate(
                    generation_history,
                    model=model,
                    **engine_kwargs,
                )
                content = (
                    result.get("content", "")
                    if isinstance(result, dict)
                    else str(result)
                )

            history.append(Message(role=Role.ASSISTANT, content=content))
            if not spoken_while_written:
                console.print()
                console.print(Markdown(content))
                console.print()
                if voice_mode:
                    assert voice_session is not None
                    interrupted_by = speak(
                        content,
                        console,
                        voice_session,
                        interruptible=True,
                        wake_word=wake_word if hands_free else None,
                    )

            publish_completed_exchange(
                bus,
                user_input,
                content,
                source="cli.chat",
            )
            if interrupted_by:
                pending_voice_input = interruption_command(
                    interrupted_by, wake_word if hands_free else None
                )
        except KeyboardInterrupt:
            console.print("\n[dim]Generation interrupted.[/dim]")
        except Exception as exc:
            console.print(f"\n[red]Error: {exc}[/red]\n")


__all__ = ["chat"]
