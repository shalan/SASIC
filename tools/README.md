# SASIC Tools

Scripts for the Sky130 Structured ASIC flow: synthesis, placement, visualization and reporting. Fabrics
themselves (cells, rows, pins) are built by the `sasic` command, see below.

## Flow Overview

```
fabric.yaml ─┬─► sasic fabric ──► fabric.def (rows, cells, pins)
             └─► draw-tile.py ──► tile.png

design.v ────► synth.py ──► mapped.json ──► place.py ──► placement.yaml
                                                │
                                                ├──► visualize_placement.py
                                                └──► placement.def
```

## Core Tools

### synth.py — Yosys Synthesis Wrapper

Maps RTL to the fabric cell library using Yosys + ABC, then checks resource capacity.

```bash
python3 tools/synth.py \
  -d designs/src/arith.v \
  -t sasic_top \
  -l fabric/fabric_11x66.lib \
  -m tech/techmap_2.v \
  --fabric fabric/fabric_11x66.yaml \
  -o designs/synth/arith_11x66 \
  --flatten -v

# SystemVerilog designs
python3 tools/synth.py -d designs/src/tt_warp.sv ... --sv
```

**Key flags:**
| Flag | Description |
|------|-------------|
| `-d/--design` | Input Verilog/SV file(s) |
| `-t/--top` | Top module name |
| `-l/--liberty` | Fabric liberty file for ABC |
| `-m/--techmap` | Yosys techmap file |
| `--fabric` | Fabric YAML (for capacity checking) |
| `-o/--output` | Output base path |
| `--flatten` | Flatten hierarchy before synthesis |
| `--sv` | Enable SystemVerilog parsing |
| `--abc-mode` | `gate_default`, `area_basic`, `area_min` |
| `-D/--delay` | Target delay in ps |

**Outputs:** `{output}_mapped.json`, `{output}_mapped.v`, `{output}_mapped.blif`

**Exit codes:** 0 = success, 2 = capacity overflow, 3 = $lut detected (ABC failure)

---

### synthesize_all.sh — Batch Synthesis

Auto-discovers all `.v` and `.sv` designs in `designs/src/` and synthesizes each.

```bash
# Default fabric
./tools/synthesize_all.sh fabric_11x66

# NAND2-only fabric
./tools/synthesize_all.sh nand2_11x66
```

Per-design flags (e.g., `--sv` for SystemVerilog) are configured via the `DESIGN_FLAGS` associative array at the top of the script.

---

### place.py — Cell Placement (Greedy + Simulated Annealing)

Assigns synthesized netlist cells to pre-placed fabric cell positions, minimizing HPWL wirelength.

```bash
python3 tools/place.py \
  --netlist designs/synth/arith_11x66_mapped.json \
  --fabric-cells output/fabric_cells.yaml \
  --fabric-yaml fabric/fabric_11x66.yaml \
  --pins output/pins.yaml \
  --out-yaml output/arith/placement.yaml
```

**Algorithm:** Greedy initial assignment (I/O-connected cells first, then by connectivity), refined by Simulated Annealing with cell-cell and cell-empty swaps.

**Key flags:**
| Flag | Description |
|------|-------------|
| `--fabric-yaml` | Fabric definition YAML (for cell type resolution) |
| `--sa-iterations` | SA iterations (default: 10000) |
| `--tile-radius` | Swap radius in tiles (default: 3) |

---

### sasic — Fabric Generator

Installed with the repository (`pip install -e .`); the code is in `sasic/`.

```bash
sasic check  fabric/nand2_11x66.yaml
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 -o output/f10.def
```

| Flag | Description |
|------|-------------|
| `--cols`, `--rows` | Fabric size in tiles (default: `tiles_x`, `tiles_y` of the tile file) |
| `--margin-sites`, `--margin-rows` | Margin between die edge and cells, in sites and rows (default 10 and 2: 4.6 µm and 5.44 µm) |
| `--name` | DEF design name (default `<tile>_<cols>x<rows>`) |

`check` reports cells outside the tile, overlapping cells and empty sites. `fabric` writes one DEF:

- **Rows** alternate N and FS over the whole fabric, across tile boundaries too.
- **Cells** are named `T<col>Y<row>__<template_name>`, with `_0`, `_1`, … appended for a repeated entry, and are `FIXED`.
- **Pins** follow the `sasic_top` interface: groups 0–9 on the left edge (bottom to top), 10–19 on the top
  (left to right), 20–29 on the right (top to bottom), 30–39 on the bottom (right to left), `clk` in the middle
  of the bottom edge and `rst_n` in the middle of the top. Top and bottom pins are on met2 tracks, side pins on
  met3 tracks; `in`, `out` and `oeb` of a group are two tracks apart. A die too small to give every pin its own
  track is refused.

It replaces `gen_fabric_cells_by_tile.py`, `gen_pins_yaml.py`, `check_pin_tracks.py` and `check_pin_overlap.py`.
`place.py`, `draw-fp.py` and `visualize_placement.py` still read the `fabric_cells.yaml` and `pins.yaml` files
those scripts wrote, which nothing produces any more; they are due to be replaced.

---

## Visualization Tools

### draw-tile.py — Tile Layout Visualization

Renders a single tile from the fabric YAML as a color-coded PNG.

```bash
python3 tools/draw-tile.py fabric/fabric_11x66.yaml -o docs/tile_11x66.png
```

### draw-fp.py — Interactive Floorplan Viewer

Interactive viewer for pin placement with zoom/pan (mouse scroll, drag). Keyboard: `r` reset, `h` help, `q` quit.

```bash
python3 tools/draw-fp.py output/pins.yaml -o docs/floorplan.png
```

### visualize_placement.py — Placement Visualization

Shows placed cells on the fabric grid, color-coded by type.

```bash
python3 tools/visualize_placement.py \
  --placement output/arith/placement.yaml \
  --pins output/pins.yaml \
  --fabric fabric/fabric_11x66.yaml \
  --output docs/arith_placed.png
```

---

## Reporting Tools

### resource_report.py — Fabric Resource Report

Analyzes synthesized designs against fabric capacity. Loads all data from the fabric YAML.

```bash
# Report for a specific fabric
python3 tools/resource_report.py \
  --fabric fabric/fabric_11x66.yaml \
  --designs designs/synth/ \
  --suffix nand2_11x66

# Report for all designs (no suffix filter)
python3 tools/resource_report.py --fabric fabric/fabric_11x66.yaml
```

