"""A model on a connection, as SPARK's synchronous orchestrators call it.

SPARK's orchestrators (the conversation manager, debates, panels, sub-agents,
scheduled actions, knowledge graph builds, compaction) are synchronous, run on
worker threads, and speak SPARK's own transcript format: messages as
``{"role", "content"}`` with text, ``tool_use``, ``tool_result`` and image blocks,
and a response dictionary with ``content``, ``stop_reason``, ``usage``,
``tool_use`` and ``content_blocks``. That format is what SPARK stores, so it stays.

:class:`ConnectionService` maps one call in that format to a conduit
``ModelRequest`` on the connection's provider, and conduit's stream back. Every
call goes through the sync facade on the process's conduit loop
(:class:`conduit.LoopThread`): never from the loop's own thread, which the facade
refuses (``FacadeError``) rather than deadlocking. Text is passed to the caller's
stream callback as it arrives, on the caller's thread.

A call is attributed (:class:`spark.connections.usage.Attribution`) before it is
made, so conduit's ``model_call_finished`` event becomes a usage record for the
right user, connection, model and task. conduit's refusals (an undeclared model,
a model outside the connection's residency policy, an output budget above the
model's limit) surface as :class:`ModelRefused` carrying conduit's reason.

On the deployment's managed connection (MP14, MP15) a rejected call may mean the
provider has suspended the account's access to Amazon Bedrock (its AWS Budgets
action denies the task role). conduit reports every rejection alike, without the
AWS error code, so the service asks Bedrock once more with an empty request
(:func:`access_denied`): IAM refuses a denied role before it looks at the request,
so ``AccessDeniedException`` means suspended, while a usable role gets a validation
error and nothing is billed. The answer is kept for five minutes. A suspended
connection raises :class:`ProviderSuspended`, and the plan meter is told
(:func:`spark.usage.plan.suspended`: the plan documents are read soon, and it is
audited). Other connections and other failures are unchanged.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any, Final, Protocol

from conduit import (
    CacheBreakpoint,
    ConduitError,
    ConfigurationError,
    FacadeError,
    ImageBlock,
    LoopThread,
    Message,
    MeteredProvider,
    ModelEntry,
    ModelRequest,
    ProviderError,
    ProviderFailure,
    ProviderStateBlock,
    ProviderStateReported,
    StreamStopped,
    TextBlock,
    TextDelta,
    ToolCallFinished,
    ToolResultBlock,
    ToolSpec,
    ToolUseBlock,
    Usage,
)
from conduit.core.types import TOOL_NAME_PATTERN

from spark.connections.refs import ModelRef
from spark.connections.usage import Attribution, UsageSink
from spark.core.reasoning import block_reasoning

__all__ = [
    "ConnectionService",
    "ModelCallFailed",
    "ProviderSuspended",
    "access_denied",
    "ModelRefused",
    "ModelUnavailable",
    "ServiceHost",
]

logger = logging.getLogger(__name__)

#: Retries of a call the provider could not serve (unavailable or timed out), made
#: only before any of its output reached the caller.
_RETRIES: Final = 2
_RETRY_DELAY_S: Final = 2.0
_MEDIA_TYPES: Final = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


class ModelUnavailable(RuntimeError):
    """The chosen connection or model cannot be used now (not configured, disabled, or failed
    to start)."""


class ModelRefused(RuntimeError):
    """conduit refused the call before reaching the provider; the message is conduit's reason."""


class ModelCallFailed(RuntimeError):
    """The provider failed the call (unavailable, timed out, rejected or refused)."""

    def __init__(self, failure: ProviderFailure) -> None:
        self.failure = failure
        reasons = {
            ProviderFailure.UNAVAILABLE: (
                "the model provider is unavailable (it may be rate limited or down)"
            ),
            ProviderFailure.TIMEOUT: "the model provider timed out",
            ProviderFailure.REJECTED: (
                "the model provider rejected the request (check the connection's "
                "credentials and the model)"
            ),
            ProviderFailure.REFUSED: "the model declined to answer",
            ProviderFailure.PROTOCOL: "the model provider's response was malformed",
        }
        super().__init__(reasons.get(failure, f"the model call failed ({failure.value})"))


