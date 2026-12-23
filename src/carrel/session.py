"""The chats: Claude Code sessions in the library, kept on the server, reached through WebSockets.

A chat outlives the socket that started it. Its messages are numbered and kept, so a page
that reloads, opens another paper, or wakes after the tablet slept attaches again and
catches up from the last number it saw. A chat whose prompt cache has expired is closed;
its transcript stays, and the next question resumes it.

Claude Code runs through the Agent SDK with its default tools, as in the terminal and VS
Code. What it may do without asking is set by two things, both passed as one settings layer:

- Permission rules: reading in the library and the PDFs (Claude Code's default for the
  session's folders), web search and fetch, `paperlib`, and writing notes.
- The sandbox around Bash: a command runs without asking when it stays inside the sandbox,
  which writes only in the library, the PDFs and the engine's cache, and reaches only the
  listed domains.
- The reader's stars and tags (`catalog/reader.yaml`) are never written, by Edit or by Bash.

Anything else is put to the reader on the tablet as Allow / Deny.
"""

import asyncio
import contextlib
import dataclasses
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    RateLimitEvent,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    ToolPermissionContext,
    get_session_info,
    get_session_messages,
    list_sessions,
)

from .claude_code import ClaudeCode
from .engine import Library, Paper
from .prompt import compose, context_line, selection_block, split_question
from .settings import DEFAULT_MODEL, Settings, offered, runs, unasked
from .settings import effort as known_effort
from .settings import model as known_model
from .usage import record_permission, record_session

# How long a permission request waits for the reader before it is denied.
PERMISSION_TIMEOUT = 300

# How long the prompt cache keeps a chat after its last turn. A chat idle this long is
# closed, and a question in it reads the whole chat again at full price.
CACHE_TTL = 3600

# Closed chats kept in memory; older ones are read again from their transcripts.
KEEP_CLOSED = 20

# Claude Code's session lists (VS Code's, `claude --resume`) leave out the SDK's sessions
# ("sdk-py", "sdk-ts", "sdk-cli"); under a name of its own, carrel's chats are listed beside
# the reader's. Not "cli": Claude Code turns that into "sdk-cli" when it runs for a program.
# Like the terminal's, these sessions get the Artifact tools and the claude-code-guide agent.
ENTRYPOINT = "carrel"

# What `paperlib add` and `paperlib info` reach: arXiv's listing, API and PDFs, allowed up front.
# Any other host a sandboxed command reaches is allowed as Claude Code asks (`can_use_tool`):
# reading means fetching data and papers from wherever they are.
ALLOWED_DOMAINS = ["arxiv.org", "export.arxiv.org", "*.arxiv.org"]

# How long a reading of the plan's usage is kept before Claude Code is asked again.
USAGE_TTL = 60

log = logging.getLogger("carrel")

# Never read, whatever a session's folders are.
SECRETS = ["~/.ssh", "~/.aws", "~/.gnupg", "~/.config", "~/.netrc", "~/.claude.json"]

Send = Callable[[dict], Awaitable[None]]


def note_folders(library: Library) -> list[Path]:
    """Where a session writes without asking: the library's notes, and the reader's own
    overview notes when the library keeps them elsewhere."""
    return [folder for folder in (library.notes_dir, library.overview_dir) if folder]


def agent_settings(library: Library) -> dict:
    """The settings layer a session runs with, on top of the library's own."""
    writable = [library.root, library.pdf_root, library.cache_dir, *note_folders(library)]
    return {
        # `paperlib` runs through `uv run`, which writes to its cache on every run; the sandbox
        # lets it write only here.
        "env": {"UV_CACHE_DIR": str(library.cache_dir / "uv")},
        "permissions": {
            "allow": [
                "WebSearch",
                "WebFetch",
                "Bash(paperlib *)",
                # An absolute path in a rule starts with "//".
                *(f"Edit(/{folder}/**)" for folder in note_folders(library)),
            ],
            "deny": [f"Read({path}/**)" for path in SECRETS]
            # The reader's stars and tags are theirs alone: no agent writes them, asked or not.
            + [f"Edit(/{library.reader_file})"],
        },
        "sandbox": {
            "enabled": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": True,
            "filesystem": {
                "allowWrite": list(dict.fromkeys(str(folder) for folder in writable)),
                "denyRead": SECRETS,
                "denyWrite": [str(library.reader_file)],
            },
            "network": {"allowedDomains": ALLOWED_DOMAINS},
        },
    }


