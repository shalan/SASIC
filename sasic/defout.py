"""DEF output: the bare fabric, and the fabric with a design placed on it.

Both list the die, the rows, every cell of the fabric fixed in its place, and the pins. With a design, the fabric
cells it uses carry its instance names and the nets are the design's; the cells it does not use keep their fabric
names and are connected to nothing, unless the clock tree, a fanout repair or tie-off puts them to use.

When the tile describes a power grid (power.py), both also have it: the vias it uses, the two supply pins, and
the two supply nets with every cell's supply pins on them and the grid's metal.
"""
from __future__ import annotations

import re

from .clock import ClockError, ClockSpec, Tree, enables, fixed_nets, is_fabric_tree, split_net, wired_problems
from .fabric import Fabric
from .hold import Hold, pad_nets
from .netlist import Netlist
from .pins import Pin
from .place import PlacementError, check_fit
from .power import Grid, build_grid, def_pins, def_specialnets, def_vias
from .repair import Repair, apply
from .tie import tie_nets
from .treewires import Wires, spell_wiring, unrouted


def _head(fabric: Fabric, design: str, grid: Grid | None) -> list[str]:
    t = fabric.tile
    out = ["VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;', f"DESIGN {design} ;",
           f"UNITS DISTANCE MICRONS {t.dbu} ;", f"DIEAREA ( 0 0 ) ( {fabric.die_w} {fabric.die_h} ) ;"]
    for r in fabric.site_rows():
        out.append(f"ROW {r.name} {t.site_name} {r.x} {r.y} {r.orient} DO {r.sites} BY 1 STEP {t.site_w} 0 ;")
    return out + (def_vias(grid) if grid else [])


def _components(fabric: Fabric, name_of: dict[str, str]) -> list[str]:
    out = [f"COMPONENTS {len(fabric.cells)} ;"]
    for c in fabric.cells.values():
        out.append(f"- {name_of.get(c.name, c.name)} {c.type} + FIXED ( {c.llx} {c.lly} ) {c.orient} ;")
    return out + ["END COMPONENTS"]


def _pins(pins: list[Pin], net_of: dict[str, str], grid: Grid | None) -> list[str]:
    out = [f"PINS {len(pins) + (len(grid.ports) if grid else 0)} ;"]
    for p in pins:
        x0, y0, x1, y1 = p.rect
        out.append(f"- {p.name} + NET {net_of.get(p.name, p.name)} + DIRECTION {p.direction} + USE {p.use}")
        out.append(f"  + LAYER {p.layer} ( {x0} {y0} ) ( {x1} {y1} ) + FIXED ( {p.x} {p.y} ) N ;")
    return out + (def_pins(grid) if grid else []) + ["END PINS"]


def _supplies(grid: Grid | None, pins: list[Pin], what: str) -> None:
    """a supply net is a pin of its own name: no signal pin may have it"""
    if grid:
        clash = sorted({grid.power.power_net, grid.power.ground_net} & {p.name for p in pins})
        if clash:
            raise PlacementError(f"{what} has a pin named {clash[0]}, which is a supply net of the power grid")


def fabric_def(fabric: Fabric, pins: list[Pin], power: bool = True) -> str:
    """The fabric with no design on it, and its power grid unless ``power`` is off or the tile describes none."""
    grid = build_grid(fabric) if power else None
    _supplies(grid, pins, fabric.name)
    out = _head(fabric, fabric.name, grid) + _components(fabric, {}) + _pins(pins, {}, grid)
    return "\n".join(out + (def_specialnets(grid) if grid else []) + ["END DESIGN"]) + "\n"


def _instance(name: str) -> str:
    """An instance name as DEF spells it: a divider or a bus bracket that is part of the name is escaped.

    A backslash stays as it is (Yosys leaves them in the names of flattened cells), which is how OpenROAD reads it."""
    return re.sub(r"([/\[\]])", r"\\\1", name)


def _net(name: str) -> str:
    """A net name as DEF spells it: a bit of a bus keeps its ``[index]``, anything else special is escaped."""
    m = re.fullmatch(r"(.*)(\[\d+\])", name)
    stem, bit = (m.group(1), m.group(2)) if m else (name, "")
    return _instance(stem) + bit