class ProviderSuspended(ModelCallFailed):
    """The provider has suspended the managed connection (Bedrock denies its role, MP15)."""

    def __init__(self, connection_name: str) -> None:
        super().__init__(ProviderFailure.REJECTED)
        self.args = (
            f"{connection_name} has been suspended by your provider. "
            "Ask your administrator to contact your provider.",
        )

    def __str__(self) -> str:
        return str(self.args[0])


#: How long a probe's answer is kept, per connection and model.
PROBE_SECONDS: Final = 300.0
_probe_lock = threading.Lock()
_probed: dict[tuple[str, str], tuple[float, bool]] = {}


def _bedrock_runtime(region: str) -> Any:
    import boto3

    return boto3.client("bedrock-runtime", region_name=region or None)


#: Builds the Bedrock runtime client a probe uses (the task role's credentials).
probe_client: Callable[[str], Any] = _bedrock_runtime


def access_denied(region: str, model_id: str) -> bool:
    """Whether Bedrock refuses the role outright for ``model_id`` in ``region``.

    One request with an empty body: a denied role gets ``AccessDeniedException``
    before the request is read; an allowed one gets a validation error, unbilled.
    """
    try:
        probe_client(region).invoke_model(
            modelId=model_id, body=b"{}", contentType="application/json", accept="application/json"
        )
    except Exception as exc:  # noqa: BLE001 - only the error code matters
        response = getattr(exc, "response", None)
        code = response.get("Error", {}).get("Code") if isinstance(response, dict) else None
        return code == "AccessDeniedException"
    return False


def forget_probes() -> None:
    """Drop every kept probe answer (tests)."""
    with _probe_lock:
        _probed.clear()


class ServiceHost(Protocol):
    """What a service needs from the connection runtime."""

    @property
    def loop(self) -> LoopThread: ...

    @property
    def usage(self) -> UsageSink | None: ...

    @property
    def timeout(self) -> float: ...

    def provider(self, connection_id: str) -> MeteredProvider: ...

    def entry(self, ref: ModelRef) -> ModelEntry: ...

    def connection_name(self, connection_id: str) -> str: ...

    def access_info(self, connection_id: str) -> str: ...

    def listed_models(self, connection_id: str) -> list[dict[str, Any]]: ...


# -- Tool names -----------------------------------------------------------------------


def _alias(name: str) -> str:
    """A tool name conduit accepts, the same for the same name every time."""
    if re.fullmatch(TOOL_NAME_PATTERN, name):
        return name
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", name)[:40] or "tool"
    digest = hashlib.sha256(name.encode("utf-8")).hexdigest()[:10]
    return f"t_{safe}_{digest}"


class _Names:
    """Tool names as SPARK knows them, and as conduit is sent them."""

    def __init__(self) -> None:
        self._back: dict[str, str] = {}

    def out(self, name: str) -> str:
        alias = _alias(name)
        self._back[alias] = name
        return alias

    def back(self, alias: str) -> str:
        return self._back.get(alias, alias)


# -- SPARK's format to conduit's -----------------------------------------------------


def _b64(value: Any) -> bytes | None:
    if not isinstance(value, str):
        return None
    try:
        return base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        return None


def _text_parts(content: Any) -> tuple[TextBlock | ImageBlock, ...]:
    """A tool result's content as conduit blocks."""
    if content is None:
        return ()
    if isinstance(content, str):
        return (TextBlock(text=content),)
    blocks: list[TextBlock | ImageBlock] = []
    if isinstance(content, list):
        for item in content:
            if isinstance(item, str):
                blocks.append(TextBlock(text=item))
            elif isinstance(item, Mapping):
                if item.get("type") == "image":
                    image = _image(item)
                    if image is not None:
                        blocks.append(image)
                else:
                    blocks.append(TextBlock(text=str(item.get("text", ""))))
        return tuple(blocks)
    return (TextBlock(text=str(content)),)


