"""The cache points a model request carries (ConnectionService), seen through conduit's
own provider mappings: Bedrock Converse (Claude and Nova) and the Anthropic Messages API.
No network: the stub provider records each request SPARK sends."""

from __future__ import annotations

from typing import Any

import pytest
from conduit import CacheBreakpoint, ModelRequest, TextBlock
from conduit.providers.anthropic.request import build_params
from conduit.providers.stub import StubTurn

from tests.model_helpers import stub_connection, stub_runtime
from tests.prompt_cache_helpers import bedrock_params, cache_points, converse_blocks

MODEL = "stub/stub-echo"
TOOLS = [
    {
        "name": "search_corpus",
        "description": "Search the synthetic corpus.",
        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
    }
]
HISTORY: list[dict[str, Any]] = [
    {"role": "user", "content": "Who registered example.org?"},
    {
        "role": "assistant",
        "content": [{"type": "tool_use", "id": "t1", "name": "search_corpus", "input": {}}],
    },
    {
        "role": "user",
        "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "A synthetic result."}],
    },
]


class Recorder:
    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []

    def __call__(self, request: ModelRequest, index: int) -> StubTurn:
        self.requests.append(request)
        return StubTurn(text="ok")


@pytest.fixture()
def sent() -> Any:
    """Calls the stub service and returns the conduit request it received."""
    recorder = Recorder()
    runtime = stub_runtime(connections=[stub_connection(script="rec")], scripts={"rec": recorder})

    def call(messages: list[dict[str, Any]] = HISTORY, **kwargs: Any) -> ModelRequest:
        service = runtime.service(MODEL)
        assert service is not None
        service.invoke_model(messages, **kwargs)
        return recorder.requests[-1]

    yield call
    runtime.close()


def _breaks(request: ModelRequest) -> list[int]:
    """Indexes of the messages that carry a cache breakpoint."""
    return [
        i
        for i, m in enumerate(request.messages)
        if any(isinstance(b, CacheBreakpoint) for b in m.content)
    ]


class TestHistoryPoint:
    def test_points_end_this_and_the_previous_history(self, sent: Any) -> None:
        """One point ends the history; one ends it as the previous call sent it (before
        the latest tool call and its results)."""
        request = sent(system="Be brief.", tools=TOOLS, prompt_caching=True)
        assert _breaks(request) == [0, len(HISTORY) - 1]
        assert isinstance(request.messages[0].content[-1], CacheBreakpoint)
        assert isinstance(request.messages[-1].content[-1], CacheBreakpoint)
        assert request.cache_tools is True
        assert isinstance(request.system[-1], CacheBreakpoint)

    def test_a_single_message_has_one_point(self, sent: Any) -> None:
        request = sent([{"role": "user", "content": "Hello."}], prompt_caching=True)
        assert _breaks(request) == [0]
        assert len(request.messages[0].content) == 2

    def test_no_previous_point_without_an_assistant_reply(self, sent: Any) -> None:
        history = [
            {"role": "user", "content": "One."},
            {"role": "user", "content": "Two."},
            {"role": "user", "content": "Three."},
        ]
        assert _breaks(sent(history, prompt_caching=True)) == [2]

    def test_no_point_without_caching(self, sent: Any) -> None:
        request = sent(system="Be brief.", tools=TOOLS, prompt_caching=False)
        assert _breaks(request) == []
        assert request.cache_tools is False
        assert not any(isinstance(b, CacheBreakpoint) for b in request.system)

    def test_no_point_by_default(self, sent: Any) -> None:
        """Callers that never ask for caching (compaction, rollup, extraction) are unchanged."""
        assert _breaks(sent(system="Be brief.")) == []

    def test_history_unchanged_apart_from_the_point(self, sent: Any) -> None:
        cached = sent(system="Be brief.", tools=TOOLS, prompt_caching=True)
        plain = sent(system="Be brief.", tools=TOOLS, prompt_caching=False)
        stripped = [
            tuple(b for b in m.content if not isinstance(b, CacheBreakpoint))
            for m in cached.messages
        ]
        assert stripped == [m.content for m in plain.messages]