def design_nets(fabric: Fabric, netlist: Netlist, pl: dict[str, str], clock: tuple[ClockSpec, Tree] | None = None,
                repair: Repair | None = None, tie: bool = False, hold: Hold | None = None,
                wires: Wires | None = None) -> dict[str, list[tuple[str | None, str]]]:
    """The nets of the placed design as the DEF has them: the design's own, with the nets a repair cut replaced
    by their pieces, the clock net cut at the clock tree's buffers, the endpoints a hold padding names behind
    their buffers, and the open inputs tied, as far as each is asked for. A cell of the design is named by its
    instance, any other by its fabric cell.

    With the wires of the fabric's own clock tree (treewires.py) the tree's nets are there whatever the design:
    a design with nothing on the clock gets them too, every gate held shut. So it is, with a clock tree, on a
    fabric whose flip-flops are wired to its tree (clock_tree.loads). WiresError when the design's clock does
    not go through the fabric's tree, ClockError when it clocks a wired flip-flop another way."""
    nets = apply(netlist.nets, repair) if repair else netlist.nets
    if clock:
        nets = split_net(fabric, netlist, *clock, nets=nets, pl=pl)
    still = False
    plan = fabric.clock_plan
    pin = wires.pin if wires is not None else clock[0].root if clock and plan and plan.loads else None
    if pin is not None:
        errs = wired_problems(fabric, netlist, pl, pin)
        if errs:
            raise ClockError(f"{netlist.name} cannot go on {fabric.name}: {errs[0]}"
                             + (f"; and {len(errs) - 1} more" if len(errs) > 1 else ""))
        on_pin = next((net for net, terms in nets.items() if (None, pin) in terms), None)
        if on_pin is None or len(nets[on_pin]) == 1:
            # nothing on the clock: the fabric's tree is there all the same
            trunk = fixed_nets(fabric, pin, on_pin, taken=set(nets) | set(netlist.ports))
            nets = {net: terms for net, terms in nets.items() if net != on_pin} | trunk
            still = True
    if wires is not None:
        wires.of(nets, netlist.name, pl)
    if hold:
        nets = pad_nets(fabric, nets, hold)
    if not tie:
        return nets
    # on a fabric with a clock tree of its own the tie cells also say where the clock runs
    tree = Tree([("r", "root", None)], []) if still else clock[1] if clock else None
    return tie_nets(fabric, netlist, pl, nets, levels=enables(fabric, tree) if tree else None)


def placed_names(fabric: Fabric, pins: list[Pin], netlist: Netlist,
                 pl: dict[str, str]) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """What the DEF and the netlist of a placed design both go by: the design's instance on each fabric cell it
    uses, the net on each of its ports, and the fabric's pins it has no port for. Raises PlacementError when the
    design does not fit the fabric or one of its names is one of the fabric's."""
    check_fit(fabric, pins, netlist)
    name_of = {slot: inst for inst, slot in pl.items()}
    clash = sorted(set(name_of.values()) & (set(fabric.cells) - set(name_of)))
    if clash:
        raise PlacementError(f"{netlist.name} has a cell named {clash[0]}, which is also a cell of the fabric")
    net_of = {port: net for net, terms in netlist.nets.items() for inst, port in terms if inst is None}
    # a pin the design has no port for keeps a net of its own, so nothing else gets wired to it
    spare = [p.name for p in pins if p.name not in net_of]
    clash = sorted(set(spare) & set(netlist.nets))
    if clash:
        raise PlacementError(f"{netlist.name} has a net named {clash[0]} that is not on its port {clash[0]}, "
                             "and the fabric has a pin of that name")
    return name_of, net_of, spare


def unused_pins(spare: list[str], nets: dict[str, list], what: str) -> list[str]:
    """The pins of ``spare`` (placed_names) that are still on no net of the design as it stands (design_nets):
    the routed clock tree of a fabric is on the clock pin whether the design has a clock or not. Raises
    PlacementError when a net made for the design has the name of one of them."""
    on_net = {port for terms in nets.values() for inst, port in terms if inst is None}
    spare = [p for p in spare if p not in on_net]
    clash = sorted(set(spare) & set(nets))
    if clash:
        raise PlacementError(f"{what}: the net {clash[0]} made for it has the name of a pin of the fabric")
    return spare


