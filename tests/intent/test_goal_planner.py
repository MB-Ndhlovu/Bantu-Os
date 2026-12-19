from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from bantu_os.core.intent.goal_planner import GoalPlanner
from bantu_os.core.kernel.llm_manager import LLMManager
from bantu_os.core.kernel.providers.base import GenerateResult
from bantu_os.core.kernel.providers.openrouter import OpenRouterProvider


class DummyLLM:
    async def generate(self, *, messages, temperature=0.2):
        return {
            "text": '{"root_goal":"deploy","steps":[{"id":"1","text":"test","tool":"process","params":{},"requires":[],"destructive":false,"children":[]}]}'
        }


@pytest.mark.asyncio
async def test_goal_planner_builds_tree():
    planner = GoalPlanner(llm_manager=DummyLLM(), available_tools=["process"])
    tree = await planner.decompose("deploy")
    assert tree.root_goal == "deploy"
    assert tree.root.children[0].text == "test"


@pytest.mark.asyncio
async def test_goal_planner_validation_rejects_unknown_tool():
    planner = GoalPlanner(llm_manager=DummyLLM(), available_tools=["file"])
    with pytest.raises(ValueError):
        await planner.decompose("deploy")


@pytest.mark.asyncio
async def test_goal_planner_can_return_clarification():
    class ClarifyLLM:
        async def generate(self, *, messages, temperature=0.2):
            return {
                "text": '{"root_goal":"deploy","steps":[],"clarification_needed":true,"clarification_question":"Which project should I deploy?"}'
            }

    planner = GoalPlanner(llm_manager=ClarifyLLM(), available_tools=[])
    tree = await planner.decompose("deploy")
    assert tree.clarification_needed is True
    assert tree.clarification_question == "Which project should I deploy?"


# ---------------------------------------------------------------------------
# Real LLMManager + mocked provider
# ---------------------------------------------------------------------------

PLAN_JSON = (
    '{"root_goal":"deploy","steps":[{"id":"1","text":"run tests",'
    '"tool":"process","params":{},"requires":[],"destructive":false,'
    '"children":[]}]}'
)


class StubProvider:
    """Mock provider that returns a GenerateResult like the real ones do."""

    def __init__(self, text="", api_key="sk-test", error=None):
        self.text = text
        self.api_key = api_key
        self.error = error
        self.calls = 0

    async def generate(
        self, messages, temperature=0.7, max_tokens=None, **kwargs
    ) -> GenerateResult:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return GenerateResult(text=self.text, raw={"choices": []})


def _manager(provider):
    manager = LLMManager()
    manager.models["default"] = provider
    manager.active_model = "default"
    return manager


@pytest.mark.asyncio
async def test_goal_planner_plans_with_real_llm_manager():
    provider = StubProvider(text=PLAN_JSON)
    planner = GoalPlanner(llm_manager=_manager(provider), available_tools=["process"])
    tree = await planner.decompose("deploy")
    assert provider.calls == 1
    assert tree.root_goal == "deploy"
    assert tree.root.children[0].text == "run tests"
    assert tree.root.children[0].tool == "process"


@pytest.mark.asyncio
async def test_goal_planner_parses_fenced_json_from_llm():
    provider = StubProvider(text="```json\n" + PLAN_JSON + "\n```")
    planner = GoalPlanner(llm_manager=_manager(provider), available_tools=["process"])
    tree = await planner.decompose("deploy")
    assert tree.root.children[0].text == "run tests"


@pytest.mark.asyncio
async def test_goal_planner_accepts_object_shaped_generate_result():
    class ObjectResultProvider(StubProvider):
        async def generate(self, messages, temperature=0.7, max_tokens=None, **kwargs):
            self.calls += 1
            return SimpleNamespace(text=PLAN_JSON)

    provider = ObjectResultProvider()
    planner = GoalPlanner(llm_manager=_manager(provider), available_tools=["process"])
    tree = await planner.decompose("deploy")
    assert tree.root.children[0].text == "run tests"


@pytest.mark.asyncio
async def test_goal_planner_falls_back_when_llm_has_no_api_key(monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    manager = LLMManager()
    provider = OpenRouterProvider(model="test/model", api_key=None)
    manager.models["default"] = provider
    manager.active_model = "default"
    provider.generate = AsyncMock(side_effect=AssertionError("must not be called"))
    planner = GoalPlanner(llm_manager=manager, available_tools=["process"])
    tree = await planner.decompose("deploy")
    assert tree.root_goal == "deploy"
    assert [child.text for child in tree.root.children] == ["deploy"]
    provider.generate.assert_not_called()


@pytest.mark.asyncio
async def test_goal_planner_falls_back_when_no_active_model():
    planner = GoalPlanner(llm_manager=LLMManager())
    tree = await planner.decompose("deploy")
    assert tree.root_goal == "deploy"
    assert [child.text for child in tree.root.children] == ["deploy"]


@pytest.mark.asyncio
async def test_goal_planner_falls_back_when_provider_call_fails():
    provider = StubProvider(error=RuntimeError("provider unreachable"))
    planner = GoalPlanner(llm_manager=_manager(provider))
    tree = await planner.decompose("deploy")
    assert tree.root_goal == "deploy"
    assert [child.text for child in tree.root.children] == ["deploy"]
    assert provider.calls == 1


@pytest.mark.asyncio
async def test_goal_planner_falls_back_when_llm_returns_non_json():
    provider = StubProvider(text="stub")
    planner = GoalPlanner(llm_manager=_manager(provider))
    tree = await planner.decompose("deploy")
    assert tree.root_goal == "deploy"
    assert [child.text for child in tree.root.children] == ["deploy"]
    assert provider.calls == 3
