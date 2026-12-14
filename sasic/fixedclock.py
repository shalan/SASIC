"""A clock tree that is part of the fabric: the same cells carry the clock in every design.

A tile description with a ``clock_tree`` section names the cells of a tile the tree is made of: a clock buffer
for the tree's upper levels (the trunk buffer), one that drives the tile's own cells (the leaf buffer), and two
gates, one in front of each. ``plan`` lays the tree out for a fabric of any size, from nothing but the number
of tiles, so it is the same for every design:

    clock pin -> feeder -> root -> ... -> a buffer for each small block of tiles
              -> in every tile: leaf gate -> leaf buffer -> the tile's cells on the clock

**The blocks.** The fabric is halved along both sides, level by level, until no block is more than three tiles
a side; a side of three tiles or fewer is not halved. Every level has a trunk buffer in the middle tile of each
of its blocks, driven by the buffer of the block it is a part of, and the last level's buffers drive the leaf
gates of their tiles. Every block goes through the same number of levels, so every tile is behind the same
number of buffers. On 32 x 32 tiles the blocks are 16, 8, 4 and 2 tiles a side: an H-tree.

**Long branches.** Where a level's blocks are more than ``block`` tiles a side, its buffers do not drive four
buffers a quarter of a block away each. They drive two, left and right, and each of those the buffers above
and below it. (Not on a fabric so narrow that the level's blocks are not halved both ways: there a buffer
drives two as it is.)

**The gates.** A gate lets the clock through when a tie cell of its tile holds its enable high, and holds its
branch still when the enable is low. Every tile has one in front of its leaf buffer. The first level with
blocks of ``block`` tiles a side or fewer has one in front of each of its trunk buffers, so a whole block can
be held still; on a fabric no larger than that it is the one in front of the root. Every path has two gates,
so the clock arrives the way round it left the pin. Which enables are high is the one thing a design decides
(clock.fixed_tree, clock.enables).

**The leaves.** A leaf buffer drives the cells of its tile that a design has on the clock. With ``loads`` in the
description it drives the clock input of every flip-flop of its tile instead, in every design and whether the
design uses the flip-flop or not: the tree then ends at the flip-flops, and nothing of it is a design's.

**The feeder.** The pin is at the fabric's edge and the root in its middle: trunk buffers of the root's
column, ``block`` tiles apart, repeat the clock on the way.

A buffer goes on the trunk buffer of the tile it is meant for, or of the nearest tile whose trunk buffer is
free, upper levels first.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from .tile import Gate, Tile, TileError

# the key of what the clock pin drives in Plan.drives
PIN = ""
# a block of more tiles a side than this is halved again
LAST = 3


@dataclass(frozen=True)
class Plan:
    """The fabric's clock tree, by the names of its fabric cells."""
    drives: dict[str, list[str]]  # a cell of the tree (PIN for the clock pin) -> the cells it drives
    gates: dict[str, Gate]  # each gate of the tree -> its pins
    leaf: dict[tuple[int, int], str]  # tile -> its leaf buffer
    levels: int  # trunk buffers and gates between the pin and a tile's cells, the leaf's two included
    # a leaf buffer -> the (cell, input) it drives in every design; empty when its loads are each design's
    loads: dict[str, list[tuple[str, str]]] = field(default_factory=dict)

    @property
    def wired(self) -> dict[tuple[str, str], str]:
        """every input the tree drives in every design -> its leaf buffer"""
        return {load: leaf for leaf, loads in self.loads.items() for load in loads}

    @property
    def buffers(self) -> list[str]:
        return [c for c in self.drives if c != PIN and c not in self.gates]


def cell(x: int, y: int, slot: str) -> str:
    return f"T{x}Y{y}__{slot}"


def _halves(start: int, size: int) -> list[tuple[int, int]]:
    """the two halves of a side, the larger first; a side that is short enough already stays whole"""
    if size <= LAST:
        return [(start, size)]
    first = -(-size // 2)
    return [(start, first), (start + first, size - first)]


def plan(tile: Tile, cols: int, rows: int) -> Plan | None:
    """The clock tree of a fabric of cols by rows of this tile; None when the tile describes none."""
    ct = tile.clock_tree
    if ct is None:
        return None
    side = [max(cols, rows)]  # the longest side of a block, level by level
    while side[-1] > LAST:
        side.append(-(-side[-1] // 2))
    last = len(side) - 1
    gated = min(next(k for k, s in enumerate(side) if s <= ct.block or k == last), last)
    # the levels whose branches are long, and whose blocks are all halved both ways
    long = [s > ct.block and (min(cols, rows) >> k) > LAST for k, s in enumerate(side[:last])]

    taken: set[tuple[int, int]] = set()

    def take(x: int, y: int) -> tuple[int, int]:
        """the tile nearest (x, y) whose trunk buffer is free"""
        x, y = min(max(x, 0), cols - 1), min(max(y, 0), rows - 1)
        if (x, y) in taken:
            free = [(abs(tx - x) + abs(ty - y), abs(ty - y), ty, tx) for tx in range(cols) for ty in range(rows)
                    if (tx, ty) not in taken]
            if not free:
                raise TileError(f"{tile.path}: a fabric of {cols} by {rows} tiles has too few trunk buffers "
                                "for its clock tree")
            _, _, y, x = min(free)
        taken.add((x, y))
        return x, y

    drives: dict[str, list[str]] = {PIN: []}
    gates: dict[str, Gate] = {}
    leaf: dict[tuple[int, int], str] = {}

    def drive(src: str, load: str) -> None:
        drives[src].append(load)
        drives.setdefault(load, [])

    root = take(cols // 2, rows // 2)
    src, stages = PIN, 0
    for row in range(0, root[1] - ct.block // 2, ct.block):
        feeder = cell(*take(root[0], row), ct.trunk)
        drive(src, feeder)
        src, stages = feeder, stages + 1

    todo = deque([(0, (0, 0, cols, rows), src, root)])
    while todo:
        k, (bx, by, w, h), src, at = todo.popleft()
        buf = cell(*at, ct.trunk)
        if k == gated:
            gate = cell(*at, ct.block_gate.cell)
            gates[gate] = ct.block_gate
            drive(src, gate)
            src = gate
        drive(src, buf)
        if k == last:
            for x in range(bx, bx + w):
                for y in range(by, by + h):
                    gate = cell(x, y, ct.leaf_gate.cell)
                    gates[gate] = ct.leaf_gate
                    drive(buf, gate)
                    leaf[x, y] = cell(x, y, ct.leaf)
                    drive(gate, leaf[x, y])
            continue
        for x, cw in _halves(bx, w):
            src = buf
            if long[k]:
                src = cell(*take(x + cw // 2, at[1]), ct.trunk)
                drive(buf, src)
            for y, ch in _halves(by, h):
                todo.append((k + 1, (x, y, cw, ch), src, take(x + cw // 2, y + ch // 2)))
    # feeder, a trunk buffer for each level and one more where a level's branches are long, and the two gates
    stages += last + 1 + sum(long) + 2 + 1
    loads = {buf: [(cell(x, y, c), pin) for c, pin in ct.loads] for (x, y), buf in leaf.items()} if ct.loads else {}
    return Plan(drives, gates, leaf, stages, loads)
