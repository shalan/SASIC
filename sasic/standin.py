"""Stand-ins: a cell of the design on a fabric cell of another type, wired to do the same thing.

A fabric has a fixed number of cells of each type, and a design seldom wants them in the same proportion: one type
runs out while the others have room. Where the tile description says a type can stand in for another (``stands_in``,
see tile.py), a design that needs more cells of a type than the fabric has still fits: a NAND gate with one input
held high is an inverter.

Which cells are moved is decided before placement, from the counts alone. Only a type the design has too many of
gives cells away, and it goes on giving until it is no fuller than the type that takes them, so that the cells
left on it are not forced onto every last one of the fabric's. The cells given away are the first of their type by
name.

The design is then a different netlist: the moved cells have the stand-in's type and pins, and the inputs to be
held are on a constant net of the design (one it has, or a new one from a tie cell added to it). ``sasic def
--tie`` holds each of them from a tie cell of its own tile, like any other constant. The placement records which
cells were moved, and every later step reads the design the same way.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import replace

from .fabric import Fabric
from .netlist import Netlist
from .tile import LEVELS, Tile


class StandInError(ValueError):
    """Stand-ins that are not ones this tile allows for this design."""


def spread(need: dict[str, int], have: dict[str, int], stands_in: dict[str, list[str]]) -> dict[tuple[str, str], int]:
    """How many cells of each type go on cells of which other type: {(type, stand-in type): cells}.

    need is what the design has of each type, have what the fabric has, stands_in the types that can stand in for
    each type. Empty when the design fits as it is. A design too big for the fabric is spread all the same, and
    is then still too big: the caller has to look."""
    need = Counter(need)
    if all(n <= have.get(t, 0) for t, n in need.items()):
        return {}
    left = dict(need)                       # cells of each type the design came with that have not been moved
    moved: Counter = Counter()

    def fill(t, d=0):
        n = need[t] + d
        return n / have[t] if have.get(t) else (float("inf") if n > 0 else 0.0)

    giving = set()
    while True:
        giving |= {t for t, n in need.items() if n > have.get(t, 0)}
        best = None
        for t in sorted(giving):
            if left.get(t, 0) > 0:
                for s in stands_in.get(t, ()):
                    # one more only while that leaves the giver at least as full as the taker; a type the
                    # fabric has none of gives all it has
                    if (have.get(s) and (not have.get(t) or fill(t, -1) >= fill(s, 1))
                            and (best is None or (fill(s, 1), s, t) < best)):
                        best = (fill(s, 1), s, t)
        if best is None:
            break
        _, s, t = best
        need[t] -= 1
        left[t] -= 1
        need[s] += 1
        moved[t, s] += 1
    return dict(moved)


def offers(tile: Tile) -> dict[str, list[str]]:
    """For each cell type, the logic types of the tile that can stand in for it, sorted."""
    out: dict[str, list[str]] = {}
    for ct in tile.celltypes.values():
        for other in ct.stands_in:
            out.setdefault(other, []).append(ct.name)
    return {t: sorted(names) for t, names in out.items()}


def choose(fabric: Fabric, netlist: Netlist) -> dict[str, str]:
    """The cells of the design to put on a stand-in, as instance -> the stand-in's type. Empty when the design
    fits as it is. They may not be enough to make it fit (see ``spread``)."""
    have = Counter(c.type for c in fabric.cells.values() if c.role == "logic")
    moved = spread(Counter(netlist.cells.values()), have, offers(fabric.tile))
    by_type: dict[str, list[str]] = {}
    for inst, typ in netlist.cells.items():
        if any(t == typ for t, _ in moved):
            by_type.setdefault(typ, []).append(inst)
    out = {}
    for typ, insts in by_type.items():
        insts.sort()
        at = 0
        for (t, s), n in sorted(moved.items()):
            if t == typ:
                out.update((inst, s) for inst in insts[at:at + n])
                at += n
    return out


def _constant_net(tile: Tile, cells: dict[str, str], nets: dict[str, list], level: str, taken: set[str]) -> str:
    """The design's net at this level: one it has, else a new one on a tie cell it has, else on a new tie cell"""
    types = tile.celltypes
    kind = lambda inst, pin: types[cells[inst]].pins.get(pin) if cells.get(inst) in types else None
    on_a_net = set()
    for net, terms in nets.items():
        for inst, pin in terms:
            if inst is not None:
                on_a_net.add((inst, pin))
                if kind(inst, pin) == level:
                    return net

    def fresh(base, used):
        name, n = base, 0
        while name in used:
            n += 1
            name = f"{base}_{n}"
        return name

    net = fresh(f"stand_in_{level}", set(nets) | taken)
    for inst in sorted(cells):
        pin = types[cells[inst]].constant(level) if cells[inst] in types else None
        if pin and (inst, pin) not in on_a_net:
            nets[net] = [(inst, pin)]
            return net
    tie = next((ct for _, ct in sorted(types.items()) if ct.role == "logic" and ct.constant(level)), None)
    if tie is None:
        raise StandInError(f"{tile.name} has no tie cell to hold a stand-in's input {level}")
    inst = fresh("stand_in_tie", set(cells))
    cells[inst] = tie.name
    nets[net] = [(inst, tie.constant(level))]
    return net


def with_stand_ins(tile: Tile, netlist: Netlist, chosen: dict[str, str]) -> Netlist:
    """The design with the chosen cells turned into their stand-ins: each has the stand-in's type, its nets are on
    the stand-in's pins, and the inputs to hold are on a constant net of the design. StandInError when a cell is
    not the design's or the tile does not let that type stand in for it."""
    if not chosen:
        return netlist
    types = tile.celltypes
    cells = dict(netlist.cells)
    onto: dict[tuple[str, str], list[str]] = {}       # (instance, its pin) -> the stand-in's pins
    hold: list[tuple[str, str, str]] = []             # (instance, the stand-in's pin, level)
    for inst, typ in sorted(chosen.items()):
        was = netlist.cells.get(inst)
        if was is None:
            raise StandInError(f"{inst} is not a cell of {netlist.name}")
        how = types[typ].stands_in.get(was) if typ in types else None
        if how is None:
            raise StandInError(f"{inst} is a {was}, which {typ} does not stand in for in {tile.name}")
        cells[inst] = typ
        for pin, to in how.items():
            if to in LEVELS and types[typ].pins[pin] == "input":
                hold.append((inst, pin, to))
            else:
                onto.setdefault((inst, to), []).append(pin)
    nets = {net: [(inst, p) for inst, pin in terms for p in (onto.get((inst, pin), [pin]) if inst in chosen else [pin])]
            for net, terms in netlist.nets.items()}
    taken = set(netlist.ports)
    for level in LEVELS:
        pins = [(inst, pin) for inst, pin, lv in hold if lv == level]
        if pins:
            nets[_constant_net(tile, cells, nets, level, taken)] += pins
    return replace(netlist, cells=cells, nets=nets)


def summary(netlist: Netlist, chosen: dict[str, str]) -> list[tuple[int, str, str]]:
    """(cells, their type, the type they are on) for what was moved, sorted by type"""
    n = Counter((netlist.cells[inst], typ) for inst, typ in chosen.items())
    return [(k, was, typ) for (was, typ), k in sorted(n.items())]
