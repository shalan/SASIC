"""The clock tree: from the clock pin, through buffers on the fabric's clock cells, to everything the clock drives.

The clock cells are part of the fabric, so building a tree is choosing which of them to use and what each
drives. Every sink is reached through the same number of buffers, and no buffer (nor the pin) drives more than
``fanout`` loads.

Delay is modelled by length: a sink's latency is the wire from the pin to it, measured as the Manhattan distance
between the centres of the cells on the way, plus ``bufdelay`` for each buffer. Skew is the difference between
the longest and the shortest latency. Timing analysis of the placed DEF gives the real figures; the model is what
the tree is balanced by.

Two topologies are tried, one cut top down (means and medians) and one clustered from the sinks up. The buffers
of each are put on clock cells level by level, by a minimum-cost assignment; then single buffers are moved to
nearby free clock cells while that lowers the skew; then, if a limit on skew or latency is missed, sinks at the
extremes are moved between buffers.

Of the two trees the one kept is the one that meets the limits best, then the one whose buffers are loaded most
evenly, then the one with less wire. Even loading comes before wire because a buffer's delay grows with what it
drives, which the length model does not see: with a propagated clock in OpenROAD, the evenly loaded tree of the
6502 and of the Z80 had 59 to 359 ps of skew where the other had 125 to 543 ps.

Adapted from py-fabplace by Yomna Hisham (https://github.com/yomnahisham/py-fabplace); see NOTICE. The choice
between the two trees by how evenly they are loaded is new here.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass

from .fabric import Fabric
from .fixedclock import PIN
from .hungarian import assign
from .netlist import Netlist
from .pins import Pin
from .place import centre

# how many of the nearest free clock cells each buffer may choose from during assignment
CANDIDATES = 12
# loads one buffer, or the clock pin, drives at most, unless told otherwise
FANOUT = 16


class ClockError(ValueError):
    """A clock tree that cannot be built, or a tree that is not one of this design on this fabric."""


@dataclass(frozen=True)
class ClockSpec:
    root: str  # the clock pin
    fanout: int = FANOUT
    bufdelay: int = 0  # what a buffer adds to the latency, as a length of wire in database units
    max_skew: int | None = None  # limits in database units of wire, None for no limit
    max_latency: int | None = None


@dataclass
class Tree:
    # (id, kind, ref) with kind root, buf or sink; ref is the fabric clock cell for a buffer, the instance for a sink
    nodes: list
    # (parent id, child id)
    edges: list


@dataclass(frozen=True)
class _Spot:
    x: int
    y: int
    role: str


@dataclass(frozen=True)
class Layout:
    """Where things are, for the tree builder: the centre and role of every fabric cell, and the pins."""
    cells: dict[str, _Spot]
    pins: dict[str, Pin]
    fabric: Fabric | None = None

    @property
    def fixed(self) -> bool:
        """whether the fabric has a clock tree of its own (fixedclock.py)"""
        return self.fabric is not None and self.fabric.clock_plan is not None


def layout(fabric: Fabric, pins: list[Pin]) -> Layout:
    return Layout({name: _Spot(*centre(fabric, c), c.role) for name, c in fabric.cells.items()},
                  {p.name: p for p in pins}, fabric)


def clock_spec(pins: list[Pin], **limits) -> ClockSpec:
    """The spec for the fabric's clock pin; ClockError unless the fabric has exactly one."""
    clocks = [p.name for p in pins if p.use == "CLOCK"]
    if len(clocks) != 1:
        raise ClockError(f"the fabric has {len(clocks)} clock pins, a clock tree needs exactly one")
    spec = ClockSpec(clocks[0], **limits)
    if spec.fanout < 2:
        raise ClockError(f"the fanout has to be at least 2, not {spec.fanout}")
    return spec


def clock_sinks(netlist: Netlist, spec: ClockSpec) -> list[str]:
    """The cells on the net of the clock pin, sorted; none when the design does not use the clock."""
    for terms in netlist.nets.values():
        if (None, spec.root) in terms:
            return sorted({inst for inst, _ in terms if inst is not None})
    return []


def fixed_tree(fabric: Fabric, netlist: Netlist, pl: dict[str, str], spec: ClockSpec) -> Tree:
    """The fabric's own clock tree with this design on it: every buffer and gate of the tree, whether the
    design's clock runs through it or not, and each cell on the clock under the leaf buffer of its tile.

    A design with nothing on the clock gets a tree of the pin alone, as from build_clock. ClockError when the
    fabric's flip-flops are wired to its tree and the design clocks one another way (wired_problems)."""
    plan = fabric.clock_plan
    errs = wired_problems(fabric, netlist, pl, spec.root)
    if errs:
        more = f"; and {len(errs) - 3} more" if len(errs) > 3 else ""
        raise ClockError(f"{netlist.name} cannot go on {fabric.name}: " + "; ".join(errs[:3]) + more)
    sinks = clock_sinks(netlist, spec)
    if not sinks:
        return Tree([("r", "root", None)], [])
    ids = {PIN: "r"}
    nodes = [("r", "root", None)]
    for k, c in enumerate(c for c in plan.drives if c != PIN):
        ids[c] = f"b{k}"
        nodes.append((ids[c], "buf", c))
    edges = [(ids[d], ids[x]) for d, loads in plan.drives.items() for x in loads]
    for k, s in enumerate(sinks):
        at = fabric.cells[pl[s]]
        nodes.append((f"s{k}", "sink", s))
        edges.append((ids[plan.leaf[at.tx, at.ty]], f"s{k}"))
    return Tree(nodes, edges)


