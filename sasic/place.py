"""Placement: every cell of a design on a free fabric cell of its own type.

A design with more cells of a type than the fabric has is placed with some of them on stand-ins, where the tile
allows it (standin.py): ``fit`` gives the design as it goes on the fabric.

The fabric's cells do not move, so placing a design is choosing, for each of its cells, the logic cell of the fabric
that stands for it. A constructive pass gives a start: cells are taken breadth first from the pins inwards, each to
the free fabric cell nearest what it is already connected to. Simulated annealing (sa.py) then shortens the total
wirelength: the sum over every net but the clock of the half perimeter of the box around what the net joins, a
cell counted at its centre and a port at its pin.

No tile takes more of the design than ``tile_cap``, so a dense design is spread instead of packed into the tiles
nearest its pins, where its wires could not all be routed.

The constructive pass and the annealing set-up are adapted from py-fabplace by Yomna Hisham
(https://github.com/yomnahisham/py-fabplace); see NOTICE.
"""
from __future__ import annotations

import json
from collections import Counter, deque

from . import sa
from .fabric import Cell, Fabric, build_fabric
from .netlist import Netlist
from .pins import Pin
from .standin import StandInError, choose, offers, with_stand_ins
from .tile import Tile

# moves the annealer makes for every cell of the design, unless told otherwise
MOVES_PER_CELL = 1000


class PlacementError(ValueError):
    """A design that cannot be placed on the fabric, or a placement that is not one of this design on this fabric."""


def centre(fabric: Fabric, c: Cell) -> tuple[int, int]:
    return c.llx + c.width // 2, c.lly + fabric.tile.site_h // 2


def logic_cells(fabric: Fabric) -> dict[str, list[str]]:
    """The fabric cells a design may use, by type, each list sorted by name."""
    out: dict[str, list[str]] = {}
    for c in fabric.cells.values():
        if c.role == "logic":
            out.setdefault(c.type, []).append(c.name)
    for names in out.values():
        names.sort()
    return out


def capacity(fabric: Fabric, netlist: Netlist) -> list[tuple[str, int, int]]:
    """(type, cells of it in the design, logic cells of it in the fabric) for every type either has, sorted."""
    need = Counter(netlist.cells.values())
    have = {typ: len(names) for typ, names in logic_cells(fabric).items()}
    return [(typ, need.get(typ, 0), have.get(typ, 0)) for typ in sorted(set(need) | set(have))]


def check_ports(pins: list[Pin], netlist: Netlist) -> None:
    """PlacementError unless the fabric has a pin for every port of the design."""
    by_name = {p.name: p for p in pins}
    for port, direction in netlist.ports.items():
        if port not in by_name:
            raise PlacementError(f"{netlist.name} has a port {port}, and the fabric has no such pin")
        if by_name[port].direction != direction:
            raise PlacementError(f"{netlist.name}'s port {port} is an {direction.lower()}, "
                                 f"the fabric's pin {port} an {by_name[port].direction.lower()}")


def check_fit(fabric: Fabric, pins: list[Pin], netlist: Netlist) -> None:
    """PlacementError unless the fabric has a pin for every port of the design and a cell for every one of its cells."""
    check_ports(pins, netlist)
    short = [f"{need} {typ} (the fabric has {have})" for typ, need, have in capacity(fabric, netlist) if need > have]
    if short:
        raise PlacementError(f"{netlist.name} does not fit on {fabric.name}: it needs " + ", ".join(short))


def fit(fabric: Fabric, pins: list[Pin], netlist: Netlist) -> tuple[Netlist, dict[str, str]]:
    """The design as it goes on the fabric, and the cells of it that are on stand-ins (instance -> the stand-in's
    type): the design itself and none when the fabric has a cell of its own type for every cell. PlacementError
    when it does not fit, stand-ins or not."""
    check_ports(pins, netlist)
    chosen = choose(fabric, netlist)
    design = netlist
    if chosen:
        netlist = with_stand_ins(fabric.tile, design, chosen)
    over = {typ for typ, need, have in capacity(fabric, netlist) if need > have}
    # what is said to be missing is counted in the design as it came: the types it has too many of even so
    short = [f"{need} {typ} (the fabric has {have})" for typ, need, have in capacity(fabric, design)
             if need > have and typ in over]
    if short:
        more = "; the cells that can stand in have no room for the rest either"
        raise PlacementError(f"{design.name} does not fit on {fabric.name}: it needs " + ", ".join(short)
                             + (more if over & set(offers(fabric.tile)) else ""))
    check_fit(fabric, pins, netlist)
    return netlist, chosen


