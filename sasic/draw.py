"""A picture of a placed design, as an SVG: which cells of the fabric the design is on, the clock tree, and the
buffers a repair or a hold padding took.

The picture needs nothing but a browser. Pointing at a cell or a pin shows its name. Cells the placement left
free are not drawn one by one: a tile is a grey field and what is used stands out on it. Three colours tell the
design's cells, the clock tree and the added buffers apart; the legend names them with their counts, and a
style sheet in the file switches to a dark set when the viewer's system is dark.

With the wires of a fabric's own clock tree (treewires.py) the tree is drawn as it is routed: the wires
themselves between its buffers and gates, and a straight line only from a leaf buffer to each cell it clocks.
Where the flip-flops are wired to the tree (clock_tree.loads) those are wires of the fabric too, and drawn so.
"""
from __future__ import annotations

from xml.sax.saxutils import escape

from .clock import ClockSpec, Tree, is_fabric_tree, running, fixed_nets
from .fabric import Fabric
from .hold import Hold
from .netlist import Netlist
from .pins import Pin
from .place import centre
from .repair import Repair
from .treewires import Wires, shapes

DBU = 1000  # database units a micron
WIDTH = 900  # of the picture, in pixels
PAD = 20
HEAD = 58
PIN = 4  # the side of a pin's mark, in pixels

STYLE = """
svg { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; background: #ffffff; }
.t1 { fill: #191919; font-size: 16px; font-weight: 600; }
.t2 { fill: #666666; font-size: 12px; }
.die { fill: none; stroke: #9c9c9c; stroke-width: 1; }
.tile { fill: #efefef; stroke: #ffffff; stroke-width: 1; }
.d rect, rect.d { fill: #257de0; }
.c rect, rect.c { fill: #f47230; stroke: #191919; stroke-width: 0.5; }
.b rect, rect.b { fill: #00b894; stroke: #191919; stroke-width: 0.5; }
.ct { stroke: #f47230; stroke-width: 1; stroke-opacity: 0.7; fill: none; }
.cs rect, rect.cs { fill: #c4c4c4; stroke: #191919; stroke-width: 0.5; }
.cst { stroke: #9c9c9c; stroke-width: 1; stroke-opacity: 0.6; fill: none; }
.p rect, rect.p { fill: #cfcfcf; }
.pu rect, rect.pu { fill: #666666; }
@media (prefers-color-scheme: dark) {
  svg { background: #191919; }
  .t1 { fill: #efefef; }
  .t2 { fill: #9c9c9c; }
  .die { stroke: #666666; }
  .tile { fill: #2b2b2b; stroke: #191919; }
  .d rect, rect.d { fill: #338ced; }
  .c rect, rect.c { fill: #e76624; stroke: #efefef; }
  .b rect, rect.b { fill: #00a888; stroke: #efefef; }
  .ct { stroke: #e76624; }
  .cs rect, rect.cs { fill: #5c5c5c; stroke: #efefef; }
  .cst { stroke: #6e6e6e; }
  .p rect, rect.p { fill: #4a4a4a; }
  .pu rect, rect.pu { fill: #9c9c9c; }
}
"""


def _n(n: int, what: str) -> str:
    return f"{n:,} {what}" + ("" if n == 1 else "s")


