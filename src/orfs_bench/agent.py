"""The LLM agent: an OpenAI-compatible chat model (e.g. an open-weight model on OpenRouter)
that drives the MCP server's tools until its run budget is spent.

The model only ever sees the MCP tools. Its tool list comes from the server, so the same server
can be used from any other MCP client.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from mcp import Client, StdioServerParameters

from .config import BenchConfig
from .ledger import Ledger

SYSTEM_PROMPT = """\
You are an experienced physical-design engineer tuning one OpenROAD-flow-scripts run.
Goal: reach the lowest score you can within your run budget. Each flow run takes minutes,
so think before each run.

How to work:
- Call describe_task first.
- Before each run_flow call, write one or two sentences on what you expect and why.
- After each result, compare it with earlier runs (list_runs helps) and adjust.
- If a run fails, call read_log on it before trying again, so you do not repeat the mistake.
- You may start up to max_parallel_runs runs at once with wait=false, then call wait_for_runs.
- When the budget is used up, reply without tool calls: give the best run id, its settings,
  and two or three lines on what you learned about this design.
"""

# The same prompt is used for every model, so differences come from the model, not the prompt.


def _extra(msg: Any, name: str) -> Any:
    """A field the OpenAI SDK does not define (e.g. OpenRouter's reasoning fields)."""
    value = getattr(msg, name, None)
    if value is None:
        value = (getattr(msg, "model_extra", None) or {}).get(name)
    return value


def _msg_to_dict(msg: Any) -> dict[str, Any]:
    d: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
    # Pass the model's reasoning back unchanged, as OpenRouter recommends during tool calling,
    # so it can continue its line of thought after reading tool results. Same for every model.
    details = _extra(msg, "reasoning_details")
    reasoning = _extra(msg, "reasoning")
    if details:
        d["reasoning_details"] = details
    elif reasoning:
        d["reasoning"] = reasoning
    if getattr(msg, "tool_calls", None):
        d["tool_calls"] = [
            {"id": tc.id, "type": "function",
             "function": {"name": tc.function.name, "arguments": tc.function.arguments or "{}"}}
            for tc in msg.tool_calls
        ]
    return d


def _usage(resp: Any) -> tuple[int, int, int]:
    u = getattr(resp, "usage", None)
    if not u:
        return 0, 0, 0
    details = getattr(u, "completion_tokens_details", None)
    reasoning = getattr(details, "reasoning_tokens", 0) if details else 0
    return int(u.prompt_tokens or 0), int(u.completion_tokens or 0), int(reasoning or 0)


def make_llm(cfg: BenchConfig) -> Any:
    try:
        from openai import AsyncOpenAI
    except ImportError:
        sys.exit("The agent needs the openai package: pip install openai")
    key = os.environ.get(cfg.agent.api_key_env)
    if not key:
        sys.exit(f"Set the {cfg.agent.api_key_env} environment variable to your API key.")
    return AsyncOpenAI(base_url=cfg.agent.base_url, api_key=key)


def server_params(cfg: BenchConfig, method: str, trial: int, session: str) -> StdioServerParameters:
    env = {"PYTHONPATH": os.environ["PYTHONPATH"]} if os.environ.get("PYTHONPATH") else None
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "orfs_bench", "--config", str(cfg.path), "serve", "--method", method,
              "--trial", str(trial), "--session", session],
        env=env,
    )


async def _complete(llm: Any, **kwargs: Any) -> Any:
    delay = 5.0
    for attempt in range(4):
        try:
            return await llm.chat.completions.create(**kwargs)
        except Exception as e:  # network or provider error: retry a few times, then give up
            if attempt == 3:
                raise
            print(f"  model call failed ({type(e).__name__}: {e}); retrying in {delay:.0f} s", file=sys.stderr)
            await asyncio.sleep(delay)
            delay *= 2


