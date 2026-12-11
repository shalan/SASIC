"""The ``sasic`` command.

    sasic check  TILE.yaml                         is the tile description usable?
    sasic fabric TILE.yaml -o FABRIC.def           the fabric as a DEF: rows, cells and pins
                 [--cols N --rows M]               size in tiles (the description's own by default)
                 [--margin-sites S --margin-rows R] [--name NAME]
"""
from __future__ import annotations

import argparse
import sys

from . import __version__
from .defout import fabric_def
from .fabric import MARGIN_ROWS, MARGIN_SITES, build_fabric
from .pins import plan
from .tile import TileError, load_tile


def cmd_check(a) -> int:
    tile = load_tile(a.tile)
    problems = tile.problems()
    for p in problems:
        print(f"{a.tile}: {p}", file=sys.stderr)
    if problems:
        return 1
    counts = ", ".join(f"{n} {name}" for name, n in sorted(tile.count().items()) if n)
    print(f"{tile.name}: {tile.width} sites x {tile.height} rows, {len(tile.slots)} cells ({counts})")
    return 0


def cmd_fabric(a) -> int:
    tile = load_tile(a.tile)
    fabric = build_fabric(tile, a.cols, a.rows, margin_sites=a.margin_sites, margin_rows=a.margin_rows, name=a.name)
    pins = plan(fabric.die_w, fabric.die_h)
    with open(a.out, "w") as f:
        f.write(fabric_def(fabric, pins))
    roles = ", ".join(f"{n} {role}" for role, n in sorted(fabric.count().items()))
    print(f"{fabric.name}: {fabric.cols} x {fabric.rows} tiles, "
          f"die {fabric.die_w / tile.dbu:.3f} x {fabric.die_h / tile.dbu:.3f} um, "
          f"{len(fabric.cells)} cells ({roles}), {len(fabric.site_rows())} rows, {len(pins)} pins -> {a.out}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="sasic", description="Structured-ASIC fabrics on SKY130.")
    ap.add_argument("--version", action="version", version=f"sasic {__version__}")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="check a tile description")
    p.add_argument("tile", help="tile description (YAML)")
    p.set_defaults(fn=cmd_check)

    p = sub.add_parser("fabric", help="write a fabric as a DEF")
    p.add_argument("tile", help="tile description (YAML)")
    p.add_argument("-o", "--out", required=True, help="the DEF to write")
    p.add_argument("--cols", type=int, help="tiles across (default: the description's tiles_x)")
    p.add_argument("--rows", type=int, help="tiles up (default: the description's tiles_y)")
    p.add_argument("--margin-sites", type=int, default=MARGIN_SITES,
                   help=f"margin left and right of the cells, in sites (default {MARGIN_SITES})")
    p.add_argument("--margin-rows", type=int, default=MARGIN_ROWS,
                   help=f"margin below and above the cells, in rows (default {MARGIN_ROWS})")
    p.add_argument("--name", help="the DEF's design name (default: <tile>_<cols>x<rows>)")
    p.set_defaults(fn=cmd_fabric)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (TileError, ValueError, OSError) as e:
        # a bad input is the user's to fix: say what and where, without a traceback
        print(f"sasic: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
