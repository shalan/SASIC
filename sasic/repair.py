"""Fanout repair: a net with too many loads is repeated through the fabric's spare buffers.

A driver with too many loads switches slowly and can miss its slew and capacitance limits. Such a net is cut
into a tree: its driver drives buffers, and the buffers drive the loads, in groups of loads that lie together.
Every load of a repaired net ends up behind the same number of buffers. The buffers are the cells of the tile's
buffer type (``buffer: true`` in the tile description) that the placement left free, chosen near the loads they
drive, by the same grouping and assignment that builds the clock tree (clock.py).

An output pin can be a heavier load than a cell's input: a flow that takes the fabric as a macro loads every
output with a large gate's input. ``pin_load`` is how many loads a pin among a net's loads counts for. A net
that is within its limit by the number of its loads and over it by what its pins weigh is not cut into a tree:
each of its pins gets a buffer of its own, the free one nearest the driver, which then drives a buffer's input
in the pin's place.

A repair is a list of the nets that were cut and, for each, the pieces it now consists of. A buffer keeps its
fabric cell's name. The design's netlist and placement are not changed; ``sasic def --repair`` writes the pieces
in place of the net.
"""
from __future__ import annotations

import json
from dataclasses import dataclass

from .clock import ClockError, Layout, _balanced, _dist, _embed, _levels, layout
from .fabric import Fabric
from .netlist import Netlist
from .pins import Pin
from .place import centre, clock_nets

# loads one driver sees at most before its net is repeated, unless told otherwise
MAX_FANOUT = 16
# loads a pin among a net's loads counts for, unless told otherwise: one, as a cell's input does
PIN_LOAD = 1
# why a net held by a tie cell is left as it is: sasic def --tie spreads its loads over tie cells (tie.py)
CONSTANT = "it is a constant"

Term = tuple  # (instance or fabric cell, pin), or (None, port)


class RepairError(ValueError):
    """A repair that cannot be made, or one that is not a repair of this design as placed."""


@dataclass(frozen=True)
class Repair:
    max_fanout: int
    # net of the design -> the nets it was cut into (the first keeps its name), each a list of terms, driver first
    nets: dict[str, dict[str, list[Term]]]
    # loads a pin among a net's loads was counted for
    pin_load: int = PIN_LOAD

    def buffers(self, netlist: Netlist) -> list[str]:
        """The fabric cells used as buffers, in the order the pieces name them."""
        seen: dict[str, None] = {}
        for pieces in self.nets.values():
            for terms in pieces.values():
                for cell, _ in terms:
                    if cell is not None and cell not in netlist.cells:
                        seen.setdefault(cell)
        return list(seen)


def _types(fabric: Fabric, netlist: Netlist):
    """The tile's cell type of every cell of the design; RepairError when one names no pins."""
    types = fabric.tile.celltypes
    for typ in sorted(set(netlist.cells.values())):
        if typ not in types or not types[typ].pins:
            raise RepairError(f"{fabric.tile.path}: cell_definitions.{typ} needs pins, "
                              f"to tell the driver of a net from its loads")
    return types


def driver(fabric: Fabric, netlist: Netlist, terms: list[Term]) -> Term | None:
    """The term that drives a net: an input port or a cell's output. None when the net has none."""
    types = fabric.tile.celltypes
    for inst, pin in terms:
        if inst is None:
            if netlist.ports.get(pin) == "INPUT":
                return (inst, pin)
        elif inst in netlist.cells:
            if pin in types[netlist.cells[inst]].outputs:
                return (inst, pin)
        elif inst in fabric.cells and pin in types[fabric.cells[inst].type].outputs:
            return (inst, pin)
    return None


def free_buffers(fabric: Fabric, pl: dict[str, str]) -> list[str]:
    """The fabric's cells of the buffer type that the placement does not use, sorted."""
    buf = fabric.tile.buffer
    used = set(pl.values())
    return sorted(c.name for c in fabric.cells.values() if buf and c.type == buf.name and c.name not in used)


def _fresh(base: str, taken: set[str]) -> str:
    name, n = base, 0
    while name in taken:
        n += 1
        name = f"{base}_{n}"
    taken.add(name)
    return name