def clock_nets(fabric: Fabric, nets: dict[str, list], clock: tuple[ClockSpec, Tree]) -> set[str]:
    """The nets of a design's nets (design_nets) that a clock tree drives: the one on the clock pin and the one
    each of its buffers and gates drives."""
    spec, tree = clock
    types = fabric.tile.celltypes
    outs = {(ref, pin) for _, kind, ref in tree.nodes if kind == "buf"
            for pin in types[fabric.cells[ref].type].outputs}
    return {net for net, terms in nets.items() if any(t == (None, spec.root) or t in outs for t in terms)}


def placed_def(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str],
               clock: tuple[ClockSpec, Tree] | None = None, repair: Repair | None = None, tie: bool = False,
               power: bool = True, hold: Hold | None = None, wires: Wires | None = None) -> str:
    """The fabric with the design on it: used cells under the design's instance names, and the design's nets.

    With a clock tree, the clock net is cut at every buffer: the pin drives the first buffers and each buffer
    has a net of its own (see clock.split_net). With a repair, each net it cut is replaced by its pieces (see
    repair.py). With a hold padding, each endpoint it names is behind its buffers (see hold.py). With tie,
    every input left open is held by a tie cell of its tile (see tie.py). The power grid
    is there unless ``power`` is off or the tile describes none (see power.py).

    The nets of a fabric's own clock tree (fixedclock.py) are marked as clock nets, so that a router gives them
    the clock's layers in every design. With the tree's wires (treewires.py) its fixed nets have them, as
    ``+ FIXED`` wiring: the same metal in every design, which a router is to leave as it is."""
    grid = build_grid(fabric) if power else None
    _supplies(grid, pins, fabric.name)
    names, net_of, spare = placed_names(fabric, pins, netlist, pl)
    name_of = {slot: _instance(inst) for slot, inst in names.items()}
    out = (_head(fabric, netlist.name, grid) + _components(fabric, name_of)
           + _pins(pins, {p: _net(n) for p, n in net_of.items()}, grid))
    nets = design_nets(fabric, netlist, pl, clock, repair, tie, hold, wires)
    if grid:
        clash = sorted({grid.power.power_net, grid.power.ground_net} & set(nets))
        if clash:
            raise PlacementError(f"{netlist.name} has a net named {clash[0]}, which is a supply net of the power grid")
        out += def_specialnets(grid)
    spare = unused_pins(spare, nets, netlist.name)
    fixed = wires.of(nets, netlist.name, pl) if wires else {}
    marked = clock_nets(fabric, nets, clock) if clock and is_fabric_tree(fabric, clock[1]) else set()
    if wires is None and clock and fabric.clock_plan and fabric.clock_plan.loads:
        # the fabric's tree is there whole, also under a design with nothing on the clock
        marked |= set(unrouted(fabric, pins).of(nets, netlist.name, pl))
    marked |= set(fixed)
    out.append(f"NETS {len(nets) + len(spare)} ;")
    for net, terms in nets.items():
        joined = " ".join(f"( PIN {pin} )" if inst is None else f"( {_instance(inst)} {pin} )" for inst, pin in terms)
        wiring = f"\n  + FIXED {spell_wiring(fixed[net])}" if fixed.get(net) else ""
        out.append(f"- {_net(net)} {joined}{' + USE CLOCK' if net in marked else ''}{wiring} ;")
    out += [f"- {p} ( PIN {p} ) ;" for p in spare]
    out += ["END NETS", "END DESIGN"]
    return "\n".join(out) + "\n"


def bare(name: str) -> Netlist:
    """a design of nothing: what is on a fabric that has only its own clock tree"""
    return Netlist(name, "", {}, {}, {})


def tree_def(fabric: Fabric, pins: list[Pin], name: str | None = None, power: bool = True,
             wires: Wires | None = None, tie: bool = True) -> str:
    """The fabric with no design on it and the nets of its own clock tree: what a router is given to draw the
    tree's wires once (treewires.py). With ``wires``, the nets have them: the fabric as every design finds it.
    WiresError when the fabric has no clock tree of its own.

    Every input is tied, as in a design, unless ``tie`` is off, and every gate of the tree held shut. The tie
    wires are no part of the fabric, a design ties its own; they are there so that the router draws the tree's
    wires where they leave a way to the pins around them. Drawn alone, a gate's output wire runs across the
    way to its own enable pin in every few tiles, and no design could be routed."""
    wires = wires or unrouted(fabric, pins)
    return placed_def(fabric, pins, bare(name or fabric.name), {}, tie=tie, power=power, wires=wires)