def wired_problems(fabric: Fabric, netlist: Netlist, pl: dict[str, str], pin: str) -> list[str]:
    """What a design asks of the clock that a fabric cannot give once the clock inputs of its flip-flops are
    wired to its own tree (clock_tree.loads), one line each: a flip-flop clocked by anything but the clock pin,
    and the clock on an input that is not a flip-flop's clock input. None on any other fabric."""
    plan = fabric.clock_plan
    if plan is None or not plan.loads:
        return []
    wired = plan.wired
    errs = []
    for net, terms in netlist.nets.items():
        on_clock = (None, pin) in terms
        for inst, p in terms:
            slot = pl.get(inst) if inst is not None else None
            if slot is None or on_clock == ((slot, p) in wired):
                continue
            if on_clock:
                if p in fabric.tile.celltypes[fabric.cells[slot].type].inputs:
                    errs.append(f"{inst} has its input {p} on the clock {pin}, and the fabric's clock tree ends at "
                                "the clock inputs of its flip-flops")
            else:
                errs.append(f"{inst} has its clock input {p} on the net {net}, and on this fabric it is wired to "
                            f"the clock tree: every flip-flop is clocked by {pin}")
    return errs


def is_fabric_tree(fabric: Fabric, tree: Tree) -> bool:
    """Whether a tree is the fabric's own and not one built for the design: it goes through a gate. (A tree of
    the pin alone, of a design with nothing on the clock, is the same either way.)"""
    gates = fabric.clock_plan.gates if fabric.clock_plan else {}
    return any(kind == "buf" and ref in gates for _, kind, ref in tree.nodes)


def running(tree: Tree) -> set[str]:
    """The buffers and gates of a tree, by fabric cell, that have a cell on the clock somewhere under them."""
    kind = {i: (k, r) for i, k, r in tree.nodes}
    parent = {c: p for p, c in tree.edges}
    out = set()
    for i, (k, _) in kind.items():
        at = parent.get(i) if k == "sink" else None
        while at is not None and kind[at][0] == "buf" and kind[at][1] not in out:
            out.add(kind[at][1])
            at = parent.get(at)
    return out


def enables(fabric: Fabric, tree: Tree) -> dict[tuple[str, str], str]:
    """The level each gate of the fabric's clock tree is to be held at, as (gate, enable pin) -> hi or lo: hi
    where a cell on the clock is under the gate, and lo everywhere under a tree built for the design, which
    uses no gate. Empty for a fabric without a clock tree of its own."""
    plan = fabric.clock_plan
    if plan is None:
        return {}
    on = running(tree)
    return {(g, pins.enable): "hi" if g in on else "lo" for g, pins in plan.gates.items()}


def fixed_use(fabric: Fabric, tree: Tree) -> dict[str, int]:
    """How much of the fabric's own clock tree a design's clock runs through: its buffers and gates, the tiles
    (leaf gates) and the blocks (the other gates) in all, and of each how many the clock runs in. And of the
    inputs wired to the tree (clock_tree.loads): how many there are, how many are in tiles the clock runs in,
    and how many of those are the design's."""
    plan = fabric.clock_plan
    on = running(tree)
    leaf = {g for g in plan.gates if fabric.cells[g].slot == fabric.tile.clock_tree.leaf_gate.cell}
    return {"buffers": len(plan.buffers), "gates": len(plan.gates), "levels": plan.levels,
            "tiles": len(leaf), "tiles_on": len(leaf & on),
            "blocks": len(plan.gates) - len(leaf), "blocks_on": len((set(plan.gates) - leaf) & on),
            "buffers_on": len(set(plan.buffers) & on),
            "wired": sum(len(x) for x in plan.loads.values()),
            "wired_on": sum(len(x) for buf, x in plan.loads.items() if buf in on),
            "wired_used": sum(1 for _, kind, _ in tree.nodes if kind == "sink") if plan.loads else 0}