# The longest passage a question carries.
LONGEST_SELECTION = 4000


def reader_prompt(note: str) -> dict:
    """Claude Code's own system prompt, with the reader's note after it."""
    return {"type": "preset", "preset": "claude_code", "append": f"# The reader\n\n{note.strip()}"}


def to_wire(message: Any) -> dict:
    """An SDK message as JSON-ready data. The SDK's messages are dataclasses; anything else
    is passed as its repr, so a new message type is shown plainly rather than dropped."""
    if dataclasses.is_dataclass(message) and not isinstance(message, type):
        data = dataclasses.asdict(message)
    else:
        data = {"repr": repr(message)}
    return json.loads(json.dumps(data, default=str))


def history(session_id: str, directory: Path) -> list[tuple[str, dict]]:
    """A chat's transcript as the kinds the page draws: the reader's questions, the model's
    messages, and the tools' results."""
    drawn = []
    for message in get_session_messages(session_id, directory=str(directory)):
        content = (message.message or {}).get("content")
        if message.type == "assistant":
            drawn.append(("AssistantMessage", {"content": content or []}))
        elif isinstance(content, str):
            drawn.append(("Question", split_question(content)))
        elif any(block.get("type") == "tool_result" for block in content or []):
            drawn.append(("UserMessage", {"content": content}))
        else:
            text = "\n".join(block["text"] for block in content or [] if "text" in block)
            if text:
                drawn.append(("Question", split_question(text)))
    return json.loads(json.dumps(drawn, default=str))


