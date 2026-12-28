"""sasic as a SiPath plugin: the steps that put a design on a fabric and route it there.

A design file loads it with ``plugins: [sasic.sipath_plugin]``, and an installed sasic registers it by itself
through the ``sipath.plugins`` entry point. The fabric is the design file's, not a step's::

    netlist: arith_mapped.v              # the design on the fabric's cells (tools/synth.py)
    supply_names: {VDD: VPWR, VSS: VGND} # the fabric's two supply nets, as its tile description names them
    plugins: [sasic.sipath_plugin]
    extensions:
      sasic: {tile: fabric/nand2_11x66.yaml, cols: 10, rows: 10, rings: true}
    flow:
    - step: sasic_place                  # tool steps: the sasic commands, in this process
      variants: [{seed: 1}, {seed: 2}, {seed: 3}]
    - step: sasic_clock
    - step: sasic_repair
    - step: sasic_load                   # OpenROAD: the fabric and the design on it, timed
    - step: sasic_route                  # OpenROAD: global and detailed routing, nothing else
      variants: [{}, {min_layer_adjustment: 0.3}]

``sasic_place``, ``sasic_clock``, ``sasic_repair`` and ``sasic_hold`` are the commands of the same names. Each
leaves the fabric as it stands after it: a DEF and its netlist (``sasic def --verilog``), with every open input
tied unless ``tie: false``. ``sasic_load`` reads that pair into OpenROAD, where the cells are fixed, and lists
the endpoints that fail hold; ``sasic_hold`` pads those, and a second load (``step: sasic_load_padded`` with
``fn: sasic_load``) reads the padded fabric. ``sasic_route`` routes what a load read. It adds no cell and moves
none: the fabric is fixed, so it has no timing repair, no antenna diodes and no fill.

A fabric with a clock tree of its own has the tree's wires drawn once, by a flow of its own with no design in
it, ``sasic_tree``, ``sasic_load``, ``sasic_route``, which leaves them in ``tree_wires.def``. A design file that
names that file (``extensions.sasic.tree_wires``) gets the same wires: its DEFs have them from ``sasic_clock``
on, and ``sasic_route`` routes the design's own nets around them and checks afterwards that they are as they
were.

The steps hand the files on in ``outputs["sasic"]``: the design's netlist and what each step wrote.
"""
from __future__ import annotations

import os
import re

from sipath import registry, schema
from sipath.params import Param

from .clock import (FANOUT, ClockError, build_clock, check_tree, clock_sinks, clock_spec, fixed_nets, fixed_use, is_fabric_tree,
                    layout, metrics, missed, read_tree, write_tree)
from .defout import design_nets, placed_def, tree_def
from .fabric import MARGIN_ROWS, MARGIN_SITES, build_fabric
from .hold import MAX_PAD, PER_BUFFER, pad_hold, read_hold, read_slacks, write_hold
from .netlist import VERILOG, load_netlist
from .pins import plan
from .place import MOVES_PER_CELL, anneal, constructive, fit, read_placement, wirelength, write_placement
from .repair import CONSTANT, MAX_FANOUT, buffer_nets, free_buffers, read_repair, write_repair
from .tie import open_inputs
from .tile import load_tile
from .treewires import WiresError, read_wires, routed_tree, spell, wires_def
from .vlogout import placed_verilog, tree_verilog

registry.register_extension("sasic", {
    "tile": schema.Field("path", "the tile description (YAML): an absolute path, or one from the directory "
                                 "sipath runs in", required=True),
    "cols": schema.Field("int", "tiles across (default: the description's tiles_x)"),
    "rows": schema.Field("int", "tiles up (default: the description's tiles_y)"),
    "margin_sites": schema.Field("int", f"margin left and right of the cells, in sites (default {MARGIN_SITES})"),
    "margin_rows": schema.Field("int", f"margin below and above the cells, in rows (default {MARGIN_ROWS})"),
    "rings": schema.Field("bool", "make the margin at least what the power grid's rings need (default: false)"),
    "tie": schema.Field("bool", "hold every input nothing drives from a tie cell of its tile (default: true)"),
    "power": schema.Field("bool", "the tile's power grid in the DEF (default: true)"),
    "tree_wires": schema.Field("path", "the wires of the fabric's own clock tree, as a flow of sasic_tree, sasic_load "
                                       "and sasic_route left them (tree_wires.def): every design then has them"),
})


class SasicStepError(RuntimeError):
    """A step that cannot run as the flow has it; the message says what is missing."""


# ------------------------------------------------------------------- what the steps share
def _settings(ctx) -> dict:
    s = (ctx.design.extensions or {}).get("sasic")
    if not s or not s.get("tile"):
        raise SasicStepError("the design file names no fabric: extensions.sasic.tile is the tile description")
    return s


