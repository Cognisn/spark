"""The live stack's scripted model server, checked without a stack (the default suite runs it).

``deploy/live/model_stub.py`` is standard library only and is loaded here from its
file, as the stack's ``model-stub`` container runs it. These checks cover the reply
directives the live suite scripts its turns with.
"""

from __future__ import annotations

import base64
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

STUB = Path(__file__).resolve().parents[2] / "deploy" / "live" / "model_stub.py"


@pytest.fixture(scope="module")
def stub() -> ModuleType:
    spec = importlib.util.spec_from_file_location("live_model_stub", STUB)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules.setdefault("live_model_stub", module)
    spec.loader.exec_module(module)
    return module


def _reply(stub: ModuleType, text: str) -> dict[str, Any]:
    message, _prompt, _output = stub.ollama_reply(
        {"messages": [{"role": "user", "content": text}], "tools": []}
    )
    found: dict[str, Any] = message
    return found


def _b64(arguments: dict[str, Any]) -> str:
    return base64.b64encode(json.dumps(arguments).encode()).decode()


def test_call_takes_json_without_brackets(stub: ModuleType) -> None:
    message = _reply(stub, 'please [[call read_my_file {"file_id": 7}]]')
    assert message["tool_calls"] == [
        {"function": {"name": "read_my_file", "arguments": {"file_id": 7}}}
    ]


def test_call64_carries_arguments_with_arrays(stub: ModuleType) -> None:
    arguments = {
        "title": "Units sold by quarter",
        "definition": {
            "type": "bar",
            "data": {"columns": ["quarter", "units"], "rows": [["Q1", 3], ["Q2", 5]]},
            "encoding": {"x": "quarter", "y": "units"},
        },
    }
    message = _reply(stub, f"draw it [[call64 create_chart {_b64(arguments)}]]")
    assert message["tool_calls"] == [{"function": {"name": "create_chart", "arguments": arguments}}]


def test_call64_answers_the_tool_result_like_call(stub: ModuleType) -> None:
    arguments = {"names": ["a", "b"]}
    message, _prompt, _output = stub.ollama_reply(
        {
            "messages": [
                {"role": "user", "content": f"[[call64 some_tool {_b64(arguments)}]]"},
                {"role": "assistant", "content": ""},
                {"role": "tool", "content": "the result"},
            ]
        }
    )
    assert message == {"role": "assistant", "content": "TOOL RESULT SEEN: the result"}


CONTEXT = (
    '<spark-turn-context id="abc">\nSPARK added this block for this turn.\n'
    '</spark-turn-context id="abc">'
)


def test_a_tool_result_followed_by_the_turn_context_is_still_answered(stub: ModuleType) -> None:
    """Since 0.3.0rc95 the turn context comes last: after a tool result it arrives as a user
    message of its own (conduit's Ollama adapter), and the stub still answers the result
    and records it as the last message, with the context kept apart."""
    body = {
        "messages": [
            {"role": "user", "content": "[[call some_tool {}]]\n\n" + CONTEXT},
            {"role": "assistant", "content": ""},
            {"role": "tool", "content": "the result"},
            {"role": "user", "content": CONTEXT},
        ]
    }
    message, _prompt, _output = stub.ollama_reply(body)
    assert message == {"role": "assistant", "content": "TOOL RESULT SEEN: the result"}
    record = stub.chat_record(body)
    assert (record["last_role"], record["last"]) == ("tool", "the result")
    assert record["user"].startswith("[[call some_tool {}]]")
    assert record["context"] == CONTEXT


def test_the_context_of_an_ordinary_turn_is_recorded_too(stub: ModuleType) -> None:
    body = {"messages": [{"role": "user", "content": "hello [[tokens 2]]\n\n" + CONTEXT}]}
    record = stub.chat_record(body)
    assert (record["last_role"], record["context"]) == ("user", CONTEXT)
    assert stub.ollama_reply(body)[0] == {"role": "assistant", "content": "abcdabcd"}


def test_a_later_user_turn_with_its_context_is_the_turn_answered(stub: ModuleType) -> None:
    """Only a user message holding nothing but the turn context is skipped: a later user
    turn with words and its context is the turn the stub reads."""
    body = {
        "messages": [
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "abcd"},
            {"role": "user", "content": "second [[tokens 3]]\n\n" + CONTEXT},
        ]
    }
    record = stub.chat_record(body)
    assert record["user"].startswith("second") and record["last_role"] == "user"
    assert stub.ollama_reply(body)[0] == {"role": "assistant", "content": "abcdabcdabcd"}


def test_a_directive_quoted_in_the_turn_context_is_not_obeyed(stub: ModuleType) -> None:
    """The turn context may carry passages retrieved from earlier turns, directives
    included: only the user's own words direct the stub."""
    quoted = CONTEXT.replace("SPARK added", "Earlier: write a lot [[tokens 700]]. SPARK added")
    body = {"messages": [{"role": "user", "content": "now [[tokens 3]]\n\n" + quoted}]}
    assert stub.ollama_reply(body)[0] == {"role": "assistant", "content": "abcdabcdabcd"}
    plain = {"messages": [{"role": "user", "content": "now\n\n" + quoted}]}
    assert stub.ollama_reply(plain)[0]["content"] == "abcd" * 8