def _objects(terms) -> list[tuple[str | None, str | None]]:
    """What a net joins, each cell and port once in first seen order: (instance, None) or (None, port)."""
    return list(dict.fromkeys((inst, None) if inst is not None else (None, pin) for inst, pin in terms))


def clock_nets(pins: list[Pin], netlist: Netlist) -> set[str]:
    """The nets on the fabric's clock pins: their wires are the clock tree's business, not the placer's."""
    clocks = {p.name for p in pins if p.use == "CLOCK"}
    return {name for name, terms in netlist.nets.items() if any(inst is None and pin in clocks for inst, pin in terms)}


def signal_nets(pins: list[Pin], netlist: Netlist) -> list[list[tuple[str | None, str | None]]]:
    """The objects of every net that is not a clock and joins at least two of them."""
    skip = clock_nets(pins, netlist)
    return [objs for name, terms in netlist.nets.items() if name not in skip
            for objs in [_objects(terms)] if len(objs) >= 2]


def wirelength(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str]) -> int:
    """Total half-perimeter wirelength of the placement in database units, clock nets left out."""
    pos = {(None, p.name): (p.x, p.y) for p in pins}
    for inst, name in pl.items():
        pos[inst, None] = centre(fabric, fabric.cells[name])
    total = 0
    for objs in signal_nets(pins, netlist):
        xs = [pos[o][0] for o in objs]
        ys = [pos[o][1] for o in objs]
        total += max(xs) - min(xs) + max(ys) - min(ys)
    return total