def _tile(ctx):
    path = os.path.abspath(_settings(ctx)["tile"])
    if not os.path.isfile(path):
        raise SasicStepError(f"extensions.sasic.tile: no file {path} (a path that is not absolute is taken from "
                             "the directory sipath runs in)")
    return load_tile(path)


def _fabric(ctx, tile):
    """the fabric the design file asks for, as ``sasic place`` builds it from its command line"""
    s = _settings(ctx)
    sites, rows = s.get("margin_sites", MARGIN_SITES), s.get("margin_rows", MARGIN_ROWS)
    if s.get("rings"):
        need = tile.ring_margin()
        if need is None:
            raise SasicStepError(f"extensions.sasic.rings: {tile.path} has no power grid with a ring")
        sites, rows = max(sites, need[0]), max(rows, need[1])
    return build_fabric(tile, s.get("cols"), s.get("rows"), margin_sites=sites, margin_rows=rows)


def _wires(ctx, fabric, pins):
    """the wires of the fabric's clock tree the design file names, or None"""
    path = _settings(ctx).get("tree_wires")
    if not path:
        return None
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise SasicStepError(f"extensions.sasic.tree_wires: no file {path} (a path that is not absolute is taken "
                             "from the directory sipath runs in)")
    try:
        return read_wires(path, fabric, pins)
    except WiresError as e:
        raise SasicStepError(f"extensions.sasic.tree_wires: {e}") from None


def _supplies(ctx, tile) -> list:
    """The DEF's two supply nets, which the netlist does not have: sasic_load makes them before it reads the
    DEF. They are the fabric's, named in its tile description, and the design file has to call SiPath's two
    supplies by the same names: SiPath's steps after routing (extraction, the sign-off checks) look the supplies
    up by the design file's names, and stop on a net the fabric does not have."""
    grid = tile.power if _settings(ctx).get("power", True) else None
    if not grid:
        return []
    want = {"VDD": grid.power_net, "VSS": grid.ground_net}
    have = {name: ctx.design.net(name) for name in want}
    if have != want:
        raise SasicStepError(f"the fabric's supply nets are {grid.power_net} and {grid.ground_net} ({tile.path}), "
                             f"and the design file's are {have['VDD']} and {have['VSS']}: give the design file "
                             f"supply_names: {{VDD: {grid.power_net}, VSS: {grid.ground_net}}}")
    return [[grid.power_net, "POWER"], [grid.ground_net, "GROUND"]]


def _state(ctx) -> dict:
    """what the sasic steps before this one left, or {} for the first of them"""
    try:
        return dict(ctx.ancestor_output("sasic"))
    except KeyError:
        return {}


def _design_netlist(ctx) -> str:
    """the netlist the design comes from: a tool step's before this one (synthesis), else the design file's"""
    parent = ctx.parent
    path = parent.checkpoint if parent is not None and parent.kind == "tool" else ctx.design.netlist
    if not path:
        raise SasicStepError("sasic_place has no netlist to place: give the design file a netlist, or put a "
                             "synthesis step before it")
    if not path.lower().endswith(VERILOG):
        raise SasicStepError(f"{path}: the netlist has to be structural Verilog ({', '.join(VERILOG)})")
    return path


class _Placed:
    """The fabric with the design as the chain has it: what every step after sasic_place reads."""

    def __init__(self, ctx, need_placement: str):
        self.state = _state(ctx)
        if "placement" not in self.state:
            raise SasicStepError(f"{need_placement} needs a placement: put sasic_place before it")
        self.tile = _tile(ctx)
        design = load_netlist(self.state["netlist"], ctx.design.top)
        self.fabric, self.netlist, self.pl = read_placement(self.state["placement"], self.tile, design)
        self.pins = plan(self.fabric.die_w, self.fabric.die_h)

    @property
    def clock(self):
        path = self.state.get("clock")
        return read_tree(path, layout(self.fabric, self.pins), self.netlist, self.pl, self.pins) if path else None

    @property
    def repair(self):
        path = self.state.get("repair")
        return read_repair(path, self.fabric, self.pins, self.netlist, self.pl) if path else None

    def hold(self, repair):
        path = self.state.get("hold")
        return read_hold(path, self.fabric, self.pins, self.netlist, self.pl, repair) if path else None


