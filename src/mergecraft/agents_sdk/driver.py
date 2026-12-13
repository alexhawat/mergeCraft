"""Run the registered review roster through the OpenAI Agents SDK and role-scoped MCP."""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

from agents.mcp import MCPServerStreamableHttp
from openai import APIConnectionError, AsyncOpenAI, RateLimitError

from agents import (
    Agent,
    ModelSettings,
    OpenAIChatCompletionsModel,
    OpenAIResponsesModel,
    RunConfig,
    RunHooks,
    Runner,
)
from mergecraft.agents.harness_render import merge_manifest_metadata, render_for_run
from mergecraft.agents.post_run import run_post_run_retry_loop
from mergecraft.agents.shared import AgentResult, AgentRunContext, AgentUsage, mcp_http_server_entry
from mergecraft.agents.stream_budget import charge_review_stream_step
from mergecraft.agents_sdk.workspace import workspace_tools
from mergecraft.config.env.agents import AgentRuntimeEnv, ProviderGatewayEnv
from mergecraft.config.runtime_provider_registry import (
    indexed_api_key_for_entry,
    lookup_registry_entry,
)
from mergecraft.config.settings_snapshot import repo_settings_for_gateway_resolvers
from mergecraft.types import VERIFIER_AGENT_NAME

if TYPE_CHECKING:
    from agents.items import TResponseInputItem

    from agents import ModelResponse, RunContextWrapper, Tool


def api_key() -> str | None:
    entry = lookup_registry_entry(repo_settings_for_gateway_resolvers(), "openai")
    indexed = indexed_api_key_for_entry(entry) if entry else None
    flat = ProviderGatewayEnv().openai_api_key
    return indexed or (flat.get_secret_value() if flat else None)


class _UsageHooks(RunHooks[Any]):
    def __init__(self, ctx: AgentRunContext) -> None:
        self.ctx = ctx
        self.usage = AgentUsage("agents-sdk", 0, 0)

    async def on_llm_end(
        self, context: RunContextWrapper[Any], agent: Agent[Any], response: ModelResponse
    ) -> None:
        usage = response.usage
        cached = usage.input_tokens_details.cached_tokens or 0
        self.usage.input_tokens += usage.input_tokens
        self.usage.output_tokens += usage.output_tokens
        self.usage.cache_read_tokens = (self.usage.cache_read_tokens or 0) + cached
        reason = charge_review_stream_step(
            {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "input_tokens_details": {"cached_tokens": cached},
            },
            budget_tracker=self.ctx.budget_tracker,
            provider_budget=None,
            stream_charges=self.ctx.stream_charges,
        )
        if reason:
            raise RuntimeError(reason)


def _server(
    ctx: AgentRunContext, agent_id: str | None, *, verifier: bool = False
) -> MCPServerStreamableHttp:
    entry = mcp_http_server_entry(ctx, VERIFIER_AGENT_NAME if verifier else agent_id)
    headers = entry.get("headers", {})
    if agent_id:
        headers["X-MergeCraft-Agent-Id"] = agent_id
    denied = ctx.verifier_denied_tools if verifier else ctx.subagent_denied_tools
    return MCPServerStreamableHttp(
        name=agent_id or "mergecraft",
        params={"url": entry["url"], "headers": headers},
        tool_filter={"blocked_tool_names": list(denied)} if agent_id else None,
        cache_tools_list=True,
        client_session_timeout_seconds=180,
    )


async def run(ctx: AgentRunContext) -> AgentResult:
    key = api_key()
    if not key:
        return AgentResult(
            False, error="agents-sdk requires an OpenAI API key (OPENAI_API_KEY or indexed API_KEY)"
        )
    slug = ctx.resolved_model or ""
    if "/" in slug and not slug.startswith("openai/"):
        return AgentResult(False, error="agents-sdk requires an openai/ model")
    if not slug:
        from mergecraft.agents_sdk.model import DEFAULT_OPENAI_MODEL

        slug = DEFAULT_OPENAI_MODEL
    port = AgentRuntimeEnv().agents_sdk_harvest_port
    url = "https://api.openai.com/v1"
    if port is not None:
        if not key.startswith("mc-harvest-") or not 1 <= port <= 65535:
            return AgentResult(False, error="Invalid harvest broker credentials")
        url = f"http://127.0.0.1:{port}/v1"
    render = render_for_run(ctx, "agents-sdk")
    run_config = RunConfig(tracing_disabled=True, trace_include_sensitive_data=False)
    ctx.tool_state.driver_reports_reads = True
    hooks = _UsageHooks(ctx)
    async with AsyncExitStack() as stack:
        client = await stack.enter_async_context(
            AsyncOpenAI(api_key=key, base_url=url, max_retries=0)
        )
        model_class = OpenAIResponsesModel if port is not None else OpenAIChatCompletionsModel
        model = model_class(model=slug.removeprefix("openai/"), openai_client=client)
        settings = (
            ModelSettings(max_tokens=4096, store=False)
            if port is not None
            else ModelSettings(extra_args={"max_completion_tokens": 4096})
        )
        primary = await stack.enter_async_context(_server(ctx, None))
        tools: list[Tool] = list(workspace_tools(ctx, primary=True))
        assert isinstance(render.payload, dict)
        for name, binding in render.payload.items():
            server = await stack.enter_async_context(
                _server(ctx, name, verifier=binding["role"] == "verifier")
            )
            secondary: Agent[Any] = Agent(
                name=name,
                instructions=binding["instructions"],
                model=model,
                model_settings=settings,
                mcp_servers=[server],
                tools=list(workspace_tools(ctx, primary=False)),
            )
            tools.append(
                secondary.as_tool(
                    tool_name=name,
                    tool_description=f"Dispatch the read-only {name} with a specific review assignment.",
                    run_config=run_config,
                    hooks=hooks,
                    max_turns=12,
                )
            )
        system = "\n\n".join(
            filter(
                None,
                [
                    ctx.instructions.system,
                    render.metadata.get("reviewer_dispatch_instructions"),
                    "Use read_review_diff for the patch and the git tool for tracked file contents.",
                ],
            )
        )
        reviewer: Agent[Any] = Agent(
            name="mergecraft",
            instructions=system,
            model=model,
            model_settings=settings,
            tools=tools,
            mcp_servers=[primary],
        )
        history: list[TResponseInputItem] = []

        async def attempt(prompt: str) -> AgentResult:
            hooks.usage = AgentUsage("agents-sdk", 0, 0)
            history.append({"role": "user", "content": prompt})
            try:
                result = await Runner.run(
                    reviewer, list(history), run_config=run_config, hooks=hooks, max_turns=60
                )
            except Exception as exc:
                # Provider error bodies can contain prompt, tool content or key fragments.
                return AgentResult(
                    False,
                    error=f"Agents SDK review failed ({type(exc).__name__})",
                    metadata={"retryable": isinstance(exc, (APIConnectionError, RateLimitError))},
                    usage=hooks.usage,
                    prompt=prompt,
                )
            history[:] = result.to_input_list()
            return AgentResult(
                True, output=str(result.final_output or ""), usage=hooks.usage, prompt=prompt
            )

        result = await run_post_run_retry_loop(
            ctx, initial=await attempt(ctx.instructions.user), resume=attempt
        )
        return merge_manifest_metadata(result, render)