def _image(block: Mapping[str, Any]) -> ImageBlock | None:
    source = block.get("source")
    if not isinstance(source, Mapping) or source.get("type") != "base64":
        return None
    media_type = source.get("media_type")
    data = _b64(source.get("data"))
    if media_type not in _MEDIA_TYPES or data is None:
        return None
    return ImageBlock(media_type=media_type, data=data)


def _blocks(content: Any, role: str, names: _Names) -> list[Any]:
    if isinstance(content, str):
        return [TextBlock(text=content)] if content else []
    blocks: list[Any] = []
    for item in content if isinstance(content, list) else ():
        if isinstance(item, str):
            if item:
                blocks.append(TextBlock(text=item))
            continue
        if not isinstance(item, Mapping):
            continue
        kind = item.get("type")
        if kind == "text":
            text = str(item.get("text", ""))
            if text:
                blocks.append(TextBlock(text=text))
        elif kind == "tool_use":
            raw_input = item.get("input")
            blocks.append(
                ToolUseBlock(
                    id=str(item.get("id", "")),
                    name=names.out(str(item.get("name", ""))),
                    input=dict(raw_input) if isinstance(raw_input, Mapping) else {},
                )
            )
        elif kind == "tool_result":
            blocks.append(
                ToolResultBlock(
                    tool_use_id=str(item.get("tool_use_id", "")),
                    content=_text_parts(item.get("content")),
                    is_error=bool(item.get("is_error", False)),
                )
            )
        elif kind == "image":
            image = _image(item)
            if image is not None:
                blocks.append(image)
        elif kind == "provider_state" and role == "assistant":
            payload = _b64(item.get("payload"))
            if payload is not None:
                blocks.append(
                    ProviderStateBlock(
                        provider_kind=str(item.get("provider_kind", "")),
                        state_type=str(item.get("state_type", "")),
                        payload=payload,
                    )
                )
    return blocks


def to_messages(messages: Sequence[Mapping[str, Any]], names: _Names) -> tuple[Message, ...]:
    """SPARK's messages as conduit's. Empty messages are left out."""
    converted: list[Message] = []
    for message in messages:
        role = message.get("role")
        if role not in ("user", "assistant"):
            continue
        blocks = _blocks(message.get("content"), str(role), names)
        if blocks:
            converted.append(Message(role=role, content=tuple(blocks)))
    return tuple(converted)


def _with_history_point(
    messages: tuple[Message, ...], *, cache: bool, turn_context: str | None
) -> tuple[Message, ...]:
    """``messages`` with cache breakpoints in the history (when ``cache``) and the turn's
    own context after them, as the last text of the last user message.

    One breakpoint ends the history: the next call of the tool loop, and the next turn,
    send it again unchanged and read it from the cache. When the history ends with an
    assistant message and the user's reply to it (a tool call and its results, or an
    answer and the next question), a second breakpoint ends the history as the call
    before this one sent it, so this call reads that call's entry even where the
    provider does not look back from the last breakpoint. With the tools and system
    breakpoints that makes four at most, the limit of Bedrock and Anthropic.

    The turn context (date and time, retrieved context) changes from turn to turn and so
    stays after the breakpoints, outside the cached prefix. It is added only to the
    request, never to the caller's messages. Without ``cache`` no breakpoint is placed;
    the context still comes last.
    """
    if not messages:
        return messages
    if cache and len(messages) >= 3 and [m.role for m in messages[-2:]] == ["assistant", "user"]:
        before = messages[-3]
        messages = (
            *messages[:-3],
            Message(role=before.role, content=(*before.content, CacheBreakpoint())),
            *messages[-2:],
        )
    tail: tuple[Any, ...] = (CacheBreakpoint(),) if cache else ()
    context: tuple[Any, ...] = (TextBlock(text=turn_context),) if turn_context else ()
    last = messages[-1]
    if last.role == "user":
        return (*messages[:-1], Message(role="user", content=(*last.content, *tail, *context)))
    ended = (*messages[:-1], Message(role=last.role, content=(*last.content, *tail)))
    if context:
        return (*ended, Message(role="user", content=context))
    return ended