def _emit(ctx, state: dict, fabric, pins, netlist, pl, clock=None, repair=None, hold=None):
    """Write the fabric as it stands, a DEF and its netlist, and hand the files on. The netlist is the step's
    checkpoint: it is what an OpenROAD step after this one is given to load."""
    s = _settings(ctx)
    tie, power = s.get("tie", True), s.get("power", True)
    top = ctx.design.top
    supplies = _supplies(ctx, fabric.tile)
    if netlist.name != top:
        raise SasicStepError(f"the design file's top is {top}, the netlist's module is {netlist.name}")
    def_path, v_path = ctx.path(f"{top}.def"), ctx.path(f"{top}.v")
    wires = _wires(ctx, fabric, pins)
    if wires and not clock and clock_sinks(netlist, clock_spec(pins)):
        wires = None  # the design's clock is not in a tree yet: the fabric's wires come in with sasic_clock
    try:
        nets = design_nets(fabric, netlist, pl, clock, repair, hold=hold, wires=wires)
        with open(def_path, "w") as f:
            f.write(placed_def(fabric, pins, netlist, pl, clock, repair, tie, power, hold, wires))
        with open(v_path, "w") as f:
            f.write(placed_verilog(fabric, pins, netlist, pl, clock, repair, tie, hold, wires))
    except WiresError as e:
        raise SasicStepError(f"extensions.sasic.tree_wires: {e}") from None
    except ClockError as e:
        raise SasicStepError(str(e)) from None
    out = dict(state, **{"def": def_path, "verilog": v_path, "supplies": supplies})
    out.pop("tree_nets", None)
    if wires:  # the nets that come with the fabric's wires, which no router is to touch
        out["tree_nets"] = sorted(wires.of(nets, netlist.name, pl))
    ctx.outputs["sasic"] = out
    ctx.outputs["checkpoint"] = v_path
    ctx.metrics["sasic_fabric_cells"] = len(fabric.cells)
    ctx.metrics["sasic_design_cells"] = len(pl)
    if wires:
        ctx.metrics["sasic_tree_nets"] = len(wires.routes)
    if tie:
        ctx.metrics["sasic_tied_inputs"] = len(open_inputs(fabric, pl, nets))


def _um(value, tile):
    """a length given in microns, in database units"""
    return None if value is None else round(value * tile.dbu)


def _fanout(ctx, param: str, own: int) -> int:
    """A step's limit on the loads of one driver: the one given, else the PDK's (``constraints.max_fanout``: 10
    on SKY130), which is what SiPath's timing check counts every driver's loads against, and never more than
    the command's own default. A PDK without a limit leaves the command's default."""
    given = ctx.params.get(param)
    if given is not None:
        return given
    limit = (getattr(ctx.pdk, "constraints", None) or {}).get("max_fanout")
    return min(own, int(limit)) if limit else own


# What sasic_repair counts an output pin for, in loads. SiPath loads every output of a macro with the PDK's
# output_load (constraints.output_load: 33 fF on SKY130, the input of a 16x inverter), and the inputs of the
# fabric's gates are 2 to 5 fF each. On the arith example a flip-flop with a pin and one to three gates on a
# long wire missed the slew limit; the same flip-flops with a buffer in front of the pin meet it.
PIN_LOAD = 8


# ------------------------------------------------------------------------------- scores
@registry.score
def sasic_wirelength(m):
    """Shortest wirelength of a sasic placement."""
    v = m.get("sasic_wirelength_mm")
    return None if v is None else -v


@registry.score
def sasic_skew(m):
    """Least skew of a sasic clock tree, then least wire."""
    if m.get("sasic_clock_skew_um") is None:
        return None
    return (-m["sasic_clock_skew_um"], -m.get("sasic_clock_wire_mm", 0))


@registry.score
def sasic_left(m):
    """Fewest nets or endpoints a repair or a hold padding left as they were, then fewest buffers used."""
    if m.get("sasic_left") is None:
        return None
    return (-m["sasic_left"], -m.get("sasic_buffers", 0))


@registry.score
def sasic_tree_nets(m):
    """The fabric with its clock tree's nets: one way to write it, so one score."""
    return None if m.get("sasic_tree_nets") is None else 0


@registry.score
def sasic_violations(m):
    """Fewest routing violations, then setup slack where the design is constrained. A route that stopped after
    global routing has no violations to count and ranks by its slack alone."""
    wns = m.get("wns")
    return (-(m.get("drc") or 0), wns if wns is not None else 0.0)


# --------------------------------------------------------------------------- tool steps
@registry.step("sasic_place", tool=True, requires={"netlist"}, provides={"sasic_placed"}, score="sasic_wirelength",
               params=[
                   Param("seed", "int", 1, "seed of the annealer's random moves"),
                   Param("effort", "int", MOVES_PER_CELL, "annealing moves per cell of the design; 0 keeps the "
                         "first placement", min=0),
                   Param("seconds", "float", None, "anneal for this long instead; the result then depends on "
                         "the machine", unit="s", min=0),
               ])
