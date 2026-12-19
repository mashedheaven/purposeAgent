from __future__ import annotations

import itertools
from collections.abc import Callable

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from labpilot.demo import setup_sim
from labpilot.lab.store import LabStore

_ids = itertools.count(1)


def call(name: str, **args) -> dict:
    return {"name": name, "args": args, "id": f"call_{next(_ids)}", "type": "tool_call"}


def ai(*calls: dict, content: str = "") -> AIMessage:
    return AIMessage(content=content, tool_calls=list(calls),
                     usage_metadata={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120})


class ScriptedChatModel(BaseChatModel):
    """A chat model whose replies come from a Python function of the conversation."""

    script: Callable[[list[BaseMessage]], AIMessage]

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self.script(messages))])

    @property
    def _llm_type(self) -> str:
        return "scripted"


class BrokenChatModel(BaseChatModel):
    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        raise ConnectionError("connection refused: http://localhost:11434")

    @property
    def _llm_type(self) -> str:
        return "broken"


def tool_messages(messages: list[BaseMessage]) -> list[ToolMessage]:
    return [m for m in messages if isinstance(m, ToolMessage)]


@pytest.fixture
def demo():
    store = LabStore()
    lab, run_id = setup_sim(store)
    return store, lab, run_id
