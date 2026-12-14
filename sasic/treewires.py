"""The wires of a fabric's own clock tree: routed once, with no design on the fabric, and then the same metal in
every design.

The nets of the tree that no design changes (clock.fixed_nets) run from the clock pin through the trunk buffers
and the gates to the input of every tile's leaf buffer and, on a fabric whose flip-flops are wired to the tree
(clock_tree.loads), on from the leaf buffer to the clock input of every flip-flop. A router draws them once, on
the fabric with nothing else on it (defout.tree_def is that fabric), and ``routed_tree`` takes their wires out
of the DEF the router wrote. From then on a design's DEF has them as they are, marked ``+ FIXED``
(defout.placed_def), and its own nets are routed around them. What is left to each design is what it decides:
the tie nets that hold the gates' enables and, where the flip-flops are not wired, the short net from a leaf
buffer to the design's cells in its tile.

The wires are kept as a DEF with a NETS section and nothing else of the fabric (``wires_def``), each net as the
router wrote it. They are the wires of one fabric: the same tile, the same number of tiles and the same margin,
which the die's size and the nets' own cells say. A net is known by what it joins, not by its name, since a
design names the tree's nets after its own clock net.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .clock import ClockError, clock_spec, fixed_nets
from .fabric import Fabric
from .pins import Pin
from .tech import METALS, VIAS

Term = tuple[str | None, str]
# what a path of DEF wiring has besides layers, points and vias
SKIP_ONE, SKIP_TWO = ("TAPER",), ("TAPERRULE", "STYLE", "MASK")
ORIENTS = ("N", "S", "E", "W", "FN", "FS", "FE", "FW")
WIRED = ("ROUTED", "FIXED", "COVER")
# the two layers a via of the technology joins, by the first letters of its name (M1M2_PR, M1M2_PR_MR, ...)
VIA_LAYERS = {"L1M1": ("li1", METALS[0]), **{v.rule[:4]: (METALS[i], METALS[i + 1]) for i, v in enumerate(VIAS)}}


class WiresError(ValueError):
    """Wires that are not those of this fabric's clock tree; the message says what is wrong with them."""


@dataclass(frozen=True)
class Wires:
    """The fabric's clock tree as routed: the wiring of each of its fixed nets, as DEF has it after ROUTED."""
    pin: str  # the fabric's clock pin
    routes: dict[frozenset, str]  # what a net joins -> its wiring; "" for a net not routed yet

    def of(self, nets: dict[str, list[Term]], what: str = "the design",
           pl: dict[str, str] | None = None) -> dict[str, str]:
        """The wiring of each of ``nets`` that is one of the tree's, by the net's name. WiresError unless every
        net of the tree is among them, joining what it joins on the fabric. ``pl`` is the design's placement,
        for nets that name the design's cells: the tree's are known by the fabric cells they join."""
        pl = pl or {}
        by_terms = {frozenset((pl.get(inst, inst), pin) for inst, pin in terms): net for net, terms in nets.items()}
        out = {}
        for terms, wiring in self.routes.items():
            if terms not in by_terms:
                raise WiresError(f"{what} does not have the fabric's clock tree as it is routed: no net joins "
                                 f"{spell(terms)}. The fabric's wires are there in every design, so its clock "
                                 "has to go through the fabric's tree (sasic clock, without --tree built)")
            out[by_terms[terms]] = wiring
        return out

    @property
    def routed(self) -> bool:
        return all(self.routes.values())

    def moved(self, other: "Wires") -> list[frozenset]:
        """The nets, by what they join, whose metal in ``other`` is not what it is here: a wire, a via or a
        patch that is elsewhere, missing or added. How a wire is cut into paths does not count."""
        return [terms for terms, wiring in self.routes.items()
                if terms not in other.routes or geometry(other.routes[terms]) != geometry(wiring)]

    def length(self) -> int:
        """the wire of all the nets, in database units"""
        return sum(abs(a[0] - b[0]) + abs(a[1] - b[1]) for w in self.routes.values()
                   for kind, _, a, b in shapes(w) if kind == "seg")

    def vias(self) -> int:
        return sum(1 for w in self.routes.values() for kind, *_ in shapes(w) if kind == "via")