def sasic_place(ctx):
    """Put the design on the fabric (``sasic place``): a constructive start, then annealing."""
    p = ctx.params
    tile = _tile(ctx)
    _supplies(ctx, tile)  # a design file that names the supplies otherwise stops here, before the annealing
    path = _design_netlist(ctx)
    design = load_netlist(path, ctx.design.top)
    fabric = _fabric(ctx, tile)
    pins = plan(fabric.die_w, fabric.die_h)
    netlist, stand_ins = fit(fabric, pins, design)
    start = constructive(fabric, pins, netlist)
    seconds = p.get("seconds")
    moves = None if seconds is not None else p.get("effort", MOVES_PER_CELL) * len(netlist.cells)
    pl = anneal(fabric, pins, netlist, start, seed=p.get("seed", 1), moves=moves, seconds=seconds)
    out = ctx.path("placement.json")
    write_placement(out, fabric, netlist, pl, stand_ins)
    mm = 1000 * tile.dbu
    ctx.metrics.update(sasic_wirelength_mm=round(wirelength(fabric, pins, netlist, pl) / mm, 3),
                       sasic_wirelength_start_mm=round(wirelength(fabric, pins, netlist, start) / mm, 3),
                       sasic_stand_ins=len(stand_ins))
    _emit(ctx, {"netlist": path, "placement": out}, fabric, pins, netlist, pl)


@registry.step("sasic_tree", tool=True, requires=(), provides={"sasic_placed"}, score="sasic_tree_nets")
def sasic_tree(ctx):
    """The fabric with no design on it and the nets of its own clock tree (``sasic fabric --tree``): the first
    step of the flow that routes the tree once. ``sasic_load`` and ``sasic_route`` after it draw the tree's
    wires and leave them in ``tree_wires.def``, the file a design names as ``extensions.sasic.tree_wires``."""
    s = _settings(ctx)
    tile = _tile(ctx)
    fabric = _fabric(ctx, tile)
    pins = plan(fabric.die_w, fabric.die_h)
    power, top = s.get("power", True), ctx.design.top
    supplies = _supplies(ctx, tile)
    def_path, v_path = ctx.path(f"{top}.def"), ctx.path(f"{top}.v")
    try:
        with open(def_path, "w") as f:
            f.write(tree_def(fabric, pins, top, power))
        with open(v_path, "w") as f:
            f.write(tree_verilog(fabric, pins, top))
    except WiresError as e:
        raise SasicStepError(f"sasic_tree: {e}") from None
    ctx.outputs["sasic"] = {"def": def_path, "verilog": v_path, "supplies": supplies, "tree_only": True}
    ctx.outputs["checkpoint"] = v_path
    cp = fabric.clock_plan
    ctx.metrics.update(sasic_fabric_cells=len(fabric.cells), sasic_clock_buffers=len(cp.buffers),
                       sasic_clock_gates=len(cp.gates), sasic_clock_levels=cp.levels,
                       sasic_tree_nets=len(fixed_nets(fabric, clock_spec(pins).root)),
                       sasic_clock_wired=sum(len(x) for x in cp.loads.values()))


@registry.step("sasic_clock", tool=True, requires={"sasic_placed"}, provides={"clock_tree"}, score="sasic_skew",
               params=[
                   Param("fanout", "int", None, "loads one buffer, or the clock pin, drives at most (default: "
                         f"the PDK's max_fanout, and {FANOUT} at most or where it has none)", min=2),
                   Param("max_skew", "float", None, "limit on the skew, as a length of wire", unit="um", min=0),
                   Param("max_latency", "float", None, "limit on the latency, as a length of wire", unit="um", min=0),
                   Param("buffer_delay", "float", 0.0, "what a buffer adds to the latency, as a length of wire",
                         unit="um", min=0),
                   Param("tree", "str", None, "on a fabric with a clock tree of its own: fabric for that tree "
                         "(the default there), built for one built for the design, which a tile that wires its "
                         "flip-flops to its tree does not allow", choices=("fabric", "built")),
               ])
