"""A fabric tile: the fixed arrangement of cells that is repeated to make a fabric, read from its YAML description.

The description (see ``fabric/*.yaml``) has these parts::

    fabric_info:      technology, site size in microns, database units per micron, site name
    fabric_layout:    how many tiles the fabric has by default (tiles_x, tiles_y)
    cell_definitions: each cell type's width in sites, its role (logic, clock or infra) and its pins
    tile_definition:  the tile's size in sites and rows, and its cells
    power:            the power grid, when the fabric has one (see below)

A cell entry may carry ``repeat`` and ``spacing``: it then stands for ``repeat`` cells ``spacing`` sites apart,
named ``<template_name>_0``, ``<template_name>_1`` and so on.

A cell type's signal pins are given as ``pins: { A: input, B: input, Y: output }``. A pin that is always high or
always low is ``hi`` or ``lo`` (``pins: { HI: hi, LO: lo }``), which makes the type a tie cell. Three more keys
say how the type is used when a placed design is made fit to build:

    tie_off: { A: hi }   the level an input is held at when nothing drives it (``lo`` unless given)
    buffer: true         spare cells of this type repeat nets with too many loads (one type of a tile at most)
    max_fanout: 8        a cell of this type drives no more loads than this before its net is repeated

A logic cell can also be said to stand in for another type, for the designs that need more cells of that type
than the fabric has (see standin.py). Each of its inputs is given the pin of the other type that it takes the
place of, or the level it is held at; each output it uses, the output it takes the place of::

    sky130_fd_sc_hd__nand2_2: { ..., stands_in: { sky130_fd_sc_hd__inv_2: { A: A, B: hi, Y: Y } } }

The power grid has a rail along every row boundary, straps at the same places in every tile, and two rings around
the cells of the whole fabric. Distances are in microns, and a strap is placed by its
centre, measured from the tile's lower left corner::

    power:
      nets:       { power: VPWR, ground: VGND }
      pins:       { power: [VPWR, VPB], ground: [VGND, VNB] }      the cells' supply pins on each net
      rails:      { layer: met1, width: 0.48 }
      vertical:   { layer: met4, width: 1.6, power: [16.10], ground: [0.92] }
      horizontal: { layer: met5, width: 1.6, power: [22.44], ground: [7.48] }     optional
      ring:       { width: 1.6, spacing: 1.7, core_offset: 1.5, die_offset: 0.8 }  optional, needs both straps
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import yaml

from .tech import METALS

# what a cell type is for: logic is what a design is mapped onto, clock is kept for the clock tree,
# infra (taps, decaps, the scan gate) is never given to a design
ROLES = ("logic", "clock", "infra")
PIN_KINDS = ("input", "output", "hi", "lo")
LEVELS = ("hi", "lo")
DEFAULT_SITE = "unithd"


class TileError(ValueError):
    """A tile description that cannot be used; the message names the file and what is wrong in it."""


@dataclass(frozen=True)
class CellType:
    name: str
    width: int  # sites
    role: str
    pins: dict[str, str] = field(default_factory=dict)  # pin -> input, output, hi or lo
    tie_off: dict[str, str] = field(default_factory=dict)  # input -> hi or lo, for the inputs not held lo
    buffer: bool = False  # spare cells of this type repeat nets with too many loads
    max_fanout: int | None = None  # loads a cell of this type drives at most, when fewer than the general limit
    # the types this one can stand in for: type -> {a pin of this cell: the pin of that type it is, or hi or lo}
    stands_in: dict[str, dict[str, str]] = field(default_factory=dict)

    @property
    def inputs(self) -> dict[str, str]:
        """Each input and the level it is held at when nothing drives it."""
        return {p: self.tie_off.get(p, "lo") for p, kind in self.pins.items() if kind == "input"}

    @property
    def outputs(self) -> tuple[str, ...]:
        """The pins the cell drives, constant ones included."""
        return tuple(p for p, kind in self.pins.items() if kind != "input")

    def constant(self, level: str) -> str | None:
        """The pin that is always at this level (hi or lo), if the type has one."""
        return next((p for p, kind in self.pins.items() if kind == level), None)


@dataclass(frozen=True)
class Straps:
    """The straps of one direction in a tile: their layer, their width, and where their centres are, measured
    from the tile's left edge (vertical straps) or bottom edge (horizontal ones). Database units."""
    layer: str
    width: int
    power: tuple[int, ...]
    ground: tuple[int, ...]


