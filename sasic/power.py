"""The power grid of a fabric: rails, straps, rings, the vias between them, and the two supply pins.

The grid is the fabric's: every design placed on it gets the same one. From the tile description's ``power``
section (see tile.py):

* a rail along every row boundary, on the cells' own supply rails: ground under a row that faces N, power
  under one that faces FS, so the two alternate;
* vertical straps at fixed places in every tile, joined to each rail of their net by a stack of vias;
* horizontal straps, if the description has them, joined to the vertical ones of their net where they cross;
* two rings around the cells, ground inside and power outside, with their left and right sides on the vertical
  straps' layer and their top and bottom on the horizontal straps'. Every strap runs on to the ring of its net.

The rings need room between the cells and the die's edge. A fabric whose margin has less gets the grid without
them: straps then end at the outermost rails and at the cells' edge.

Vias are the generated arrays OpenROAD's grid generator cuts for the same crossings (tech.py), and the metal a
stack of them leaves on the layers in between is squared off the way it does.
"""
from __future__ import annotations

from dataclasses import dataclass

from .fabric import Fabric, build_fabric
from .tech import METALS, SPACING, VIAS
from .tile import Power, Tile


class PowerError(ValueError):
    """A power grid that cannot be drawn as the tile description asks."""


@dataclass(frozen=True)
class ViaDef:
    """A generated via, as the DEF's VIAS section defines it."""
    name: str
    rule: str
    cut: int
    layers: tuple[str, str, str]  # lower metal, cut, upper metal
    space: int
    enclosure: tuple[int, int, int, int]  # lower x, lower y, upper x, upper y
    rows: int
    cols: int


@dataclass(frozen=True)
class Wire:
    """A straight piece of metal by its centre line. shape is DEF's: FOLLOWPIN, STRIPE, RING or DRCFILL."""
    net: str
    layer: str
    width: int
    x0: int
    y0: int
    x1: int
    y1: int
    shape: str


@dataclass(frozen=True)
class ViaAt:
    net: str
    x: int
    y: int
    via: ViaDef
    shape: str


@dataclass(frozen=True)
class Port:
    """A supply pin: the net's metal on the grid's top layer, as rectangles (x0, y0, x1, y1)."""
    net: str
    use: str  # POWER or GROUND
    layer: str
    rects: tuple[tuple[int, int, int, int], ...]


@dataclass(frozen=True)
class Grid:
    power: Power
    rings: bool
    wires: tuple[Wire, ...]
    vias: tuple[ViaAt, ...]
    ports: tuple[Port, ...]

    def viadefs(self) -> list[ViaDef]:
        """The vias the grid uses, each once, lowest first."""
        seen = {v.via.name: v.via for v in self.vias}
        return sorted(seen.values(), key=lambda d: (METALS.index(d.layers[0]), d.name))

    def layers(self) -> list[str]:
        """The metal layers the grid has wires on, bottom to top."""
        used = {w.layer for w in self.wires if w.shape != "DRCFILL"}
        return [m for m in METALS if m in used]


def has_room(fabric: Fabric) -> bool:
    """Whether the fabric's margin has room for the rings its tile describes."""
    need = fabric.tile.ring_margin()
    return need is not None and fabric.origin_x >= need[0] * fabric.tile.site_w and fabric.origin_y >= need[1] * fabric.tile.site_h