def sasic_clock(ctx):
    """Build the clock tree of the placed design on the fabric's clock cells (``sasic clock``). On a fabric with
    a clock tree of its own the tree is the fabric's, and the step works out where the clock runs in it, unless
    ``tree`` is ``built``."""
    p = ctx.params
    d = _Placed(ctx, "sasic_clock")
    spec = clock_spec(d.pins, fanout=_fanout(ctx, "fanout", FANOUT), bufdelay=_um(p.get("buffer_delay", 0.0), d.tile),
                      max_skew=_um(p.get("max_skew"), d.tile), max_latency=_um(p.get("max_latency"), d.tile))
    lay = layout(d.fabric, d.pins)
    try:
        tree = build_clock(lay, d.netlist, d.pl, spec, own={"fabric": True, "built": False}.get(p.get("tree")))
    except ClockError as e:
        raise SasicStepError(f"sasic_clock: {e}") from None
    errs = check_tree(lay, d.netlist, d.pl, spec, tree)
    if errs:
        raise AssertionError("the tree built is not a legal one: " + "; ".join(errs))
    out = ctx.path("clock.json")
    write_tree(out, d.netlist, spec, tree)
    m = metrics(lay, d.pl, spec, tree)
    um = d.tile.dbu
    ctx.metrics.update(sasic_clock_sinks=len(clock_sinks(d.netlist, spec)), sasic_clock_buffers=m["buffers"],
                       sasic_clock_levels=m["depth"], sasic_clock_wire_mm=round(m["wire"] / (1000 * um), 3),
                       sasic_clock_latency_um=round(m["latency"] / um, 1),
                       sasic_clock_skew_um=round(m["skew"] / um, 1))
    if is_fabric_tree(d.fabric, tree):
        u = fixed_use(d.fabric, tree)
        ctx.metrics.update(sasic_clock_buffers=u["buffers"], sasic_clock_gates=u["gates"],
                           sasic_clock_levels=u["levels"], sasic_clock_tiles_on=u["tiles_on"],
                           sasic_clock_blocks_on=u["blocks_on"], sasic_clock_buffers_on=u["buffers_on"])
        if u["wired"]:  # the flip-flops the fabric has on its tree: those clocked, and those of them the design's
            ctx.metrics.update(sasic_clock_wired=u["wired"], sasic_clock_wired_on=u["wired_on"],
                               sasic_clock_wired_used=u["wired_used"])
    over = missed(spec, m)
    if over:
        ctx.outputs["sasic_over_limit"] = over
    repair = d.repair
    _emit(ctx, dict(d.state, clock=out), d.fabric, d.pins, d.netlist, d.pl, (spec, tree), repair, d.hold(repair))


@registry.step("sasic_repair", tool=True, requires={"sasic_placed"}, provides=(), score="sasic_left",
               params=[
                   Param("max_fanout", "int", None, "loads one driver sees at most before its net is "
                         "repeated; a cell type with max_fanout in the tile description takes fewer (default: "
                         f"the PDK's max_fanout, and {MAX_FANOUT} at most or where it has none)", min=2),
                   Param("pin_load", "int", PIN_LOAD, "loads an output pin among a net's loads counts for; a net "
                         "over its limit by that alone gets a buffer in front of the pin. SiPath loads every "
                         "output of a macro with the PDK's output_load, on SKY130 a 16x inverter's input: about "
                         "eight inputs of the fabric's gates", min=1),
               ])
def sasic_repair(ctx):
    """Repeat the nets with too many loads through the fabric's spare buffers (``sasic repair``). An output pin
    counts as ``pin_load`` loads, so a weak driver is not left to drive one."""
    d = _Placed(ctx, "sasic_repair")
    if d.state.get("hold"):
        raise SasicStepError("sasic_repair after sasic_hold: a hold padding is made for the repair it is given, "
                             "so repair first")
    limit = _fanout(ctx, "max_fanout", MAX_FANOUT)
    free = len(free_buffers(d.fabric, d.pl))
    repair, report = buffer_nets(d.fabric, d.pins, d.netlist, d.pl, limit, ctx.params.get("pin_load", PIN_LOAD))
    out = ctx.path("repair.json")
    write_repair(out, d.netlist, repair)
    left = [r for r in report if not isinstance(r[2], int) and r[2] != CONSTANT]
    ctx.metrics.update(sasic_over_fanout=len(report), sasic_repeated=len(repair.nets),
                       sasic_buffers=sum(r[2] for r in report if isinstance(r[2], int)), sasic_free_buffers=free,
                       sasic_constants=sum(1 for r in report if r[2] == CONSTANT), sasic_left=len(left))
    if left:
        ctx.outputs["sasic_left"] = [{"net": net, "loads": loads, "why": why} for net, loads, why in left]
    _emit(ctx, dict(d.state, repair=out), d.fabric, d.pins, d.netlist, d.pl, d.clock, repair)