@dataclass(frozen=True)
class Ring:
    """The two rings around the cells, ground inside and power outside: their width, the gap between them, the
    gap from the cells to the inner one, and the least gap from the outer one to the die's edge."""
    width: int
    spacing: int
    core_offset: int
    die_offset: int

    @property
    def reach(self) -> int:
        """How far from the cells the rings need the die to go."""
        return self.core_offset + 2 * self.width + self.spacing + self.die_offset


@dataclass(frozen=True)
class Power:
    power_net: str
    ground_net: str
    power_pins: tuple[str, ...]  # the cells' pins on the power net
    ground_pins: tuple[str, ...]
    rail_layer: str
    rail_width: int
    vertical: Straps
    horizontal: Straps | None
    ring: Ring | None


@dataclass(frozen=True)
class Gate:
    """A cell of the tile that lets the clock through or holds it: a two-input gate, by its name in the tile."""
    cell: str
    clock: str  # the input the clock is on
    enable: str  # the input a tie cell holds high (the clock runs) or low
    out: str


@dataclass(frozen=True)
class ClockTree:
    """A clock tree that is part of the fabric (fixedclock.py): the cells of a tile it is made of."""
    trunk: str  # the clock buffer the tree's upper levels use, in the tiles where a level has a buffer
    leaf: str  # the clock buffer that drives the tile's own cells
    leaf_gate: Gate  # in front of the leaf buffer
    block_gate: Gate  # in front of the trunk buffer of a block of tiles
    block: int  # tiles a side of a gated block, at most
    # the inputs of the tile's cells that are wired to its leaf buffer in every design, as (cell, pin): the
    # clock inputs of its flip-flops. None of them when a leaf buffer drives what each design puts on the clock
    loads: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Slot:
    """One cell of the tile: its name inside the tile, its type and where its lower left corner sits."""
    name: str
    type: str
    x: int  # site, from the tile's left edge
    y: int  # row, from the tile's bottom