def to_tools(tools: Sequence[Mapping[str, Any]] | None, names: _Names) -> tuple[ToolSpec, ...]:
    specs: list[ToolSpec] = []
    for tool in tools or ():
        schema = tool.get("inputSchema") or tool.get("input_schema") or {}
        schema = dict(schema) if isinstance(schema, Mapping) else {}
        schema.setdefault("type", "object")
        specs.append(
            ToolSpec(
                name=names.out(str(tool.get("name", ""))),
                description=str(tool.get("description", "") or ""),
                input_schema=schema,
            )
        )
    return tuple(specs)


# -- conduit's stream to SPARK's response --------------------------------------------


@dataclass
class _Collected:
    blocks: list[dict[str, Any]]
    text: list[str]
    tool_uses: list[dict[str, Any]]
    stop: StreamStopped | None = None
    usage: Usage | None = None
    streamed: bool = False

    def flush(self) -> None:
        if self.text:
            self.blocks.append({"type": "text", "text": "".join(self.text)})
            self.text.clear()


def _response(collected: _Collected) -> dict[str, Any]:
    collected.flush()
    usage = collected.usage or Usage.zero()
    text = "".join(b["text"] for b in collected.blocks if b["type"] == "text")
    stop = collected.stop.stop_reason.value if collected.stop is not None else "end_turn"
    return {
        "content": text,
        "stop_reason": stop,
        "usage": {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_input_tokens": usage.cache_read_tokens,
            "cache_creation_input_tokens": usage.cache_write_tokens,
        },
        "tool_use": collected.tool_uses or None,
        "content_blocks": collected.blocks,
    }


def _estimate(text: str) -> int:
    try:
        import tiktoken

        return len(tiktoken.get_encoding("cl100k_base").encode(text))
    except Exception:  # noqa: BLE001 - an estimate is enough
        return len(text) // 4