@registry.step("sasic_hold", tool=True, requires={"sasic_placed", "sasic_timed"}, provides=(), score="sasic_left",
               params=[
                   Param("per_buffer", "float", PER_BUFFER, "what one buffer adds to a path", unit="ns"),
                   Param("margin", "float", 0.0, "pad every endpoint with less hold slack than this, up to it",
                         unit="ns"),
                   Param("max_buffers", "int", MAX_PAD, "buffers in front of one endpoint at most", min=1),
               ])
def sasic_hold(ctx):
    """Pad the endpoints the load before it found failing hold with spare buffers (``sasic hold``). A second
    sasic_hold, after the padded fabric was loaded again, adds to the first."""
    p = ctx.params
    d = _Placed(ctx, "sasic_hold")
    try:
        slacks_path = ctx.ancestor_output("sasic_hold_slacks")
    except KeyError:
        raise SasicStepError("sasic_hold needs the hold slacks of a sasic_load before it") from None
    repair = d.repair
    base = d.hold(repair)
    hold, report = pad_hold(d.fabric, d.pins, d.netlist, d.pl, read_slacks(slacks_path), repair,
                            p.get("per_buffer", PER_BUFFER), p.get("margin", 0.0), p.get("max_buffers", MAX_PAD), base)
    out = ctx.path("hold.json")
    write_hold(out, d.netlist, hold)
    left = [r for r in report if not isinstance(r[2], int)]
    ctx.metrics.update(sasic_hold_endpoints=len(report), sasic_padded=len(report) - len(left),
                       sasic_buffers=sum(r[2] for r in report if isinstance(r[2], int)), sasic_left=len(left))
    if left:
        ctx.outputs["sasic_left"] = [{"endpoint": end, "slack_ns": slack, "why": why} for end, slack, why in left]
    _emit(ctx, dict(d.state, hold=out), d.fabric, d.pins, d.netlist, d.pl, d.clock, repair, hold)


# ----------------------------------------------------------------------- OpenROAD steps
# the instances the DEF did not place, and the ones a later step could move
UNPLACED_TCL = """set __n 0
foreach __i [[ord::get_db_block] getInsts] { if {![$__i isFixed]} { incr __n } }
set __n"""

# A DEF read onto a linked netlist changes what the netlist has and skips the rest. The netlist has no supply
# nets, so each is made first, special and with its pin: then the DEF's supply pins, the grid's metal and every
# cell's supply pins come in with it.
SUPPLY_TCL = """set __b [ord::get_db_block]
foreach {__name __type} {%s} {
  set __net [$__b findNet $__name]
  if {$__net eq "NULL"} { set __net [odb::dbNet_create $__b $__name] }
  $__net setSpecial
  $__net setSigType $__type
  if {[$__b findBTerm $__name] eq "NULL"} {
    set __t [odb::dbBTerm_create $__net $__name]
    $__t setSigType $__type
    $__t setIoType INOUT
  }
}"""

# the grid as it came in: its shapes, and the supply pins of cells that are on no net
GRID_TCL = """set __shapes 0
set __open 0
foreach __net [[ord::get_db_block] getNets] {
  if {![$__net isSpecial]} continue
  foreach __w [$__net getSWires] { incr __shapes [llength [$__w getWires]] }
}
foreach __i [[ord::get_db_block] getInsts] {
  foreach __t [$__i getITerms] {
    if {[[$__t getMTerm] getSigType] in {POWER GROUND} && [$__t getNet] eq "NULL"} { incr __open }
  }
}
list $__shapes $__open"""

# the nets that came in with wires
WIRED_TCL = """set __o {}
foreach __net [[ord::get_db_block] getNets] {
  if {![$__net isSpecial] && [$__net getWire] ne "NULL"} { lappend __o [$__net getName] }
}
join $__o "\\n\""""

# every endpoint under the margin, with its hold slack in ns; the worst of an endpoint named twice is kept later
HOLD_TCL = """::flow_timing_prep
set __o {}
foreach __e [find_timing_paths -path_delay min -slack_max %s -group_path_count 100000] {
  lappend __o [format "%%s %%.4f" [get_full_name [$__e pin]] [expr {[$__e slack] * 1e9}]]
}
join $__o "\\n\""""


@registry.step("sasic_load", requires={"sasic_placed"}, provides={"floorplan", "placed", "sasic_timed"},
               params=[
                   Param("hold_margin", "float", 0.0, "list every endpoint with less hold slack than this for "
                         "sasic_hold", unit="ns"),
               ])