class TestProviderMappings:
    def test_bedrock_order_tools_system_messages(self, sent: Any) -> None:
        params = bedrock_params(sent(system="Be brief.", tools=TOOLS, prompt_caching=True))
        blocks = converse_blocks(params)
        where = [i for i, b in enumerate(blocks) if "cachePoint" in b]
        assert len(where) == 4
        assert "toolSpec" in blocks[where[0] - 1]
        assert blocks[where[1] - 1] == {"text": "Be brief."}
        assert blocks[where[2] - 1]["text"] == "Who registered example.org?"
        assert where[3] == len(blocks) - 1  # the end of the history
        assert params["messages"][-1]["content"][-1] == {"cachePoint": {"type": "default"}}

    def test_nova_takes_no_tools_point(self, sent: Any) -> None:
        params = bedrock_params(
            sent(system="Be brief.", tools=TOOLS, prompt_caching=True), "amazon.nova-pro-v1:0"
        )
        assert cache_points(params) == 3
        assert not any("cachePoint" in t for t in params["toolConfig"]["tools"])
        assert params["messages"][-1]["content"][-1] == {"cachePoint": {"type": "default"}}

    def test_bedrock_without_caching_has_no_points(self, sent: Any) -> None:
        params = bedrock_params(sent(system="Be brief.", tools=TOOLS, prompt_caching=False))
        assert cache_points(params) == 0

    def test_anthropic_marks_tool_system_and_history(self, sent: Any) -> None:
        params = build_params(
            sent(system="Be brief.", tools=TOOLS, prompt_caching=True), structured_output=False
        )
        assert "cache_control" in params["tools"][-1]
        assert "cache_control" in params["system"][-1]
        last = params["messages"][-1]["content"][-1]
        assert last["type"] == "tool_result" and "cache_control" in last
        marked = [
            b
            for m in params["messages"]
            for b in m["content"]
            if isinstance(b, dict) and "cache_control" in b
        ]
        assert len(marked) == 2

    @pytest.mark.parametrize("model", ["anthropic.claude-sonnet-4-6", "amazon.nova-pro-v1:0"])
    def test_never_more_than_four(self, sent: Any, model: str) -> None:
        request = sent(system="Be brief.", tools=TOOLS, prompt_caching=True)
        assert cache_points(bedrock_params(request, model)) <= 4
        params = build_params(request, structured_output=False)
        marked = [
            b
            for part in (params.get("tools", []), params.get("system", []))
            for b in part
            if "cache_control" in b
        ] + [b for m in params["messages"] for b in m["content"] if "cache_control" in b]
        assert len(marked) <= 4

    def test_a_system_text_block_is_unchanged(self, sent: Any) -> None:
        request = sent(system="Be brief.", tools=TOOLS, prompt_caching=True)
        assert request.system == (TextBlock(text="Be brief."), CacheBreakpoint())