def _via(i: int, w: int, h: int, lower_fills: str | None, upper_fills: str | None) -> ViaDef:
    """The via between METALS[i] and METALS[i + 1] for a crossing w wide and h tall: as many cuts as fit, with
    the enclosure of a layer that is a wire there widened to the wire's whole width (x or y)."""
    r = VIAS[i]
    below, above = (r.below, r.above) if w >= h else (r.below[::-1], r.above[::-1])

    def count(span, k):
        n = (span - 2 * max(below[k], above[k]) + r.space) // (r.cut + r.space)
        if n < 1:
            raise PowerError(f"a crossing of {w} by {h} database units is too small for a via from "
                             f"{METALS[i]} to {METALS[i + 1]}")
        return n

    cols, rows = count(w, 0), count(h, 1)
    aw, ah = cols * r.cut + (cols - 1) * r.space, rows * r.cut + (rows - 1) * r.space

    def enclosure(mins, fills):
        return ((w - aw) // 2 if fills == "x" else mins[0], (h - ah) // 2 if fills == "y" else mins[1])

    pitch = r.cut + r.space
    return ViaDef(f"via{i + 2}_{i + 3}_{w}_{h}_{rows}_{cols}_{pitch}_{pitch}", r.rule, r.cut,
                  (METALS[i], r.cut_layer, METALS[i + 1]), r.space,
                  enclosure(below, lower_fills) + enclosure(above, upper_fills), rows, cols)


def _pad(v: ViaDef, upper: bool) -> tuple[int, int]:
    """the size of a via's metal on its lower or its upper layer"""
    ex, ey = v.enclosure[2:] if upper else v.enclosure[:2]
    return (v.cols * v.cut + (v.cols - 1) * v.space + 2 * ex, v.rows * v.cut + (v.rows - 1) * v.space + 2 * ey)


class _Builder:
    def __init__(self):
        self.wires: list[Wire] = []
        self.vias: list[ViaAt] = []
        self._stacks: dict = {}

    def cross(self, net, x, y, vertical, horizontal, shape="STRIPE"):
        """joins a vertical wire (layer, width) and a horizontal one where their centre lines cross"""
        (vl, vw), (hl, hw) = vertical, horizontal
        key = (vl, vw, hl, hw)
        if key not in self._stacks:
            a, b = sorted((METALS.index(vl), METALS.index(hl)))
            fills = {METALS.index(vl): "x", METALS.index(hl): "y"}
            self._stacks[key] = [_via(i, vw, hw, fills.get(i), fills.get(i + 1)) for i in range(a, b)]
        stack = self._stacks[key]
        # between two vias of a stack the layer gets one rectangle that covers both their pads
        for lower, upper in zip(stack, stack[1:]):
            (w1, h1), (w2, h2) = _pad(lower, True), _pad(upper, False)
            w, h = max(w1, w2), max(h1, h2)
            self.wires.append(Wire(net, upper.layers[0], h, x - w // 2, y, x + w // 2, y, "DRCFILL"))
        for v in reversed(stack):
            self.vias.append(ViaAt(net, x, y, v, shape))


def build_grid(fabric: Fabric) -> Grid | None:
    """The fabric's power grid; None when its tile describes none. PowerError when it cannot be drawn."""
    p = fabric.tile.power
    if p is None:
        return None
    t = fabric.tile
    tw, th = t.width * t.site_w, t.height * t.site_h
    x0, y0 = fabric.origin_x, fabric.origin_y
    x1, y1 = x0 + fabric.cols * tw, y0 + fabric.rows * th
    V, H, ring = p.vertical, p.horizontal, p.ring
    if V.width < p.rail_width:
        raise PowerError(f"{t.path}: the vertical straps ({V.width} database units) are narrower than the rails ({p.rail_width})")
    rings = has_room(fabric)
    b = _Builder()

    # rails: the lower edge of a row that faces N is ground, of one that faces FS power
    rows = fabric.site_rows()
    rails = [(p.ground_net if r.orient == "N" else p.power_net, r.y) for r in rows]
    rails.append((p.power_net if rows[-1].orient == "N" else p.ground_net, rows[-1].y + t.site_h))
    for net, y in rails:
        b.wires.append(Wire(net, p.rail_layer, p.rail_width, x0, y, x1, y, "FOLLOWPIN"))

    def straps(s, start, tile_span, count):
        out = [(p.power_net, start + k * tile_span + at) for k in range(count) for at in s.power]
        return sorted(out + [(p.ground_net, start + k * tile_span + at) for k in range(count) for at in s.ground],
                      key=lambda s: s[1])

    vertical = straps(V, x0, tw, fabric.cols)
    horizontal = straps(H, y0, th, fabric.rows) if H else []
    # the rings, by how far their centre lines are from the cells: ground inside, power outside
    out = {}
    if rings:
        out[p.ground_net] = ring.core_offset + ring.width // 2
        out[p.power_net] = out[p.ground_net] + ring.width + ring.spacing

    for net, x in vertical:
        own = [y for n, y in rails if n == net]
        if rings:
            lo, hi = y0 - out[net] - ring.width // 2, y1 + out[net] + ring.width // 2
        else:
            lo, hi = own[0] - p.rail_width // 2, own[-1] + p.rail_width // 2
        b.wires.append(Wire(net, V.layer, V.width, x, lo, x, hi, "STRIPE"))
        for y in own:
            b.cross(net, x, y, (V.layer, V.width), (p.rail_layer, p.rail_width))
        for n, y in horizontal:
            if n == net:
                b.cross(net, x, y, (V.layer, V.width), (H.layer, H.width))
        if rings:
            for y in (y0 - out[net], y1 + out[net]):
                b.cross(net, x, y, (V.layer, V.width), (H.layer, ring.width))
    for net, y in horizontal:
        if rings:
            lo, hi = x0 - out[net] - ring.width // 2, x1 + out[net] + ring.width // 2
        else:
            lo, hi = x0, x1
        b.wires.append(Wire(net, H.layer, H.width, lo, y, hi, y, "STRIPE"))
        if rings:
            for x in (x0 - out[net], x1 + out[net]):
                b.cross(net, x, y, (V.layer, ring.width), (H.layer, H.width))
    for net, d in out.items():
        half = ring.width // 2
        for y in (y0 - d, y1 + d):
            b.wires.append(Wire(net, H.layer, ring.width, x0 - d - half, y, x1 + d + half, y, "RING"))
        for x in (x0 - d, x1 + d):
            b.wires.append(Wire(net, V.layer, ring.width, x, y0 - d - half, x, y1 + d + half, "RING"))
            for y in (y0 - d, y1 + d):
                b.cross(net, x, y, (V.layer, ring.width), (H.layer, ring.width), "RING")

    # the pins are the grid's metal on its top layer
    top = max((V.layer, H.layer) if H else (V.layer,), key=METALS.index)
    ports = []
    for net, use in ((p.power_net, "POWER"), (p.ground_net, "GROUND")):
        rects = tuple(_rect(w) for w in b.wires if w.net == net and w.layer == top and w.shape != "DRCFILL")
        ports.append(Port(net, use, top, rects))
    return Grid(p, rings, tuple(b.wires), tuple(b.vias), tuple(ports))


def _rect(w: Wire) -> tuple[int, int, int, int]:
    half = w.width // 2
    if w.y0 == w.y1:
        return (w.x0, w.y0 - half, w.x1, w.y0 + half)
    return (w.x0 - half, w.y0, w.x0 + half, w.y1)


def shorts(grid: Grid) -> list[tuple[str, int, int]]:
    """Where metal of the two nets is closer on one layer than the layer allows, as (layer, x, y): there should
    be none. A via counts as its pad on both of its layers."""
    boxes: dict[str, list[tuple[int, int, int, int, str]]] = {}
    for w in grid.wires:
        boxes.setdefault(w.layer, []).append((*_rect(w), w.net))
    for v in grid.vias:
        for upper in (False, True):
            pw, ph = _pad(v.via, upper)
            boxes.setdefault(v.via.layers[2 if upper else 0], []).append(
                (v.x - pw // 2, v.y - ph // 2, v.x + pw // 2, v.y + ph // 2, v.net))
    out = []
    for layer, bs in boxes.items():
        gap = SPACING[layer]
        first, second = (sorted(b for b in bs if b[4] == net) for net in (grid.power.power_net, grid.power.ground_net))
        start = 0
        for ax0, ay0, ax1, ay1, _ in first:
            while start < len(second) and second[start][0] < ax0 - gap and second[start][2] <= ax0 - gap:
                start += 1
            for bx0, by0, bx1, by1, _ in second[start:]:
                if bx0 >= ax1 + gap:
                    break
                if bx1 > ax0 - gap and by0 < ay1 + gap and ay0 < by1 + gap:
                    out.append((layer, max(ax0, bx0), max(ay0, by0)))
    return out


def grid_problems(tile: Tile) -> list[str]:
    """What is wrong with the tile's power grid, tried on a small fabric with and without the rings; empty when
    it is fine or the tile has none."""
    if tile.power is None:
        return []
    p, um = tile.power, tile.dbu
    margins = [(0, 0)] + ([tile.ring_margin()] if p.ring else [])
    out = []
    for sites, rows in margins:
        try:
            close = shorts(build_grid(build_fabric(tile, 2, 2, margin_sites=sites, margin_rows=rows)))
        except PowerError as e:
            out.append(str(e))
            continue
        for layer in METALS:
            at = sorted((x, y) for l, x, y in close if l == layer)
            if at:
                out.append(f"{p.power_net} and {p.ground_net} are under {SPACING[layer] / um:g} um apart on {layer} "
                           f"in {len(at)} place{'s' if len(at) > 1 else ''} of a 2 by 2 fabric "
                           f"{'with' if sites else 'without'} rings, first at ({at[0][0] / um:g}, {at[0][1] / um:g}) um")
    return list(dict.fromkeys(out))


def def_vias(grid: Grid) -> list[str]:
    """The DEF's VIAS section."""
    defs = grid.viadefs()
    out = [f"VIAS {len(defs)} ;"]
    for d in defs:
        e = d.enclosure
        rowcol = f" + ROWCOL {d.rows} {d.cols}" if (d.rows, d.cols) != (1, 1) else ""
        out.append(f"- {d.name} + VIARULE {d.rule} + CUTSIZE {d.cut} {d.cut} + LAYERS {' '.join(d.layers)} "
                   f"+ CUTSPACING {d.space} {d.space} + ENCLOSURE {e[0]} {e[1]} {e[2]} {e[3]}{rowcol} ;")
    return out + ["END VIAS"]


def def_pins(grid: Grid) -> list[str]:
    """The supply pins, as entries of the DEF's PINS section: each one port, fixed at the middle of its first shape."""
    out = []
    for port in grid.ports:
        x0, y0, x1, y1 = port.rects[0]
        cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
        out.append(f"- {port.net} + NET {port.net} + SPECIAL + DIRECTION INOUT + USE {port.use}")
        out.append("  + PORT")
        for a, b_, c, d in port.rects:
            out.append(f"    + LAYER {port.layer} ( {a - cx} {b_ - cy} ) ( {c - cx} {d - cy} )")
        out.append(f"    + FIXED ( {cx} {cy} ) N ;")
    return out


def def_specialnets(grid: Grid) -> list[str]:
    """The DEF's SPECIALNETS section: both nets, on every cell's supply pins, with the grid's metal and vias."""
    p = grid.power
    out = ["SPECIALNETS 2 ;"]
    for net, use, pins in ((p.ground_net, "GROUND", p.ground_pins), (p.power_net, "POWER", p.power_pins)):
        out.append(f"- {net} ( PIN {net} ) " + " ".join(f"( * {pin} )" for pin in pins) + f" + USE {use}")
        lines = [f"{w.layer} {w.width} + SHAPE {w.shape} ( {w.x0} {w.y0} ) ( {w.x1} {w.y1} )"
                 for w in grid.wires if w.net == net]
        lines += [f"{v.via.layers[0]} 0 + SHAPE {v.shape} ( {v.x} {v.y} ) {v.via.name}" for v in grid.vias if v.net == net]
        out += [("  + ROUTED " if k == 0 else "    NEW ") + line for k, line in enumerate(lines)]
        out.append("  ;")
    return out + ["END SPECIALNETS"]