def sasic_load(ctx):
    """Read the fabric with the design on it into OpenROAD: the netlist the step before wrote is linked already,
    and its DEF gives the die, the rows, the pins, every cell's place and the power grid. Every cell has to come
    out fixed. With a clock tree in the chain the clocks are propagated from here on. The endpoints that fail
    hold are listed for sasic_hold."""
    from sipath.tools.openroad.ops import floorplan as fp_ops
    state = _state(ctx)
    if "def" not in state:
        raise SasicStepError("sasic_load needs the fabric a sasic step wrote: put sasic_place before it")
    if ctx.parent is None or ctx.parent.checkpoint != state.get("verilog"):
        raise SasicStepError("sasic_load has to follow the sasic step whose fabric it loads (sasic_place, "
                             "sasic_clock, sasic_repair or sasic_hold): OpenROAD is given that step's netlist")
    s = ctx.session
    supplies = state.get("supplies") or []
    if supplies:
        s.run(SUPPLY_TCL % " ".join(f"{{{name}}} {use}" for name, use in supplies))
    fp_ops.floorplan_from_def(s, ctx.pdk, state["def"])
    loose = int(s.value(UNPLACED_TCL) or 0)
    if loose:
        raise RuntimeError(f"{loose} cells are not fixed after reading {state['def']}: the netlist and the DEF "
                           "do not name the same cells")
    if supplies:
        shapes, unpowered = (int(v) for v in s.value(GRID_TCL).split())
        if not shapes or unpowered:
            raise RuntimeError(f"the power grid of {state['def']} did not come in whole: {shapes} shapes, "
                               f"{unpowered} supply pins of cells on no net")
        ctx.metrics["sasic_power_shapes"] = shapes
    # the wires of the fabric's clock tree are in the DEF: they have to be on their nets, and on no other
    wired, want = set(s.value(WIRED_TCL).split()), {_db_name(n) for n in state.get("tree_nets") or []}
    if wired != want:
        raise RuntimeError(f"the wires of the fabric's clock tree did not come in with {state['def']}: "
                           f"{len(want)} nets have them there, {len(wired & want)} of those here, and "
                           f"{len(wired - want)} other nets")
    if state.get("clock"):
        s.run("::flow_set_flag flow_post_cts\nset_propagated_clock [all_clocks]")
    margin = ctx.params.get("hold_margin", 0.0)
    worst: dict[str, float] = {}
    for line in s.value(HOLD_TCL % format(margin, "g")).splitlines():
        end, _, slack = line.rpartition(" ")
        if end:
            worst[end] = min(float(slack), worst.get(end, float("inf")))
    out = ctx.path("hold_slacks.txt")
    with open(out, "w") as f:
        f.write(f"# endpoints with hold slack under {margin:g} ns, as placed (ns)\n")
        f.writelines(f"{end} {slack:.4f}\n" for end, slack in sorted(worst.items(), key=lambda kv: (kv[1], kv[0])))
    ctx.outputs["sasic_hold_slacks"] = out
    ctx.metrics["sasic_hold_violations"] = len(worst)


def _db_name(net: str) -> str:
    """a net's name as OpenROAD's database has it, read from the DEF: a divider that is part of it escaped"""
    return net.replace("/", "\\/")


def _check_wires(ctx) -> None:
    """After routing: every net of the fabric's clock tree has to have the metal it has in the fabric's own
    file. The routers are given the wires as the nets' own, marked ``FIXED``, and this is what holds them to it."""
    path = ctx.path("tree_after.def")
    ctx.session.run(f"write_def {{{path}}}")
    fabric = _fabric(ctx, _tile(ctx))
    pins = plan(fabric.die_w, fabric.die_h)
    try:
        with open(path) as f:
            now = routed_tree(f.read(), fabric, pins, path)
    except WiresError as e:
        raise RuntimeError(f"after routing, {e}") from None
    moved = _wires(ctx, fabric, pins).moved(now)
    if moved:
        raise RuntimeError(f"{len(moved)} nets of the fabric's clock tree do not have the fabric's wires after "
                           f"routing, the first the one joining {spell(moved[0])}")


@registry.step("sasic_route", requires={"placed"}, provides={"routed"}, score="sasic_violations",
               params=[
                   Param("adjustment", "float", 0.2, "share of every routing layer's tracks kept from the global "
                         "router; a layer with a value under the design file's layer_adjustments keeps that one",
                         min=0, max=1),
                   Param("min_layer_adjustment", "float", None, "the same for the lowest routing layer alone "
                         "(metal 1 on SKY130): its tracks are also where the cells' pins and the tie wires are",
                         min=0, max=1),
                   Param("detailed", "bool", True, "detailed routing; off: stop after global routing"),
                   Param("iters", "int", 64, "detailed-routing passes at most", min=1),
                   Param("max_drc", "int", 0, "routing violations allowed", min=0),
                   Param("max_antenna", "int", None, "antenna violations allowed; unset: counted and not "
                         "limited, since a fixed fabric has no diode to add", min=0),
               ])
