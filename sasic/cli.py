"""The ``sasic`` command.

    sasic check  TILE.yaml                         is the tile description usable?
    sasic fabric TILE.yaml -o FABRIC.def           the fabric as a DEF: rows, cells and pins
    sasic place  TILE.yaml NETLIST -o PLACEMENT.json
                                                   put a synthesized design on the fabric
    sasic clock  TILE.yaml NETLIST PLACEMENT.json -o CLOCK.json
                                                   the clock tree of the placed design, on the fabric's clock cells
    sasic repair TILE.yaml NETLIST PLACEMENT.json -o REPAIR.json
                                                   nets with too many loads, repeated through spare buffers
    sasic hold   TILE.yaml NETLIST PLACEMENT.json SLACKS.txt -o HOLD.json [--add HOLD.json]
                                                   spare buffers in front of the endpoints a timer says fail hold
    sasic draw   TILE.yaml NETLIST PLACEMENT.json -o PICTURE.svg [--clock CLOCK.json] [--repair REPAIR.json]
                 [--hold HOLD.json]                a picture of the placed design
    sasic def    TILE.yaml NETLIST PLACEMENT.json -o PLACED.def [--clock CLOCK.json] [--repair REPAIR.json]
                 [--hold HOLD.json] [--tie] [--verilog PLACED.v]
                                                   the fabric with the placed design on it, as a DEF, and its
                                                   netlist as structural Verilog

``fabric`` and ``place`` take the fabric's size: --cols N --rows M in tiles (the description's own by default) and
--margin-sites S --margin-rows R. ``place`` records it in the placement, and ``def`` reads it from there.

Both DEFs carry the power grid the tile describes; --no-power leaves it out. Its rings are drawn when the margin
has room for them, and --rings widens the margin to that.
"""
from __future__ import annotations

import argparse
import sys
import time

from . import __version__
from .clock import (FANOUT, build_clock, check_tree, clock_sinks, clock_spec, fixed_use, is_fabric_tree, layout,
                    metrics, missed, read_tree, write_tree)
from .draw import write_svg
from .defout import design_nets, fabric_def, placed_def
from .fabric import MARGIN_ROWS, MARGIN_SITES, build_fabric
from .hold import MAX_PAD, PER_BUFFER, pad_hold, read_hold, read_slacks, write_hold
from .netlist import load_netlist
from .pins import plan
from .place import MOVES_PER_CELL, anneal, constructive, fit, read_placement, wirelength, write_placement
from .standin import summary
from .power import build_grid, grid_problems
from .repair import CONSTANT, MAX_FANOUT, buffer_nets, free_buffers, read_repair, write_repair
from .tie import far_constants, open_inputs
from .tile import load_tile
from .vlogout import placed_verilog


def cmd_check(a) -> int:
    tile = load_tile(a.tile)
    problems = tile.problems()
    problems = problems or [f"power grid: {p}" for p in grid_problems(tile)]
    for p in problems:
        print(f"{a.tile}: {p}", file=sys.stderr)
    if problems:
        return 1
    counts = ", ".join(f"{n} {name}" for name, n in sorted(tile.count().items()) if n)
    grid = ""
    if tile.power:
        p = tile.power
        layers = [p.rail_layer, p.vertical.layer] + ([p.horizontal.layer] if p.horizontal else [])
        grid = f", power grid on {_list(layers)}"
        if p.ring:
            sites, rows = tile.ring_margin()
            grid += f", rings with a margin of {_n(sites, 'site')} and {_n(rows, 'row')}"
    tree = ""
    if tile.clock_tree:
        t = tile.clock_tree
        tree = (f", a clock tree of its own (trunk buffer {t.trunk}, leaf buffer {t.leaf}, gates {t.leaf_gate.cell} "
                f"and {t.block_gate.cell}, gated blocks of {t.block} tiles a side)")
    print(f"{tile.name}: {tile.width} sites x {tile.height} rows, {len(tile.slots)} cells ({counts}){grid}{tree}")
    return 0