def fixed_nets(fabric: Fabric, pin: str, name: str | None = None,
               taken: Iterable[str] = ()) -> dict[str, list[tuple[str | None, str]]]:
    """The nets of the fabric's own clock tree that every design has the same: the one on the clock pin, and the
    one from each trunk buffer and each gate to what it drives. A leaf buffer's net is one of them when the
    flip-flops are wired to the tree (clock_tree.loads); otherwise it is the design's, and goes to the
    design's cells on the clock. They are what split_net makes of a design's clock net, here with no
    design: ``<name>`` and ``<name>_<fabric cell>``, ``name`` being the pin's unless given, and the buffers'
    nets kept clear of the names in ``taken``."""
    plan = fabric.clock_plan
    by_type = buffer_pins(fabric)

    def pins_of(cell):
        return (plan.gates[cell].clock, plan.gates[cell].out) if cell in plan.gates else by_type[fabric.cells[cell].type]

    stem = pin if name is None else name
    taken = set(taken) | {stem}
    out = {}
    for d, loads in plan.drives.items():
        if not loads and d not in plan.loads:
            continue
        net, n = (stem if d == PIN else f"{stem}_{d}"), 0
        while d != PIN and net in taken:
            n += 1
            net = f"{stem}_{d}_{n}"
        taken.add(net)
        out[net] = ([(None, pin) if d == PIN else (d, pins_of(d)[1])] + [(x, pins_of(x)[0]) for x in loads]
                    + plan.loads.get(d, []))
    return out


def buffer_pins(fabric: Fabric) -> dict[str, tuple[str, str]]:
    """Clock cell type -> its (input pin, output pin), from the tile description."""
    out = {}
    for ct in fabric.tile.celltypes.values():
        if ct.role != "clock":
            continue
        ins = [p for p, d in ct.pins.items() if d == "input"]
        outs = [p for p, d in ct.pins.items() if d == "output"]
        if len(ins) != 1 or len(outs) != 1:
            raise ClockError(f"{fabric.tile.path}: the clock cell {ct.name} needs one input and one output pin "
                             "in its cell_definitions entry, as pins: { A: input, X: output }")
        out[ct.name] = (ins[0], outs[0])
    return out


def _levels(n_sinks, fanout):
    """fewest buffer levels L, at least one, with fanout^(L+1) sinks reachable"""
    L = 1
    while fanout ** (L + 1) < n_sinks:
        L += 1
    return L


def _split(points, k):
    """means and medians, cut along the wider axis in proportion until there are at most k groups"""
    if k <= 1 or len(points) <= 1:
        return [points]
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    axis = 0 if max(xs) - min(xs) >= max(ys) - min(ys) else 1
    pts = sorted(points, key=lambda p: (p[axis], p[1 - axis], p[2]))
    k1 = k // 2
    cut = min(max(round(len(pts) * k1 / k), 1), len(pts) - 1)
    return _split(pts[:cut], k1) + _split(pts[cut:], k - k1)


