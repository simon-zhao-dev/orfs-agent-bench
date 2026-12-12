"""A stand-in for the real flow, so the whole pipeline (server, agent, baselines, report) can be
tried before OpenROAD is installed. Its numbers are invented and mean nothing about real chips.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import time
from pathlib import Path

DEMO_SDC = """\
current_design gcd
set clk_name core_clock
set clk_port_name clk
set clk_period 10.0
create_clock -name $clk_name -period $clk_period [get_ports $clk_port_name]
"""


def create_demo_flow(flow_dir: Path, platform: str = "sky130hd", design: str = "gcd") -> None:
    d = flow_dir / "designs" / platform / design
    d.mkdir(parents=True, exist_ok=True)
    (d / "constraint.sdc").write_text(DEMO_SDC)
    (d / "config.mk").write_text(f"export DESIGN_NAME = {design}\nexport PLATFORM = {platform}\n")


class FakeExecutor:
    def __init__(self, flow_dir: Path, delay_s: float = 0.0):
        self.flow_dir = Path(flow_dir)
        self.delay_s = delay_s

    def run(self, cmd: str, log_path: Path, timeout_s: int) -> int | None:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        tokens = shlex.split(cmd)
        if "util/genMetrics.py" in tokens:
            log_path.write_text("fake genMetrics: metrics.json was written by the fake make\n")
            return 0
        if "make" not in tokens:
            log_path.write_text(f"fake executor: unknown command {cmd}\n")
            return 2
        args = dict(t.split("=", 1) for t in tokens if re.match(r"^[A-Z_][A-Z0-9_]*=", t))
        variant = args["FLOW_VARIANT"]
        cfg_path = self.flow_dir / args["DESIGN_CONFIG"]
        design_dir = cfg_path.parent
        platform, design = design_dir.parent.name, design_dir.name
        sdc = Path(args["SDC_FILE"]) if "SDC_FILE" in args else design_dir / "constraint.sdc"
        m = re.search(r"set\s+clk_period\s+([0-9.]+)", sdc.read_text())
        clk = float(m.group(1)) if m else 10.0
        util = float(args.get("CORE_UTILIZATION", 40))
        dens = float(args.get("PLACE_DENSITY", 0.6))

        logs = self.flow_dir / "logs" / platform / design / variant
        logs.mkdir(parents=True, exist_ok=True)
        if self.delay_s:
            time.sleep(self.delay_s)
        (logs / "1_1_yosys.log").write_text("fake synthesis done\n")
        (logs / "2_1_floorplan.log").write_text(f"fake floorplan: core utilization {util:g}%\n")

        if dens < util / 100 + 0.05:
            (logs / "3_3_place_gp.log").write_text(
                f"[ERROR GPL-0302] Use a higher -density or re-floorplan with a larger core area.\n"
                f"Given target density: {dens:.2f}\nSuggested target density: {util / 100 + 0.05:.2f}\n")
            log_path.write_text("make: *** [global_place] Error 1\n")
            return 2

        jitter = int(hashlib.sha256(cmd.encode()).hexdigest()[:6], 16) / 0xFFFFFF - 0.5
        path_delay = 7.0 + 0.002 * (util - 50) ** 2 + 25 * (dens - 0.55) ** 2 + 0.05 * jitter
        ws = clk - path_delay
        drc = 3 if dens > 0.88 else 0
        (logs / "3_3_place_gp.log").write_text("fake global placement done\n")
        (logs / "5_2_route.log").write_text(f"fake detailed route: {drc} DRC violations\n")
        metrics = {
            "constraints": {"clocks__details": [f"core_clock: {clk:.4f}"]},
            "floorplan": {"design__instance__utilization": util / 100},
            "detailedroute": {"route__drc_errors": drc, "route__wirelength": int(30000 * 40 / util)},
            "finish": {
                "timing__setup__ws": round(ws, 4),
                "power__total": round(0.004 * 10 / clk, 6),
                "design__instance__utilization": util / 100,
                "design__instance__area": round(9000 + 600 * max(0.0, -ws), 2),
                "design__core__area": round(9000 / (util / 100), 2),
                "design__die__area": round(9000 / (util / 100) * 1.2, 2),
            },
        }
        (logs / "metrics.json").write_text(json.dumps(metrics, indent=2))
        log_path.write_text("fake make finished\n")
        return 0
