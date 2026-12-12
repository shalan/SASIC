"""Where the fabric's pins sit on the die edge.

Every design on the fabric has the same interface, ``sasic_top``: ``clk``, ``rst_n`` and 40 groups of three pins,
``in_k``, ``out_k`` and ``oeb_k`` (see docs/SASIC_INTEGRATION_GUIDE.md). The groups go clockwise from the bottom
of the left edge, ten to an edge:

    groups  0- 9   left edge,   bottom to top
    groups 10-19   top edge,    left to right
    groups 20-29   right edge,  top to bottom
    groups 30-39   bottom edge, right to left

The left and right edges are divided into 11 parts with a group at each division. The top and bottom edges are
divided into 12 and the middle division is left free: ``clk`` takes it at the bottom and ``rst_n`` at the top.
Every pin is on a routing track: the vertical layer's tracks on the top and bottom edges, the horizontal layer's
on the sides. Inside a group ``in``, ``out`` and ``oeb`` are ``spacing`` tracks apart, ``out`` in the middle.

A pin's shape has at least the least area its layer allows, so that a pin no wire is routed to is still a legal
piece of metal by itself.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction

from .tech import AREA

GROUPS = 40
PER_EDGE = 10
# bus, direction, and its place in a group in units of the spacing
BUSES = (("in", "INPUT", -1), ("out", "OUTPUT", 0), ("oeb", "OUTPUT", 1))


@dataclass(frozen=True)
class Track:
    """The routing tracks pins of one direction sit on, and the pin shape; database units."""
    layer: str
    pitch: int
    offset: int  # the first track's distance from the die's lower left corner
    width: int  # across the track
    depth: int  # into the die


# sky130_fd_sc_hd: met2 runs vertically (top and bottom pins), met3 horizontally (left and right pins).
# met3 needs 0.24 um2 of metal, so a pin 0.3 um wide goes 0.8 um into the die; met2 needs 0.0676 um2
SKY130_HD_VERTICAL = Track("met2", pitch=460, offset=230, width=280, depth=600)
SKY130_HD_HORIZONTAL = Track("met3", pitch=680, offset=340, width=300, depth=800)


@dataclass(frozen=True)
class Pin:
    name: str
    direction: str  # INPUT or OUTPUT
    use: str  # SIGNAL or CLOCK
    edge: str  # west, north, east or south
    layer: str
    x: int
    y: int
    rect: tuple[int, int, int, int]  # the pin's shape around (x, y)


def _snap(v: Fraction, t: Track) -> int:
    """The track nearest to v; a tie goes to the even track, as Python rounds."""
    return round((v - t.offset) / t.pitch) * t.pitch + t.offset


def _pin(name, direction, edge, pos, die_w, die_h, vertical, horizontal, use="SIGNAL") -> Pin:
    if edge in ("south", "north"):
        t, half = vertical, vertical.width // 2
        x, y = pos, (0 if edge == "south" else die_h)
        rect = (-half, 0, half, t.depth) if edge == "south" else (-half, -t.depth, half, 0)
    else:
        t, half = horizontal, horizontal.width // 2
        x, y = (0 if edge == "west" else die_w), pos
        rect = (0, -half, t.depth, half) if edge == "west" else (-t.depth, -half, 0, half)
    return Pin(name, direction, use, edge, t.layer, x, y, rect)


def plan(die_w: int, die_h: int, vertical: Track = SKY130_HD_VERTICAL, horizontal: Track = SKY130_HD_HORIZONTAL,
         spacing: int = 2) -> list[Pin]:
    """The 122 pins of ``sasic_top`` on a die of the given size. Raises ValueError when the die is too small
    for every pin to have a track of its own with room for its shape."""
    pins = []
    mid = _snap(Fraction(die_w, 2), vertical)
    pins.append(_pin("clk", "INPUT", "south", mid, die_w, die_h, vertical, horizontal, use="CLOCK"))
    pins.append(_pin("rst_n", "INPUT", "north", mid, die_w, die_h, vertical, horizontal))
    for k in range(GROUPS):
        side, i = divmod(k, PER_EDGE)
        if side in (0, 2):  # left edge going up, right edge going down
            edge, t = ("west", "east")[side // 2], horizontal
            slot = i + 1 if side == 0 else PER_EDGE - i
            centre = _snap(Fraction(slot * die_h, PER_EDGE + 1), t)
        else:  # top edge going right, bottom edge going left; the middle division belongs to clk and rst_n
            edge, t = ("north", "south")[side // 2], vertical
            j = i if side == 1 else PER_EDGE - 1 - i
            slot = j + 1 if j < PER_EDGE // 2 else j + 2
            centre = _snap(Fraction(slot * die_w, PER_EDGE + 2), t)
        for bus, direction, step in BUSES:
            pins.append(_pin(f"{bus}_{k}", direction, edge, centre + step * spacing * t.pitch,
                             die_w, die_h, vertical, horizontal))
    _check(pins, die_w, die_h, vertical, horizontal)
    return pins


def _check(pins, die_w, die_h, vertical, horizontal):
    for t in (vertical, horizontal):
        if t.layer in AREA and t.width * t.depth < AREA[t.layer]:
            raise ValueError(f"a pin of {t.width} by {t.depth} on {t.layer} is under the layer's least area: "
                             f"at that width it has to be {-(-AREA[t.layer] // t.width)} deep")
    for edge in ("west", "north", "east", "south"):
        along_x = edge in ("south", "north")
        t, length = (vertical, die_w) if along_x else (horizontal, die_h)
        on_edge = sorted(((p.x if along_x else p.y), p.name) for p in pins if p.edge == edge)
        for (a, na), (b, nb) in zip(on_edge, on_edge[1:]):
            if b - a < t.pitch:
                raise ValueError(f"the die ({die_w} x {die_h}) is too small for the pin plan: "
                                 f"{na} and {nb} would share a track on the {edge} edge")
        for pos, name in (on_edge[0], on_edge[-1]):
            if pos - t.width // 2 < 0 or pos + t.width // 2 > length:
                raise ValueError(f"the die ({die_w} x {die_h}) is too small for the pin plan: "
                                 f"{name} would lie off the {edge} edge")
