"""A fabric: a tile repeated in columns and rows, with a margin around it.

Rows of cells alternate N and FS so that neighbouring rows share a supply rail. They are counted over the whole
fabric, not inside each tile: a tile with an odd number of rows (the 11-row tiles here) would otherwise put two
rows facing the same way at every tile boundary, one's power rail on the other's ground rail. Counting over the
fabric flips every other row of tiles and moves no cell.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .fixedclock import Plan, plan
from .tile import Tile, TileError

# the margin between the die edge and the cells, in sites and rows so that the cells stay on the site grid
MARGIN_SITES = 10
MARGIN_ROWS = 2


@dataclass(frozen=True)
class Cell:
    name: str  # T<column>Y<row>__<name in the tile>
    type: str
    role: str
    llx: int  # lower left corner, database units
    lly: int
    width: int  # database units
    orient: str  # N or FS
    tx: int  # the tile it is in
    ty: int
    slot: str  # its name in the tile


@dataclass(frozen=True)
class Row:
    name: str
    x: int
    y: int
    orient: str
    sites: int


@dataclass(frozen=True)
class Fabric:
    name: str
    tile: Tile
    cols: int  # tiles
    rows: int
    origin_x: int  # lower left corner of the cells, database units
    origin_y: int
    cells: dict[str, Cell]
    clock_plan: Plan | None = None  # the fabric's own clock tree, when the tile describes one

    @property
    def die_w(self) -> int:
        return 2 * self.origin_x + self.cols * self.tile.width * self.tile.site_w

    @property
    def die_h(self) -> int:
        return 2 * self.origin_y + self.rows * self.tile.height * self.tile.site_h

    def site_rows(self) -> list[Row]:
        """The rows of sites, bottom to top, each as wide as the fabric."""
        t = self.tile
        return [Row(f"ROW_{r}", self.origin_x, self.origin_y + r * t.site_h, orient(r), self.cols * t.width)
                for r in range(self.rows * t.height)]

    def count(self) -> dict[str, int]:
        """Cells of each role in the whole fabric."""
        out: dict[str, int] = {}
        for c in self.cells.values():
            out[c.role] = out.get(c.role, 0) + 1
        return out


def orient(row: int) -> str:
    """The orientation of a row of the fabric, counted from the bottom of the fabric."""
    return "N" if row % 2 == 0 else "FS"


def build_fabric(tile: Tile, cols: int | None = None, rows: int | None = None, *,
                 margin_sites: int = MARGIN_SITES, margin_rows: int = MARGIN_ROWS, name: str | None = None) -> Fabric:
    """A fabric of ``cols`` by ``rows`` tiles (the tile description's own size when not given)."""
    cols = tile.cols if cols is None else cols
    rows = tile.rows if rows is None else rows
    if cols is None or rows is None:
        raise TileError(f"{tile.path}: no fabric size given, and the description has no fabric_layout")
    if cols < 1 or rows < 1:
        raise TileError(f"a fabric needs at least 1 by 1 tiles, not {cols} by {rows}")
    if margin_sites < 0 or margin_rows < 0:
        raise TileError(f"the margin cannot be negative ({margin_sites} sites, {margin_rows} rows)")
    problems = tile.problems()
    if problems:
        raise TileError(f"{tile.path}: " + "; ".join(problems))

    ox, oy = margin_sites * tile.site_w, margin_rows * tile.site_h
    cells = {}
    for ty in range(rows):
        for tx in range(cols):
            for s in sorted(tile.slots, key=lambda s: (s.y, s.x)):
                ct = tile.celltypes[s.type]
                row = ty * tile.height + s.y
                cname = f"T{tx}Y{ty}__{s.name}"
                cells[cname] = Cell(name=cname, type=s.type, role=ct.role,
                                    llx=ox + (tx * tile.width + s.x) * tile.site_w, lly=oy + row * tile.site_h,
                                    width=ct.width * tile.site_w, orient=orient(row), tx=tx, ty=ty, slot=s.name)
    # the gates of the fabric's clock tree are the tree's: no design is placed on them
    clock_plan = plan(tile, cols, rows)
    for gate in clock_plan.gates if clock_plan else ():
        cells[gate] = replace(cells[gate], role="clock")
    return Fabric(name=name or f"{tile.name}_{cols}x{rows}", tile=tile, cols=cols, rows=rows,
                  origin_x=ox, origin_y=oy, cells=cells, clock_plan=clock_plan)
