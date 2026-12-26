"""Command-line interface for eprj3-enclosure."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .config import (
    CliWritebackError,
    EnclosureConfig,
    EnclosureError,
    ProjectParseError,
    UnsupportedBoardError,
)
from .parser import parse_project


def _cmd_parse(args: argparse.Namespace) -> int:
    geom = parse_project(args.input)
    payload = json.dumps(geom, ensure_ascii=False, indent=2)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(payload + "\n", encoding="utf-8")
        print(
            json.dumps(
                {
                    "ok": True,
                    "output": str(out),
                    "board": geom["board"],
                    "summary": geom["summary"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(payload)

    if args.strict and not geom["board"].get("supported"):
        print(f"ERROR: {geom['board'].get('reason')}", file=sys.stderr)
        return 2
    return 0


def _cmd_generate(args: argparse.Namespace) -> int:
    from .generator import generate_enclosure_artifacts

    geom = json.loads(Path(args.input).read_text(encoding="utf-8"))
    cfg = EnclosureConfig.from_file(args.config)
    report = generate_enclosure_artifacts(
        geom,
        outdir=args.outdir,
        cfg=cfg,
        render_preview=not args.no_preview,
        pcb_step_path=args.pcb_step,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["digital_verification_pass"] else 1


def _cmd_run(args: argparse.Namespace) -> int:
    from .generator import generate_enclosure_artifacts

    geom = parse_project(args.input)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    geom_path = out / "board_geometry.json"
    geom_path.write_text(json.dumps(geom, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    cfg = EnclosureConfig.from_file(args.config)
    report = generate_enclosure_artifacts(
        geom,
        outdir=out,
        cfg=cfg,
        render_preview=not args.no_preview,
        pcb_step_path=args.pcb_step,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["digital_verification_pass"] else 1


def _cmd_writeback(args: argparse.Namespace) -> int:
    from .writeback import writeback_keepouts_to_copy

    geom = json.loads(Path(args.geometry).read_text(encoding="utf-8"))
    cfg = EnclosureConfig.from_file(args.config)
    retention = None
    if args.report:
        rep_data = json.loads(Path(args.report).read_text(encoding="utf-8"))
        retention = rep_data.get("retention")
    res = writeback_keepouts_to_copy(
        geom=geom,
        project_dir=args.project_dir,
        copy_dir=args.copy_dir,
        cfg=cfg,
        cli_bin=args.cli,
        verify_reopen=not args.no_verify,
        mode=args.mode,
        retention=retention,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["roundtrip_pass"] else 1


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from .mcp_server import run_stdio_server

    run_stdio_server()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="eprj3-enclosure",
        description="Automatic parametric 3D enclosure generator and Keepout write-back for JLCEDA Pro (.eprj3/.epro2)",
    )
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    # parse
    sp_parse = sub.add_parser("parse", help="Parse .eprj3/.epro2/.epcb2 into decoupled board_geometry.json")
    sp_parse.add_argument("-i", "--input", required=True, help="Path to .eprj3 dir/file, .epro2 archive, or .epcb2")
    sp_parse.add_argument("-o", "--output", default=None, help="Output board_geometry.json path (stdout if omitted)")
    sp_parse.add_argument("--strict", action="store_true", help="Exit with code 2 if board outline is unsupported")
    sp_parse.set_defaults(func=_cmd_parse)

    # generate
    sp_gen = sub.add_parser("generate", help="Generate STL/STEP enclosure and assembly report from board_geometry.json")
    sp_gen.add_argument("-i", "--input", required=True, help="Input board_geometry.json path")
    sp_gen.add_argument("-o", "--outdir", required=True, help="Output directory for STL/STEP/reports/preview")
    sp_gen.add_argument("-c", "--config", default=None, help="Optional parameter override JSON file")
    sp_gen.add_argument("--pcb-step", default=None, help="Optional real PCB 3D STEP file for exact height backfill & B-Rep surface interference check")
    sp_gen.add_argument("--no-preview", action="store_true", help="Skip rendering preview.png")
    sp_gen.set_defaults(func=_cmd_generate)

    # run (parse + generate)
    sp_run = sub.add_parser("run", help="End-to-end offline pipeline: parse .eprj3/.epro2 -> generate STL/STEP + reports")
    sp_run.add_argument("-i", "--input", required=True, help="Path to .eprj3 dir/file, .epro2 archive, or .epcb2")
    sp_run.add_argument("-o", "--outdir", required=True, help="Output directory")
    sp_run.add_argument("-c", "--config", default=None, help="Optional parameter override JSON file")
    sp_run.add_argument("--pcb-step", default=None, help="Optional real PCB 3D STEP file for exact height backfill & B-Rep surface interference check")
    sp_run.add_argument("--no-preview", action="store_true", help="Skip rendering preview.png")
    sp_run.set_defaults(func=_cmd_run)

    # writeback
    sp_wb = sub.add_parser("writeback", help="Write Keepout zones into an .eprj3 copy via JLCEDA Pro CLI")
    sp_wb.add_argument("-g", "--geometry", required=True, help="Input board_geometry.json path")
    sp_wb.add_argument("-p", "--project-dir", required=True, help="Source .eprj3 project directory (read-only)")
    sp_wb.add_argument("-d", "--copy-dir", required=True, help="Target copy directory for safe write-back")
    sp_wb.add_argument("-c", "--config", default=None, help="Optional parameter override JSON file")
    sp_wb.add_argument("-r", "--report", default=None, help="Optional assembly_report.json to reuse exact snap_ledge retention zones")
    sp_wb.add_argument("--cli", default=None, help="JLCEDA Pro CLI binary (default: LCEDA_CLI_BIN or lceda-pro)")
    sp_wb.add_argument("--mode", default="half_offline", choices=["half_offline", "offline", "online"], help="CLI session mode")
    sp_wb.add_argument("--no-verify", action="store_true", help="Skip reopen round-trip verification")
    sp_wb.set_defaults(func=_cmd_writeback)

    # mcp
    sp_mcp = sub.add_parser("mcp", help="Run lightweight stdio MCP server named 'eprj3-enclosure'")
    sp_mcp.set_defaults(func=_cmd_mcp)

    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except UnsupportedBoardError as exc:
        print(json.dumps({"ok": False, "error_type": "UnsupportedBoardError", "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except (ProjectParseError, CliWritebackError, ValueError, FileNotFoundError) as exc:
        print(json.dumps({"ok": False, "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except EnclosureError as exc:
        print(json.dumps({"ok": False, "error_type": type(exc).__name__, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
