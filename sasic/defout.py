"""The fabric as a DEF: die, rows, every cell fixed in its place, and the pins."""
from __future__ import annotations

from .fabric import Fabric
from .pins import Pin


def fabric_def(fabric: Fabric, pins: list[Pin]) -> str:
    t = fabric.tile
    out = ["VERSION 5.8 ;", 'DIVIDERCHAR "/" ;', 'BUSBITCHARS "[]" ;', f"DESIGN {fabric.name} ;",
           f"UNITS DISTANCE MICRONS {t.dbu} ;", f"DIEAREA ( 0 0 ) ( {fabric.die_w} {fabric.die_h} ) ;"]
    for r in fabric.site_rows():
        out.append(f"ROW {r.name} {t.site_name} {r.x} {r.y} {r.orient} DO {r.sites} BY 1 STEP {t.site_w} 0 ;")
    out.append(f"COMPONENTS {len(fabric.cells)} ;")
    for c in fabric.cells.values():
        out.append(f"- {c.name} {c.type} + FIXED ( {c.llx} {c.lly} ) {c.orient} ;")
    out.append("END COMPONENTS")
    out.append(f"PINS {len(pins)} ;")
    for p in pins:
        x0, y0, x1, y1 = p.rect
        out.append(f"- {p.name} + NET {p.name} + DIRECTION {p.direction} + USE {p.use}")
        out.append(f"  + LAYER {p.layer} ( {x0} {y0} ) ( {x1} {y1} ) + FIXED ( {p.x} {p.y} ) N ;")
    out.append("END PINS")
    out.append("END DESIGN")
    return "\n".join(out) + "\n"