def tile_cap(fabric: Fabric, netlist: Netlist) -> int:
    """Most cells of the design one tile may hold: half its logic cells, or 1.2 times the average if that is more."""
    t = fabric.tile
    per_tile = sum(1 for s in t.slots if t.celltypes[s.type].role == "logic")
    # integer ceiling of 1.2 * cells / tiles, so an exact multiple never rounds up through float error
    return max(per_tile // 2, -(-12 * len(netlist.cells) // (10 * fabric.cols * fabric.rows)))


def _order(netlist: Netlist, nets):
    """Cells on nets with a port first, then breadth first over shared nets, then whatever is left."""
    cell_nets: dict[str, list[int]] = {}
    for i, objs in enumerate(nets):
        for inst, _ in objs:
            if inst is not None:
                cell_nets.setdefault(inst, []).append(i)
    seeds = sorted({inst for objs in nets if any(i is None for i, _ in objs) for inst, _ in objs if inst is not None})
    seen, order, queue = set(seeds), [], deque(seeds)
    while queue:
        c = queue.popleft()
        order.append(c)
        for i in cell_nets.get(c, ()):
            for inst, _ in nets[i]:
                if inst is not None and inst not in seen:
                    seen.add(inst)
                    queue.append(inst)
    order += sorted(set(netlist.cells) - seen)
    return order, cell_nets


def constructive(fabric: Fabric, pins: list[Pin], netlist: Netlist, big_net: int = 64) -> dict[str, str]:
    """A first placement: each cell on the free fabric cell nearest the cells and pins it is already connected to.

    Nets joining more than ``big_net`` objects (a reset, say) pull on nothing here: they reach everywhere anyway."""
    check_fit(fabric, pins, netlist)
    cap = tile_cap(fabric, netlist)
    t = fabric.tile
    tile_dx, tile_dy = t.width * t.site_w, t.height * t.site_h
    at = {name: centre(fabric, c) for name, c in fabric.cells.items() if c.role == "logic"}

    # type -> tile -> free fabric cells
    free: dict[str, dict[tuple[int, int], list[str]]] = {}
    for typ, names in logic_cells(fabric).items():
        for nm in names:
            c = fabric.cells[nm]
            free.setdefault(typ, {}).setdefault((c.tx, c.ty), []).append(nm)
    used: Counter = Counter()
    pos = {(None, p.name): (p.x, p.y) for p in pins}
    skip = clock_nets(pins, netlist)
    nets = [objs for name, terms in netlist.nets.items() if name not in skip
            for objs in [_objects(terms)] if 2 <= len(objs) <= big_net]
    order, cell_nets = _order(netlist, nets)
    mid_x, mid_y = fabric.die_w // 2, fabric.die_h // 2

    def slot(typ, x, y, respect_cap):
        """The free fabric cell of the type nearest (x, y), looking tile ring by tile ring around it."""
        tx0 = min(max((x - fabric.origin_x) // tile_dx, 0), fabric.cols - 1)
        ty0 = min(max((y - fabric.origin_y) // tile_dy, 0), fabric.rows - 1)
        best, hit = None, None
        for r in range(max(fabric.cols, fabric.rows)):
            # one ring past the first hit, since a nearer cell can sit just outside it
            if hit is not None and r > hit + 1:
                break
            for tx in range(tx0 - r, tx0 + r + 1):
                for ty in range(ty0 - r, ty0 + r + 1):
                    if max(abs(tx - tx0), abs(ty - ty0)) != r:
                        continue
                    names = free[typ].get((tx, ty))
                    if not names or (respect_cap and used[tx, ty] >= cap):
                        continue
                    for nm in names:
                        cand = (abs(at[nm][0] - x) + abs(at[nm][1] - y), nm)
                        if best is None or cand < best:
                            best = cand
                    hit = r if hit is None else hit
        return best[1] if best else None

    pl = {}
    for inst in order:
        typ = netlist.cells[inst]
        pts = [pos[o] for i in cell_nets.get(inst, ()) for o in nets[i] if o != (inst, None) and o in pos]
        if pts:
            x, y = sum(p[0] for p in pts) // len(pts), sum(p[1] for p in pts) // len(pts)
        else:
            x, y = mid_x, mid_y
        nm = slot(typ, x, y, True) or slot(typ, x, y, False)
        c = fabric.cells[nm]
        free[typ][c.tx, c.ty].remove(nm)
        used[c.tx, c.ty] += 1
        pl[inst] = nm
        pos[inst, None] = at[nm]
    return pl


def anneal(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str], *, seed: int = 1,
           moves: int | None = None, seconds: float | None = None, trace=None, _check_every=None) -> dict[str, str]:
    """A shorter placement than ``pl``, by simulated annealing; ``pl`` itself is left as it is.

    ``moves`` makes the run repeatable (MOVES_PER_CELL for every cell when neither it nor ``seconds`` is given);
    ``seconds`` stops at the clock instead, and then the result depends on how fast the machine is."""
    insts = sorted(netlist.cells)
    if not insts:
        return dict(pl)
    if moves is None and seconds is None:
        moves = MOVES_PER_CELL * len(insts)
    # cells are objects 0..N-1, the pins come after them
    oid = {(inst, None): i for i, inst in enumerate(insts)}
    ports = sorted(pins, key=lambda p: p.name)
    for p in ports:
        oid[None, p.name] = len(oid)

    # the fabric's logic cells are the slots, one class per type, binned by tile
    by_type = logic_cells(fabric)
    types = sorted(by_type)
    tix = {typ: i for i, typ in enumerate(types)}
    slot_name = [by_type[typ] for typ in types]
    lookup = [{nm: s for s, nm in enumerate(names)} for names in slot_name]
    ctype = [tix[netlist.cells[inst]] for inst in insts]
    at = [[centre(fabric, fabric.cells[nm]) for nm in names] for names in slot_name]
    problem = sa.Problem(
        n_cells=len(insts),
        fixed_x=[p.x for p in ports], fixed_y=[p.y for p in ports],
        slot_x=[[x for x, _ in pts] for pts in at], slot_y=[[y for _, y in pts] for pts in at],
        slot_bin=[[(fabric.cells[nm].tx, fabric.cells[nm].ty) for nm in names] for names in slot_name],
        bins_x=fabric.cols, bins_y=fabric.rows,
        ctype=ctype, slot_of=[lookup[ctype[i]][pl[inst]] for i, inst in enumerate(insts)],
        nets=[[oid[o] for o in objs] for objs in signal_nets(pins, netlist)],
        bin_cap=tile_cap(fabric, netlist))

    def named(slot_of):
        return {inst: slot_name[ctype[i]][slot_of[i]] for i, inst in enumerate(insts)}

    slot_of = sa.run(problem, seed, seconds if seconds is not None else 0.0, moves, trace, _check_every=_check_every,
                     _full_cost=lambda so: wirelength(fabric, pins, netlist, named(so)))
    return named(slot_of)


def place(fabric: Fabric, pins: list[Pin], netlist: Netlist, *, seed: int = 1, moves: int | None = None,
          seconds: float | None = None, trace=None) -> dict[str, str]:
    """The design placed on the fabric, as instance -> fabric cell; PlacementError when it does not fit."""
    return anneal(fabric, pins, netlist, constructive(fabric, pins, netlist), seed=seed, moves=moves,
                  seconds=seconds, trace=trace)


def check_placement(fabric: Fabric, netlist: Netlist, pl: dict[str, str]) -> list[str]:
    """What is wrong with a placement, one line each: every cell of the design has to be on a logic cell of the
    fabric of its own type, once, and no two on the same one."""
    errs, owner = [], {}
    for inst in sorted(set(netlist.cells) - set(pl)):
        errs.append(f"{inst} is not placed")
    for inst, nm in sorted(pl.items()):
        c = fabric.cells.get(nm)
        if inst not in netlist.cells:
            errs.append(f"{inst} is not a cell of {netlist.name}")
        elif c is None:
            errs.append(f"{inst} is on {nm}, and the fabric has no such cell")
        elif c.role != "logic":
            errs.append(f"{inst} is on {nm}, which is a {c.role} cell")
        elif c.type != netlist.cells[inst]:
            errs.append(f"{inst} is a {netlist.cells[inst]} and {nm} a {c.type}")
        elif nm in owner:
            errs.append(f"{owner[nm]} and {inst} are both on {nm}")
        else:
            owner[nm] = inst
    return errs


def write_placement(path: str, fabric: Fabric, netlist: Netlist, pl: dict[str, str],
                    stand_ins: dict[str, str] | None = None) -> None:
    """The placement as JSON, with the fabric it was made for so that later steps rebuild the same one, and the
    cells that are on stand-ins (see ``fit``) so that they read the design the same way."""
    t = fabric.tile
    doc = {"design": netlist.name,
           "fabric": {"tile": t.name, "cols": fabric.cols, "rows": fabric.rows,
                      "margin_sites": fabric.origin_x // t.site_w, "margin_rows": fabric.origin_y // t.site_h},
           "cells": {inst: pl[inst] for inst in sorted(pl)}}
    if stand_ins:
        doc["stand_ins"] = {inst: stand_ins[inst] for inst in sorted(stand_ins)}
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")


def read_placement(path: str, tile: Tile, netlist: Netlist) -> tuple[Fabric, Netlist, dict[str, str]]:
    """The fabric a placement file was made for, the design as it was placed (with the stand-ins the file
    records, see ``fit``) and the placement, checked against the tile and the design."""
    with open(path) as f:
        try:
            doc = json.load(f)
            fab, pl = doc["fabric"], doc["cells"]
            size = [fab[k] for k in ("cols", "rows", "margin_sites", "margin_rows")]
            made_for = fab["tile"]
            stand_ins = dict(doc.get("stand_ins", {}))
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
            raise PlacementError(f"{path}: not a placement written by sasic place ({e!r})") from None
    if made_for != tile.name:
        raise PlacementError(f"{path}: made for the tile {made_for}, not {tile.name}")
    fabric = build_fabric(tile, size[0], size[1], margin_sites=size[2], margin_rows=size[3])
    try:
        netlist = with_stand_ins(tile, netlist, stand_ins)
    except StandInError as e:
        raise PlacementError(f"{path}: {e}") from None
    errs = check_placement(fabric, netlist, pl)
    if errs:
        more = f", and {len(errs) - 3} more" if len(errs) > 3 else ""
        raise PlacementError(f"{path}: not a placement of {netlist.name} on {fabric.name}: "
                             + "; ".join(errs[:3]) + more)
    return fabric, netlist, pl