def sasic_route(ctx):
    """Global and detailed routing of the fabric as loaded, and nothing else: no timing repair, no antenna
    diodes, no cell added or moved. Signals and clock run on the design's layer range as SiPath sets it (the
    clock from the PDK's clock layer up).

    The wires of the fabric's own clock tree, when the fabric loaded has them (``extensions.sasic.tree_wires``),
    are the nets' own and marked ``FIXED``: the routers route the rest around them, and the step fails if one
    is not as the fabric's file has it afterwards. (Made special wiring for the routers instead, they cost the
    detailed router violations it reports and cannot clear between such a wire on metal 1 and a net of the
    design beside it, where the metal as written keeps the rule.) After ``sasic_tree`` the step routes the tree
    alone and writes its wires to ``tree_wires.def``."""
    from sipath.steps import _check_unrouted, _drt_numbers, _global_route, check_antennas
    from sipath.tools.openroad.ops import route as route_ops
    d, s, p = ctx.design, ctx.session, ctx.params
    if int(s.value("llength [[ord::get_db_block] getRows]") or 0) == 0:
        raise SasicStepError("sasic_route has a netlist with no placement: put sasic_load right before it "
                             "(after sasic_hold, load again)")
    state = _state(ctx)
    fixed = state.get("tree_nets") or []
    if _settings(ctx).get("tree_wires") and not fixed:
        raise SasicStepError("sasic_route: the fabric's clock tree is routed (extensions.sasic.tree_wires) and "
                             "the fabric loaded does not have its wires: put sasic_clock before the load")
    ctx.metrics["sasic_tree_nets_kept"] = len(fixed)
    route_ops.set_routing_layers(s, d, ctx.pdk)
    layers = list(ctx.pdk.layers)
    span = layers[layers.index(d.min_route_layer):layers.index(d.max_route_layer) + 1]
    low = p.get("min_layer_adjustment")
    adj = {ly: p.get("adjustment", 0.2) for ly in span}
    if low is not None:
        adj[span[0]] = low
    adj.update({ly: v for ly, v in (d.layer_adjustments or {}).items() if ly in adj})
    s.run("\n".join(f"set_global_routing_layer_adjustment {ly} {v:g}" for ly, v in adj.items()))
    ctx.outputs["sasic_layer_adjustments"] = adj
    _global_route(ctx, route_ops.global_route_digital(ctx.path("congestion.rpt")), "congestion.rpt")
    if not p.get("detailed", True):
        if fixed:
            _check_wires(ctx)
        route_ops.global_route_parasitics(s)
        ctx.metrics["routed"] = "global"
        return
    r = route_ops.detailed_route(s, ctx.path("drc.rpt"), p.get("iters", 64))
    if fixed:
        _check_wires(ctx)
    nums = _drt_numbers(r.output)
    if "drc" not in nums:
        raise RuntimeError("detailed_route reported no violation count")
    ctx.metrics.update(nums)
    ctx.outputs.setdefault("reports", {})["drc"] = ctx.path("drc.rpt")
    if nums["drc"] > p.get("max_drc", 0):
        raise RuntimeError(f"{nums['drc']} violations after detailed routing (see drc.rpt)")
    _check_unrouted(ctx)
    ctx.metrics["antenna_violations"] = check_antennas(ctx)
    limit = p.get("max_antenna")
    if limit is not None and ctx.metrics["antenna_violations"] > limit:
        raise RuntimeError(f"{ctx.metrics['antenna_violations']} antenna violations (see antenna.rpt)")
    if state.get("tree_only"):
        _keep_tree(ctx)


def _keep_tree(ctx) -> None:
    """after the tree was routed alone: its wires, out of the routed fabric, as the file designs name"""
    tile = _tile(ctx)
    fabric = _fabric(ctx, tile)
    pins = plan(fabric.die_w, fabric.die_h)
    routed = ctx.path("tree_routed.def")
    ctx.session.run(f"write_def {{{routed}}}")
    with open(routed) as f:
        text = f.read()
    try:
        wires = routed_tree(text, fabric, pins, routed)
    except WiresError as e:
        raise RuntimeError(str(e)) from None
    out = ctx.path("tree_wires.def")
    with open(out, "w") as f:
        f.write(wires_def(fabric, pins, wires))
    ctx.outputs["sasic_tree_wires"] = out
    ctx.metrics.update(sasic_tree_nets=len(wires.routes), sasic_tree_wire_mm=round(wires.length() / (1000 * tile.dbu), 3),
                       sasic_tree_vias=wires.vias())