async def run_agent(cfg: BenchConfig, model: str, method: str, trial: int, session: str,
                    server: Any = None, llm: Any = None, ledger: Ledger | None = None,
                    log: Any = print) -> dict[str, Any]:
    """Run one agent trial. `server` defaults to launching `orfs_bench serve` over stdio."""
    llm = llm or make_llm(cfg)
    ledger = ledger or Ledger(cfg.out_dir / "ledger.jsonl")
    server = server or server_params(cfg, method, trial, session)
    transcript = cfg.out_dir / "transcripts" / f"{method}-t{trial}-{session}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)

    tokens_in = tokens_out = tokens_reasoning = 0
    turns = invalid = nudges = 0
    budget_left: int | None = None
    started = time.monotonic()
    final_text = ""

    def record(entry: dict[str, Any]) -> None:
        with open(transcript, "a") as f:
            f.write(json.dumps(entry, default=str) + "\n")

    async with Client(server, read_timeout_seconds=cfg.flow.run_timeout_s * 3 + 600) as mcp:
        tools = (await mcp.list_tools()).tools
        oa_tools = [{"type": "function",
                     "function": {"name": t.name, "description": t.description or "",
                                  "parameters": t.input_schema}} for t in tools]
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": "Start now. Use the tools to tune the flow."},
        ]
        while turns < cfg.agent.max_turns:
            turns += 1
            kwargs: dict[str, Any] = {"model": model, "messages": messages, "tools": oa_tools}
            if cfg.agent.temperature is not None:
                kwargs["temperature"] = cfg.agent.temperature
            resp = await _complete(llm, **kwargs)
            i, o, r = _usage(resp)
            tokens_in, tokens_out, tokens_reasoning = tokens_in + i, tokens_out + o, tokens_reasoning + r
            msg = resp.choices[0].message
            messages.append(_msg_to_dict(msg))
            reasoning = _extra(msg, "reasoning")
            record({"turn": turns, "assistant": msg.content, "reasoning": reasoning,
                    "tool_calls": messages[-1].get("tool_calls")})
            if msg.content:
                log(f"  [{method} t{trial}] {msg.content.strip()[:300]}")
            elif isinstance(reasoning, str) and reasoning.strip():
                log(f"  [{method} t{trial}] (thinking) {reasoning.strip()[:200]}")

            if not getattr(msg, "tool_calls", None):
                if budget_left == 0 or nudges >= 3:
                    final_text = msg.content or ""
                    break
                nudges += 1
                left = "some" if budget_left is None else str(budget_left)
                messages.append({"role": "user", "content":
                                 f"You still have {left} runs left. Keep using the tools until the budget is used."})
                continue

            for tc in msg.tool_calls:
                name = tc.function.name
                try:
                    args = json.loads(tc.function.arguments or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                except (json.JSONDecodeError, ValueError) as e:
                    invalid += 1
                    text = json.dumps({"ok": False, "error": f"could not parse the tool arguments: {e}"})
                else:
                    result = await mcp.call_tool(name, args)
                    text = "\n".join(getattr(c, "text", "") for c in result.content)
                    if result.is_error:
                        invalid += 1  # e.g. unknown tool or arguments of the wrong type
                    try:
                        parsed = json.loads(text)
                        if isinstance(parsed, dict) and "budget_left" in parsed:
                            budget_left = parsed["budget_left"]
                    except json.JSONDecodeError:
                        pass
                record({"turn": turns, "tool": name, "arguments": tc.function.arguments, "result": text})
                messages.append({"role": "tool", "tool_call_id": tc.id,
                                 "content": text[: cfg.agent.max_tool_result_chars]})

        # make sure nothing the agent started is still running before we leave
        await mcp.call_tool("wait_for_runs", {"run_ids": []})

    usage = {"type": "agent_usage", "method": method, "trial": trial, "session": session, "model": model,
             "turns": turns, "prompt_tokens": tokens_in, "completion_tokens": tokens_out,
             "reasoning_tokens": tokens_reasoning, "invalid_tool_calls": invalid,
             "wall_s": round(time.monotonic() - started, 1), "final_answer": final_text}
    ledger.write(usage)
    return usage