class ConnectionService:
    """One model on one connection, called synchronously. Cheap to make: one per turn."""

    def __init__(
        self,
        host: ServiceHost,
        ref: ModelRef,
        *,
        attribution: Attribution | None = None,
    ) -> None:
        self._host = host
        self._ref = ref
        self._attribution = attribution

    # -- what SPARK's orchestrators ask ---------------------------------------------

    @property
    def ref(self) -> ModelRef:
        return self._ref

    @property
    def current_model(self) -> str:
        return str(self._ref)

    @property
    def attribution(self) -> Attribution | None:
        return self._attribution

    def get_provider_name(self) -> str:
        return self._host.connection_name(self._ref.connection_id)

    def get_access_info(self) -> str:
        return self._host.access_info(self._ref.connection_id)

    def list_available_models(self) -> list[dict[str, Any]]:
        return self._host.listed_models(self._ref.connection_id)

    def set_model(self, model: str) -> None:
        """Use ``model`` (a connection and model, or a model on this connection) from now on."""
        parsed = ModelRef.parse(model)
        self._ref = parsed if parsed is not None else ModelRef(self._ref.connection_id, model)

    def supports_streaming(self) -> bool:
        return True

    def count_tokens(self, text: str) -> int:
        return _estimate(text)

    def get_rate_limits(self) -> dict[str, Any] | None:
        return None

    def attributed(self, attribution: Attribution | None) -> ConnectionService:
        """The same model, its calls billed as ``attribution`` says."""
        return ConnectionService(self._host, self._ref, attribution=attribution)

    def with_source(self, source: str) -> ConnectionService:
        """The same model and user, recorded under another task (compaction, say)."""
        if self._attribution is None:
            return self.attributed(None)
        return self.attributed(replace(self._attribution, source=source))

    # -- the call ---------------------------------------------------------------------

    def _request(
        self,
        messages: Sequence[Mapping[str, Any]],
        *,
        max_tokens: int,
        temperature: float | None,
        tools: Sequence[Mapping[str, Any]] | None,
        system: str | None,
        prompt_caching: bool,
        names: _Names,
        correlation: str | None,
        entry: ModelEntry,
        turn_context: str | None = None,
    ) -> ModelRequest:
        limit = entry.output_limit or max_tokens
        system_blocks: tuple[TextBlock | CacheBreakpoint, ...] = ()
        if system:
            system_blocks = (TextBlock(text=system),)
            if prompt_caching:
                system_blocks += (CacheBreakpoint(),)
        specs = to_tools(tools, names)
        return ModelRequest(
            model=self._ref.model_id,
            system=system_blocks,
            messages=_with_history_point(
                to_messages(messages, names), cache=prompt_caching, turn_context=turn_context
            ),
            tools=specs,
            cache_tools=bool(prompt_caching and specs),
            max_output_tokens=max(1, min(int(max_tokens), limit)),
            temperature=temperature,
            timeout_s=min(self._host.timeout, 3_600),
            correlation_id=correlation,
            task_class=self._attribution.source if self._attribution is not None else None,
        )

    def invoke_model(
        self,
        messages: list[dict[str, Any]],
        *,
        max_tokens: int = 4096,
        temperature: float = 0.7,
        tools: list[dict[str, Any]] | None = None,
        system: str | None = None,
        stream_callback: Callable[[str], Any] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Call the model and return SPARK's response dictionary.

        Raises :class:`ModelUnavailable`, :class:`ModelRefused` (conduit's reason) or
        :class:`ModelCallFailed`. A call the provider could not serve is retried
        (twice, with a short wait) only while none of its output has reached the caller;
        reasoning passed to ``reasoning_callback`` counts as output.

        With ``prompt_caching`` the request caches the tools, the system prompt and the
        history (breakpoints as :func:`_with_history_point` places them). ``turn_context``, when given, is this turn's
        own context (date and time, retrieved context): it follows the history's
        breakpoint as the last text of the last user message, so it is never part of the
        cached prefix, and it is never added to ``messages``.

        ``reasoning_callback(text)``, when given, is called with each reasoning block's
        readable text as conduit reports it, before the answer that follows it streams.
        """
        if self._host.loop.on_loop_thread():
            # Code on conduit's loop (an event sink, a tool executor) awaits the async API;
            # the sync facade would wait on itself. Refused before any stream is made.
            raise FacadeError(
                "a model service was called on conduit's own loop thread; await the async "
                "API there instead"
            )
        provider = self._host.provider(self._ref.connection_id)
        try:
            entry = self._host.entry(self._ref)
        except ConduitError as refused:
            raise ModelRefused(str(refused)) from None
        usage = self._host.usage
        correlation = (
            usage.attribute(self._attribution)
            if usage is not None and self._attribution is not None
            else None
        )
        names = _Names()
        try:
            request = self._request(
                messages,
                max_tokens=max_tokens,
                temperature=temperature,
                tools=tools,
                system=system,
                prompt_caching=bool(kwargs.get("prompt_caching", False)),
                names=names,
                correlation=correlation,
                entry=entry,
                turn_context=kwargs.get("turn_context"),
            )
            attempt = 0
            while True:
                collected = _Collected(blocks=[], text=[], tool_uses=[])
                try:
                    self._stream(
                        provider,
                        request,
                        collected,
                        names,
                        stream_callback,
                        kwargs.get("reasoning_callback"),
                    )
                    return _response(collected)
                except ProviderError as error:
                    transient = error.failure in (
                        ProviderFailure.UNAVAILABLE,
                        ProviderFailure.TIMEOUT,
                    )
                    if transient and not collected.streamed and attempt < _RETRIES:
                        attempt += 1
                        logger.warning(
                            "Model call on %s failed (%s); retrying (%d of %d)",
                            self._ref.connection_id,
                            error.failure.value,
                            attempt,
                            _RETRIES,
                        )
                        time.sleep(_RETRY_DELAY_S * attempt)
                        continue
                    if error.failure is ProviderFailure.REJECTED and self._suspended():
                        raise ProviderSuspended(self.get_provider_name()) from None
                    raise ModelCallFailed(error.failure) from None
                except ConfigurationError as refused:
                    raise ModelRefused(str(refused)) from None
        finally:
            if usage is not None and correlation is not None:
                usage.release(correlation)

    def _suspended(self) -> bool:
        """Whether this rejected call means the provider suspended the managed connection."""
        find = getattr(self._host, "connection", None)
        connection = find(self._ref.connection_id) if callable(find) else None
        if connection is None or not getattr(connection, "managed", False):
            return False
        key = (self._ref.connection_id, self._ref.model_id)
        now = time.monotonic()
        with _probe_lock:
            kept = _probed.get(key)
        if kept is not None and now - kept[0] < PROBE_SECONDS:
            denied = kept[1]
        else:
            denied = access_denied(str(connection.region or ""), self._ref.model_id)
            with _probe_lock:
                _probed[key] = (now, denied)
        if denied:
            from spark.usage import plan

            logger.warning(
                "Amazon Bedrock refused the managed connection %s: suspended by the provider",
                self._ref.connection_id,
            )
            plan.suspended(self._ref.connection_id, self._ref.model_id)
        return denied

    def _stream(
        self,
        provider: MeteredProvider,
        request: ModelRequest,
        collected: _Collected,
        names: _Names,
        stream_callback: Callable[[str], Any] | None,
        reasoning_callback: Callable[[str], Any] | None = None,
    ) -> None:
        # The facade's iterate refuses to run on conduit's own loop thread, too.
        events: Iterator[Any] = self._host.loop.iterate(
            provider.stream(request), timeout=self._host.timeout
        )
        for event in events:
            if isinstance(event, TextDelta):
                collected.text.append(event.text)
                collected.streamed = True
                if stream_callback is not None and event.text:
                    stream_callback(event.text)
            elif isinstance(event, ToolCallFinished):
                collected.flush()
                block = {
                    "type": "tool_use",
                    "id": event.id,
                    "name": names.back(event.name),
                    "input": dict(event.input),
                }
                collected.tool_uses.append(block)
                collected.blocks.append(block)
            elif isinstance(event, ProviderStateReported):
                collected.flush()
                state = event.state
                collected.blocks.append(
                    {
                        "type": "provider_state",
                        "provider_kind": state.provider_kind,
                        "state_type": state.state_type,
                        "payload": base64.b64encode(state.payload).decode("ascii"),
                    }
                )
                if reasoning_callback is not None:
                    self._report_reasoning(collected, reasoning_callback)
            elif isinstance(event, StreamStopped):
                collected.stop = event
                collected.usage = event.usage

    @staticmethod
    def _report_reasoning(collected: _Collected, callback: Callable[[str], Any]) -> None:
        """Pass the block just collected to ``callback`` when it holds readable reasoning.

        Reasoning given to the caller has reached it, so the call is no longer retried.
        A callback that raises never breaks the call; only its exception class is logged,
        never the reasoning.
        """
        text = block_reasoning(collected.blocks[-1])
        if not text:
            return
        collected.streamed = True
        try:
            callback(text)
        except Exception as failure:  # noqa: BLE001 - the caller's hook must not break the call
            logger.warning("A reasoning callback failed (%s)", type(failure).__name__)

    def __repr__(self) -> str:
        return f"ConnectionService({str(self._ref)!r})"
