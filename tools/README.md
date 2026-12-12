# SASIC Tools

Scripts for the Sky130 Structured ASIC flow: synthesis, visualization and reporting. Fabrics (cells, rows,
pins) are built and designs are placed on them by the `sasic` command, see below.

## Flow Overview

```
fabric.yaml ─┬─► sasic fabric ──► fabric.def (rows, cells, pins)
             └─► draw-tile.py ──► tile.png

design.v ────► synth.py ──► mapped.json ──► sasic place ──► placement.json ─┬──────────────────────────────┬─► sasic def ──► placed.def
                                                                            └─► sasic clock ──► clock.json ─┘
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

### sasic — Fabrics, Placement and Clock Tree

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

```bash
sasic place fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json --cols 10 --rows 10 \
  -o output/arith.place.json
sasic clock fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  -o output/arith.clock.json
sasic def   fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  --clock output/arith.clock.json -o output/arith.def
```

| Flag (`place`) | Description |
|------|-------------|
| `--cols`, `--rows`, `--margin-sites`, `--margin-rows` | The fabric, as for `fabric`; recorded in the placement, where `def` reads it |
| `--top` | The design's module (default: the one Yosys marked as top) |
| `--seed` | Seed of the annealer's random moves (default 1) |
| `--effort` | Annealing moves per cell of the design (default 1000); 0 keeps the first placement |
| `--seconds` | Anneal for this long instead; the result then depends on the machine |

`place` reads the Yosys JSON netlist `synth.py` writes and puts every cell of the design on a free logic cell
of the fabric of its own type:

- **Fit.** Every port of the design has to be a fabric pin of the same direction, and the fabric needs as many
  cells of each type as the design. Otherwise nothing is written and the message says what is short.
- **Start.** Cells are taken breadth first from the pins inwards, each to the free fabric cell nearest what it
  is already connected to.
- **Annealing.** Moves and swaps inside a window of tiles that shrinks as fewer are accepted, on VPR's
  temperature schedule. The cost is the half-perimeter wirelength of every net but the clock.
- **Spreading.** No tile takes more of the design than half its logic cells (or 1.2 times the average).
- **Repeatable.** The same netlist, fabric, seed and effort give the same placement again.

| Flag (`clock`) | Description |
|------|-------------|
| `--fanout` | Loads one buffer, or the clock pin, drives at most (default 16) |
| `--max-skew`, `--max-latency` | Limits on the tree's skew and latency, as lengths of wire in microns (default: none) |
| `--buffer-delay` | What a buffer adds to the latency, as a length of wire in microns (default 0) |
| `--top` | The design's module (default: the one Yosys marked as top) |

`clock` builds the clock tree of a placed design from the fabric's clock buffers (the cell types with
`role: clock` in the tile file, which also names their pins: `pins: { A: input, X: output }`):

- **Shape.** Every cell on the clock is reached from the clock pin through the same number of buffers, and
  nothing drives more than `--fanout` loads. The number of levels is the fewest that reaches every cell.
- **Buffers.** Two groupings are tried, one cutting the cells in halves from the top and one clustering them
  from the bottom. Each buffer then goes to a free clock cell near what it drives, and single buffers are moved
  while that evens out the paths.
- **Model.** Latency is the length of wire from the pin, between cell centres; skew is the longest less the
  shortest. It is a guide: timing analysis of the placed DEF with a propagated clock gives the real figures.
- **Limits.** With `--max-skew` or `--max-latency`, cells at the extremes are moved between buffers to meet
  them. A limit that is missed is a warning, and the tree is still written.
- **Output.** A JSON file: for the clock pin and for each buffer used (by its fabric cell), what it drives.

`def` writes the fabric's DEF with the design's instance names on the cells it uses and a `NETS` section.
Cells the design does not use keep their fabric names and are connected to nothing. With `--clock`, the clock
net is cut at the tree's buffers: the pin's net keeps its name and ends at the first buffers, and each buffer
drives a net named after the clock net and the buffer, such as `clk_T8Y5__R5_CB`. Buffers the tree does not use
stay unconnected.

`sasic` replaces `gen_fabric_cells_by_tile.py`, `gen_pins_yaml.py`, `check_pin_tracks.py`,
`check_pin_overlap.py` and `place.py`. `visualize_placement.py` read `place.py`'s output and is gone with it;
`sasic` draws no picture of a placement yet. `draw-fp.py` still reads the `pins.yaml` the old pin script
wrote, which nothing produces any more.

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