def spell(terms) -> str:
    names = sorted(f"the pin {pin}" if inst is None else f"{inst}/{pin}" for inst, pin in terms)
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def shapes(wiring: str):
    """What a net's wiring is made of: ("seg", layer, (x, y), (x, y)), ("via", name, (x, y), None) and
    ("rect", layer, (x, y), (dx0, dy0, dx1, dy1)). A path that goes on after a via goes on on the via's other
    layer, for the vias of the technology (VIA_LAYERS)."""
    toks = wiring.split()
    i, layer, last, new = 0, None, None, True
    while i < len(toks):
        t = toks[i]
        if new:
            layer, last, new = t, None, False
            i += 1
        elif t == "NEW":
            new = True
            i += 1
        elif t in SKIP_ONE:
            i += 1
        elif t in SKIP_TWO:
            i += 2
        elif t in ("(", "RECT", "VIRTUAL"):
            i += t != "("
            j = toks.index(")", i)
            v = toks[i + 1:j]
            i = j + 1
            if t == "RECT":
                yield "rect", layer, last, tuple(int(x) for x in v)
                continue
            at = (last[0] if v[0] == "*" else int(v[0]), last[1] if v[1] == "*" else int(v[1]))
            if t == "(" and last is not None and at != last:
                yield "seg", layer, last, at
            last = at
        else:
            yield "via", t, last, None
            pair = VIA_LAYERS.get(t[:4])
            if pair and layer in pair:
                layer = pair[layer == pair[0]]
            i += 1
            if i < len(toks) and toks[i] in ORIENTS:
                i += 1


def geometry(wiring: str) -> tuple[frozenset, frozenset]:
    """A net's metal whatever way its wiring is written: its straight wires, with the pieces of one line that
    touch or overlap joined, and its vias and patches."""
    lines: dict[tuple, list[tuple[int, int]]] = {}
    rest = set()
    for kind, a, b, c in shapes(wiring):
        if kind != "seg":
            rest.add((kind, a, b, c))
        elif b[1] == c[1]:
            lines.setdefault((a, "h", b[1]), []).append((min(b[0], c[0]), max(b[0], c[0])))
        elif b[0] == c[0]:
            lines.setdefault((a, "v", b[0]), []).append((min(b[1], c[1]), max(b[1], c[1])))
        else:
            rest.add((kind, a, *sorted((b, c))))
    joined = set()
    for key, spans in lines.items():
        spans.sort()
        lo, hi = spans[0]
        for x, y in spans[1:]:
            if x > hi:
                joined.add((key, lo, hi))
                lo, hi = x, y
            hi = max(hi, y)
        joined.add((key, lo, hi))
    return frozenset(joined), frozenset(rest)


def _trunk(fabric: Fabric, pins: list[Pin]) -> tuple[str, dict[str, list[Term]]]:
    if fabric.clock_plan is None:
        raise WiresError(f"{fabric.tile.path} describes no clock tree of its own (clock_tree): the fabric has no "
                         "tree to route")
    try:
        pin = clock_spec(pins).root
    except ClockError as e:
        raise WiresError(str(e)) from None
    return pin, fixed_nets(fabric, pin)


def unrouted(fabric: Fabric, pins: list[Pin]) -> Wires:
    """The tree's fixed nets with no wires yet: what the fabric is given to a router with."""
    pin, nets = _trunk(fabric, pins)
    return Wires(pin, {frozenset(terms): "" for terms in nets.values()})


def _statements(text: str, path: str):
    """every net of a DEF: (what it joins, its wiring or "")"""
    m = re.search(r"\nNETS \d+ ;(.*?)\nEND NETS", text, re.S)
    if not m:
        raise WiresError(f"{path}: not a DEF with a NETS section")
    for stmt in m.group(1).split(";"):
        toks = stmt.split()
        if len(toks) < 2 or toks[0] != "-":
            continue
        i, terms = 2, []
        while i + 3 < len(toks) + 1 and toks[i] == "(" and toks[i + 3] == ")":
            terms.append((None, toks[i + 2]) if toks[i + 1] == "PIN" else (toks[i + 1], toks[i + 2]))
            i += 4
        wiring = []
        for j in range(i, len(toks) - 1):
            if toks[j] == "+" and toks[j + 1] in WIRED:
                end = next((k for k in range(j + 2, len(toks)) if toks[k] == "+"), len(toks))
                wiring = toks[j + 2:end]
                break
        yield frozenset(terms), " ".join(wiring)


def _own_names(text: str, fabric: Fabric) -> dict[str, str]:
    """The fabric cell under each component of a DEF that goes by another name: a design's DEF has the design's
    names on the cells it uses, and a cell is the fabric's by where it is."""
    m = re.search(r"\nCOMPONENTS \d+ ;(.*?)\nEND COMPONENTS", text, re.S)
    at: dict[tuple[int, int], str] = {}
    out = {}
    for name, x, y in re.findall(r"^\s*- (\S+) \S+ .*?\+ (?:FIXED|PLACED) \( (-?\d+) (-?\d+) \)",
                                 m.group(1) if m else "", re.M):
        if name in fabric.cells:
            continue
        at = at or {(c.llx, c.lly): c.name for c in fabric.cells.values()}
        if (int(x), int(y)) in at:
            out[name] = at[int(x), int(y)]
    return out


