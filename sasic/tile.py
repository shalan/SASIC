"""A fabric tile: the fixed arrangement of cells that is repeated to make a fabric, read from its YAML description.

The description (see ``fabric/*.yaml``) has four parts::

    fabric_info:      technology, site size in microns, database units per micron, site name
    fabric_layout:    how many tiles the fabric has by default (tiles_x, tiles_y)
    cell_definitions: each cell type's width in sites and its role (logic, clock or infra); a clock cell also
                      names its pins, as ``pins: { A: input, X: output }``
    tile_definition:  the tile's size in sites and rows, and its cells

A cell entry may carry ``repeat`` and ``spacing``: it then stands for ``repeat`` cells ``spacing`` sites apart,
named ``<template_name>_0``, ``<template_name>_1`` and so on.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

import yaml

# what a cell type is for: logic is what a design is mapped onto, clock is kept for the clock tree,
# infra (taps, decaps, the scan gate) is never given to a design
ROLES = ("logic", "clock", "infra")
DEFAULT_SITE = "unithd"


class TileError(ValueError):
    """A tile description that cannot be used; the message names the file and what is wrong in it."""


@dataclass(frozen=True)
class CellType:
    name: str
    width: int  # sites
    role: str
    pins: dict[str, str] = field(default_factory=dict)  # pin -> input or output, where the description says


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
        if not isinstance(pins, dict) or any(v not in ("input", "output") for v in pins.values()):
            raise TileError(f"{path}: {where}pins must map each pin to input or output, not {pins!r}")
        celltypes[name] = CellType(name, width, role, {str(k): v for k, v in pins.items()})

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
                celltypes=celltypes, slots=tuple(slots))
