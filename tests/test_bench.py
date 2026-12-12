"""Tests run against the fake flow, so they need no OpenROAD install and no API key."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from orfs_bench.agent import run_agent
from orfs_bench.autotuner_bridge import autotuner_space, import_autotuner
from orfs_bench.baselines import run_random
from orfs_bench.bench import BenchSession, load_space, make_runner
from orfs_bench.config import load_config
from orfs_bench.fake import create_demo_flow
from orfs_bench.ledger import Ledger
from orfs_bench.mcp_server import build_server
from orfs_bench.metrics import parse_metrics
from orfs_bench.objective import evaluate
from orfs_bench.report import best_so_far, build_report, write_report
from orfs_bench.space import read_clock_period, write_clock_period

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"


@pytest.fixture
def cfg(tmp_path):
    shutil.copy(ROOT / "bench.demo.toml", tmp_path / "bench.toml")
    c = load_config(tmp_path / "bench.toml")
    create_demo_flow(c.flow.flow_dir_host)
    c.runs_per_trial = 6
    return c


# ---- pure pieces ---------------------------------------------------------------------------

def test_clock_rewrite_both_styles():
    a = "set clk_period 10.0\ncreate_clock -period $clk_period [get_ports clk]\n"
    assert read_clock_period(a) == 10.0
    assert read_clock_period(write_clock_period(a, 8.5)) == 8.5
    b = "create_clock -name core_clock -period 5.2 [get_ports clk]\n"
    assert read_clock_period(b) == 5.2
    assert "-period 4.4" in write_clock_period(b, 4.4)


def test_space_validation(cfg):
    space = load_space(cfg)
    assert space.default_clock == 10.0
    assert space.params["CLK_PERIOD"].lo == 7.0 and space.params["CLK_PERIOD"].hi == 13.0
    clean, errors = space.validate({"CORE_UTILIZATION": 45, "PLACE_DENSITY": 0.613, "CLK_PERIOD": "9.5"})
    assert errors == [] and clean == {"CORE_UTILIZATION": 45, "PLACE_DENSITY": 0.61, "CLK_PERIOD": 9.5}
    _, errors = space.validate({"CORE_UTILIZATION": 45.5, "PLACE_DENSITY": 2, "FOO": 1, "CLK_PERIOD": True})
    assert len(errors) == 4
    _, errors = space.validate([1, 2])
    assert errors


def test_metrics_and_objective():
    data = {
        "constraints": {"clocks__details": ["core_clock: 10.0000"]},
        "floorplan": {"design__instance__utilization": 0.4},
        "detailedroute": {"route__drc_errors": 0, "route__wirelength": 1234},
        "finish": {"timing__setup__ws": -0.5, "design__instance__area": "9000", "power__total": "ERR"},
    }
    m = parse_metrics(data, "finish")
    assert m.clk_period == 10.0 and m.worst_slack == -0.5 and m.instance_area == 9000 and m.total_power is None
    ev = evaluate(m, "autotuner", "finish", None)
    assert ev.score == pytest.approx(1050.0) and ev.feasible
    ev2 = evaluate(m, "area_at_timing", "finish", None)
    assert ev2.score is None and not ev2.feasible
    assert evaluate(None, "autotuner", "finish", None).score is None


def test_best_so_far():
    runs = [{"run_index": 1, "score": None}, {"run_index": 2, "score": 5.0}, {"run_index": 4, "score": 3.0}]
    assert best_so_far(runs, 5) == [None, 5.0, 5.0, 3.0, 3.0]


# ---- a session on the fake flow ------------------------------------------------------------

def test_make_command_contents(cfg):
    space = load_space(cfg)
    runner = make_runner(cfg, space)
    cmd = runner.make_command("x-r01", {"CORE_UTILIZATION": 40, "CLK_PERIOD": 9.0}, "/f/bench_sdc/x.sdc")
    assert "FLOW_VARIANT=x-r01" in cmd and "CORE_UTILIZATION=40" in cmd
    assert "CLK_PERIOD" not in cmd and "SDC_FILE=/f/bench_sdc/x.sdc" in cmd
    assert cmd.startswith("timeout ")
    mcmd = runner.metrics_command("x-r01")
    assert "-o logs/sky130hd/gcd/x-r01/metrics.json" in mcmd


def test_session_budget_failure_and_logs(cfg):
    s = BenchSession(cfg, "unit", 1)
    bad = s.submit({"CORE_UTILIZATION": 60, "PLACE_DENSITY": 0.4})  # fails in placement
    ok = s.submit({"CORE_UTILIZATION": 50, "PLACE_DENSITY": 0.55, "CLK_PERIOD": 8.0})
    res = s.wait([bad["run_id"], ok["run_id"]])
    st = {r["run_id"]: r for r in res["runs"]}
    assert st[bad["run_id"]]["status"] == "flow_failed"
    assert st[ok["run_id"]]["status"] == "ok" and st[ok["run_id"]]["score"] is not None
    log = s.read_log(bad["run_id"], "place")
    assert log["ok"] and "GPL-0302" in log["tail"]
    assert s.submit({"NOPE": 1})["ok"] is False
    for _ in range(4):
        assert s.submit({})["ok"]
    over = s.submit({})
    assert over["ok"] is False and over["budget_left"] == 0
    s.wait()
    s.close()
    events = Ledger(cfg.out_dir / "ledger.jsonl").read()
    assert sum(e["type"] == "run" for e in events) == 6
    assert sum(e["type"] == "invalid_call" for e in events) == 1


def test_random_and_report(cfg):
    for t in (1, 2):
        run_random(cfg, t, log=lambda *_: None)
    rep = build_report(cfg)
    s = rep["summary"][0]
    assert s["method"] == "random" and s["trials"] == 2 and s["median_best_score"] is not None
    files = write_report(cfg, rep)
    assert any(p.suffix == ".png" for p in files)
    assert (cfg.out_dir / "report.md").read_text().startswith("# Results")


def test_autotuner_bridge(cfg, tmp_path):
    space = load_space(cfg)
    at = autotuner_space(cfg, space)
    assert at["_SDC_CLK_PERIOD"]["minmax"] == [7.0, 13.0] and at["_SDC_CLK_PERIOD"]["step"] == 0
    assert at["CORE_UTILIZATION"] == {"type": "int", "minmax": [20, 70], "step": 1}  # step 0 would freeze it
    s = BenchSession(cfg, "seed", 1)
    s.wait([s.submit({"CORE_UTILIZATION": 45, "PLACE_DENSITY": 0.6})["run_id"]])
    s.close()
    rows = import_autotuner(cfg, space, cfg.flow.flow_dir_host / "logs", trial=1)
    assert len(rows) == 1 and rows[0]["score"] is not None


# ---- MCP server and agent ------------------------------------------------------------------

class ScriptedLLM:
    """Plays the model: a fixed script that exercises every tool and a few mistakes."""

    def __init__(self):
        self.step = 0
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    @staticmethod
    def _call(name, args, raw=None):
        return SimpleNamespace(id=f"call_{name}_{os.urandom(2).hex()}",
                               function=SimpleNamespace(name=name, arguments=raw or json.dumps(args)))

    def _reply(self, content, calls=None):
        msg = SimpleNamespace(content=content, tool_calls=calls)
        usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=50, completion_tokens_details=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)], usage=usage)

    async def create(self, **kw):
        msgs = kw["messages"]
        last = next((json.loads(m["content"]) for m in reversed(msgs) if m["role"] == "tool"), {})
        self.step += 1
        st = self.step
        if st == 1:
            return self._reply("Reading the task.", [self._call("describe_task", {})])
        if st == 2:
            return self._reply("Low density on purpose.", [self._call(
                "run_flow", {"settings": {"CORE_UTILIZATION": 60, "PLACE_DENSITY": 0.4}})])
        if st == 3:
            rid = last["runs"][0]["run_id"]
            return self._reply("Why did it fail?", [self._call("read_log", {"run_id": rid, "stage": "place"})])
        if st == 4:
            return self._reply("Two mistakes.", [self._call("run_flow", {"settings": {"FOO": 1}}),
                                                 self._call("run_flow", {}, raw="{not json")])
        if st == 5:
            return self._reply("Two in parallel.", [
                self._call("run_flow", {"settings": {"CORE_UTILIZATION": 50, "PLACE_DENSITY": 0.56}, "wait": False}),
                self._call("run_flow", {"settings": {"CORE_UTILIZATION": 48, "PLACE_DENSITY": 0.58}, "wait": False})])
        if st == 6:
            ids = [json.loads(m["content"])["run_id"] for m in msgs[-2:]]
            return self._reply(None, [self._call("wait_for_runs", {"run_ids": ids})])
        if st == 7:
            return self._reply("Stopping early to test the nudge.")
        if last.get("budget_left", 1) > 0:
            return self._reply(None, [self._call("run_flow", {"settings": {"CLK_PERIOD": 8.0}})])
        return self._reply("Best run is the 8.0 period one. Done.")


def test_agent_against_in_process_server(cfg):
    session = BenchSession(cfg, "agent-scripted", 1, session="abcd")
    server = build_server(session)
    usage = asyncio.run(run_agent(cfg, "scripted", "agent-scripted", 1, "abcd", server=server,
                                  llm=ScriptedLLM(), log=lambda *_: None))
    session.close()
    assert usage["invalid_tool_calls"] == 1  # the unparsable arguments; FOO is counted by the server
    assert session.budget_left == 0
    events = Ledger(cfg.out_dir / "ledger.jsonl").read()
    runs = [e for e in events if e["type"] == "run"]
    assert len(runs) == 6 and any(r["status"] == "flow_failed" for r in runs)
    assert sum(e["type"] == "invalid_call" for e in events) == 1
    assert usage["final_answer"].startswith("Best run")
    rep = build_report(cfg)
    row = rep["summary"][0]
    assert row["invalid_calls_per_trial"] == 2 and row["tokens_per_trial"] > 0


def test_mcp_over_stdio(cfg):
    from mcp import Client, StdioServerParameters

    async def go():
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "orfs_bench", "--config", str(cfg.path), "serve", "--method", "stdio", "--trial", "1"],
            env={"PYTHONPATH": str(SRC)})
        async with Client(params, read_timeout_seconds=60) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert {"describe_task", "run_flow", "wait_for_runs", "get_metrics", "read_log", "list_runs"} <= names
            d = json.loads((await c.call_tool("describe_task", {})).content[0].text)
            assert d["budget_total"] == 12  # the demo config's own budget (the fixture's override is in-memory)
            r = json.loads((await c.call_tool("run_flow", {"settings": {"CORE_UTILIZATION": 45}})).content[0].text)
            assert r["runs"][0]["status"] == "ok"

    asyncio.run(go())


def test_reasoning_is_passed_back_and_recorded(cfg):
    seen = []

    class ThinkingLLM(ScriptedLLM):
        def _reply(self, content, calls=None):
            resp = super()._reply(content, calls)
            msg = resp.choices[0].message
            msg.reasoning = f"thinking at step {self.step}"
            msg.reasoning_details = [{"type": "reasoning.text", "text": msg.reasoning, "index": 0}]
            return resp

        async def create(self, **kw):
            seen.append([m for m in kw["messages"] if m["role"] == "assistant"])
            return await super().create(**kw)

    session = BenchSession(cfg, "agent-thinking", 1, session="th01")
    asyncio.run(run_agent(cfg, "scripted", "agent-thinking", 1, "th01", server=build_server(session),
                          llm=ThinkingLLM(), log=lambda *_: None))
    session.close()
    # the second call already carries the first reply's reasoning, unchanged
    assert seen[1][0]["reasoning_details"][0]["text"] == "thinking at step 1"
    lines = (cfg.out_dir / "transcripts" / "agent-thinking-t1-th01.jsonl").read_text().splitlines()
    assert json.loads(lines[0])["reasoning"] == "thinking at step 1"


def test_report_baseline_from_check(cfg):
    s = BenchSession(cfg, "check", 0, budget=1)
    s.wait([s.submit({})["run_id"]])
    s.close()
    run_random(cfg, 1, log=lambda *_: None)
    rep = build_report(cfg)
    base = rep["baseline"]
    assert base is not None
    row = rep["summary"][0]
    assert row["vs_default_pct"] == round((base - row["median_best_score"]) / base * 100, 2)
    assert all(r["method"] != "check" for r in rep["summary"])
    write_report(cfg, rep)
    assert "Design's own settings score" in (cfg.out_dir / "report.md").read_text()