def placement_svg(fabric: Fabric, pins: list[Pin], netlist: Netlist, pl: dict[str, str],
                  clock: tuple[ClockSpec, Tree] | None = None, repair: Repair | None = None,
                  hold: Hold | None = None, wires: Wires | None = None) -> str:
    """The picture as SVG text. clock, repair and hold add the clock tree and the buffers each took; wires are
    those of the fabric's own clock tree, drawn in place of the straight lines between its cells."""
    t = fabric.tile
    s = (WIDTH - 2 * PAD) / fabric.die_w  # pixels a database unit
    height = fabric.die_h * s
    f = lambda v: f"{v:.2f}".rstrip("0").rstrip(".")
    X = lambda x: PAD + x * s
    Y = lambda y: HEAD + (fabric.die_h - y) * s  # the fabric's y runs upwards

    def box(c, cls=None):
        attr = f' class="{cls}"' if cls else ""
        return (f'<rect{attr} x="{f(X(c.llx))}" y="{f(Y(c.lly + t.site_h))}" width="{f(c.width * s)}" '
                f'height="{f(t.site_h * s)}">')

    def named(shape, *lines):
        return shape + "<title>" + escape("\n".join(lines)) + "</title></rect>"

    short = lambda typ: typ.rsplit("__", 1)[-1]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{f(HEAD + height + 96)}" '
           f'viewBox="0 0 {WIDTH} {f(HEAD + height + 96)}" role="img">',
           f"<title>{escape(netlist.name)} placed on {escape(fabric.name)}</title>", f"<style>{STYLE}</style>"]
    used = len(pl)
    out.append(f'<text class="t1" x="{PAD}" y="26">{escape(netlist.name)} on {escape(fabric.name)}</text>')
    out.append(f'<text class="t2" x="{PAD}" y="46">{fabric.cols} × {fabric.rows} tiles, '
               f'{fabric.die_w / DBU:.2f} × {fabric.die_h / DBU:.2f} µm, {_n(used, "cell")} of the design on '
               f'{len(fabric.cells):,} fabric cells</text>')
    out.append(f'<rect class="die" x="{f(X(0))}" y="{f(Y(fabric.die_h))}" width="{f(fabric.die_w * s)}" height="{f(height)}"/>')
    tw, th = t.width * t.site_w, t.height * t.site_h
    for ty in range(fabric.rows):
        for tx in range(fabric.cols):
            out.append(f'<rect class="tile" x="{f(X(fabric.origin_x + tx * tw))}" '
                       f'y="{f(Y(fabric.origin_y + (ty + 1) * th))}" width="{f(tw * s)}" height="{f(th * s)}"/>')

    # the design's cells
    out.append('<g class="d">')
    for inst, slot in pl.items():
        c = fabric.cells[slot]
        out.append(named(box(c), inst, f"{short(c.type)} on {slot}"))
    out.append("</g>")

    # the buffers a repair and a hold padding took
    added: dict[str, str] = {}
    if repair:
        for net, pieces in repair.nets.items():
            for terms in pieces.values():
                for cell, _ in terms:
                    if cell is not None and cell not in netlist.cells:
                        added.setdefault(cell, f"repeats {net}")
    if hold:
        for (inst, pin), chain in hold.pads.items():
            for b in chain:
                added.setdefault(b, f"hold padding of {inst} {pin}")
    if added:
        out.append('<g class="b">')
        out += [named(box(fabric.cells[b]), b, why) for b, why in added.items()]
        out.append("</g>")

    # the clock tree: a line from each driver to what it drives, and its buffers on top
    # of a fabric's own tree, the part this design's clock does not run in is drawn first and fainter
    buffers = still = 0
    on: set[str] = set()
    if clock and is_fabric_tree(fabric, clock[1]):
        on = running(clock[1])
    if wires is not None:
        # the wires as routed: the part the clock runs in on top of the rest
        paths: dict[bool, list[str]] = {False: [], True: []}
        for terms in fixed_nets(fabric, wires.pin).values():
            driver = terms[0][0]
            runs_here = driver in on if driver is not None else bool(on)
            paths[runs_here] += [f"M{f(X(a[0]))} {f(Y(a[1]))}L{f(X(b[0]))} {f(Y(b[1]))}"
                                 for kind, _, a, b in shapes(wires.routes[frozenset(terms)]) if kind == "seg"]
        out += [f'<path class="{cls}" d="{"".join(paths[want])}"/>'
                for cls, want in (("cst", False), ("ct", True)) if paths[want]]
    if clock:
        spec, tree = clock
        at_pin = {p.name: (p.x, p.y) for p in pins}
        where, cell_of = {}, {}
        for i, kind, ref in tree.nodes:
            if kind == "root":
                where[i] = at_pin[spec.root]
            else:
                where[i] = centre(fabric, fabric.cells[ref if kind == "buf" else pl[ref]])
            if kind == "buf":
                cell_of[i] = ref
        own = is_fabric_tree(fabric, tree)
        gates = fabric.clock_plan.gates if own else {}
        on = running(tree) if own else set(cell_of.values())
        runs = lambda i: i not in cell_of or cell_of[i] in on
        routed = wires is not None and own
        # with the flip-flops wired to the tree, the leaf buffers' nets are among the wires drawn
        leaves = routed and bool(fabric.clock_plan.loads)
        for cls, want in (("cst", False), ("ct", True)):
            lines = [(where[p], where[c]) for p, c in tree.edges if runs(c) == want
                     and not (routed and (leaves or c in cell_of))]
            if lines:
                out.append(f'<g class="{cls}">')
                out += [f'<line x1="{f(X(x1))}" y1="{f(Y(y1))}" x2="{f(X(x2))}" y2="{f(Y(y2))}"/>'
                        for (x1, y1), (x2, y2) in lines]
                out.append("</g>")
        for cls, want in (("cs", False), ("c", True)):
            cells = [ref for i, ref in cell_of.items() if runs(i) == want]
            if cells:
                out.append(f'<g class="{cls}">')
                out += [named(box(fabric.cells[ref]), ref,
                              ("clock gate" if ref in gates else "clock buffer") + ("" if want else ", held still"))
                        for ref in cells]
                out.append("</g>")
            buffers, still = (len(cells), still) if want else (buffers, len(cells))

    # the pins: the ones the design uses darker
    for cls, group in (("p", [p for p in pins if p.name not in netlist.ports]),
                       ("pu", [p for p in pins if p.name in netlist.ports])):
        out.append(f'<g class="{cls}">')
        for p in group:
            x = min(max(X(p.x) - PIN / 2, PAD), PAD + fabric.die_w * s - PIN)
            y = min(max(Y(p.y) - PIN / 2, HEAD), HEAD + height - PIN)
            out.append(named(f'<rect x="{f(x)}" y="{f(y)}" width="{PIN}" height="{PIN}">', p.name,
                             f"{p.direction.lower()} on {p.layer}" + ("" if cls == "pu" else ", not used")))
        out.append("</g>")

    # the legend
    rows = [("d", f"the design's cells ({used:,})")]
    if clock and is_fabric_tree(fabric, clock[1]):
        rows.append(("c", f"the fabric's clock tree where the clock runs ({buffers:,} buffers and gates)"))
        rows.append(("cs", f"the rest of it, held still ({still:,})"))
    elif clock:
        rows.append(("c", f"clock buffers ({buffers:,}) and the clock tree"))
    if added:
        rows.append(("b", f"buffers of the repair and the hold padding ({len(added):,})"))
    rows += [("tile", f"a tile; its other cells are free ({len(fabric.cells) - used - buffers - still - len(added):,} in all)"),
             ("pu", f"pins the design uses ({sum(1 for p in pins if p.name in netlist.ports)} of {len(pins)})")]
    y0 = HEAD + height + 22
    for k, (cls, label) in enumerate(rows):
        x, y = PAD + (k % 2) * (WIDTH - 2 * PAD) / 2, y0 + (k // 2) * 22
        out.append(f'<rect class="{cls}" x="{f(x)}" y="{f(y - 10)}" width="12" height="12"/>')
        out.append(f'<text class="t2" x="{f(x + 20)}" y="{f(y)}">{escape(label)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def write_svg(path: str, *args, **kwargs) -> None:
    with open(path, "w") as fh:
        fh.write(placement_svg(*args, **kwargs))
