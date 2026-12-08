"""Optional OpenAI Agents SDK harness entry point for the shared review lifecycle."""

from __future__ import annotations

from importlib.util import find_spec

from mergecraft.agents.shared import AgentResult, AgentRunContext, agent


async def _install(token: str | None = None) -> str:
    if find_spec("agents") is None:
        raise FileNotFoundError("Install mergecraft-action[agents] to use the agents-sdk harness")
    return "agents-sdk"


async def _run(ctx: AgentRunContext) -> AgentResult:
    from mergecraft.agents_sdk.driver import run

    return await run(ctx)


sdk = agent(name="agents-sdk", install=_install, run=_run, integrity_gate=True)
