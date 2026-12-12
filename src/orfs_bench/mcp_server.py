"""MCP server that lets any MCP client (this repo's agent, Claude Desktop, ...) drive the flow.

Every tool returns a JSON string. Mistakes come back as {"ok": false, "error": ...} instead of
raising, so the model can read and fix them, and each one is counted in the ledger.
"""

from __future__ import annotations

import json
from typing import Any

from mcp.server.mcpserver import MCPServer

from .bench import BenchSession

INSTRUCTIONS = """\
You are tuning an OpenROAD-flow-scripts (ORFS) run of a small digital design.
Call describe_task first: it lists the settings you may change, their ranges, the score
(lower is better) and your run budget. Each run_flow call spends one run of the budget,
including runs that fail. Use read_log to see why a run failed.
"""


def _j(obj: Any) -> str:
    return json.dumps(obj, default=str)


def build_server(session: BenchSession) -> MCPServer:
    server = MCPServer("orfs-bench", instructions=INSTRUCTIONS)

    @server.tool()
    def describe_task() -> str:
        """Describe the design, the settings you may change (with ranges), the score and the run budget."""
        return _j(session.describe())

    @server.tool()
    def run_flow(settings: dict[str, Any], wait: bool = True) -> str:
        """Run the full flow once with these settings, e.g. {"CORE_UTILIZATION": 45, "PLACE_DENSITY": 0.62}.

        Settings you leave out keep the design's own value. Spends one run of the budget.
        With wait=true (default) this returns when the run finishes, with its score and metrics.
        With wait=false it returns a run_id at once, so you can start up to max_parallel_runs
        runs together and then call wait_for_runs.
        """
        res = session.submit(settings)
        if res.get("ok") and wait:
            return _j(session.wait([res["run_id"]]))
        return _j(res)

    @server.tool()
    def wait_for_runs(run_ids: list[str], timeout_s: int = 3600) -> str:
        """Wait until these runs finish (or timeout_s passes) and return their results."""
        return _j(session.wait(run_ids, timeout_s))

    @server.tool()
    def get_metrics(run_id: str) -> str:
        """Return the status, score and metrics of one run."""
        return _j(session.get(run_id))

    @server.tool()
    def read_log(run_id: str, stage: str, tail_lines: int = 60) -> str:
        """Return the last lines of a run's log for a stage, such as "floorplan", "place", "cts",
        "route" or "make" (the overall build output). The reply lists the logs that exist."""
        return _j(session.read_log(run_id, stage, tail_lines))

    @server.tool()
    def list_runs() -> str:
        """List every run so far with its settings, status and score, and the best run id."""
        return _j(session.list_runs())

    return server


def serve(session: BenchSession) -> None:
    try:
        build_server(session).run("stdio")
    finally:
        session.close()
