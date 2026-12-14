"""Tie-off: every input on the fabric that nothing drives is held high or low by a tie cell of its own tile.

A gate input left open sits at no defined voltage: its cell can draw current through both of its transistors,
and its output is unknown. On a fabric most cells are spare, so most inputs are open until they are tied. The
level each input is held at comes from the tile description (``tie_off``, lo unless given), and so do the tie
cells: the cell types with a ``hi`` or a ``lo`` pin.

No tie wire leaves its tile. Within a tile each open input goes to the nearest tie output with room, and an
output nothing uses yet is taken before a constant net of the design that already runs there.

That holds for the design's own constants too. Synthesis gives a design one tie cell for all its ones and one
for all its zeros, so a constant net can have hundreds of loads all over the fabric. Each load that sits in
another tile than its tie cell is taken off that net and held, at the same level, by a tie cell of its own
tile. The design's tie cell keeps the loads of its own tile and the ports it drives.
"""
from __future__ import annotations

from .fabric import Fabric
from .netlist import Netlist
from .place import centre

# inputs one tie output holds at most
TIE_FANOUT = 32

Term = tuple  # (instance or fabric cell, pin), or (None, port)


class TieError(ValueError):
    """A tile whose tie cells cannot hold all of its open inputs."""


def _slots(nets: dict[str, list[Term]], pl: dict[str, str]):
    """every (fabric cell, pin) on a net, with its net"""
    for net, terms in nets.items():
        for cell, pin in terms:
            if cell is not None:
                yield pl.get(cell, cell), pin, net


def open_inputs(fabric: Fabric, pl: dict[str, str], nets: dict[str, list[Term]]) -> list[tuple[str, str, str]]:
    """Every input on the fabric that no net is on, as (fabric cell, pin, level to hold it at): cells the design
    uses and spare ones alike. nets are the nets as the DEF will have them, clock tree and repair included."""
    on_a_net = {(slot, pin) for slot, pin, _ in _slots(nets, pl)}
    types = fabric.tile.celltypes
    return [(c.name, pin, level) for c in sorted(fabric.cells.values(), key=lambda c: c.name)
            for pin, level in types[c.type].inputs.items() if (c.name, pin) not in on_a_net]


def far_constants(fabric: Fabric, pl: dict[str, str], nets: dict[str, list[Term]]) -> list[tuple[str, Term, str]]:
    """The loads of constant nets that sit in another tile than the tie cell that drives them, as
    (net, load, level). A port is no such load: it is in no tile."""
    types = fabric.tile.celltypes
    out = []
    for net, terms in nets.items():
        for cell, pin in terms:
            slot = fabric.cells[pl.get(cell, cell)] if cell is not None else None
            level = types[slot.type].pins.get(pin) if slot else None
            if level in ("hi", "lo"):
                out += [(net, (c, p), level) for c, p in terms if c is not None and (c, p) != (cell, pin)
                        and (fabric.cells[pl.get(c, c)].tx, fabric.cells[pl.get(c, c)].ty) != (slot.tx, slot.ty)]
                break
    return out


def tie_nets(fabric: Fabric, netlist: Netlist, pl: dict[str, str], nets: dict[str, list[Term]],
             fanout: int = TIE_FANOUT, levels: dict[tuple[str, str], str] | None = None) -> dict[str, list[Term]]:
    """The nets with every open input tied: new nets from free tie outputs, named ``tie_<level>_<tie cell>``, come
    after the others, and a constant net of the design that took spare inputs of its tile has them at its end.
    A constant net loses its loads in other tiles than its tie cell: they are tied in their own (far_constants).

    levels, when given, are inputs to hold at another level than the tile description's, as (fabric cell, pin)
    -> hi or lo: the enables of the fabric's clock tree (clock.enables).

    A cell of the design is named by its instance, any other by its fabric cell. TieError when a tile's tie cells
    cannot hold all its open inputs."""
    types = fabric.tile.celltypes
    # the level a load taken off a constant net is held at: its net's, whatever the tile says of the pin
    moved = {(net, term): level for net, term, level in far_constants(fabric, pl, nets)}
    if moved:
        nets = {net: [t for t in terms if (net, t) not in moved] for net, terms in nets.items()}
    level_of = dict(levels or {})
    level_of.update({(pl.get(cell, cell), pin): level for (_, (cell, pin)), level in moved.items()})
    todo = [(name, pin, level_of.get((name, pin), level)) for name, pin, level in open_inputs(fabric, pl, nets)]
    inst_of = {slot: inst for inst, slot in pl.items()}
    # tie outputs already on a net: (fabric cell, level) -> the net
    busy = {}
    for slot, pin, net in _slots(nets, pl):
        kind = types[fabric.cells[slot].type].pins.get(pin)
        if kind in ("hi", "lo"):
            busy[slot, kind] = net
    room = {key: fanout - (len(nets[net]) - 1) for key, net in busy.items()}
    by_tile: dict[tuple[int, int], list] = {}
    for c in sorted(fabric.cells.values(), key=lambda c: c.name):
        if types[c.type].constant("hi") or types[c.type].constant("lo"):
            by_tile.setdefault((c.tx, c.ty), []).append(c)
    # every open input with every tie output of its tile that could hold it: free outputs before the design's
    # own nets, then the shortest pairs first, so each tie cell collects the inputs around it
    pairs = []
    for k, (name, pin, level) in enumerate(todo):
        c = fabric.cells[name]
        x, y = centre(fabric, c)
        for t in by_tile.get((c.tx, c.ty), ()):
            if types[t.type].constant(level):
                tx, ty = centre(fabric, t)
                pairs.append(((t.name, level) in busy, abs(tx - x) + abs(ty - y), k, t.name))
    pairs.sort()
    loads: dict[tuple[str, str], list[Term]] = {}
    held = [False] * len(todo)
    for _, _, k, tie in pairs:
        key = (tie, todo[k][2])
        if held[k] or room.get(key, fanout) <= 0:
            continue
        room[key] = room.get(key, fanout) - 1
        name, pin, _ = todo[k]
        loads.setdefault(key, []).append((inst_of.get(name, name), pin))
        held[k] = True
    if not all(held):
        name, _, level = todo[held.index(False)]
        c = fabric.cells[name]
        n = sum(1 for a, _, lv in todo if lv == level and (fabric.cells[a].tx, fabric.cells[a].ty) == (c.tx, c.ty))
        ties = sum(1 for t in by_tile.get((c.tx, c.ty), ()) if types[t.type].constant(level))
        raise TieError(f"tile {c.tx},{c.ty} of {fabric.name} has {n} open inputs to hold {level}, more than its "
                       f"{ties} tie cells can hold at {fanout} each")
    out = {name: list(terms) for name, terms in nets.items()}
    taken = set(nets) | set(netlist.ports)
    new = {}
    for (tie, level), pins in sorted(loads.items()):
        if (tie, level) in busy:
            out[busy[tie, level]] += pins
            continue
        name, n = f"tie_{level}_{tie}", 0
        while name in taken:
            n += 1
            name = f"tie_{level}_{tie}_{n}"
        taken.add(name)
        new[name] = [(inst_of.get(tie, tie), types[fabric.cells[tie].type].constant(level))] + pins
    out.update(new)
    return out