def _groups(points, cap, fanout):
    """as few groups as possible, at most fanout, each holding no more than cap sinks"""
    k = -(-len(points) // cap)
    while True:
        gs = _split(points, k)
        if max(len(g) for g in gs) <= cap or k >= fanout:
            return gs
        k += 1


def _lower_median(vals):
    s = sorted(vals)
    return s[(len(s) - 1) // 2]


def _dist(a, b):
    return abs(a[0] - b[0]) + abs(a[1] - b[1])


def _balanced(points, F, L):
    """means and medians topology, each buffer is (level, kids) with level 1 under the root and a kid ("b", index) or ("s", sink)"""
    bufs = []

    def make(group, level):
        b = len(bufs)
        bufs.append(None)
        if level == L:
            if len(group) > F:
                raise ClockError(f"a leaf group of {len(group)} sinks exceeds the fanout {F}")
            kids = [("s", p[2]) for p in group]
        else:
            # a child buffer at level + 1 can reach fanout^(L - level) sinks
            kids = [("b", make(g, level + 1)) for g in _groups(group, F ** (L - level), F)]
        bufs[b] = (level, kids)
        return b

    top = [make(g, 1) for g in _groups(points, F ** L, F)]
    return bufs, top


def _bottom_up(points, F):
    """greedy clustering from the sinks up in the spirit of Edahiro, every pass groups all nodes so every sink sees the same depth"""
    # a node is (x, y, kid) with kid ("s", sink) at the bottom and ("b", (pass, group)) above
    nodes = [(x, y, ("s", s)) for x, y, s in points]
    passes = []
    while True:
        groups, left = [], sorted(nodes, key=lambda p: (p[0] + p[1], p[0], p[2]))
        while left:
            seed = left[0]
            # sorts everything left for each group, quadratic in the sinks: fine for a few thousand
            g = sorted(left, key=lambda p: (_dist(p, seed), p[0], p[1], p[2]))[:F]
            taken = {id(p) for p in g}
            left = [p for p in left if id(p) not in taken]
            groups.append(g)
        passes.append(groups)
        nodes = [(_lower_median([p[0] for p in g]), _lower_median([p[1] for p in g]), ("b", (len(passes) - 1, k)))
                 for k, g in enumerate(groups)]
        if len(nodes) <= F:
            break
    L = len(passes)
    index, bufs = {}, []
    # numbered from the top so level 1 sits under the root as _embed expects
    for depth in range(L - 1, -1, -1):
        for k, g in enumerate(passes[depth]):
            index[depth, k] = len(bufs)
            bufs.append((L - depth, [p[2] for p in g]))
    bufs = [(lvl, [kid if kid[0] == "s" else ("b", index[kid[1]]) for kid in kids]) for lvl, kids in bufs]
    return bufs, [index[L - 1, k] for k in range(len(passes[-1]))], L


def _clock_cells(lay):
    """the cells a tree built for a design may put a buffer on: the clock cells, less the gates of the
    fabric's own tree, which are no buffers"""
    gates = lay.fabric.clock_plan.gates if lay.fixed else {}
    return sorted(nm for nm, c in lay.cells.items() if c.role == "clock" and nm not in gates)


def _embed(lay, sinks, points, bufs, top, root_pos, L, cells=None):
    """puts the buffers of a topology on clock cells level by level from the bottom with Hungarian assignment

    cells, when given, are the fabric cells the buffers may go on instead of the clock cells (repair.py)"""
    clock_cells = _clock_cells(lay) if cells is None else sorted(cells)
    if len(bufs) > len(clock_cells):
        raise ClockError(f"the tree needs {len(bufs)} buffers and the fabric has {len(clock_cells)} clock cells")

    sink_pos = {p[2]: (p[0], p[1]) for p in points}
    cell_pos = {nm: (lay.cells[nm].x, lay.cells[nm].y) for nm in clock_cells}
    buf_cell = [None] * len(bufs)
    used = set()

    def child_points(b):
        return [sink_pos[r] if k == "s" else cell_pos[buf_cell[r]] for k, r in bufs[b][1]]

    # bottom up, so a buffer's children are always placed before it
    for level in range(L, 0, -1):
        ids = [b for b in range(len(bufs)) if bufs[b][0] == level]
        pts = {b: child_points(b) + ([root_pos] if level == 1 else []) for b in ids}
        free = [nm for nm in clock_cells if nm not in used]
        cols = set()
        for b in ids:
            med = (_lower_median([p[0] for p in pts[b]]), _lower_median([p[1] for p in pts[b]]))
            cols.update(sorted(free, key=lambda nm: (_dist(cell_pos[nm], med), nm))[:CANDIDATES])
        cols = sorted(cols) if len(cols) >= len(ids) else free
        cost = [[sum(_dist(cell_pos[nm], p) for p in pts[b]) for nm in cols] for b in ids]
        for b, j in zip(ids, assign(cost)):
            buf_cell[b] = cols[j]
            used.add(cols[j])

    nodes = [("r", "root", None)] + [(f"b{b}", "buf", buf_cell[b]) for b in range(len(bufs))]
    sid = {s: f"s{i}" for i, s in enumerate(sinks)}
    nodes += [(sid[s], "sink", s) for s in sinks]
    edges = [("r", f"b{b}") for b in top]
    for b, (_, kids) in enumerate(bufs):
        edges += [(f"b{b}", f"b{r}" if k == "b" else sid[r]) for k, r in kids]
    return Tree(nodes, edges)


def build_clock(lay: Layout, netlist: Netlist, pl: dict[str, str], spec: ClockSpec, refine: bool = True,
                own: bool | None = None) -> Tree:
    """The clock tree of a placed design: both topologies built, embedded and repaired, and the one kept that
    meets the limits best, then is loaded most evenly, then has less wire.

    On a fabric with a clock tree of its own there is nothing to build, and the tree is the fabric's
    (fixed_tree). ``own`` chooses: True for the fabric's tree, False for one built for the design on the
    fabric's clock buffers, which leaves the fabric's gates unused; None for the fabric's when it has one.

    A design with nothing on the clock gets a tree of the pin alone. ClockError when the fabric has too few clock
    cells for the tree, or has no tree of its own and is asked for it."""
    if own and not lay.fixed:
        raise ClockError(f"{lay.fabric.tile.path if lay.fabric else 'the tile'} describes no clock tree of its "
                         "own (clock_tree): a tree is built for the design")
    if lay.fixed and own is False and lay.fabric.clock_plan.loads:
        raise ClockError(f"{lay.fabric.tile.path} wires the clock inputs of its flip-flops to its own clock tree "
                         "(clock_tree.loads): no other tree can be built for a design")
    if lay.fixed and own is not False:
        return fixed_tree(lay.fabric, netlist, pl, spec)
    root_pos = (lay.pins[spec.root].x, lay.pins[spec.root].y)
    sinks = clock_sinks(netlist, spec)
    if not sinks:
        return Tree([("r", "root", None)], [])
    L = _levels(len(sinks), spec.fanout)
    points = [(lay.cells[pl[s]].x, lay.cells[pl[s]].y, s) for s in sinks]
    tree = _embed(lay, sinks, points, *_balanced(points, spec.fanout, L), root_pos, L)
    if not refine:
        return tree
    best = repair(lay, pl, spec, tree)
    bufs, top, L2 = _bottom_up(points, spec.fanout)
    # bottom up can need more buffers than the fabric has, then the top down tree stands alone
    if len(bufs) <= len(_clock_cells(lay)):
        other = repair(lay, pl, spec, _embed(lay, sinks, points, bufs, top, root_pos, L2))
        best = min((best, other), key=lambda t: (_over_caps(spec, metrics(lay, pl, spec, t)), imbalance(t),
                                                  metrics(lay, pl, spec, t)["wire"]))
    return best


def _score(lay, pl, spec, tree):
    m = metrics(lay, pl, spec, tree)
    return _over_caps(spec, m), m["wire"]


def imbalance(tree: Tree) -> int:
    """How unevenly the drivers of a tree are loaded: for each level, the most loads on a driver less the fewest,
    summed over the levels."""
    kids, parent = {}, {}
    for p, c in tree.edges:
        kids[p] = kids.get(p, 0) + 1
        parent[c] = p
    by_level: dict[int, list[int]] = {}
    for i, n in kids.items():
        level = 0
        while i in parent:
            i, level = parent[i], level + 1
        by_level.setdefault(level, []).append(n)
    return sum(max(v) - min(v) for v in by_level.values())


def repair(lay, pl, spec, tree, rounds=40):
    """refine_tree, then while a limit is missed regroup the extreme sinks and refine again, keeping the best tree seen"""
    best = cur = refine_tree(lay, pl, spec, tree)
    score = _score(lay, pl, spec, best)
    for _ in range(rounds):
        if _score(lay, pl, spec, cur)[0] == 0:
            break
        moved = regroup(lay, pl, spec, cur)
        if moved is None:
            break
        # a round can only thin out the sinks tied at the extremes, so it is kept going even when the score stalls
        cur = refine_tree(lay, pl, spec, moved)
        new = _score(lay, pl, spec, cur)
        if new < score:
            best, score = cur, new
    return best


def regroup(lay, pl, spec, tree, near=8):
    """moves or swaps nodes between parents of one depth for the earliest and latest sinks, None if nothing helps"""
    kind = {i: k for i, k, _ in tree.nodes}
    pos = _positions(lay, pl, spec, tree)
    parent = {c: p for p, c in tree.edges}
    kids = {i: [] for i in kind}
    for p, c in tree.edges:
        kids[p].append(c)
    level, stack = {}, [("r", 0)]
    while stack:
        n, d = stack.pop()
        level[n] = d
        stack.extend((c, d + 1) for c in kids[n])
    by_level = {}
    for n in kind:
        by_level.setdefault(level[n], []).append(n)

    def score(par):
        t, wire, stack = [], 0, [("r", 0)]
        ch = {i: [] for i in kind}
        for c, p in par.items():
            ch[p].append(c)
        while stack:
            n, at = stack.pop()
            at += spec.bufdelay if kind[n] == "buf" else 0
            if kind[n] == "sink":
                t.append((at, n))
            for c in ch[n]:
                e = _dist(pos[n], pos[c])
                wire += e
                stack.append((c, at + e))
        lo, hi = min(t)[0], max(t)[0]
        m = {"wire": wire, "skew": hi - lo, "latency": hi}
        # sinks tied at either extreme all have to move before skew drops, so fewer ties counts as progress
        ties = sum(1 for at, _ in t if at in (lo, hi))
        return (_over_caps(spec, m), ties, wire), min(t)[1], max(t)[1]

    best, early, late = score(parent)
    best_par = None
    critical = []
    for s in (early, late):
        while s != "r":
            critical.append(s)
            s = parent[s]
    # every candidate is scored by a full pass over the tree
    for u in critical:
        pu = parent[u]
        if pu == "r":
            continue
        others = sorted((q for q in by_level[level[pu]] if q != pu), key=lambda q: (_dist(pos[q], pos[u]), q))
        for q in others[:near]:
            tries = [(c,) for c in kids[q]]
            if len(kids[q]) < spec.fanout and len(kids[pu]) > 1:
                tries.append(())
            for swap in tries:
                par = dict(parent)
                par[u] = q
                if swap:
                    par[swap[0]] = pu
                sc = score(par)[0]
                if sc < best:
                    best, best_par = sc, par
    if best_par is None:
        return None
    return Tree(tree.nodes, [(p, c) for c, p in best_par.items()])


def _over_caps(spec, m):
    """how far skew and latency are past their limits, zero when both fit"""
    over = max(0, m["skew"] - spec.max_skew) if spec.max_skew is not None else 0
    return over + (max(0, m["latency"] - spec.max_latency) if spec.max_latency is not None else 0)


def refine_tree(lay, pl, spec, tree, wire_slack=0.10, near=24):
    """moves single buffers to nearby free clock cells, first for skew within a wire budget, then for the limits at any wire"""
    nodes = list(tree.nodes)
    kind = {i: k for i, k, _ in nodes}
    kids, parent = {i: [] for i in kind}, {}
    for p, c in tree.edges:
        kids[p].append(c)
        parent[c] = p
    clock_cells = _clock_cells(lay)
    cell_pos = {nm: (lay.cells[nm].x, lay.cells[nm].y) for nm in clock_cells}
    pos = _positions(lay, pl, spec, tree)
    used = {r for _, k, r in nodes if k == "buf"}

    # sinks in depth first order so every subtree is one slice [lo, hi)
    order, lo, hi = [], {}, {}
    stack = [("r", False)]
    while stack:
        n, done = stack.pop()
        if done:
            hi[n] = len(order)
            continue
        lo[n] = len(order)
        if kind[n] == "sink":
            order.append(n)
        stack.append((n, True))
        stack.extend((c, False) for c in reversed(kids[n]))

    def delays():
        """arrival time of every sink in depth first order, and the total wire"""
        t, wire, stack = {}, 0, [("r", 0)]
        while stack:
            n, at = stack.pop()
            at += spec.bufdelay if kind[n] == "buf" else 0
            t[n] = at
            for c in kids[n]:
                e = _dist(pos[n], pos[c])
                wire += e
                stack.append((c, at + e))
        return [t[s] for s in order], wire

    def summary(t, wire):
        return {"wire": wire, "skew": max(t) - min(t) if t else 0, "latency": max(t) if t else 0}

    t0, w0 = delays()
    wire_cap = (1 + wire_slack) * w0
    # phase one ranks by skew inside the wire budget over the nearest cells, phase two by how far past the limits over every free cell
    phases = [(lambda m: (m["skew"], m["wire"]) if m["wire"] <= wire_cap else None, near),
              (lambda m: (_over_caps(spec, m), m["wire"]), len(clock_cells))]
    for phase, (key, reach) in enumerate(phases):
        if phase == 1 and _over_caps(spec, summary(*delays())) == 0:
            break
        improved = True
        while improved:
            improved = False
            for n, (i, k, ref) in enumerate(nodes):
                if k != "buf":
                    continue
                t, wire = delays()
                # sinks outside this buffer keep their times, each child's sinks all shift by the same amount
                a, b = lo[i], hi[i]
                outside = t[:a] + t[b:]
                out_min, out_max = (min(outside), max(outside)) if outside else (None, None)
                p = pos[parent[i]]
                e_p = _dist(p, pos[i])
                groups = [(min(t[lo[c]:hi[c]]), max(t[lo[c]:hi[c]]), pos[c], _dist(pos[i], pos[c]))
                          for c in kids[i] if hi[c] > lo[c]]
                e_kids = sum(_dist(pos[i], pos[c]) for c in kids[i])

                def at(q):
                    d_p = _dist(p, q) - e_p
                    lows = [] if out_min is None else [out_min]
                    highs = [] if out_max is None else [out_max]
                    for g_min, g_max, cp, e in groups:
                        shift = d_p + _dist(q, cp) - e
                        lows.append(g_min + shift)
                        highs.append(g_max + shift)
                    new_wire = wire + d_p + sum(_dist(q, pos[c]) for c in kids[i]) - e_kids
                    top = max(highs) if highs else 0
                    return {"wire": new_wire, "skew": top - min(lows) if lows else 0, "latency": top}

                best, best_cell = key(summary(t, wire)), ref
                here = cell_pos[ref]
                free = sorted((nm for nm in clock_cells if nm not in used), key=lambda nm: (_dist(cell_pos[nm], here), nm))
                for nm in free[:reach]:
                    kk = key(at(cell_pos[nm]))
                    if kk is not None and (best is None or kk < best):
                        best, best_cell = kk, nm
                if best_cell != ref:
                    nodes[n] = (i, "buf", best_cell)
                    pos[i] = cell_pos[best_cell]
                    used.discard(ref)
                    used.add(best_cell)
                    improved = True
    return Tree(nodes, tree.edges)


def _positions(lay, pl, spec, tree):
    pos = {}
    for i, kind, ref in tree.nodes:
        if kind == "root":
            pos[i] = (lay.pins[spec.root].x, lay.pins[spec.root].y)
        elif kind == "buf":
            pos[i] = (lay.cells[ref].x, lay.cells[ref].y)
        else:
            pos[i] = (lay.cells[pl[ref]].x, lay.cells[pl[ref]].y)
    return pos


def metrics(lay: Layout, pl: dict[str, str], spec: ClockSpec, tree: Tree) -> dict[str, int]:
    """wire, skew and latency of a tree under the length model, its buffer levels (depth) and buffers."""
    pos = _positions(lay, pl, spec, tree)
    kind = {i: k for i, k, _ in tree.nodes}
    kids = {i: [] for i in kind}
    for p, c in tree.edges:
        kids[p].append(c)
    wire, delay, depth = 0, [], set()
    stack = [("r", 0, 0)]
    while stack:
        n, t, b = stack.pop()
        if kind[n] == "buf":
            t, b = t + spec.bufdelay, b + 1
        if kind[n] == "sink":
            delay.append(t)
            depth.add(b)
        for c in kids[n]:
            e = _dist(pos[n], pos[c])
            wire += e
            stack.append((c, t + e, b))
    return {"wire": wire, "skew": max(delay) - min(delay) if delay else 0,
            "latency": max(delay) if delay else 0, "depth": max(depth) if depth else 0,
            "buffers": sum(1 for k in kind.values() if k == "buf")}


def missed(spec: ClockSpec, m: dict[str, int]) -> list[str]:
    """The limits of the spec a tree with these metrics misses, one line each."""
    out = []
    if spec.max_skew is not None and m["skew"] > spec.max_skew:
        out.append(f"skew {m['skew']} is over the limit {spec.max_skew}")
    if spec.max_latency is not None and m["latency"] > spec.max_latency:
        out.append(f"latency {m['latency']} is over the limit {spec.max_latency}")
    return out


def check_tree(lay: Layout, netlist: Netlist, pl: dict[str, str], spec: ClockSpec, tree: Tree) -> list[str]:
    """What is wrong with a tree, one line each: it has to be a tree from the pin, with every buffer on a clock
    cell of its own, no driver over the fanout, the same number of buffers before every sink, and for sinks
    exactly the cells on the clock net. Limits on skew and latency are not checked here, see ``missed``.

    A tree that goes through a gate of the fabric's own tree has to be that tree, with each sink under the leaf
    buffer of its tile: its fanout is the fabric's, and a buffer of it may drive nothing."""
    errs = []
    ids = [i for i, _, _ in tree.nodes]
    if len(set(ids)) != len(ids):
        return ["a node id is repeated"]
    kind = {i: k for i, k, _ in tree.nodes}
    ref = {i: r for i, _, r in tree.nodes}
    fixed = lay.fixed and is_fabric_tree(lay.fabric, tree)
    roots = [i for i in ids if kind[i] == "root"]
    if roots != ["r"]:
        return [f"expected one root named r, got {roots}"]
    kids, parent = {i: [] for i in ids}, {}
    for p, c in tree.edges:
        if p not in kind or c not in kind:
            return [f"edge {p} -> {c} names an unknown node"]
        if c in parent:
            return [f"{ref[c]} has two drivers"]
        parent[c] = p
        kids[p].append(c)
    if "r" in parent:
        return ["the root has a driver"]
    seen, stack = set(), ["r"]
    while stack:
        n = stack.pop()
        if n in seen:
            return ["cycle"]
        seen.add(n)
        stack.extend(kids[n])
    if seen != set(ids):
        return ["not everything is reached from the clock pin"]
    cells = set()
    for i in ids:
        name = spec.root if kind[i] == "root" else ref[i]
        if kind[i] == "buf":
            c = lay.cells.get(ref[i])
            if c is None or c.role != "clock":
                errs.append(f"{name} is not a clock cell of the fabric")
            if ref[i] in cells:
                errs.append(f"two buffers on {name}")
            cells.add(ref[i])
            if not kids[i] and not fixed:
                errs.append(f"{name} drives nothing")
        elif kind[i] == "sink" and kids[i]:
            errs.append(f"{name} is a sink and drives something")
        if kind[i] in ("root", "buf") and len(kids[i]) > spec.fanout and not fixed:
            errs.append(f"{name} drives {len(kids[i])}, over the fanout {spec.fanout}")
    sinks = [ref[i] for i in ids if kind[i] == "sink"]
    if sorted(sinks) != clock_sinks(netlist, spec):
        errs.append(f"the sinks are not exactly the cells on the net of {spec.root}")
    if errs:
        return errs
    depths = set()
    stack = [("r", 0)]
    while stack:
        n, b = stack.pop()
        b += kind[n] == "buf"
        if kind[n] == "sink":
            depths.add(b)
        stack.extend((c, b) for c in kids[n])
    if len(depths) > 1:
        errs.append(f"sinks are reached through different numbers of buffers: {sorted(depths)}")
    if fixed and not errs:
        want = drives(fixed_tree(lay.fabric, netlist, pl, spec), spec)
        have = drives(tree, spec)
        if {d: sorted(x) for d, x in have.items()} != {d: sorted(x) for d, x in want.items()}:
            errs.append(f"it is not the clock tree of {lay.fabric.name} with every cell on the clock under the "
                        "leaf buffer of its tile")
    return errs


def drives(tree: Tree, spec: ClockSpec) -> dict[str, list[str]]:
    """The tree as driver -> what it drives: the clock pin and every buffer (by its fabric cell) are drivers,
    and a load is a buffer or a sink (by its instance name)."""
    name = {i: spec.root if k == "root" else r for i, k, r in tree.nodes}
    out = {name[i]: [] for i, k, _ in tree.nodes if k != "sink"}
    for p, c in tree.edges:
        out[name[p]].append(name[c])
    return out


def split_net(fabric: Fabric, netlist: Netlist, spec: ClockSpec, tree: Tree,
              nets: dict[str, list[tuple[str | None, str]]] | None = None,
              pl: dict[str, str] | None = None) -> dict[str, list[tuple[str | None, str]]]:
    """The design's nets with the clock net cut at every buffer of the tree.

    nets, when given, are the design's nets as something else already changed them (repair.py), with the clock
    net as the design has it. The placement is needed on a fabric whose flip-flops are wired to its own tree
    (clock_tree.loads): there every leaf buffer has its net, to the clock input of each flip-flop of its tile,
    under the design's name where the design uses the flip-flop and the fabric cell's where it does not.

    The pin's own part keeps the net's name and drives the first buffers; every buffer gets a net of its own,
    named after the clock net and the buffer's fabric cell, from its output to what it drives. A buffer appears
    in the terms under its fabric cell's name. A gate of the fabric's own tree is cut at like a buffer, from
    its clock input to its output; a buffer that drives nothing has no net."""
    clock = next((name for name, terms in netlist.nets.items() if (None, spec.root) in terms), None)
    nets = netlist.nets if nets is None else nets
    kids: dict[str, list[str]] = {}
    for p, c in tree.edges:
        kids.setdefault(p, []).append(c)
    if clock is None or not kids:
        return dict(nets)
    by_type = buffer_pins(fabric)
    gates = fabric.clock_plan.gates if fabric.clock_plan else {}
    wired = fabric.clock_plan.loads if gates and is_fabric_tree(fabric, tree) else {}
    if wired and pl is None:
        raise ValueError("split_net needs the placement on a fabric whose flip-flops are wired to its clock tree")
    name_of = {slot: inst for inst, slot in pl.items()} if wired else {}

    def pins_of(cell):
        return (gates[cell].clock, gates[cell].out) if cell in gates else by_type[fabric.cells[cell].type]

    kind = {i: (k, r) for i, k, r in tree.nodes}
    on_clock: dict[str, list[str]] = {}
    for inst, pin in netlist.nets[clock]:
        if inst is not None:
            on_clock.setdefault(inst, []).append(pin)

    def loads(i):
        if kind[i][1] in wired:
            return [(name_of.get(c, c), pin) for c, pin in wired[kind[i][1]]]
        out = []
        for c in kids.get(i, ()):
            k, r = kind[c]
            out += [(r, pins_of(r)[0])] if k == "buf" else [(r, pin) for pin in on_clock[r]]
        return out

    taken = set(nets) | set(netlist.ports)
    cut = {}
    for i, (k, r) in kind.items():
        if k == "root":
            cut[clock] = [t for t in netlist.nets[clock] if t[0] is None] + loads(i)
        elif k == "buf" and (kids.get(i) or r in wired):
            name, n = f"{clock}_{r}", 0
            while name in taken:
                n += 1
                name = f"{clock}_{r}_{n}"
            taken.add(name)
            cut[name] = [(r, pins_of(r)[1])] + loads(i)
    out = {}
    for name, terms in nets.items():
        if name == clock:
            out.update(cut)
        else:
            out[name] = terms
    return out


def write_tree(path: str, netlist: Netlist, spec: ClockSpec, tree: Tree) -> None:
    """The tree as JSON: for the clock pin and for every buffer, what it drives."""
    doc = {"design": netlist.name, "pin": spec.root, "fanout": spec.fanout, "drives": drives(tree, spec)}
    with open(path, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")


def read_tree(path: str, lay: Layout, netlist: Netlist, pl: dict[str, str], pins: list[Pin]) -> tuple[ClockSpec, Tree]:
    """The tree a file holds and the spec it was built to, checked against the fabric, the design and its placement."""
    with open(path) as f:
        try:
            doc = json.load(f)
            spec = clock_spec(pins, fanout=doc["fanout"])
            table = {str(d): [str(x) for x in loads] for d, loads in doc["drives"].items()}
            made_for = doc["pin"]
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as e:
            raise ClockError(f"{path}: not a clock tree written by sasic clock ({e!r})") from None
    if made_for != spec.root or spec.root not in table:
        raise ClockError(f"{path}: made for the pin {made_for}, and the fabric's clock pin is {spec.root}")
    # a driver is the pin or a buffer; anything driven that drives nothing itself is a sink
    ids = {spec.root: "r"}
    nodes = [("r", "root", None)]
    for k, d in enumerate(x for x in table if x != spec.root):
        ids[d] = f"b{k}"
        nodes.append((ids[d], "buf", d))
    edges = []
    for d, loads in table.items():
        for x in loads:
            if x not in ids:
                ids[x] = f"s{len(ids)}"
                nodes.append((ids[x], "sink", x))
            edges.append((ids[d], ids[x]))
    tree = Tree(nodes, edges)
    errs = check_tree(lay, netlist, pl, spec, tree)
    if errs:
        more = f", and {len(errs) - 3} more" if len(errs) > 3 else ""
        raise ClockError(f"{path}: not a clock tree of {netlist.name} as placed: " + "; ".join(errs[:3]) + more)
    return spec, tree