class Session:
    """One chat. Its messages go to every page attached to it, and are kept for the next."""

    def __init__(
        self,
        library: Library,
        session_id: str | None = None,
        connect: Callable | None = None,
        extra_folders: tuple[Path, ...] = (),
        usage: "Usage | None" = None,
        clock: Callable[[], float] = time.time,
        settings: Settings | None = None,
        commands: dict | None = None,
        claude: ClaudeCode | None = None,
    ):
        self.library = library
        self.id = session_id or str(uuid.uuid4())
        # The reader's note, read when Claude Code's process starts.
        self.settings = settings or Settings()
        # The model the running process started on, the one the asking page chose; None while
        # there is no process.
        self.model: str | None = None
        # The exact version that is ("claude-opus-5-6"): what Claude Code's list says when it
        # starts, then what it says it runs.
        self.runs_on: str | None = None
        # The effort it started with, likewise; None for Claude Code's default.
        self.effort: str | None = None
        # Numbers restart when the server does; a page that saw another epoch draws anew.
        self.epoch = uuid.uuid4().hex[:8]
        # Folders the session reaches beside the library: read freely, written on asking.
        self.folders = list(dict.fromkeys([*library.outside_folders(), *extra_folders]))
        self._connect = connect or self._connect_client
        self._clock = clock
        # The plan's usage, shared by every chat; a change of a limit's state makes it stale.
        self.usage = usage if usage is not None else Usage(clock)
        # The slash commands and the models Claude Code offers, learnt when a process starts.
        self.commands = commands if commands is not None else {}
        self.claude = claude or ClaudeCode()
        self._running: tuple[str | None, str] = (None, "")  # the Claude Code last started
        self.seq = 0
        self.log: list[dict] = []
        self.subscribers: set[Send] = set()
        self.client: ClaudeSDKClient | None = None
        self.busy = False
        self.started = False  # Claude Code has a transcript for it: the next start resumes
        self.last_turn_end: float | None = None
        self.last_used = clock()
        self._relay: asyncio.Task | None = None
        self._pending: dict[str, asyncio.Future] = {}
        self._sending = asyncio.Lock()  # the relay, permission requests and attaching all send

    @classmethod
    def from_transcript(cls, library: Library, session_id: str, **kwargs) -> "Session | None":
        """A chat Claude Code ran in the library before, carrel's or the reader's own."""
        info = get_session_info(session_id, directory=str(library.root))
        if info is None:
            return None
        talk = cls(library, session_id, **kwargs)
        talk.started = True
        talk.last_turn_end = info.last_modified / 1000
        for kind, data in history(session_id, library.root):
            talk.seq += 1
            talk.log.append({"seq": talk.seq, "kind": kind, "data": data})
        return talk

    def state(self) -> dict:
        expires = self.last_turn_end + CACHE_TTL if self.last_turn_end else None
        return {
            "id": self.id,
            "epoch": self.epoch,
            "busy": self.busy,
            "live": self.client is not None,
            "model": self.model,
            "runs_on": self.runs_on,
            "effort": self.effort,
            "cache_expires_at": expires,
        }

    def expired(self) -> bool:
        return bool(self.last_turn_end) and self._clock() > self.last_turn_end + CACHE_TTL

    async def attach(self, send: Send, after: int = 0, epoch: str | None = None) -> None:
        """Sends a page the chat's state and the messages after the last it saw, then
        everything that follows."""
        if epoch != self.epoch:
            after = 0
        async with self._sending:
            await send({"kind": "Chat", "data": {**self.state(), "replay_from": after}})
            for message in self.log:
                if message["seq"] > after:
                    await send(message)
            self.subscribers.add(send)
        self.last_used = self._clock()

    def detach(self, send: Send) -> None:
        self.subscribers.discard(send)
        self.last_used = self._clock()

    async def emit(self, kind: str, data: dict, keep: bool = True) -> None:
        """Sends a message to every page attached; a kept one is numbered and replayed."""
        async with self._sending:
            message = {"kind": kind, "data": data}
            if keep:
                self.seq += 1
                message = {"seq": self.seq, **message}
                self.log.append(message)
            for send in list(self.subscribers):
                try:
                    await send(message)
                except Exception:  # that page has gone; it catches up when it is back
                    self.subscribers.discard(send)

    async def emit_state(self) -> None:
        await self.emit("Chat", self.state(), keep=False)

    async def handle(self, message: dict) -> None:
        """A message from a page."""
        match message.get("type"):
            case "ask":
                await self.ask(
                    str(message.get("text") or ""),
                    message.get("paper"),
                    message.get("page"),
                    message.get("selection"),
                    message.get("model"),
                    message.get("review"),
                    message.get("effort"),
                )
            case "permission":
                self.answer(str(message.get("id")), bool(message.get("allow")))
            case "stop":
                if self.client and self.busy:
                    await self.client.interrupt()
            case other:
                await self.emit("Error", {"message": f"unknown message type {other!r}"})

    async def ask(
        self,
        text: str,
        paper: str | None = None,
        page: int | None = None,
        selection: dict | None = None,
        model: str | None = None,
        review: str | None = None,
        effort: str | None = None,
    ) -> None:
        """A question about the paper open at `page`, or beside the review of the scope
        `review`, with what the reader selected in a paper: `selection` is {pdf, page, text}.
        `model` and `effort` are the asking page's; they are used only when the question starts
        Claude Code's process."""
        if not text.strip():
            return
        if self.busy:
            await self.emit("Error", {"message": "A turn is still running."})
            return
        self.busy = True
        self.last_used = self._clock()
        try:
            beside = self._review(review)
            found = None if beside else self._paper(paper)
            page = page if isinstance(page, int) and page > 0 else None
            question = {"text": text}
            if beside:
                question["review"] = beside
            if found:
                question |= {
                    "paper": found.title,
                    "pdf": found.pdf,
                    **({"page": page} if page else {}),
                }
            quote, block = self._selection(selection, found)
            if quote:
                question["selection"] = quote
            await self.emit("Question", question)
            await self.emit_state()
            if self.client is None:
                self.model = known_model(model, self.commands.get("models"))
                self.effort = known_effort(effort)
                self.client = await self._connect()
                await self.learn_commands(self.client)
                self.runs_on = next(
                    (m["exact"] for m in self.commands.get("models", []) if m["id"] == self.model),
                    None,
                )
                self._relay = asyncio.create_task(self._relay_messages())
            if not self.started:
                record_session(self.id)
                self.started = True
            await self.client.query(
                compose(text, context_line(found.text if found else None, page, beside) + block)
            )
        except BaseException:
            self.busy = False
            if self.client is None:
                self.model = None
                self.runs_on = None
                self.effort = None
            raise

    async def learn_commands(self, client: ClaudeSDKClient) -> None:
        info = await client.get_server_info()
        if info and isinstance(info.get("commands"), list):
            self.commands["listed"] = info["commands"]
        if info and (models := offered(info.get("models"))):
            self.commands["models"] = models
            self.commands["version"] = self._running[1]

    def _selection(self, selection: object, open_paper: Paper | None) -> tuple[dict | None, str]:
        """A selection as the question shows it, and as the prompt carries it."""
        if not isinstance(selection, dict):
            return None, ""
        text = " ".join(str(selection.get("text") or "").split())[:LONGEST_SELECTION]
        found = self._paper(selection.get("pdf"))
        if not text or not found:
            return None, ""
        page = selection.get("page")
        page = page if isinstance(page, int) and page > 0 else None
        other = open_paper is None or found.pdf != open_paper.pdf
        quote = {"text": text, "pdf": found.pdf, **({"page": page} if page else {})}
        if other:
            quote["paper"] = found.title
        return quote, selection_block(text, page, found.text if other else None)

    def _review(self, scope: object) -> str | None:
        """The file of the review of `scope`, relative to the library root, when there is one."""
        if not isinstance(scope, str) or not scope:
            return None
        review = self.library.lib.load_reviews().get(scope)
        if not review:
            return None
        main = Path(review["main"]).resolve()
        return (
            main.relative_to(self.library.root).as_posix()
            if main.is_relative_to(self.library.root)
            else str(main)
        )

    def _paper(self, pdf: str | None) -> Paper | None:
        """The paper whose PDF is open, when it is one of the library's."""
        if not pdf:
            return None
        try:
            return self.library.paper_for_pdf(pdf)
        except LookupError:
            return None

    async def _connect_client(self) -> ClaudeSDKClient:
        self._running = await asyncio.to_thread(self.claude.find)
        client = ClaudeSDKClient(self.options())
        await client.connect()
        return client

    def options(self) -> ClaudeAgentOptions:
        settings = self.settings.get()
        # What the default was in another release is not what it is in the one about to start.
        listed_by = self.commands.get("version")
        models = self.commands.get("models") if listed_by == self._running[1] else None
        # A resumed chat keeps the system prompt Claude Code recorded when it began, so a note
        # changed since then reaches only new chats.
        prompt = (
            {"system_prompt": reader_prompt(settings["note"])} if settings["note"].strip() else {}
        )
        return ClaudeAgentOptions(
            cwd=self.library.root,
            cli_path=self._running[0],
            model=runs(self.model or DEFAULT_MODEL, models),
            effort=self.effort,
            **prompt,
            add_dirs=self.folders,
            settings=json.dumps(agent_settings(self.library)),
            can_use_tool=self.can_use_tool,
            include_partial_messages=True,
            enable_file_checkpointing=True,
            env={"PAPER_LIBRARY": str(self.library.root), "CLAUDE_CODE_ENTRYPOINT": ENTRYPOINT},
            **({"resume": self.id} if self.started else {"session_id": self.id}),
        )

    async def _relay_messages(self) -> None:
        try:
            async for message in self.client.receive_messages():
                if isinstance(message, RateLimitEvent):
                    # A limit's state changed: the page reads the usage again, not a row per event.
                    self.usage.drop()
                    await self.emit("Limits", {}, keep=False)
                    continue
                if isinstance(message, SystemMessage) and message.subtype == "init":
                    # The commands bound to a terminal; the server's list does not mark them.
                    self.commands["terminal"] = message.data.get("terminal_slash_commands", [])
                    if (exact := message.data.get("model")) and exact != self.runs_on:
                        self.runs_on = exact
                        await self.emit_state()
                await self.emit(type(message).__name__, to_wire(message))
                if isinstance(message, ResultMessage):
                    self.usage.drop()  # the answer spent some of the plan; the page asks next
                    self.busy = False
                    self.last_turn_end = self._clock()
                    # The complete messages are in the log; the stream that drew them is not
                    # needed to draw the chat again.
                    async with self._sending:
                        self.log = [m for m in self.log if m["kind"] != StreamEvent.__name__]
                    await self.emit_state()
            ended = "Claude Code stopped."
        except Exception as error:
            ended = f"Claude Code stopped: {error}"
        # It ended under us: say so, do not hang. The next question starts it again.
        self._relay = None
        await self.close()
        await self.emit("Error", {"message": ended})
        await self.emit_state()

    async def can_use_tool(
        self, tool: str, tool_input: dict[str, Any], context: ToolPermissionContext
    ) -> PermissionResultAllow | PermissionResultDeny:
        """Puts a tool use the rules leave open to the reader."""
        if tool == "Bash" and not tool_input.get("dangerouslyDisableSandbox"):
            # The sandbox bounds what a command can write and reach, whatever its shape. Claude
            # Code still asks about commands it cannot check from their text ("Quoted text in
            # this command can't be checked before it runs"), which are the agent's everyday
            # `cd …; f="…"; grep … "$f"` while reading.
            record_permission(tool, tool_input, True, by="sandbox")
            return PermissionResultAllow()
        if tool == "SandboxNetworkAccess":
            # A host a sandboxed command reaches: the web is open to reading. The sandbox still
            # bounds what the command writes and reads.
            record_permission(tool, tool_input, True, by="sandbox")
            return PermissionResultAllow()
        request = context.tool_use_id or uuid.uuid4().hex
        answer = asyncio.get_running_loop().create_future()
        self._pending[request] = answer
        # Claude Code's own wording and reason, when it gives them, say why it asks.
        why = {
            key: getattr(context, key, None)
            for key in ("title", "description", "decision_reason", "blocked_path")
        }
        await self.emit(
            "PermissionRequest",
            {
                "id": request,
                "tool": tool,
                "input": tool_input,
                **{k: v for k, v in why.items() if v},
            },
        )
        try:
            allow = await asyncio.wait_for(answer, PERMISSION_TIMEOUT)
        except TimeoutError:
            allow = False
        finally:
            self._pending.pop(request, None)
        record_permission(tool, tool_input, allow)
        await self.emit("PermissionDecision", {"id": request, "allow": allow})
        if allow:
            return PermissionResultAllow()
        return PermissionResultDeny(message="The reader did not allow this.")

    def answer(self, request: str, allow: bool) -> None:
        answer = self._pending.get(request)
        if answer and not answer.done():
            answer.set_result(allow)

    async def close(self) -> None:
        """Ends Claude Code's process. The chat stays, and its next question resumes it."""
        for answer in self._pending.values():
            if not answer.done():
                answer.set_result(False)
        if self._relay:
            self._relay.cancel()
            self._relay = None
        client, self.client = self.client, None
        self.model = None
        self.runs_on = None
        self.effort = None
        self.busy = False
        if client:
            try:
                await client.disconnect()
            except Exception:
                pass


