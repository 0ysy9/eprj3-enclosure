"""Tests for CLI entry points, Keepout spec builder, and lightweight MCP server tools."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from eprj3_enclosure import mcp_server
from eprj3_enclosure.parser import parse_project
from eprj3_enclosure.writeback import build_keepout_specs

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "fixtures"


def test_keepout_spec_builder():
    geom = parse_project(FIXTURES / "rounded_rect_m3")
    specs = build_keepout_specs(geom)
    assert len(specs) == 8  # 4 screw bosses + 4 wall strips
    boss_specs = [s for s in specs if s["layer"] == 12]
    wall_specs = [s for s in specs if s["layer"] == 1]
    assert len(boss_specs) == 4
    assert len(wall_specs) == 4
    assert all(s["ruleType"] == [2, 5] for s in boss_specs)
    assert all(s["ruleType"] == [2] for s in wall_specs)


def test_cli_non_rect_exits_with_code_2(tmp_path: Path):
    proc = subprocess.run(
        [sys.executable, "-m", "eprj3_enclosure.cli", "run", "-i", str(FIXTURES / "non_rect_lshape"), "-o", str(tmp_path / "out")],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    err = json.loads(proc.stderr.strip())
    assert err["ok"] is False
    assert err["error_type"] == "UnsupportedBoardError"


def test_cli_run_rounded_rect(tmp_path: Path):
    outdir = tmp_path / "run_out"
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "eprj3_enclosure.cli",
            "run",
            "-i",
            str(FIXTURES / "rounded_rect_m3"),
            "-o",
            str(outdir),
            "--no-preview",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["digital_verification_pass"] is True
    assert (outdir / "board_geometry.json").exists()
    assert (outdir / "bottom_shell.stl").exists()
    assert (outdir / "top_shell.stl").exists()
    assert (outdir / "assembly_report.md").exists()


def test_mcp_server_tools(tmp_path: Path):
    assert mcp_server.mcp.name == "eprj3-enclosure"
    cfg_res = mcp_server.get_default_config()
    assert "default_config" in cfg_res
    assert "enable_header_top_slots" in cfg_res["default_config"]

    geom_path = tmp_path / "geom.json"
    parse_res = mcp_server.parse_eprj3(str(FIXTURES / "rounded_rect_m3"), str(geom_path))
    assert parse_res["board"]["shape"] == "rounded_rectangle"
    assert geom_path.exists()

    gen_res = mcp_server.generate_enclosure(str(geom_path), str(tmp_path / "mcp_out"), render_preview=False)
    assert gen_res["digital_verification_pass"] is True