@dataclass(frozen=True)
class Tile:
    name: str
    path: str
    technology: str
    site_name: str
    dbu: int  # database units per micron
    site_w: int  # database units
    site_h: int
    width: int  # sites
    height: int  # rows
    cols: int | None  # the fabric's default size in tiles, when the description gives one
    rows: int | None
    celltypes: dict[str, CellType]
    slots: tuple[Slot, ...]
    power: Power | None = None  # the power grid, when the description has one
    clock_tree: ClockTree | None = None  # the fabric's own clock tree, when the description has one

    def ring_margin(self) -> tuple[int, int] | None:
        """The margin, in sites and rows, that the rings need around the cells; None without rings."""
        if self.power is None or self.power.ring is None:
            return None
        reach = self.power.ring.reach
        return -(-reach // self.site_w), -(-reach // self.site_h)

    @property
    def buffer(self) -> CellType | None:
        """The cell type whose spare cells repeat nets, if the description marks one."""
        return next((ct for ct in self.celltypes.values() if ct.buffer), None)

    def count(self) -> dict[str, int]:
        """Cells of each type in one tile."""
        out = {name: 0 for name in self.celltypes}
        for s in self.slots:
            out[s.type] += 1
        return out

    def problems(self) -> list[str]:
        """What is wrong with the tile's geometry, one line each: a cell outside the tile, cells that overlap,
        or sites left empty (every row must be filled from edge to edge)."""
        out = []
        by_row: dict[int, list[tuple[int, int, str]]] = {}
        for s in self.slots:
            end = s.x + self.celltypes[s.type].width
            if not 0 <= s.y < self.height:
                out.append(f"{s.name}: row {s.y} is outside the tile's {self.height} rows")
                continue
            if s.x < 0 or end > self.width:
                out.append(f"{s.name}: sites {s.x}-{end - 1} run past the tile's {self.width} sites")
                continue
            by_row.setdefault(s.y, []).append((s.x, end, s.name))
        for y in range(self.height):
            at, last = 0, None
            for x, end, name in sorted(by_row.get(y, [])):
                if x < at:
                    out.append(f"row {y}: {name} (sites {x}-{end - 1}) overlaps {last}")
                elif x > at:
                    out.append(f"row {y}: sites {at}-{x - 1} are empty")
                if end > at:
                    at, last = end, f"{name} (sites {x}-{end - 1})"
            if at < self.width:
                out.append(f"row {y}: sites {at}-{self.width - 1} are empty")
        return out


def _need(node, key: str, where: str, path: str, kind=None):
    """node[key], or a TileError saying which key of which file is missing or of the wrong kind."""
    if not isinstance(node, dict) or key not in node:
        raise TileError(f"{path}: {where}{key} is missing")
    v = node[key]
    if kind is int and (isinstance(v, bool) or not isinstance(v, int)):
        raise TileError(f"{path}: {where}{key} must be a whole number, not {v!r}")
    if kind is dict and not isinstance(v, dict):
        raise TileError(f"{path}: {where}{key} must be a mapping")
    return v


def _dbu(microns, dbu: int, what: str, path: str) -> int:
    if isinstance(microns, bool) or not isinstance(microns, (int, float)) or microns <= 0:
        raise TileError(f"{path}: {what} must be a positive number of microns, not {microns!r}")
    v = microns * dbu
    if abs(v - round(v)) > 1e-6:
        raise TileError(f"{path}: {what} ({microns} um) is not a whole number of database units ({dbu} per micron)")
    return round(v)


def _names(node, key: str, where: str, path: str) -> tuple[str, ...]:
    v = _need(node, key, where, path)
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not v or not all(isinstance(x, str) and x for x in v):
        raise TileError(f"{path}: {where}{key} must be a name or a list of names, not {v!r}")
    return tuple(v)


def _layer(node, where: str, path: str) -> str:
    layer = _need(node, "layer", where, path)
    if layer not in METALS:
        raise TileError(f"{path}: {where}layer must be one of {', '.join(METALS)}, not {layer!r}")
    return layer


def _width(node, key: str, where: str, path: str, dbu: int) -> int:
    """a width in database units; it has to be even, so that the wire has a centre line"""
    w = _dbu(_need(node, key, where, path), dbu, where + key, path)
    if w % 2:
        raise TileError(f"{path}: {where}{key} must be an even number of database units, not {w}")
    return w


def _straps(node, where: str, path: str, dbu: int, span: int, across: str) -> Straps:
    if not isinstance(node, dict):
        raise TileError(f"{path}: {where[:-1]} must be a mapping")
    layer, width = _layer(node, where, path), _width(node, "width", where, path, dbu)
    at = {}
    for net in ("power", "ground"):
        v = node.get(net, [])
        if not isinstance(v, list):
            raise TileError(f"{path}: {where}{net} must be a list of positions in microns, not {v!r}")
        at[net] = tuple(sorted(_dbu(x, dbu, f"{where}{net}", path) for x in v))
    if not at["power"] or not at["ground"]:
        raise TileError(f"{path}: {where[:-1]} needs at least one power and one ground strap")
    every = sorted(at["power"] + at["ground"])
    if every[0] < 0 or every[-1] >= span:
        raise TileError(f"{path}: {where[:-1]}: a strap's centre must be inside the tile, from 0 to {span / dbu:g} um")
    # no strap may touch another, the first of the next tile included
    for a, b in zip(every, every[1:] + [every[0] + span]):
        if b - a <= width:
            raise TileError(f"{path}: {where[:-1]}: the straps at {a / dbu:g} and {(b % span) / dbu:g} um touch "
                            f"({width / dbu:g} um wide, the tile is {span / dbu:g} um {across})")
    return Straps(layer, width, at["power"], at["ground"])


def _power(doc, path: str, dbu: int, tile_w: int, tile_h: int) -> Power | None:
    node = doc.get("power")
    if node is None:
        return None
    if not isinstance(node, dict):
        raise TileError(f"{path}: power must be a mapping")
    nets = _need(node, "nets", "power.", path, dict)
    pins = _need(node, "pins", "power.", path, dict)
    rails = _need(node, "rails", "power.", path, dict)
    vertical = _straps(_need(node, "vertical", "power.", path), "power.vertical.", path, dbu, tile_w, "wide")
    horizontal = ring = None
    if "horizontal" in node:
        horizontal = _straps(node["horizontal"], "power.horizontal.", path, dbu, tile_h, "tall")
        if horizontal.layer == vertical.layer:
            raise TileError(f"{path}: power.horizontal.layer and power.vertical.layer are both {vertical.layer}")
    rail_layer = _layer(rails, "power.rails.", path)
    if METALS.index(rail_layer) >= METALS.index(vertical.layer):
        raise TileError(f"{path}: power.vertical.layer ({vertical.layer}) must be above the rails' ({rail_layer})")
    rail_width = _width(rails, "width", "power.rails.", path, dbu)
    if "ring" in node:
        r = node["ring"]
        if horizontal is None:
            raise TileError(f"{path}: power.ring needs power.horizontal: the rings' top and bottom sides are on its layer")
        if abs(METALS.index(horizontal.layer) - METALS.index(vertical.layer)) != 1:
            raise TileError(f"{path}: power.ring needs the straps on two neighbouring layers, "
                            f"not {vertical.layer} and {horizontal.layer}")
        ring = Ring(_width(r, "width", "power.ring.", path, dbu),
                    _dbu(_need(r, "spacing", "power.ring.", path), dbu, "power.ring.spacing", path),
                    _dbu(_need(r, "core_offset", "power.ring.", path), dbu, "power.ring.core_offset", path),
                    _dbu(_need(r, "die_offset", "power.ring.", path), dbu, "power.ring.die_offset", path))
    power_net, ground_net = (str(_need(nets, k, "power.nets.", path)) for k in ("power", "ground"))
    if power_net == ground_net:
        raise TileError(f"{path}: power.nets gives power and ground the same net, {power_net}")
    return Power(power_net, ground_net, _names(pins, "power", "power.pins.", path),
                 _names(pins, "ground", "power.pins.", path), rail_layer, rail_width, vertical, horizontal, ring)


def _clock_tree(doc, path: str, celltypes: dict[str, CellType], slots: list[Slot]) -> ClockTree | None:
    """The clock_tree section, checked against the tile's cells; None when the description has none."""
    node = doc.get("clock_tree")
    if node is None:
        return None
    if not isinstance(node, dict):
        raise TileError(f"{path}: clock_tree must be a mapping")
    by_name = {s.name: celltypes[s.type] for s in slots}

    def buffer(key):
        name = str(_need(node, key, "clock_tree.", path))
        ct = by_name.get(name)
        if ct is None:
            raise TileError(f"{path}: clock_tree.{key} names {name}, which is not a cell of the tile")
        if ct.role != "clock" or sorted(ct.pins.values()) != ["input", "output"]:
            raise TileError(f"{path}: clock_tree.{key} needs a clock cell with one input and one output, and "
                            f"{name} is a {ct.name}")
        return name

    def gate(key):
        d = _need(node, key, "clock_tree.", path, dict)
        where = f"clock_tree.{key}."
        name = str(_need(d, "cell", where, path))
        ct = by_name.get(name)
        if ct is None:
            raise TileError(f"{path}: {where}cell names {name}, which is not a cell of the tile")
        clock, enable = str(_need(d, "clock", where, path)), str(_need(d, "enable", where, path))
        if ct.role != "logic" or sorted(ct.inputs) != sorted({clock, enable}) or len(ct.outputs) != 1:
            raise TileError(f"{path}: {where}cell needs a logic cell with the two inputs {clock} and {enable} "
                            f"and one output, and {name} is a {ct.name}")
        return Gate(name, clock, enable, ct.outputs[0])

    trunk, leaf = buffer("trunk"), buffer("leaf")
    leaf_gate, block_gate = gate("leaf_gate"), gate("block_gate")
    if trunk == leaf or leaf_gate.cell == block_gate.cell:
        raise TileError(f"{path}: clock_tree gives one cell two jobs "
                        f"({trunk if trunk == leaf else leaf_gate.cell})")
    block = _need(node, "block", "clock_tree.", path, int)
    if isinstance(block, bool) or block < 2:
        raise TileError(f"{path}: clock_tree.block must be a whole number of at least 2, not {block!r}")
    loads = node.get("loads", {})
    if not isinstance(loads, dict):
        raise TileError(f"{path}: clock_tree.loads must be a mapping of cell types to their clock inputs")
    wired = []
    for name, pin in loads.items():
        ct = celltypes.get(str(name))
        if ct is None or ct.role != "logic" or str(pin) not in ct.inputs:
            raise TileError(f"{path}: clock_tree.loads.{name} needs a logic cell type of the tile and one of its "
                            f"inputs, not {pin!r}")
        cells = [s.name for s in slots if s.type == ct.name and s.name not in (leaf_gate.cell, block_gate.cell)]
        if not cells:
            raise TileError(f"{path}: clock_tree.loads.{name}: the tile has no cell of that type")
        wired += [(c, str(pin)) for c in cells]
    return ClockTree(trunk, leaf, leaf_gate, block_gate, block, tuple(wired))


def _stand_in(ct: CellType, other: str, celltypes: dict[str, CellType], path: str) -> None:
    """TileError unless ct, wired as its stands_in says, has every pin of the other type and no input left open"""
    where = f"cell_definitions.{ct.name}.stands_in.{other}"
    if other not in celltypes or other == ct.name:
        raise TileError(f"{path}: {where}: {other} is not another cell type in cell_definitions")
    them = celltypes[other]
    signal = lambda t: all(kind in ("input", "output") for kind in t.pins.values())
    if ct.role != "logic" or them.role != "logic" or not signal(ct) or not signal(them):
        raise TileError(f"{path}: {where}: both have to be logic cells with input and output pins only")
    taken = []
    for pin, kind in ct.pins.items():
        to = ct.stands_in[other].get(pin)
        if to is None and kind == "output":
            continue                      # an output nothing needs
        if to is None:
            raise TileError(f"{path}: {where} leaves the input {pin} out: give it a pin of {other}, or hi or lo")
        if to in LEVELS and kind == "input":
            continue
        if them.pins.get(to) != kind:
            raise TileError(f"{path}: {where}.{pin}: {to} is not an {kind} of {other}"
                            + (", nor hi or lo" if kind == "input" else ""))
        taken.append(to)
    stray = sorted(set(ct.stands_in[other]) - set(ct.pins))
    if stray:
        raise TileError(f"{path}: {where} names {stray[0]}, which is not a pin of {ct.name}")
    for pin, kind in them.pins.items():
        if pin not in taken:
            raise TileError(f"{path}: {where}: no pin stands for {other}'s {kind} {pin}")
        if kind == "output" and taken.count(pin) > 1:
            raise TileError(f"{path}: {where}: more than one output stands for {other}'s {pin}")


def load_tile(path: str) -> Tile:
    """The tile a YAML file describes. Raises TileError for a file that is not a tile description; geometry
    mistakes inside a well-formed one are reported by Tile.problems()."""
    try:
        with open(path) as f:
            doc = yaml.safe_load(f)
    except OSError as e:
        raise TileError(f"{path}: {e.strerror}") from e
    except yaml.YAMLError as e:
        raise TileError(f"{path}: not valid YAML: {e}") from e

    info = _need(doc, "fabric_info", "", path, dict)
    units = _need(info, "units", "fabric_info.", path)
    if isinstance(units, dict):
        units = _need(units, "database_units_per_micron", "fabric_info.units.", path)
    if isinstance(units, bool) or not isinstance(units, int) or units <= 0:
        raise TileError(f"{path}: fabric_info.units must be the database units per micron, not {units!r}")
    site = _need(info, "site_dimensions_um", "fabric_info.", path, dict)
    site_w = _dbu(_need(site, "width", "fabric_info.site_dimensions_um.", path), units, "site width", path)
    site_h = _dbu(_need(site, "height", "fabric_info.site_dimensions_um.", path), units, "site height", path)

    celltypes = {}
    for name, d in _need(doc, "cell_definitions", "", path, dict).items():
        where = f"cell_definitions.{name}."
        width = _need(d, "width_sites", where, path, int)
        role = d.get("role", "logic")
        if width <= 0:
            raise TileError(f"{path}: {where}width_sites must be positive, not {width}")
        if role not in ROLES:
            raise TileError(f"{path}: {where}role must be one of {', '.join(ROLES)}, not {role!r}")
        pins = d.get("pins", {})
        if not isinstance(pins, dict) or any(v not in PIN_KINDS for v in pins.values()):
            raise TileError(f"{path}: {where}pins must map each pin to input, output, hi or lo, not {pins!r}")
        pins = {str(k): v for k, v in pins.items()}
        tie_off = d.get("tie_off", {})
        if not isinstance(tie_off, dict) or any(v not in LEVELS for v in tie_off.values()):
            raise TileError(f"{path}: {where}tie_off must map inputs to hi or lo, not {tie_off!r}")
        tie_off = {str(k): v for k, v in tie_off.items()}
        stray = sorted(p for p in tie_off if pins.get(p) != "input")
        if stray:
            raise TileError(f"{path}: {where}tie_off names {stray[0]}, which is not an input in pins")
        buffer = d.get("buffer", False)
        if not isinstance(buffer, bool):
            raise TileError(f"{path}: {where}buffer must be true or false, not {buffer!r}")
        if buffer and (role != "logic" or sorted(pins.values()) != ["input", "output"]):
            raise TileError(f"{path}: {where}buffer needs a logic cell with one input and one output in pins")
        max_fanout = d.get("max_fanout")
        if max_fanout is not None and (isinstance(max_fanout, bool) or not isinstance(max_fanout, int) or max_fanout < 2):
            raise TileError(f"{path}: {where}max_fanout must be a whole number of at least 2, not {max_fanout!r}")
        stands_in = d.get("stands_in", {})
        if not isinstance(stands_in, dict) or any(not isinstance(m, dict) for m in stands_in.values()):
            raise TileError(f"{path}: {where}stands_in must map a cell type to this cell's pins, not {stands_in!r}")
        stands_in = {str(t): {str(k): str(v) for k, v in m.items()} for t, m in stands_in.items()}
        celltypes[name] = CellType(name, width, role, pins, tie_off, buffer, max_fanout, stands_in)
    for ct in celltypes.values():
        for other in ct.stands_in:
            _stand_in(ct, other, celltypes, path)
    buffers = sorted(name for name, ct in celltypes.items() if ct.buffer)
    if len(buffers) > 1:
        raise TileError(f"{path}: cell_definitions marks {len(buffers)} cell types as buffer "
                        f"({', '.join(buffers)}), one at most can be")

    tdef = _need(doc, "tile_definition", "", path, dict)
    dims = _need(tdef, "dimensions_sites", "tile_definition.", path, dict)
    width = _need(dims, "width", "tile_definition.dimensions_sites.", path, int)
    height = _need(dims, "height", "tile_definition.dimensions_sites.", path, int)
    if width <= 0 or height <= 0:
        raise TileError(f"{path}: tile_definition.dimensions_sites must be positive, not {width} x {height}")
    cells = _need(tdef, "cells", "tile_definition.", path)
    if not isinstance(cells, list) or not cells:
        raise TileError(f"{path}: tile_definition.cells must be a list of cells")

    slots, seen = [], set()
    for i, c in enumerate(cells):
        where = f"tile_definition.cells[{i}]."
        tname = _need(c, "template_name", where, path)
        where = f"tile_definition.cells[{i}] ({tname})."
        typ = _need(c, "cell_type", where, path)
        if typ not in celltypes:
            raise TileError(f"{path}: {where}cell_type {typ} is not in cell_definitions")
        origin = _need(c, "origin_sites", where, path, dict)
        x = _need(origin, "x", where + "origin_sites.", path, int)
        y = _need(origin, "y", where + "origin_sites.", path, int)
        repeat = c.get("repeat", 1)
        spacing = c.get("spacing", celltypes[typ].width)
        for key, v in (("repeat", repeat), ("spacing", spacing)):
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise TileError(f"{path}: {where}{key} must be a whole number of at least 1, not {v!r}")
        for k in range(repeat):
            # a cell that is not repeated keeps its template name as it is
            name = f"{tname}_{k}" if repeat > 1 else str(tname)
            if name in seen:
                raise TileError(f"{path}: {where[:-1]} gives the name {name} to a second cell")
            seen.add(name)
            slots.append(Slot(name, typ, x + k * spacing, y))

    layout = doc.get("fabric_layout") or {}
    cols = _need(layout, "tiles_x", "fabric_layout.", path, int) if layout else None
    rows = _need(layout, "tiles_y", "fabric_layout.", path, int) if layout else None
    return Tile(name=os.path.splitext(os.path.basename(path))[0], path=path,
                technology=str(info.get("technology", "")), site_name=str(info.get("site_name", DEFAULT_SITE)),
                dbu=units, site_w=site_w, site_h=site_h, width=width, height=height, cols=cols, rows=rows,
                celltypes=celltypes, slots=tuple(slots),
                power=_power(doc, path, units, width * site_w, height * site_h),
                clock_tree=_clock_tree(doc, path, celltypes, slots))