class Sessions:
    """The chats this server keeps, by id."""

    def __init__(
        self,
        library: Library,
        extra_folders: tuple[Path, ...] = (),
        connect: Callable | None = None,
        clock: Callable[[], float] = time.time,
        settings: Settings | None = None,
        claude: ClaudeCode | None = None,
    ):
        self.library = library
        self.chats: dict[str, Session] = {}
        self.usage = Usage(clock)  # the plan's usage, shared by every chat
        # The slash commands and the models, as the latest process to start offered them.
        self.commands: dict = {}
        self.claude = claude or ClaudeCode()
        self.settings = settings or Settings()
        self._made = dict(
            extra_folders=extra_folders,
            connect=connect,
            clock=clock,
            settings=self.settings,
            commands=self.commands,
            usage=self.usage,
            claude=self.claude,
        )
        self._clock = clock
        self._learning = asyncio.Lock()

    def get(self, session_id: str | None) -> Session:
        """The chat with this id: kept here, else read from its transcript, else a new one
        (under this id, when it is a valid one)."""
        if session_id in self.chats:
            return self.chats[session_id]
        made = self._made
        talk = None
        if session_id and _is_uuid(session_id):
            talk = Session.from_transcript(self.library, session_id, **made)
        talk = talk or Session(self.library, session_id if _is_uuid(session_id) else None, **made)
        self.chats[talk.id] = talk
        self._forget_closed()
        return talk

    def listing(self, limit: int = 50) -> list[dict]:
        """The chats Claude Code ran in the library, newest first, with this server's state."""
        chats = []
        for info in list_sessions(directory=str(self.library.root), limit=limit):
            first = split_question(info.first_prompt or "")
            live = self.chats.get(info.session_id)
            chats.append(
                {
                    "id": info.session_id,
                    "title": info.custom_title or first["text"][:120] or info.summary,
                    "first_question": first["text"][:300],
                    "paper": first.get("paper"),
                    "last_modified": info.last_modified / 1000,
                    "live": bool(live and live.client),
                    "busy": bool(live and live.busy),
                }
            )
        return chats

    @contextlib.asynccontextmanager
    async def _probe(self):
        """A Claude Code process started only to be asked something, which asks the model nothing."""
        probe = Session(self.library, **self._made)
        client = await probe._connect()
        try:
            yield probe, client
        finally:
            await client.disconnect()

    async def usage_now(self) -> dict:
        """The plan's usage limits (`Usage.read`), asked of a running chat's process when there
        is one, else of a probe."""

        async def ask() -> dict:
            live = next((talk.client for talk in self.chats.values() if talk.client), None)
            if live is not None:
                return await ask_usage(live)
            async with self._probe() as (_, client):
                return await ask_usage(client)

        return await self.usage.get(ask)

    async def command_list(self) -> list[dict]:
        """The slash commands a question can start with, as Claude Code offers them in the
        library: known once a chat's process has started, else from a process started to ask
        (which asks the model nothing). Those bound to a terminal, and hidden ones, are left out."""
        async with self._learning:
            if "listed" not in self.commands:
                async with self._probe() as (probe, client):
                    await probe.learn_commands(client)
        terminal = set(self.commands.get("terminal", ()))
        return [
            {
                "name": command["name"],
                "description": command.get("description", ""),
                "hint": command.get("argumentHint", ""),
            }
            for command in self.commands.get("listed", [])
            if isinstance(command, dict)
            and command.get("name")
            and not command["name"].startswith("_")
            and command["name"] not in terminal
        ]

    async def model_list(self) -> dict:
        """The models a chat can run on, as Claude Code offers them, and its version: known once a
        process of this version has started, else from one started to ask (which asks the model
        nothing). `known` is false when it could not say, and the aliases stand in."""
        _, version = await asyncio.to_thread(self.claude.find)
        async with self._learning:
            if "models" not in self.commands or self.commands["version"] not in ("", version):
                try:
                    async with self._probe() as (probe, client):
                        await probe.learn_commands(client)
                except Exception as error:
                    log.warning("could not list the models: %s", error)
        models = self.commands.get("models")
        return {
            "models": models or unasked(),
            "known": bool(models),
            "claude_code": self.commands.get("version") or version,
        }

    async def reap(self) -> None:
        """Closes the chats whose prompt cache has expired."""
        for talk in list(self.chats.values()):
            if talk.client and not talk.busy and talk.expired():
                await talk.close()
                await talk.emit_state()

    async def reap_forever(self, every: float = 60) -> None:
        while True:
            await asyncio.sleep(every)
            await self.reap()

    def _forget_closed(self) -> None:
        closed = [talk for talk in self.chats.values() if not talk.client and not talk.subscribers]
        closed.sort(key=lambda talk: talk.last_used)
        for talk in closed[: max(0, len(closed) - KEEP_CLOSED)]:
            del self.chats[talk.id]

    async def close(self) -> None:
        for talk in list(self.chats.values()):
            await talk.close()


