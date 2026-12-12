"""DEF output: the bare fabric, and the fabric with a design placed on it.

Both list the die, the rows, every cell of the fabric fixed in its place, and the pins. With a design, the fabric
cells it uses carry its instance names and the nets are the design's; the cells it does not use keep their fabric
names and are connected to nothing.
"""
from __future__ import annotations

import re

from .clock import ClockSpec, Tree, split_net
from .fabric import Fabric
from .netlist import Netlist
from .pins import Pin
from .place import PlacementError, check_fit


def _head(fabric: Fabric, design: str) -> list[str]:
    t = fabric.tile
    out = ["VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;', f"DESIGN {design} ;",
           f"UNITS DISTANCE MICRONS {t.dbu} ;", f"DIEAREA ( 0 0 ) ( {fabric.die_w} {fabric.die_h} ) ;"]
    for r in fabric.site_rows():
        out.append(f"ROW {r.name} {t.site_name} {r.x} {r.y} {r.orient} DO {r.sites} BY 1 STEP {t.site_w} 0 ;")
    return out


def _components(fabric: Fabric, name_of: dict[str, str]) -> list[str]:
    out = [f"COMPONENTS {len(fabric.cells)} ;"]
    for c in fabric.cells.values():
        out.append(f"- {name_of.get(c.name, c.name)} {c.type} + FIXED ( {c.llx} {c.lly} ) {c.orient} ;")
    return out + ["END COMPONENTS"]


def _pins(pins: list[Pin], net_of: dict[str, str]) -> list[str]:
    out = [f"PINS {len(pins)} ;"]
    for p in pins:
        x0, y0, x1, y1 = p.rect
        out.append(f"- {p.name} + NET {net_of.get(p.name, p.name)} + DIRECTION {p.direction} + USE {p.use}")
        out.append(f"  + LAYER {p.layer} ( {x0} {y0} ) ( {x1} {y1} ) + FIXED ( {p.x} {p.y} ) N ;")
    return out + ["END PINS"]


def fabric_def(fabric: Fabric, pins: list[Pin]) -> str:
    """The fabric with no design on it."""
    return "\n".join(_head(fabric, fabric.name) + _components(fabric, {}) + _pins(pins, {}) + ["END DESIGN"]) + "\n"


def _instance(name: str) -> str:
    """An instance name as DEF spells it: a divider or a bus bracket that is part of the name is escaped.

    A backslash stays as it is (Yosys leaves them in the names of flattened cells), which is how OpenROAD reads it."""
    return re.sub(r"([/\[\]])", r"\\\1", name)


def _net(name: str) -> str:
    """A net name as DEF spells it: a bit of a bus keeps its ``[index]``, anything else special is escaped."""
    m = re.fullmatch(r"(.*)(\[\d+\])", name)
    stem, bit = (m.group(1), m.group(2)) if m else (name, "")
    return _instance(stem) + bit


def placed_def(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str],
               clock: tuple[ClockSpec, Tree] | None = None) -> str:
    """The fabric with the design on it: used cells under the design's instance names, and the design's nets.

    With a clock tree, the clock net is cut at every buffer: the pin drives the first buffers and each buffer
    has a net of its own (see clock.split_net)."""
    check_fit(fabric, pins, netlist)
    name_of = {slot: _instance(inst) for inst, slot in pl.items()}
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
    out = _head(fabric, netlist.name) + _components(fabric, name_of) + _pins(pins, {p: _net(n) for p, n in net_of.items()})
    nets = split_net(fabric, netlist, *clock) if clock else netlist.nets
    out.append(f"NETS {len(nets) + len(spare)} ;")
    for net, terms in nets.items():
        joined = " ".join(f"( PIN {pin} )" if inst is None else f"( {_instance(inst)} {pin} )" for inst, pin in terms)
        out.append(f"- {_net(net)} {joined} ;")
    out += [f"- {p} ( PIN {p} ) ;" for p in spare]
    out += ["END NETS", "END DESIGN"]
    return "\n".join(out) + "\n"
