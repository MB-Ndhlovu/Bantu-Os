import pytest

from bantu_os.agents.agent_manager import AgentManager
from bantu_os.core.intent.goal_tree import GoalNode, GoalTree
from bantu_os.core.intent.intent_kernel import IntentKernel


class StubPlanner:
    async def decompose(self, text, context=None):
        root = GoalNode(text=text, level=0)
        root.add_child(
            GoalNode(text="do work", level=1, tool="echo", tool_params={"value": "ok"})
        )
        return GoalTree(root=root)


@pytest.mark.asyncio
async def test_intent_kernel_executes_goal_tree():
    agent = AgentManager()
    agent.register_tool("echo", lambda value: value)
    kernel = IntentKernel(agent_manager=agent, planner=StubPlanner())
    result = await kernel.receive("deploy project")
    assert result["type"] == "goal_complete"
    assert "deploy project" in result["summary"]


@pytest.mark.asyncio
async def test_intent_kernel_uses_direct_agent_fallback():
    class FallbackAgent(AgentManager):
        async def _execute_tool_call(self, tool_name, args):
            return f"{tool_name}:{args['value']}"

    agent = FallbackAgent()
    kernel = IntentKernel(agent_manager=agent, planner=StubPlanner())
    result = await kernel.receive("deploy project")
    assert result["type"] == "goal_complete"


@pytest.mark.asyncio
async def test_intent_kernel_clarification_path():
    class ClarifyPlanner:
        async def decompose(self, text, context=None):
            root = GoalNode(text=text, level=0)
            return GoalTree(
                root=root,
                clarification_needed=True,
                clarification_question="Which one?",
            )

    agent = AgentManager()
    kernel = IntentKernel(agent_manager=agent, planner=ClarifyPlanner())
    result = await kernel.receive("deploy project")
    assert result["type"] == "clarification_needed"
    assert result["question"] == "Which one?"


@pytest.mark.asyncio
async def test_intent_kernel_fails_goal_when_tool_returns_error():
    class FailingPlanner:
        async def decompose(self, text, context=None):
            root = GoalNode(text=text, level=0)
            root.add_child(
                GoalNode(text="do work", level=1, tool="boom", tool_params={})
            )
            return GoalTree(root=root)

    agent = AgentManager()
    agent.register_tool("boom", lambda: (_ for _ in ()).throw(RuntimeError("kaboom")))
    kernel = IntentKernel(agent_manager=agent, planner=FailingPlanner())

    result = await kernel.receive("deploy project")

    assert result["type"] == "goal_failed"
    assert "kaboom" in result["error"]


@pytest.mark.asyncio
async def test_intent_kernel_default_planner_uses_kernel_llm():
    """IntentKernel with no explicit planner plans through kernel.llm."""
    from bantu_os.core.kernel.llm_manager import LLMManager
    from bantu_os.core.kernel.providers.base import GenerateResult

    plan = (
        '{"root_goal":"deploy project","steps":[{"id":"1","text":"say ok",'
        '"tool":"echo","params":{},"requires":[],"destructive":false,'
        '"children":[]}]}'
    )

    class StubProvider:
        api_key = "sk-test"

        def __init__(self):
            self.calls = 0

        async def generate(self, messages, temperature=0.7, **kwargs):
            self.calls += 1
            return GenerateResult(text=plan)

    class FakeKernel:
        def __init__(self, llm):
            self.llm = llm
            self.memory = None
            self.memory_top_k = 3

    provider = StubProvider()
    llm = LLMManager()
    llm.models["default"] = provider
    llm.active_model = "default"

    agent = AgentManager(kernel=FakeKernel(llm))
    agent.register_tool("echo", lambda **kwargs: "ok")
    kernel = IntentKernel(agent_manager=agent)

    result = await kernel.receive("deploy project")

    assert provider.calls == 1
    assert kernel.planner.llm_manager is llm
    assert result["type"] == "goal_complete"
