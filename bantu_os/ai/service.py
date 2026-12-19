"""
Bantu-OS AI Service Layer
Receives requests via IPC, invokes LLM, returns responses.
Works alongside the Rust shell REPL as the AI brain.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import signal
from dataclasses import dataclass, field
from typing import Optional

from bantu_os.core.kernel import Kernel

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
)
logger = logging.getLogger("ai_service")


@dataclass
class AIAgent:
    name: str
    system_prompt: str
    tools: list = field(default_factory=list)
    memory_context: list = field(default_factory=list)


class AIService:
    def __init__(self, kernel: Optional[Kernel] = None) -> None:
        self.agents: dict[str, AIAgent] = {}
        self.active_agent: Optional[AIAgent] = None
        self._running = False
        self._kernel = kernel

    @property
    def kernel(self) -> Kernel:
        """Lazily construct the kernel so the service can be built without a key."""
        if self._kernel is None:
            self._kernel = Kernel()
        return self._kernel

    def register_agent(
        self, name: str, system_prompt: str, tools: Optional[list] = None
    ) -> None:
        agent = AIAgent(name=name, system_prompt=system_prompt, tools=tools or [])
        self.agents[name] = agent
        logger.info(f"Registered agent: {name}")

    def set_active(self, name: str) -> bool:
        if name in self.agents:
            self.active_agent = self.agents[name]
            return True
        return False

    async def invoke(self, prompt: str, agent_name: Optional[str] = None) -> str:
        """Send a prompt to the kernel's active LLM and return its response.

        Provider errors (including a missing API key) propagate to the caller.
        """
        agent = (
            self.agents.get(agent_name or "")
            or self.active_agent
            or AIAgent(name="default", system_prompt="You are Bantu OS.")
        )
        logger.info(f"[{agent.name}] IN: {prompt[:80]}...")

        response = await self.kernel.process_input(
            prompt, system_prompt=agent.system_prompt
        )

        logger.info(f"[{agent.name}] OUT: {str(response)[:80]}...")
        return response

    def chat(self, prompt: str, agent_name: Optional[str] = None) -> str:
        """Synchronous wrapper around invoke() for the threaded CLI server."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.invoke(prompt, agent_name))

        # Called from inside a running event loop: run on a dedicated thread.
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(asyncio.run, self.invoke(prompt, agent_name))
            return future.result()

    def shutdown(self) -> None:
        self._running = False
        logger.info("AI service shutting down")


async def main() -> None:
    service = AIService()

    # Register core agents
    service.register_agent(
        name="shell_assistant",
        system_prompt="You are the Bantu-OS shell assistant. Help users navigate the OS, execute commands, and manage files.",
        tools=["exec", "read", "write", "list", "search"],
    )
    service.register_agent(
        name="task_agent",
        system_prompt="You manage tasks and scheduling on Bantu-OS.",
        tools=["schedule", "cancel", "list_tasks", "priority"],
    )
    service.register_agent(
        name="memory_agent",
        system_prompt="You manage persistent memory and knowledge on Bantu-OS.",
        tools=["store", "retrieve", "forget", "index"],
    )

    service.set_active("shell_assistant")
    logger.info("Bantu-OS AI service started")

    # Handle signals
    def signal_handler(sig, frame):
        logger.info("Received signal, shutting down...")
        service.shutdown()

    signal.signal(signal.SIGINT, signal_handler)
    signal.signal(signal.SIGTERM, signal_handler)

    service._running = True
    while service._running:
        await asyncio.sleep(1)

    logger.info("AI service stopped")


if __name__ == "__main__":
    asyncio.run(main())
