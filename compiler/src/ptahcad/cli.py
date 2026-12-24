"""Command-line interface: ``ptahcad check|ast|typed|solve|build|kinematics|sim|place|order|codes``.

Exit codes: 0 success (warnings allowed), 1 the program has errors,
2 usage or I/O error.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ptahcad import diagnostics as diag
from ptahcad.api import (
    CompileResult,
    build,
    check_file,
    data,
    display,
    firmwares,
    generate,
    kinematics,
    orders,
    parse_assignment,
    placements,
    show,
    simulate,
    solve,
    virtual_board,
    wiring,
)
from ptahcad.semantic import typed
from ptahcad.syntax import ast


def _parser() -> argparse.ArgumentParser:  # noqa: PLR0915 - one statement per option
    p = argparse.ArgumentParser(prog="ptahcad", description="PtahCAD DSL compiler")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check", help="parse and type-check a program")
    c.add_argument("file")
    a = sub.add_parser("ast", help="print the untyped AST as JSON")
    a.add_argument("file")
    a.add_argument("--spans", action="store_true", help="include source spans")
    t = sub.add_parser("typed", help="print the typed program as JSON")
    t.add_argument("file")
    s = sub.add_parser("solve", help="solve the constraints and explain each value")
    s.add_argument("file")
    s.add_argument("--json", action="store_true", help="print a machine-readable report")
    b = sub.add_parser("build", help="solve, build parts and export STEP/STL")
    b.add_argument("file")
    b.add_argument("--out", default="build", help="output directory (default: build)")
    b.add_argument("--part", help="build only this part")
    b.add_argument(
        "--format",
        action="append",
        choices=["step", "stl", "svg", "pcb"],
        help="repeatable (default: all)",
    )
    b.add_argument(
        "--set", action="append", default=[], metavar="NAME=VALUE", help="value of an unknown"
    )
    b.add_argument("--json", action="store_true", help="print a machine-readable report")
    w = sub.add_parser("show", help="print the value of a let or a param, field by field")
    w.add_argument("file")
    w.add_argument("name", nargs="+")
    for q in (c, w):  # show: numbers in mm, g, deg, s, N
        q.add_argument("--json", action="store_true", help="print a machine-readable report")
    r = sub.add_parser("wiring", help="print what each cable joins, and the bus addresses")
    r.add_argument("file")
    k = sub.add_parser("kinematics", help="print the kinematic graph of each assembly")
    k.add_argument("file")
    k.add_argument("--assembly", help="only this assembly")
    k.add_argument(
        "--pose", action="append", default=[], metavar="JOINT=VALUE", help="joint coordinate"
    )
    k.add_argument("--json", action="store_true", help="print a machine-readable report")
    m = sub.add_parser("sim", help="export each assembly to MJCF and check it in MuJoCo")
    m.add_argument("file")
    m.add_argument("--out", default="build/sim", help="output directory (default: build/sim)")
    m.add_argument("--assembly", help="only this assembly")
    m.add_argument("--steps", type=int, default=2000, help="simulated steps of 1 ms (default 2000)")
    m.add_argument("--kp", type=float, help="servo stiffness, N m/rad (default 1, not a datasheet)")
    m.add_argument("--kv", type=float, help="servo damping, N m s/rad (default 0.01)")
    m.add_argument("--json", action="store_true", help="print a machine-readable report")
    g = sub.add_parser("generate", help="run a generate block (topology optimisation), write STL")
    g.add_argument("file")
    g.add_argument("block", help="name of the generate block")
    g.add_argument("--out", default="build", help="output directory (default: build)")
    g.add_argument(
        "--backend",
        default="auto",
        choices=["auto", "numpy", "torch"],
        help="array library of the solver (auto: torch on a GPU if there is one)",
    )
    g.add_argument("--verify", action="store_true", help="check the result with CalculiX")
    g.add_argument("--quiet", action="store_true", help="do not print each iteration")
    q = sub.add_parser("place", help="place the free parts of the boards, and choose free pins")
    q.add_argument("file")
    q.add_argument("--board", help="only this board")
    q.add_argument("--seed", type=int, default=1, help="another number, another placement")
    q.add_argument(
        "--heat",
        type=float,
        default=1.0,
        help="1: forget the positions of the program; 0.1: improve them, keep their arrangement",
    )
    q.add_argument(
        "--effort",
        type=float,
        default=1.0,
        help="times the usual number of tries; 0: judge the board as it is",
    )
    q.add_argument(
        "--write", action="store_true", help="write the result into the program, if it is better"
    )
    q.add_argument("--json", action="store_true", help="print a machine-readable report")
    o = sub.add_parser("order", help="draw, check and export the boards for their house")
    o.add_argument("file")
    o.add_argument("--board", help="only this board")
    o.add_argument("--out", default="build/order", help="output directory (default: build/order)")
    o.add_argument("--lang", default="en", choices=["en", "fr"], help="language of the reports")
    o.add_argument("--offline", action="store_true", help="use the stock already read")
    o.add_argument("--seconds", type=int, default=240, help="time to draw the tracks, for a try")
    o.add_argument("--json", action="store_true", help="print a machine-readable report")
    f = sub.add_parser("firmware", help="write the program of the boards, tried first")
    f.add_argument("file")
    f.add_argument("--board", help="only this board")
    f.add_argument("--out", default="build", help="output directory (default: build)")
    f.add_argument("--lang", default="en", choices=["en", "fr"], help="language of the reports")
    f.add_argument("--untried", action="store_true", help="do not run it on a simulated chip first")
    f.add_argument("--json", action="store_true", help="print a machine-readable report")
    v = sub.add_parser("virtual", help="run a board in this computer, at the end of a port")
    v.add_argument("file")
    v.add_argument("--board", help="this board (default: the first)")
    v.add_argument("--seconds", type=float, help="for how long (default: until Ctrl+C)")
    sub.add_parser("talk", help="show what a board measures, or move its servos (talk --help)")
    d = sub.add_parser("doctor", help="say which outside programs are installed, and how to")
    d.add_argument("--json", action="store_true", help="print a machine-readable report")
    sub.add_parser("codes", help="list every diagnostic code")
    i = sub.add_parser(
        "import-box", help="turn the box generator's parametres.json into a .ptah program"
    )
    i.add_argument("json_file")
    i.add_argument("--name", default="coffret", help="name of the box and module")
    i.add_argument("--out", help="write the program here instead of printing it")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    asked = sys.argv[1:] if argv is None else argv
    if asked[:1] == ["talk"]:
        from ptahcad.electronics import ptahcad_board  # noqa: PLC0415 - it reads its own options

        return ptahcad_board.main(asked[1:], "ptahcad talk")
    args = _parser().parse_args(asked)
    if args.command == "codes":
        for code, meaning in sorted(diag.CODES.items()):
            print(f"{code}\t{meaning}")
        return 0
    if args.command == "import-box":
        return _import_box(args)
    if args.command == "doctor":
        return _doctor(args)
    try:
        result = check_file(args.file)
    except OSError as exc:
        print(f"ptahcad: cannot read {args.file}: {exc.strerror}", file=sys.stderr)
        return 2
    except UnicodeDecodeError:
        print(f"ptahcad: {args.file} is not valid UTF-8", file=sys.stderr)
        return 2

    if args.command == "show":
        return _show(args, result)
    if args.command == "wiring":
        return _wiring(result)
    if args.command == "check":
        if args.json:
            print(json.dumps(result.report(), indent=2, ensure_ascii=False))
        else:
            if result.diagnostics:
                print(result.render(), file=sys.stderr)
            if result.ok:
                print(f"{args.file}: ok")
        return 0 if result.ok else 1

    if args.command == "build":
        return _build(args, result)
    if args.command == "solve":
        return _solve(args, result)
    if args.command == "kinematics":
        return _kinematics(args, result)
    if args.command == "sim":
        return _sim(args, result)
    if args.command == "generate":
        return _generate(args, result)
    if args.command == "place":
        return _place(args, result)
    if args.command == "order":
        return _order(args, result)
    if args.command == "firmware":
        return _firmware(args, result)
    if args.command == "virtual":
        return _virtual(args, result)

    if result.ast is None or (args.command == "typed" and not result.ok):
        print(result.render(), file=sys.stderr)
        return 1
    if args.command == "ast":
        data = {
            "format_version": ast.AST_FORMAT_VERSION,
            "program": ast.to_json(result.ast, spans=args.spans),
        }
    else:
        assert result.typed is not None
        data = {
            "format_version": typed.TYPED_FORMAT_VERSION,
            "program": typed.to_json(result.typed),
        }
    print(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def _doctor(args: argparse.Namespace) -> int:
    """``ptahcad doctor``: the outside programs of the electronics chain."""
    from ptahcad.electronics import tools  # noqa: PLC0415

    found = tools.survey()
    if args.json:
        print(json.dumps([t.to_json() for t in found], indent=2, ensure_ascii=False))
    else:
        for t in found:
            state = f"{t.version or 'found'}  {t.found}" if t.found else f"MISSING  {t.install}"
            print(f"{t.name:20s} {t.role:34s} {state}")
    return 0 if all(t.found for t in found) else 1


def _place(args: argparse.Namespace, result: CompileResult) -> int:
    """``ptahcad place file``: connections as short and as little crossed as possible."""
    made = placements(result, board=args.board, seed=args.seed, heat=args.heat, effort=args.effort)
    if args.json:
        print(json.dumps(made.report(), indent=2, ensure_ascii=False))
    else:
        if made.diagnostics:
            print("\n".join(d.render(result.source) for d in made.diagnostics), file=sys.stderr)
        for p, _ in made.boards:
            print(p.board)
            for name, s in (("before", p.before), ("after", p.after)):
                print(
                    f"  {name:7s} {s.crossings:4d} crossings, {s.wire_mm:7.1f} mm of connections, "
                    f"{s.copper_mm2:.0f} mm² under a current, "
                    f"{s.overlaps} overlap(s), {s.outside} part(s) outside"
                )
            for c in p.pins:
                if c.before != c.after:
                    print(f"  {c.net}: {c.ref}.{c.before} -> {c.after} ({c.function})")
    kept = [p.board for p, _ in made.boards if p.after != p.before and not p.better]
    for name in kept:
        print(
            f"{name}: the program's own positions are better, nothing to write: "
            "search longer (--effort) or elsewhere (--seed)",
            file=sys.stderr,
        )
    if args.write and made.ok and made.source is not None and not kept:
        Path(args.file).write_text(made.source, encoding="utf-8")
    return 0 if made.ok and all(p.legal for p, _ in made.boards) else 1


def _order(args: argparse.Namespace, result: CompileResult) -> int:
    """``ptahcad order file``: one folder per board, ready for its house, and a verdict."""

    def say(board: str, step: str) -> None:
        print(f"{board}: {step}…", file=sys.stderr)  # with --json too: the report is on stdout

    made = orders(
        result,
        args.out,
        board=args.board,
        language=args.lang,
        online=not args.offline,
        seconds=args.seconds,
        say=say,
    )
    if args.json:
        print(json.dumps(made.report(), indent=2, ensure_ascii=False))
        return 0 if made.ok else 1
    shown = [d for d in made.diagnostics if d.severity is not diag.Severity.NOTE]
    if shown:
        print("\n".join(d.render(result.source) for d in shown), file=sys.stderr)
    for b in made.boards:
        print(b["verdict"])
        for s in b["steps"]:
            print(f"  {'✓' if s['ok'] else '✗'} {s['text']}")
        for f in b["findings"]:
            print(f"  {f['level']:8s} {f['text']}")
        print(f"  {b['folder']}")
    return 0 if made.ok else 1


def _firmware(args: argparse.Namespace, result: CompileResult) -> int:
    """``ptahcad firmware file``: the file that goes into the chip of each board."""

    def say(board: str) -> None:
        if not args.json:
            print(f"{board}: trial on a simulated chip…", file=sys.stderr)

    made = firmwares(
        result,
        args.out,
        board=args.board,
        language=args.lang,
        attempt=not args.untried,
        say=say,
    )
    if args.json:
        print(json.dumps(made.report(), indent=2, ensure_ascii=False))
        return 0 if made.ok else 1
    shown = [d for d in made.diagnostics if d.severity is not diag.Severity.NOTE]
    if shown:
        print("\n".join(d.render(result.source) for d in shown), file=sys.stderr)
    for b in made.boards:
        print(f"{'✓' if b['ok'] else '✗'} {b['path']}: {b['state']}")
        for f in b["findings"]:
            print(f"  {f['level']:8s} {f['text']}")
    return 0 if made.ok else 1


def _virtual(args: argparse.Namespace, result: CompileResult) -> int:
    """``ptahcad virtual file``: a board that runs, and what its pins do."""
    board, diagnostics = virtual_board(result, args.board)
    if board is None:
        print("\n".join(d.render(result.source) for d in diagnostics), file=sys.stderr)
        return 1
    from ptahcad.electronics.virtual import lent  # noqa: PLC0415 - extra 'pcb'

    end = time.monotonic() + (args.seconds or math.inf)
    with lent(board) as port, contextlib.suppress(KeyboardInterrupt):
        print(f"It runs at the end of {port}. In another terminal:")
        print(f"    ptahcad talk --port {port}\n(Ctrl+C stops it)", flush=True)
        before = ""
        while time.monotonic() < end:
            now = board.look()
            on = {k: [n for n, v in now.get(k, {}).items() if v] for k in ("group", "light")}
            pulses = [f"{n} {us:.0f} µs" for n, us in now.get("servo", {}).items() if us]
            text = f"power: {', '.join(on['group']) or 'none'} | lit: {', '.join(on['light'])}"
            text += "".join(f"\n  {p}" for p in pulses)
            if text != before:
                print(text, flush=True)
            before = text
            time.sleep(0.2)
    return 0


def _generate(args: argparse.Namespace, result: CompileResult) -> int:
    """``ptahcad generate file block``: optimise, write <block>.stl and <block>.json."""
    from ptahcad.topology import stl_bytes  # noqa: PLC0415

    def progress(step: Any, _solid: Any, _result: Any) -> bool:
        if not args.quiet:
            print(
                f"  {step.iteration:3d}  volume {step.volume * 100:5.1f} %"
                f"  compliance {step.compliance:.4g} N.mm  {step.seconds:.2f} s"
                f"  ({step.cg_iterations} CG)",
                flush=True,
            )
        return True

    made = generate(result, args.block, progress=progress, backend=args.backend, verify=args.verify)
    if made.diagnostics:
        print("\n".join(d.render(result.source) for d in made.diagnostics), file=sys.stderr)
    if made.mesh is None:
        return 1
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{args.block}.stl").write_bytes(stl_bytes(made.mesh, args.block))
    (out / f"{args.block}.json").write_text(
        json.dumps(made.summary(), indent=2, ensure_ascii=False), encoding="utf-8"
    )
    stats = made.stats
    print(
        f"{args.block}: {stats['volume_fraction'] * 100:.1f} % kept,"
        f" compliance {stats['compliance_nmm']:.4g} N.mm,"
        f" {stats['mesh_volume_mm3'] / 1000:.1f} cm3, {stats['seconds']:.0f} s"
        f" -> {out / (args.block + '.stl')}"
    )
    check = stats.get("calculix")
    if check and check.get("ran"):
        for i, case in enumerate(check["cases"], 1):
            print(
                f"  CalculiX {check['element']} case {i}: compliance"
                f" {case['compliance_nmm']:.4g} N.mm, von Mises max"
                f" {case['max_von_mises_mpa']:.3g} MPa"
            )
    return 0 if made.ok else 1


def _import_box(args: argparse.Namespace) -> int:
    from ptahcad.laser.importer import box_program  # noqa: PLC0415

    try:
        params = json.loads(Path(args.json_file).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"ptahcad: cannot read {args.json_file}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(params, dict):
        print(f"ptahcad: {args.json_file} is not a JSON object", file=sys.stderr)
        return 2
    text = box_program(params, args.name)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"wrote {args.out}")
    else:
        print(text, end="")
    return 0


def _show(args: argparse.Namespace, result: CompileResult) -> int:
    if result.diagnostics:
        print(result.render(), file=sys.stderr)
    if args.json:
        try:
            values = {name: data(result, name) for name in args.name}
        except KeyError as missing:
            print(f"ptahcad: no let or param {missing}", file=sys.stderr)
            return 1
        print(json.dumps(values, indent=2, ensure_ascii=False))
        return 0 if result.ok else 1
    shown = [(name, show(result, name)) for name in args.name]
    for name, text in shown:
        if text is None:
            print(f"ptahcad: no let or param '{name}'", file=sys.stderr)
        else:
            print(text)
    return 0 if result.ok and all(text is not None for _, text in shown) else 1


def _wiring(result: CompileResult) -> int:
    if result.diagnostics:
        print(result.render(), file=sys.stderr)
    for assembly, cables in wiring(result).items():
        print(f"assembly {assembly}: {len(cables)} cable(s)")
        for c in cables:
            start = f"{c.connector} ({c.label})" if c.connector else "no board"
            print(f"  {c.name}: {start}, {c.current:.2f} A")
            for p in c.places:
                address = f"  address {p.number}" if p.number is not None else ""
                print(f"    {p.instance}.{p.plug}{address}")
    return 0 if result.ok else 1


def _solve(args: argparse.Namespace, result: CompileResult) -> int:
    report = solve(result)
    if args.json:
        print(json.dumps(report.to_json(), indent=2, ensure_ascii=False, sort_keys=True))
        return 0 if report.ok else 1
    if report.diagnostics:
        print("\n".join(d.render(result.source) for d in report.diagnostics), file=sys.stderr)
    if report.status is None and report.ok:
        print(f"{args.file}: no unknowns to solve")
    elif report.ok:
        assert result.typed is not None
        dims = {
            u.symbol.qualified: getattr(u.type, "dimension", None) for u in result.typed.unknowns
        }
        print(f"{args.file}: {report.status} ({report.solver})")
        for name, value in sorted(report.values.items()):
            dim = dims.get(name)
            shown = display(value, dim) if dim is not None else str(value)
            print(f"  {name} = {shown}")
            for reason in report.explanation.get(name, ()):
                print(f"      {reason}")
    return 0 if report.ok else 1


def _kinematics(args: argparse.Namespace, result: CompileResult) -> int:
    report = kinematics(result, assembly=args.assembly, pose=args.pose)
    if args.json:
        print(json.dumps(report.report(), indent=2, ensure_ascii=False, sort_keys=True))
        return 0 if report.ok else 1
    if report.diagnostics:
        print(report.render(), file=sys.stderr)
    for a in report.assemblies:
        graph = a["graph"]
        print(f"assembly {a['name']}: {graph['dof']} degree(s) of freedom")
        for body in graph["bodies"]:
            ground = " (ground)" if body["grounded"] else ""
            print(f"  body {body['id']}{ground}: {', '.join(body['members'])}")
        for m in graph["mates"]:
            limits = f" in [{m['limits'][0]}, {m['limits'][1]}]" if m["limits"] else ""
            if m.get("follows"):
                limits += f", follows {m['follows']} x {m['ratio']:.6g}"
            print(f"  {m['kind']} {m['id']}: {m['parent']} -> {m['child']}{limits}")
        for source, kind, target in graph["relations"]:
            if kind == "drives":
                print(f"  {source} drives {target}")
        for name, frame in sorted(a["interfaces"].items()):
            x, y, z = frame["origin_mm"]
            print(f"  {name}: origin ({x:g}, {y:g}, {z:g}) mm, z axis {tuple(frame['z_axis'])}")
    return 0 if report.ok else 1


def _sim(args: argparse.Namespace, result: CompileResult) -> int:
    report = simulate(
        result, args.out, assembly=args.assembly, steps=args.steps, kp=args.kp, kv=args.kv
    )
    if args.json:
        print(json.dumps(report.report(), indent=2, ensure_ascii=False, sort_keys=True))
        return 0 if report.ok else 1
    if report.diagnostics:
        print(report.render(), file=sys.stderr)
    for a in report.assemblies:
        checks = a["checks"]
        print(f"assembly {a['name']}: wrote {a['mjcf']}")
        print(
            f"  mass {checks['mass']['computed_kg'] * 1000:.6g} g "
            f"(MuJoCo {checks['mass']['mujoco_kg'] * 1000:.6g} g)"
        )
        worst = max(p["max_error"] for p in checks["poses"])
        print(f"  {len(checks['poses'])} poses match the System IR (max error {worst:.3g})")
        dyn = checks["dynamics"]
        state = "stable" if dyn["stable"] else "UNSTABLE"
        print(f"  {dyn['steps']} steps ({dyn['duration_s']:g} s) holding 0: {state}")
        for name, value in sorted(dyn["final_coordinate"].items()):
            print(f"    {name} = {value:.6g} at the end")
    return 0 if report.ok else 1


def _build(args: argparse.Namespace, result: CompileResult) -> int:
    assignment: dict[str, object] = {}
    problems: list[diag.Diagnostic] = []
    if result.typed is not None:
        assignment, problems = parse_assignment(result.typed, args.set)
    if problems:
        print("\n".join(d.render() for d in problems), file=sys.stderr)
        return 1
    built = build(
        result,
        args.out,
        part=args.part,
        assignment=assignment,
        formats=tuple(args.format or ("step", "stl", "svg", "pcb")),
    )
    if args.json:
        print(json.dumps(built.report(), indent=2, ensure_ascii=False, sort_keys=True))
    else:
        if built.diagnostics:
            print(built.render(), file=sys.stderr)
        for part in built.parts:
            for export in part.exports:
                print(f"{part.name}: wrote {export['path']}")
        for board in built.boards:
            for export in board.get("exports", []):
                print(f"{board['name']}: wrote {export['path']}")
        for box in built.laser_cuts:
            if "sheets" in box:
                print(
                    f"{box['name']}: {box['sheets']} sheet(s) of {box['sheet_mm'][0]:g} x "
                    f"{box['sheet_mm'][1]:g} mm, {box['fill']:.0%} of the material used"
                )
            for export in box["exports"]:
                print(f"{box['name']}: wrote {export['path']}")
    return 0 if built.ok else 1


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