def buffer_nets(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str],
                max_fanout: int = MAX_FANOUT, pin_load: int = PIN_LOAD
                ) -> tuple[Repair, list[tuple[str, int, int | str]]]:
    """Repeats every signal net with more loads than its driver may see, a pin among them counted as
    ``pin_load`` loads.

    Returns the repair and a report, one entry for each net over the limit: (net, loads, buffers used), or
    (net, loads, why it was left as it is), the loads as they are counted. The widest nets go first, so that if
    the free buffers run out they went where they matter most. Clock nets are left to the clock tree, and a net
    a tie cell holds is left as it is: it never switches."""
    if max_fanout < 2:
        raise RepairError(f"the fanout limit has to be at least 2, not {max_fanout}")
    if pin_load < 1:
        raise RepairError(f"a pin counts for at least one load, not {pin_load}")
    types = _types(fabric, netlist)
    buf = fabric.tile.buffer
    if buf is None:
        raise RepairError(f"{fabric.tile.path}: no cell type is marked buffer: true, so there is nothing to repeat nets with")
    in_pin = next(p for p, kind in buf.pins.items() if kind == "input")
    out_pin = next(p for p, kind in buf.pins.items() if kind == "output")
    lay = layout(fabric, pins)
    free = set(free_buffers(fabric, pl))
    ties = {name for name, ct in types.items() if ct.constant("hi") or ct.constant("lo")}
    skip = clock_nets(pins, netlist)

    def where(term):
        inst, pin = term
        return (lay.pins[pin].x, lay.pins[pin].y) if inst is None else centre(fabric, fabric.cells[pl[inst]])

    def allowed(drv):
        """loads the driver may see, fewer when its cell type says so"""
        own = None if drv is None or drv[0] is None else types[netlist.cells[drv[0]]].max_fanout
        return max_fanout if own is None else min(max_fanout, own)

    wide = []
    for name, terms in netlist.nets.items():
        drv = driver(fabric, netlist, terms)
        # the loads as the driver sees them: a pin among them weighs pin_load
        loads = len(terms) - (drv is not None) + (pin_load - 1) * sum(1 for t in terms if t[0] is None and t != drv)
        if name not in skip and loads > allowed(drv):
            wide.append((-loads, name, drv))
    taken = set(netlist.nets) | set(netlist.ports) | {p.name for p in pins}
    cut: dict[str, dict[str, list[Term]]] = {}
    report: list[tuple[str, int, int | str]] = []
    for n_loads, name, drv in sorted(wide, key=lambda w: w[:2]):
        n_loads = -n_loads
        if drv is None:
            report.append((name, n_loads, "nothing drives it"))
            continue
        if drv[0] is not None and netlist.cells[drv[0]] in ties:
            report.append((name, n_loads, CONSTANT))
            continue
        F = allowed(drv)
        loads = [t for t in netlist.nets[name] if t != drv]
        if len(loads) <= F:
            # over the limit only by what its pins weigh: a buffer for each pin, the free one nearest the driver
            ports = [t for t in loads if t[0] is None]
            if len(ports) > len(free):
                report.append((name, n_loads, f"it needs {len(ports)} buffers and {len(free)} are free"))
                continue
            at, behind = where(drv), {}
            for t in ports:
                behind[t] = min(free, key=lambda c: (_dist((lay.cells[c].x, lay.cells[c].y), at), c))
                free.discard(behind[t])
            pieces = {name: [drv] + [(behind[t], in_pin) if t in behind else t for t in loads]}
            for t, b in behind.items():
                pieces[_fresh(f"{name}_{b}", taken)] = [(b, out_pin), t]
            cut[name] = pieces
            report.append((name, n_loads, len(ports)))
            continue
        # a load is known to the tree builder by its place in the list, so two pins of one cell stay apart
        points = [(*where(t), k) for k, t in enumerate(loads)]
        L = _levels(len(loads), F)
        bufs, top = _balanced(points, F, L)
        if len(bufs) > len(free):
            report.append((name, n_loads, f"it needs {len(bufs)} buffers and {len(free)} are free"))
            continue
        tree = _embed(lay, list(range(len(loads))), points, bufs, top, where(drv), L, cells=free)
        kind = {i: (k, r) for i, k, r in tree.nodes}
        kids: dict[str, list[Term]] = {}
        for p, c in tree.edges:
            k, r = kind[c]
            kids.setdefault(p, []).append((r, in_pin) if k == "buf" else loads[r])
        pieces = {name: [drv] + kids["r"]}
        for i, (k, r) in kind.items():
            if k == "buf":
                pieces[_fresh(f"{name}_{r}", taken)] = [(r, out_pin)] + kids[i]
                free.discard(r)
        cut[name] = pieces
        report.append((name, n_loads, len(pieces) - 1))
    # in the design's own order, whatever order the nets were repaired in
    return Repair(max_fanout, {name: cut[name] for name in netlist.nets if name in cut}, pin_load), report


def _named(net: str, pieces: dict[str, list[Term]]) -> dict[str, list[Term]]:
    """A repaired net's pieces under the names the DEF and the netlist give them: the repair's own, but for a
    net that has the name of an output pin it is on. A netlist calls the net on a pin by the pin, so when that
    pin ends up behind a buffer the piece on the pin has the net's name, and the driver's piece that piece's."""
    on_pin = next((piece for piece, terms in pieces.items() if piece != net and (None, net) in terms), None)
    if on_pin is None:
        return pieces
    swap = {net: on_pin, on_pin: net}
    return {swap.get(piece, piece): terms for piece, terms in pieces.items()}


def apply(nets: dict[str, list[Term]], repair: Repair) -> dict[str, list[Term]]:
    """The nets with every repaired one replaced, in its place, by its pieces."""
    out: dict[str, list[Term]] = {}
    for name, terms in nets.items():
        if name in repair.nets:
            out.update(_named(name, repair.nets[name]))
        else:
            out[name] = terms
    return out