class TestTurnContext:
    """The turn's own context joins the user message that opened the turn, on every call
    of its tool loop, never a tool-results message; the history's points are placed
    around it (``_with_history_point``)."""

    CONTEXT = "<turn context for this call>"
    QUESTION = HISTORY[0]["content"]
    LATER = [
        {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": "t2", "name": "search_corpus", "input": {}}],
        },
        {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": "t2", "content": "Another."}],
        },
    ]

    def _first(self, sent: Any, **kwargs: Any) -> ModelRequest:
        request: ModelRequest = sent(
            HISTORY[:1], turn_context=self.CONTEXT, turn_opening=0, **kwargs
        )
        return request

    def test_first_call_point_precedes_the_context(self, sent: Any) -> None:
        request = self._first(sent, system="Be brief.", prompt_caching=True)
        assert request.messages[0].content == (
            TextBlock(text=self.QUESTION),
            CacheBreakpoint(),
            TextBlock(text=self.CONTEXT),
        )
        assert _breaks(request) == [0]

    def test_first_call_reads_from_the_previous_opening(self, sent: Any) -> None:
        history = [
            {"role": "user", "content": "An earlier question."},
            {"role": "assistant", "content": "An earlier answer."},
            {"role": "user", "content": self.QUESTION},
        ]
        request = sent(
            history,
            prompt_caching=True,
            turn_context=self.CONTEXT,
            turn_opening=2,
            previous_opening=0,
        )
        assert request.messages[0].content == (
            TextBlock(text="An earlier question."),
            CacheBreakpoint(),
        )
        assert request.messages[1].content == (TextBlock(text="An earlier answer."),)
        assert request.messages[2].content == (
            TextBlock(text=self.QUESTION),
            CacheBreakpoint(),
            TextBlock(text=self.CONTEXT),
        )

    def test_second_call_keeps_it_on_the_opening_message(self, sent: Any) -> None:
        request = sent(
            prompt_caching=True, turn_context=self.CONTEXT, turn_opening=0, previous_opening=None
        )
        assert request.messages[0].content == (
            TextBlock(text=self.QUESTION),
            CacheBreakpoint(),
            TextBlock(text=self.CONTEXT),
        )
        results = request.messages[-1]
        assert results.role == "user"
        assert isinstance(results.content[-1], CacheBreakpoint)
        assert not any(isinstance(b, TextBlock) for b in results.content)
        assert _breaks(request) == [0, 2]

    def test_later_calls_mark_where_the_call_before_ended(self, sent: Any) -> None:
        request = sent(
            [*HISTORY, *self.LATER],
            prompt_caching=True,
            turn_context=self.CONTEXT,
            turn_opening=0,
            previous_opening=None,
        )
        assert request.messages[0].content == (
            TextBlock(text=self.QUESTION),
            TextBlock(text=self.CONTEXT),
        )
        assert _breaks(request) == [2, 4]
        for i in (2, 4):
            assert isinstance(request.messages[i].content[-1], CacheBreakpoint)

    def test_a_previous_opening_is_marked_only_on_the_first_call(self, sent: Any) -> None:
        history = [
            {"role": "user", "content": "An earlier question."},
            {"role": "assistant", "content": "An earlier answer."},
            *HISTORY,
        ]
        request = sent(
            history,
            prompt_caching=True,
            turn_context=self.CONTEXT,
            turn_opening=2,
            previous_opening=0,
        )
        assert _breaks(request) == [2, 4]

    def test_without_caching_it_is_on_the_opening_message(self, sent: Any) -> None:
        request = sent(prompt_caching=False, turn_context=self.CONTEXT, turn_opening=0)
        assert request.messages[0].content == (
            TextBlock(text=self.QUESTION),
            TextBlock(text=self.CONTEXT),
        )
        assert _breaks(request) == []
        assert request.messages[-1].content[-1] != TextBlock(text=self.CONTEXT)

    def test_bedrock_and_anthropic_cache_the_question_not_the_context(self, sent: Any) -> None:
        request = self._first(sent, system="Be brief.", tools=TOOLS, prompt_caching=True)
        params = bedrock_params(request)
        assert params["messages"][0]["content"] == [
            {"text": self.QUESTION},
            {"cachePoint": {"type": "default"}},
            {"text": self.CONTEXT},
        ]
        anthropic = build_params(request, structured_output=False)
        first = anthropic["messages"][0]["content"]
        assert "cache_control" in first[0] and "cache_control" not in first[1]

    @pytest.mark.parametrize("model", ["anthropic.claude-sonnet-4-6", "amazon.nova-pro-v1:0"])
    @pytest.mark.parametrize("calls", [0, 1, 2])
    def test_never_more_than_four(self, sent: Any, model: str, calls: int) -> None:
        history = [
            {"role": "user", "content": "An earlier question."},
            {"role": "assistant", "content": "An earlier answer."},
            *HISTORY[:1],
            *[*HISTORY[1:], *self.LATER][: 2 * calls],
        ]
        request = sent(
            history,
            system="Be brief.",
            tools=TOOLS,
            prompt_caching=True,
            turn_context=self.CONTEXT,
            turn_opening=2,
            previous_opening=0,
        )
        assert len(_breaks(request)) == 2
        assert cache_points(bedrock_params(request, model)) <= 4

    def test_an_empty_opening_message_still_carries_it(self, sent: Any) -> None:
        request = sent(
            [{"role": "user", "content": ""}],
            prompt_caching=True,
            turn_context=self.CONTEXT,
            turn_opening=0,
        )
        assert len(request.messages) == 1
        assert request.messages[0].role == "user"
        assert request.messages[0].content == (TextBlock(text=self.CONTEXT),)

    def test_a_context_needs_its_opening_message(self, sent: Any) -> None:
        with pytest.raises(ValueError):
            sent(prompt_caching=True, turn_context=self.CONTEXT)
        with pytest.raises(ValueError):
            sent(prompt_caching=True, turn_context=self.CONTEXT, turn_opening=1)

    def test_empty_context_adds_nothing(self, sent: Any) -> None:
        request = sent(HISTORY[:1], prompt_caching=True, turn_context="", turn_opening=0)
        assert request.messages[0].content == (TextBlock(text=self.QUESTION), CacheBreakpoint())

    def test_the_history_dicts_are_not_changed(self, sent: Any) -> None:
        history = [dict(m) for m in HISTORY]
        sent(history, prompt_caching=True, turn_context=self.CONTEXT, turn_opening=0)
        assert history == HISTORY
