"""What the pins and the power grid need to know of the technology: the metal layers, the least area and spacing
of a shape on each, and how a via between two of them is cut.

The figures are SKY130's (sky130_fd_sc_hd technology LEF), in nanometres, which are also the database units of
the tiles in ``fabric/``. A via is a ``VIARULE GENERATE`` array: square cuts ``cut`` wide and ``space`` apart, and
metal past the outermost cuts on both layers. The enclosures are (along x, along y) for an array longer in x than
in y, the pair OpenROAD's grid generator chooses there; for an array longer in y they trade places.
"""
from __future__ import annotations

from dataclasses import dataclass

# bottom to top; a via joins two neighbours
METALS = ("met1", "met2", "met3", "met4", "met5")
# the least gap between two wires of a layer that are both under 3 um wide
SPACING = {"met1": 140, "met2": 140, "met3": 300, "met4": 300, "met5": 1600}
# the least area of a shape on a layer, in square nanometres
AREA = {"met1": 83_000, "met2": 67_600, "met3": 240_000, "met4": 240_000, "met5": 4_000_000}


@dataclass(frozen=True)
class ViaRule:
    rule: str  # the VIARULE of the technology LEF
    cut_layer: str
    cut: int
    space: int
    below: tuple[int, int]  # enclosure on the lower metal
    above: tuple[int, int]  # enclosure on the upper metal


# VIAS[i] joins METALS[i] and METALS[i + 1]
VIAS = (
    ViaRule("M1M2_PR", "via", 150, 170, (85, 55), (55, 85)),
    ViaRule("M2M3_PR", "via2", 200, 200, (40, 85), (65, 65)),
    ViaRule("M3M4_PR", "via3", 200, 200, (90, 60), (65, 65)),
    ViaRule("M4M5_PR", "via4", 800, 800, (190, 190), (310, 310)),
)