def check_repair(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str], repair: Repair) -> list[str]:
    """What is wrong with a repair, one line each. A sound one cuts nets of the design into trees: the pieces of
    a net together join exactly what the net joined, through free buffer cells each used once, every piece with
    one driver and no more loads than the limit, all of them reached from the net's own driver."""
    errs: list[str] = []
    buf = fabric.tile.buffer
    if buf is None:
        return [f"the tile {fabric.tile.name} has no buffer cell type"]
    in_pin = next(p for p, kind in buf.pins.items() if kind == "input")
    out_pin = next(p for p, kind in buf.pins.items() if kind == "output")
    free = set(free_buffers(fabric, pl))
    clocks = clock_nets(pins, netlist)
    names = set(netlist.nets) | set(netlist.ports) | {p.name for p in pins}
    used: set[str] = set()
    for net, pieces in repair.nets.items():
        if net not in netlist.nets:
            errs.append(f"{net} is not a net of the design")
            continue
        if net in clocks:
            errs.append(f"{net} is a clock net, which the clock tree buffers")
            continue
        if net not in pieces:
            errs.append(f"{net}: none of its pieces keeps its name")
            continue
        own, feeds, fed = [], {}, {}
        for piece, terms in pieces.items():
            if piece != net and piece in names:
                errs.append(f"{net}: its piece {piece} has the name of another net or of a pin")
            names.add(piece)
            if len(terms) - 1 > repair.max_fanout:
                errs.append(f"{piece} has {len(terms) - 1} loads, over the limit {repair.max_fanout}")
            drivers = 0
            for k, (cell, pin) in enumerate(terms):
                if cell is None or cell in netlist.cells:
                    own.append((cell, pin))
                    drivers += driver(fabric, netlist, [(cell, pin)]) is not None
                elif cell not in free:
                    errs.append(f"{piece}: {cell} is not a free buffer cell of the fabric")
                elif pin == out_pin and cell not in feeds:
                    feeds[cell] = piece
                    drivers += 1
                elif pin == in_pin and cell not in fed:
                    fed[cell] = piece
                else:
                    errs.append(f"{piece}: {cell} {pin} is not a buffer's one input or one output")
            if drivers != 1:
                errs.append(f"{piece} has {drivers} drivers")
        if sorted(own, key=repr) != sorted(netlist.nets[net], key=repr):
            errs.append(f"{net}: its pieces do not join exactly what the net joins")
        if set(feeds) != set(fed):
            errs.append(f"{net}: a buffer has its input or its output left open")
        again = sorted(used & set(feeds))
        if again:
            errs.append(f"{net}: {again[0]} already buffers another net")
        used |= set(feeds) | set(fed)
        if errs:
            continue
        reached, stack = set(), [net]
        while stack:
            piece = stack.pop()
            reached.add(piece)
            stack.extend(feeds[cell] for cell, p in pieces[piece] if cell in feeds and feeds[cell] != piece
                         and fed.get(cell) == piece and feeds[cell] not in reached)
        if reached != set(pieces):
            errs.append(f"{net}: not every piece is reached from its driver")
    return errs


def write_repair(path: str, netlist: Netlist, repair: Repair) -> None:
    """The repair as JSON: for each net that was cut, its pieces, each a list of [cell, pin] with the driver
    first; a port is [null, port] and a buffer is named by its fabric cell."""
    doc = {"design": netlist.name, "max_fanout": repair.max_fanout, "pin_load": repair.pin_load,
           "nets": {net: {piece: [list(t) for t in terms] for piece, terms in pieces.items()}
                    for net, pieces in repair.nets.items()}}
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")


def read_repair(path: str, fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str]) -> Repair:
    """The repair a file holds, checked against the fabric, the design and its placement."""
    with open(path) as f:
        try:
            doc = json.load(f)
            limit = doc["max_fanout"]
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise TypeError("max_fanout")
            weight = doc.get("pin_load", PIN_LOAD)  # a repair written before pins had a weight has none
            if isinstance(weight, bool) or not isinstance(weight, int) or weight < 1:
                raise TypeError("pin_load")
            nets = {}
            for net, pieces in doc["nets"].items():
                nets[str(net)] = {}
                for piece, terms in pieces.items():
                    nets[str(net)][str(piece)] = [(None if cell is None else str(cell), str(pin)) for cell, pin in terms]
        except (json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as e:
            raise RepairError(f"{path}: not a repair written by sasic repair ({e!r})") from None
    _types(fabric, netlist)
    repair = Repair(limit, nets, weight)
    errs = check_repair(fabric, pins, netlist, pl, repair)
    if errs:
        more = f", and {len(errs) - 3} more" if len(errs) > 3 else ""
        raise RepairError(f"{path}: not a repair of {netlist.name} as placed: " + "; ".join(errs[:3]) + more)
    return repair