def routed_tree(text: str, fabric: Fabric, pins: list[Pin], path: str = "the DEF") -> Wires:
    """The wires of the fabric's clock tree, out of a DEF of the fabric in which a router drew them: the DEF
    ``wires_def`` writes, or the routed fabric as the router's tool wrote it, with or without a design on it.
    WiresError when the DEF is not of this fabric, or a net of the tree is not in it or has no wires."""
    pin, nets = _trunk(fabric, pins)
    units = re.search(r"\bUNITS DISTANCE MICRONS (\d+) ;", text)
    die = re.search(r"\bDIEAREA \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \) ;", text)
    here = (fabric.tile.dbu, (0, 0, fabric.die_w, fabric.die_h))
    there = (int(units.group(1)) if units else None, tuple(int(v) for v in die.groups()) if die else None)
    if here != there:
        raise WiresError(f"{path}: not a DEF of {fabric.name}, whose die is {fabric.die_w} by {fabric.die_h} "
                         f"with {fabric.tile.dbu} units to a micron")
    own = re.search(r"\nVIAS \d+ ;(.*?)\nEND VIAS", text, re.S)
    own_vias = set(re.findall(r"^\s*- (\S+)", own.group(1), re.M)) if own else set()
    want = {frozenset(terms): net for net, terms in nets.items()}
    routes = {}
    # the flip-flops wired to the tree are on its nets under the design's names, where a design uses them
    own = _own_names(text, fabric) if fabric.clock_plan.loads else {}
    for terms, wiring in _statements(text, path):
        if own:
            terms = frozenset((own.get(inst, inst), pin) for inst, pin in terms)
        if terms not in want:
            continue
        if not wiring:
            raise WiresError(f"{path}: the net {want[terms]} of the clock tree of {fabric.name} has no wires")
        made = sorted({name for kind, name, _, _ in shapes(wiring) if kind == "via"} & own_vias)
        if made:
            raise WiresError(f"{path}: the net {want[terms]} has the via {made[0]}, which is the DEF's own and not "
                             "one of the technology's, so another DEF could not have it")
        routes[terms] = wiring
    missing = [net for terms, net in want.items() if terms not in routes]
    if missing:
        raise WiresError(f"{path}: {len(missing)} of the {len(want)} nets of the clock tree of {fabric.name} are "
                         f"not in it as the fabric has them, the first {missing[0]} (joining "
                         f"{spell(frozenset(nets[missing[0]]))})")
    # in the tree's own order, whatever the DEF's
    return Wires(pin, {terms: routes[terms] for terms in want})


def read_wires(path: str, fabric: Fabric, pins: list[Pin]) -> Wires:
    with open(path) as f:
        return routed_tree(f.read(), fabric, pins, path)


def spell_wiring(wiring: str, indent: str = "    ") -> str:
    """a net's wiring over lines, a path to a line"""
    return f"\n{indent}NEW ".join(wiring.split(" NEW "))


def wires_def(fabric: Fabric, pins: list[Pin], wires: Wires) -> str:
    """The fabric's routed clock tree as a DEF of its nets alone, to keep with the fabric."""
    pin, nets = _trunk(fabric, pins)
    routes = wires.of(nets, fabric.name)
    um = fabric.tile.dbu
    out = [f"# The clock tree of {fabric.name} as routed: {len(nets)} nets, {wires.length() / um:.1f} um of wire "
           f"and {wires.vias()} vias.",
           "# These are the wires every design on the fabric has (sasic def --tree-wires).",
           "VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;', f"DESIGN {fabric.name} ;",
           f"UNITS DISTANCE MICRONS {um} ;", f"DIEAREA ( 0 0 ) ( {fabric.die_w} {fabric.die_h} ) ;",
           f"NETS {len(nets)} ;"]
    for net, terms in nets.items():
        joined = " ".join(f"( PIN {p} )" if inst is None else f"( {inst} {p} )" for inst, p in terms)
        out.append(f"- {net} {joined} + USE CLOCK\n  + ROUTED {spell_wiring(routes[net])} ;")
    return "\n".join(out + ["END NETS", "END DESIGN"]) + "\n"