def _is_uuid(value: str | None) -> bool:
    try:
        return bool(value) and str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


async def ask_usage(client: ClaudeSDKClient) -> dict:
    """What Claude Code's `/usage` shows, through the control request its TypeScript SDK calls
    `usage_EXPERIMENTAL_MAY_CHANGE_DO_NOT_RELY_ON_THIS_API_YET`; the Python SDK has no method
    for it. Asks the model nothing. Check it again when the SDK is bumped."""
    return await client._query._send_control_request(
        {"subtype": "get_usage", "skip_behaviors": True}, timeout=30
    )


def usage_from(reply: dict | None) -> dict:
    """The page's reading of a `get_usage` reply: the plan, and each of its limits with the
    percent used, its severity and when it resets (seconds since the epoch). Not available for
    an API key, or when the reply has no limits."""
    if not isinstance(reply, dict) or not reply.get("rate_limits_available"):
        return {"available": False}
    limits = []
    for each in (reply.get("rate_limits") or {}).get("limits") or []:
        if not isinstance(each, dict) or not each.get("kind"):
            continue
        resets = each.get("resets_at")
        try:
            resets = datetime.fromisoformat(resets).timestamp() if resets else None
        except (TypeError, ValueError):
            resets = None
        limits.append(
            {
                "kind": each["kind"],
                "percent": each.get("percent"),
                "severity": each.get("severity") or "normal",
                "resets_at": resets,
            }
        )
    return {"available": bool(limits), "plan": reply.get("subscription_type"), "limits": limits}


class Usage:
    """The plan's usage limits, read from Claude Code at most once a minute (`USAGE_TTL`); asks
    that come together share one reading."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._clock = clock
        self._read: dict | None = None
        self._at = 0.0
        self._lock = asyncio.Lock()

    def drop(self) -> None:
        """Forget the reading: the next ask reads again."""
        self._read = None

    async def get(self, ask: Callable[[], Awaitable[dict]]) -> dict:
        async with self._lock:
            if self._read is None or self._clock() - self._at > USAGE_TTL:
                try:
                    reply = await ask()
                except Exception as error:
                    log.warning("could not read the plan's usage: %s", error)
                    reply = None
                self._read = usage_from(reply)
                self._at = self._clock()
            return self._read