def _list(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _fabric(tile, a, name=None):
    """the fabric of the size the command line asks for; --rings makes the margin what the rings need, at least"""
    sites, rows = a.margin_sites, a.margin_rows
    if a.rings:
        need = tile.ring_margin()
        if need is None:
            raise ValueError(f"{a.tile}: --rings, but the description has no power grid with a ring")
        sites, rows = max(sites, need[0]), max(rows, need[1])
    return build_fabric(tile, a.cols, a.rows, margin_sites=sites, margin_rows=rows, name=name)


def _grid_note(fabric, power: bool) -> str:
    """what a DEF's summary line says of the power grid"""
    grid = build_grid(fabric) if power else None
    if grid is None:
        return ""
    if grid.rings:
        return f", power grid on {_list(grid.layers())} with rings"
    if fabric.tile.power.ring is None:
        return f", power grid on {_list(grid.layers())}"
    sites, rows = fabric.tile.ring_margin()
    return (f", power grid on {_list(grid.layers())} without rings "
            f"(the margin is under {_n(sites, 'site')} and {_n(rows, 'row')})")


def cmd_fabric(a) -> int:
    tile = load_tile(a.tile)
    fabric = _fabric(tile, a, a.name)
    pins = plan(fabric.die_w, fabric.die_h)
    text = fabric_def(fabric, pins, not a.no_power)
    with open(a.out, "w") as f:
        f.write(text)
    roles = ", ".join(f"{n} {role}" for role, n in sorted(fabric.count().items()))
    tree = ""
    if fabric.clock_plan:
        cp = fabric.clock_plan
        tree = f", a clock tree of {_n(len(cp.buffers), 'buffer')} and {_n(len(cp.gates), 'gate')}"
    print(f"{fabric.name}: {fabric.cols} x {fabric.rows} tiles, "
          f"die {fabric.die_w / tile.dbu:.3f} x {fabric.die_h / tile.dbu:.3f} um, "
          f"{len(fabric.cells)} cells ({roles}), {len(fabric.site_rows())} rows, {len(pins)} pins"
          f"{_grid_note(fabric, not a.no_power)}{tree} -> {a.out}")
    return 0


def cmd_place(a) -> int:
    tile = load_tile(a.tile)
    netlist = load_netlist(a.netlist, a.top)
    fabric = _fabric(tile, a)
    pins = plan(fabric.die_w, fabric.die_h)
    if a.effort < 0 or (a.seconds is not None and a.seconds < 0):
        raise ValueError("--effort and --seconds cannot be negative")
    started = time.time()
    design = netlist
    netlist, stand_ins = fit(fabric, pins, design)
    start = constructive(fabric, pins, netlist)
    moves = None if a.seconds is not None else a.effort * len(netlist.cells)
    pl = anneal(fabric, pins, netlist, start, seed=a.seed, moves=moves, seconds=a.seconds)
    write_placement(a.out, fabric, netlist, pl, stand_ins)
    mm = 1000 * tile.dbu
    budget = f"{a.seconds:g} s of annealing" if a.seconds is not None else f"{moves} moves"
    short = lambda typ: typ.rsplit("__", 1)[-1]
    moved = "".join(f"{n} {short(was)} on {short(typ)} cells, " for n, was, typ in summary(design, stand_ins))
    print(f"{netlist.name} on {fabric.name}: {len(pl)} cells placed, {moved}"
          f"wirelength {wirelength(fabric, pins, netlist, pl) / mm:.2f} mm "
          f"({wirelength(fabric, pins, netlist, start) / mm:.2f} mm before annealing), "
          f"{budget}, {time.time() - started:.1f} s -> {a.out}")
    return 0


def _n(count: int, what: str) -> str:
    return f"{count} {what}" if count == 1 else f"{count} {what}s"


def _um(v, tile) -> int | None:
    """A length given in microns, in database units."""
    if v is not None and v < 0:
        raise ValueError("a length cannot be negative")
    return None if v is None else round(v * tile.dbu)


def cmd_clock(a) -> int:
    tile = load_tile(a.tile)
    netlist = load_netlist(a.netlist, a.top)
    fabric, netlist, pl = read_placement(a.placement, tile, netlist)
    pins = plan(fabric.die_w, fabric.die_h)
    spec = clock_spec(pins, fanout=a.fanout, bufdelay=_um(a.buffer_delay, tile),
                      max_skew=_um(a.max_skew, tile), max_latency=_um(a.max_latency, tile))
    lay = layout(fabric, pins)
    tree = build_clock(lay, netlist, pl, spec, own={"fabric": True, "built": False}.get(a.tree))
    errs = check_tree(lay, netlist, pl, spec, tree)
    if errs:
        raise AssertionError("the tree built is not a legal one: " + "; ".join(errs))
    write_tree(a.out, netlist, spec, tree)
    m = metrics(lay, pl, spec, tree)
    um = tile.dbu
    through = f"{_n(m['buffers'], 'buffer')} in {_n(m['depth'], 'level')}"
    if is_fabric_tree(fabric, tree):
        u = fixed_use(fabric, tree)
        through = (f"the fabric's tree ({_n(u['buffers'], 'buffer')} and {_n(u['gates'], 'gate')}, {u['levels']} "
                   f"in a row): it runs in {u['tiles_on']} of the {_n(u['tiles'], 'tile')} and {u['blocks_on']} of "
                   f"the {_n(u['blocks'], 'gated block')}, through {_n(u['buffers_on'], 'buffer')}")
    print(f"{netlist.name} on {fabric.name}: clock {spec.root} to {len(clock_sinks(netlist, spec))} cells through "
          f"{through}, wire {m['wire'] / (1000 * um):.2f} mm, "
          f"latency {m['latency'] / um:.1f} um, skew {m['skew'] / um:.1f} um -> {a.out}")
    for line in missed(spec, m):
        what, value, *_, limit = line.split()
        print(f"sasic: warning: {what} {int(value) / um:.1f} um is over the limit of {int(limit) / um:.1f} um",
              file=sys.stderr)
    return 0


# nets left as they are that a repair names one by one, before it only counts the rest
SHOWN = 5


def cmd_repair(a) -> int:
    tile = load_tile(a.tile)
    netlist = load_netlist(a.netlist, a.top)
    fabric, netlist, pl = read_placement(a.placement, tile, netlist)
    pins = plan(fabric.die_w, fabric.die_h)
    free = len(free_buffers(fabric, pl))
    repair, report = buffer_nets(fabric, pins, netlist, pl, a.max_fanout)
    write_repair(a.out, netlist, repair)
    used = sum(r[2] for r in report if isinstance(r[2], int))
    # a constant net switches nothing, so it is counted and not warned about
    constants = sum(1 for r in report if r[2] == CONSTANT)
    print(f"{netlist.name} on {fabric.name}: {_n(len(report), 'net')} over the fanout limit of {a.max_fanout}, "
          f"{len(repair.nets)} repeated through {used} of the {_n(free, 'free buffer')}"
          + (f", {_n(constants, 'constant')} left to sasic def --tie" if constants else "")
          + f" -> {a.out}")
    left = [r for r in report if not isinstance(r[2], int) and r[2] != CONSTANT]
    for net, loads, why in left[:SHOWN]:
        print(f"sasic: warning: {net} ({loads} loads) is left as it is: {why}", file=sys.stderr)
    if len(left) > SHOWN:
        print(f"sasic: warning: {_n(len(left) - SHOWN, 'more net')} left as they are", file=sys.stderr)
    return 0


def cmd_hold(a) -> int:
    tile = load_tile(a.tile)
    netlist = load_netlist(a.netlist, a.top)
    fabric, netlist, pl = read_placement(a.placement, tile, netlist)
    pins = plan(fabric.die_w, fabric.die_h)
    repair = read_repair(a.repair, fabric, pins, netlist, pl) if a.repair else None
    slacks = read_slacks(a.slacks)
    base = read_hold(a.add, fabric, pins, netlist, pl, repair) if a.add else None
    free = (len(free_buffers(fabric, pl)) - (len(repair.buffers(netlist)) if repair else 0)
            - (len(base.buffers()) if base else 0))
    hold, report = pad_hold(fabric, pins, netlist, pl, slacks, repair, a.per_buffer, a.margin, a.max_buffers, base)
    write_hold(a.out, netlist, hold)
    left = [r for r in report if not isinstance(r[2], int)]
    added = sum(r[2] for r in report if isinstance(r[2], int))
    print(f"{netlist.name} on {fabric.name}: {_n(len(report), 'endpoint')} with hold slack under {a.margin:g} ns, "
          f"{len(report) - len(left)} padded with {added} of the {_n(free, 'free buffer')}"
          + (f", {_n(len(hold.buffers()), 'buffer')} in front of {_n(len(hold.pads), 'endpoint')} in all" if base else "")
          + f" -> {a.out}")
    for end, slack, why in left[:SHOWN]:
        print(f"sasic: warning: {end} ({slack:g} ns) is left as it is: {why}", file=sys.stderr)
    if len(left) > SHOWN:
        print(f"sasic: warning: {_n(len(left) - SHOWN, 'more endpoint')} left as they are", file=sys.stderr)
    return 0


def cmd_draw(a) -> int:
    tile = load_tile(a.tile)
    netlist = load_netlist(a.netlist, a.top)
    fabric, netlist, pl = read_placement(a.placement, tile, netlist)
    pins = plan(fabric.die_w, fabric.die_h)
    clock = read_tree(a.clock, layout(fabric, pins), netlist, pl, pins) if a.clock else None
    repair = read_repair(a.repair, fabric, pins, netlist, pl) if a.repair else None
    hold = read_hold(a.hold, fabric, pins, netlist, pl, repair) if a.hold else None
    write_svg(a.out, fabric, pins, netlist, pl, clock, repair, hold)
    extra = ""
    if clock:
        extra += ", its clock tree"
    if repair:
        extra += f", {_n(len(repair.buffers(netlist)), 'repair buffer')}"
    if hold:
        extra += f", {_n(len(hold.buffers()), 'hold buffer')}"
    print(f"{netlist.name} on {fabric.name}: {_n(len(pl), 'cell')}{extra} drawn -> {a.out}")
    return 0


def cmd_def(a) -> int:
    tile = load_tile(a.tile)
    netlist = load_netlist(a.netlist, a.top)
    fabric, netlist, pl = read_placement(a.placement, tile, netlist)
    pins = plan(fabric.die_w, fabric.die_h)
    clock = read_tree(a.clock, layout(fabric, pins), netlist, pl, pins) if a.clock else None
    repair = read_repair(a.repair, fabric, pins, netlist, pl) if a.repair else None
    hold = read_hold(a.hold, fabric, pins, netlist, pl, repair) if a.hold else None
    text = placed_def(fabric, pins, netlist, pl, clock, repair, a.tie, not a.no_power, hold)
    with open(a.out, "w") as f:
        f.write(text)
    if a.verilog:
        with open(a.verilog, "w") as f:
            f.write(placed_verilog(fabric, pins, netlist, pl, clock, repair, a.tie, hold))
    extra = ""
    if clock:
        bufs = sum(1 for _, k, _ in clock[1].nodes if k == "buf")
        if is_fabric_tree(fabric, clock[1]):
            u = fixed_use(fabric, clock[1])
            extra += (f", the fabric's clock tree running in {u['tiles_on']} of its {_n(u['tiles'], 'tile')}"
                      f" ({_n(u['buffers'], 'clock buffer')}, {_n(u['gates'], 'gate')})")
        else:
            extra += f", {_n(bufs, 'clock buffer')}"
    if repair:
        extra += f", {_n(len(repair.buffers(netlist)), 'buffer')} on {_n(len(repair.nets), 'repeated net')}"
    if hold:
        extra += f", {_n(len(hold.buffers()), 'buffer')} in front of {_n(len(hold.pads), 'endpoint')}"
    if a.tie:
        nets = design_nets(fabric, netlist, pl, clock, repair, hold=hold)
        extra += f", {_n(len(open_inputs(fabric, pl, nets)), 'open input')} tied"
        far = len(far_constants(fabric, pl, nets))
        if far:
            extra += f", {_n(far, 'load')} of constants tied in {'its own tile' if far == 1 else 'their own tiles'}"
    print(f"{netlist.name} on {fabric.name}: {len(fabric.cells)} cells, {len(pl)} of them the design's{extra}, "
          f"{len(netlist.nets)} nets{_grid_note(fabric, not a.no_power)} -> {a.out}"
          + (f", its netlist -> {a.verilog}" if a.verilog else ""))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sasic",
                                 description="Structured-ASIC fabrics on SKY130, and designs placed on them.")
    ap.add_argument("--version", action="version", version=f"sasic {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="check a tile description")
    p.add_argument("tile", help="tile description (YAML)")
    p.set_defaults(fn=cmd_check)

    size = argparse.ArgumentParser(add_help=False)
    size.add_argument("--cols", type=int, help="tiles across (default: the description's tiles_x)")
    size.add_argument("--rows", type=int, help="tiles up (default: the description's tiles_y)")
    size.add_argument("--margin-sites", type=int, default=MARGIN_SITES,
                      help=f"margin left and right of the cells, in sites (default {MARGIN_SITES})")
    size.add_argument("--margin-rows", type=int, default=MARGIN_ROWS,
                      help=f"margin below and above the cells, in rows (default {MARGIN_ROWS})")
    size.add_argument("--rings", action="store_true",
                      help="make the margin at least what the power grid's rings need, so that they are drawn")

    p = sub.add_parser("fabric", parents=[size], help="write a fabric as a DEF")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("-o", "--out", required=True, help="the DEF to write")
    p.add_argument("--name", help="the DEF's design name (default: <tile>_<cols>x<rows>)")
    p.add_argument("--no-power", action="store_true", help="leave the power grid out of the DEF")
    p.set_defaults(fn=cmd_fabric)

    p = sub.add_parser("place", parents=[size], help="place a synthesized design on a fabric")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("netlist", help="the design's netlist: Yosys JSON (write_json), or structural Verilog (.v)")
    p.add_argument("-o", "--out", required=True, help="the placement to write (JSON)")
    p.add_argument("--top", help="the design's module (default: the one Yosys marked as top)")
    p.add_argument("--seed", type=int, default=1, help="seed of the annealer's random moves (default 1)")
    p.add_argument("--effort", type=int, default=MOVES_PER_CELL,
                   help=f"annealing moves per cell of the design (default {MOVES_PER_CELL}); 0 keeps the first placement")
    p.add_argument("--seconds", type=float,
                   help="anneal for this long instead; the result then depends on the machine")
    p.set_defaults(fn=cmd_place)

    p = sub.add_parser("clock", help="build the clock tree of a placed design")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("netlist", help="the design's netlist: Yosys JSON (write_json), or structural Verilog (.v)")
    p.add_argument("placement", help="the placement sasic place wrote")
    p.add_argument("-o", "--out", required=True, help="the clock tree to write (JSON)")
    p.add_argument("--top", help="the design's module (default: the one Yosys marked as top)")
    p.add_argument("--fanout", type=int, default=FANOUT,
                   help=f"loads one buffer, or the clock pin, drives at most (default {FANOUT})")
    p.add_argument("--max-skew", type=float, metavar="UM",
                   help="limit on the skew, as a length of wire in microns (default: none)")
    p.add_argument("--max-latency", type=float, metavar="UM",
                   help="limit on the latency, as a length of wire in microns (default: none)")
    p.add_argument("--buffer-delay", type=float, default=0.0, metavar="UM",
                   help="what a buffer adds to the latency, as a length of wire in microns (default 0)")
    p.add_argument("--tree", choices=("fabric", "built"),
                   help="on a fabric with a clock tree of its own: fabric for that tree, built for one built for "
                        "the design on the fabric's clock buffers (default: fabric, when the fabric has one)")
    p.set_defaults(fn=cmd_clock)

    p = sub.add_parser("repair", help="repeat the nets with too many loads through spare buffers")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("netlist", help="the design's netlist: Yosys JSON (write_json), or structural Verilog (.v)")
    p.add_argument("placement", help="the placement sasic place wrote")
    p.add_argument("-o", "--out", required=True, help="the repair to write (JSON)")
    p.add_argument("--top", help="the design's module (default: the one Yosys marked as top)")
    p.add_argument("--max-fanout", type=int, default=MAX_FANOUT,
                   help=f"loads one driver sees at most before its net is repeated (default {MAX_FANOUT}); "
                        "a cell type with max_fanout in the tile description takes fewer")
    p.set_defaults(fn=cmd_repair)

    p = sub.add_parser("hold", help="pad the endpoints a timer reports as failing hold with spare buffers")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("netlist", help="the design's netlist: Yosys JSON (write_json), or structural Verilog (.v)")
    p.add_argument("placement", help="the placement sasic place wrote")
    p.add_argument("slacks", help="the timer's answer: an endpoint and its hold slack in ns to a line, "
                                  "or a log with '@@ hold_violation ENDPOINT SLACK' lines")
    p.add_argument("-o", "--out", required=True, help="the padding to write (JSON)")
    p.add_argument("--repair", help="the repair sasic repair wrote: its buffers are not free")
    p.add_argument("--add", metavar="HOLD.json",
                   help="a padding made before; the slacks are then those of the design as padded by it, "
                        "and the new buffers come on top of its own")
    p.add_argument("--per-buffer", type=float, default=PER_BUFFER, metavar="NS",
                   help=f"what one buffer adds to a path, in ns (default {PER_BUFFER})")
    p.add_argument("--margin", type=float, default=0.0, metavar="NS",
                   help="pad every endpoint with less hold slack than this, up to it (default 0)")
    p.add_argument("--max-buffers", type=int, default=MAX_PAD,
                   help=f"buffers in front of one endpoint at most (default {MAX_PAD})")
    p.add_argument("--top", help="the design's module (default: the one Yosys marked as top)")
    p.set_defaults(fn=cmd_hold)

    p = sub.add_parser("draw", help="draw a placed design as an SVG picture")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("netlist", help="the design's netlist: Yosys JSON (write_json), or structural Verilog (.v)")
    p.add_argument("placement", help="the placement sasic place wrote")
    p.add_argument("-o", "--out", required=True, help="the picture to write (SVG)")
    p.add_argument("--clock", help="the clock tree sasic clock wrote, to draw it")
    p.add_argument("--repair", help="the repair sasic repair wrote, to draw its buffers")
    p.add_argument("--hold", help="the padding sasic hold wrote, to draw its buffers")
    p.add_argument("--top", help="the design's module (default: the one Yosys marked as top)")
    p.set_defaults(fn=cmd_draw)

    p = sub.add_parser("def", help="write the fabric with a placed design on it as a DEF")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("netlist", help="the design's netlist: Yosys JSON (write_json), or structural Verilog (.v)")
    p.add_argument("placement", help="the placement sasic place wrote")
    p.add_argument("-o", "--out", required=True, help="the DEF to write")
    p.add_argument("--clock", help="the clock tree sasic clock wrote; the DEF then has the clock net cut at its buffers")
    p.add_argument("--repair", help="the repair sasic repair wrote; the DEF then has the nets it cut in pieces")
    p.add_argument("--hold", help="the padding sasic hold wrote; the DEF then has its buffers in front of the endpoints")
    p.add_argument("--tie", action="store_true",
                   help="hold every input nothing drives high or low, from a tie cell of its tile")
    p.add_argument("--no-power", action="store_true", help="leave the power grid out of the DEF")
    p.add_argument("--verilog", metavar="PLACED.v",
                   help="also write the DEF's netlist as structural Verilog: every cell of the fabric on the DEF's nets")
    p.add_argument("--top", help="the design's module (default: the one Yosys marked as top)")
    p.set_defaults(fn=cmd_def)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (ValueError, OSError) as e:
        # a bad input is the user's to fix: say what and where, without a traceback
        missing = isinstance(e, OSError) and e.filename
        print(f"sasic: {e.filename}: {e.strerror}" if missing else f"sasic: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
