# SASIC Tools

Scripts for the Sky130 Structured ASIC flow: synthesis, visualization and reporting. Fabrics (cells, rows,
pins) are built and designs are placed on them by the `sasic` command, see below.

## Flow Overview

```
fabric.yaml ─┬─► sasic fabric ──► fabric.def (rows, cells, pins, power grid)
             └─► draw-tile.py ──► tile.png

design.v ────► synth.py ──► mapped.json ──► sasic place ──► placement.json ─┬────────────────────────────────┬─► sasic def --tie ──► placed.def
                                                                            ├─► sasic clock ──► clock.json ───┤
                                                                            └─► sasic repair ──► repair.json ─┘

only when a timer finds hold failures in placed.def:
hold slacks ──► sasic hold ──► hold.json ──► sasic def --hold ──► placed.def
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

# A .sv file is read as SystemVerilog; --sv reads every file that way, whatever its name
python3 tools/synth.py -d designs/src/tt_warp.sv ...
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
| `--sv` | Read every file as SystemVerilog (`.sv` files are read that way without it) |
| `--abc-mode` | `gate_default`, `area_basic`, `area_min` |
| `-D/--delay` | Target delay in ps |

**Outputs:** `{output}_mapped.json`, `{output}_mapped.v`, `{output}_mapped.blif`

**Exit codes:** 0 = success, 2 = capacity overflow, 3 = $lut detected (ABC failure). A design with too many
cells of one type still passes when the tile lets another type stand in for it and that one has room; the
check then says `OK with stand-ins` and lists them.

`synthesis.log` and `techmap_whitelist.v` are written to the directory `synth.py` runs in.

---

### synthesize_all.sh — Batch Synthesis

Auto-discovers all `.v` and `.sv` designs in `designs/src/` and synthesizes each.

```bash
# NAND2-only fabric (the default)
./tools/synthesize_all.sh

# Mixed-gate fabric
./tools/synthesize_all.sh fabric_11x66

# NAND2 tile with the smaller flip-flop
./tools/synthesize_all.sh nand2b_11x66
```

A `.sv` file is synthesized as SystemVerilog. Flags another design needs go in the `design_flags` function at
the top of the script. The summary gives each design as `OK`, `OVER` (it synthesizes but needs more cells of
some type than the fabric has) or `FAIL`, and the script exits with 1 only when a design failed. It runs under
the bash 3.2 that macOS ships.

---

### sasic — Fabrics, Placement, Clock Tree, Repair and Hold Padding

Installed with the repository (`pip install -e .`); the code is in `sasic/`.

```bash
sasic check  fabric/nand2_11x66.yaml
sasic fabric fabric/nand2_11x66.yaml --cols 10 --rows 10 -o output/f10.def
```

| Flag | Description |
|------|-------------|
| `--cols`, `--rows` | Fabric size in tiles (default: `tiles_x`, `tiles_y` of the tile file) |
| `--margin-sites`, `--margin-rows` | Margin between die edge and cells, in sites and rows (default 10 and 2: 4.6 µm and 5.44 µm) |
| `--rings` | Make the margin at least what the power grid's rings need (16 sites and 3 rows: 7.36 µm and 8.16 µm), so that they are drawn |
| `--no-power` | Leave the power grid out of the DEF |
| `--name` | DEF design name (default `<tile>_<cols>x<rows>`) |

`check` reports cells outside the tile, overlapping cells and empty sites, and a power grid that cannot be drawn
or has its two nets too close. `fabric` writes one DEF:

- **Rows** alternate N and FS over the whole fabric, across tile boundaries too.
- **Cells** are named `T<col>Y<row>__<template_name>`, with `_0`, `_1`, … appended for a repeated entry, and are `FIXED`.
- **Pins** follow the `sasic_top` interface: groups 0–9 on the left edge (bottom to top), 10–19 on the top
  (left to right), 20–29 on the right (top to bottom), 30–39 on the bottom (right to left), `clk` in the middle
  of the bottom edge and `rst_n` in the middle of the top. Top and bottom pins are on met2 tracks, side pins on
  met3 tracks; `in`, `out` and `oeb` of a group are two tracks apart. A pin is 0.28 × 0.6 µm on met2 and
  0.3 × 0.8 µm on met3, the least area its layer allows or more. A die too small to give every pin its own
  track is refused.
- **Power grid**, when the tile file has a `power` section: the vias it uses (`VIAS`), a `VPWR` and a `VGND` pin
  on its top layer, and both nets in `SPECIALNETS`, on every cell's supply pins and with all of the grid's metal.

The grid is the fabric's, the same for every design on it:

```yaml
power:
  nets:       { power: VPWR, ground: VGND }
  pins:       { power: [VPWR, VPB], ground: [VGND, VNB] }
  rails:      { layer: met1, width: 0.48 }
  vertical:   { layer: met4, width: 1.6, power: [16.10], ground: [0.92] }
  horizontal: { layer: met5, width: 1.6, power: [22.44], ground: [7.48] }
  ring:       { width: 1.6, spacing: 1.7, core_offset: 1.5, die_offset: 0.8 }
```

| Key | Meaning |
|-----|---------|
| `nets`, `pins` | The two supply nets, and the cells' pins that go on each |
| `rails` | A rail along every row boundary, on the cells' own: ground under a row that faces N, power under one that faces FS |
| `vertical` | Straps in every tile, by their centre in microns from the tile's left edge. Each is joined to every rail of its net by a stack of vias |
| `horizontal` | Optional. Straps by their centre from the tile's bottom edge, joined to the vertical ones of their net where they cross |
| `ring` | Optional. Two rings around the cells, ground inside and power outside, `core_offset` from the cells, `spacing` apart and at least `die_offset` from the die's edge; sides on the vertical straps' layer, top and bottom on the horizontal straps'. Every strap runs on to the ring of its net |

The rings are drawn when the margin has room for them, which `--rings` sees to; on a fabric with the default
margin the straps end at the edge of the cells instead, and the summary line says so. The vias are the ones
OpenROAD's grid generator cuts for the same crossings. The tiles in `fabric/` have the same grid: straps
half a tile apart in both directions (15.18 µm and 14.96 µm).

What each cell type is, the tile file says in `cell_definitions`:

| Key | Meaning |
|-----|---------|
| `width_sites` | The cell's width |
| `role` | `logic` (the default): a design is mapped onto it. `clock`: kept for the clock tree. `infra`: taps, decaps, the scan gate |
| `pins` | The signal pins: `input`, `output`, or `hi` / `lo` for the constant outputs of a tie cell |
| `tie_off` | The level an input is held at when nothing drives it, `lo` unless given (`tie_off: { A: hi }`) |
| `buffer` | `true` on the one cell type whose spare cells repeat nets with too many loads |
| `max_fanout` | A lower fanout limit for a cell too weak for the general one |
| `stands_in` | A type this cell can take the place of, with each of this cell's pins given the pin of that type it is, or `hi` / `lo` to hold it: `stands_in: { sky130_fd_sc_hd__inv_2: { A: A, B: hi, Y: Y } }` on the NAND2 |

```bash
sasic place fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json --cols 10 --rows 10 \
  -o output/arith.place.json
sasic clock fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  -o output/arith.clock.json
sasic repair fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  -o output/arith.repair.json
sasic def   fabric/nand2_11x66.yaml designs/synth/arith_nand2_11x66_mapped.json output/arith.place.json \
  --clock output/arith.clock.json --repair output/arith.repair.json --tie -o output/arith.def
```

| Flag (`place`) | Description |
|------|-------------|
| `--cols`, `--rows`, `--margin-sites`, `--margin-rows`, `--rings` | The fabric, as for `fabric`; recorded in the placement, where `def` reads it |
| `--top` | The design's module (default: the one Yosys marked as top) |
| `--seed` | Seed of the annealer's random moves (default 1) |
| `--effort` | Annealing moves per cell of the design (default 1000); 0 keeps the first placement |
| `--seconds` | Anneal for this long instead; the result then depends on the machine |

`place` reads the Yosys JSON netlist `synth.py` writes and puts every cell of the design on a free logic cell
of the fabric of its own type.

**Netlists.** Every command that takes a netlist reads Yosys JSON (`write_json`), or structural Verilog when the
file's name ends in `.v`, `.vg` or `.sv`: one flat module of cell instances with named connections (`.A(n1)`),
wires and `assign` between nets, as `write_verilog` of Yosys or OpenROAD writes it. Vectors, bit and part
selects, concatenations and escaped names are read. Anything that is logic rather than wiring (`always`,
operators, gate primitives, connections by position, instances of other modules) is refused with its line;
so is a constant on a pin, which has to come from a tie cell (`hilomap`). The clock, repair and hold files name
cells, so give every command the same netlist file: Yosys numbers its cells anew in the `_mapped.v` it writes
(`write_verilog -norename` keeps the names of the JSON).

`place` works like this:

- **Fit.** Every port of the design has to be a fabric pin of the same direction, and the fabric needs as many
  cells of each type as the design. Otherwise nothing is written and the message says what is short.
- **Stand-ins.** A design with more cells of a type than the fabric has still fits when the tile file lets
  another type stand in for it (`stands_in`) and that one has room. The short type gives cells away, the first
  by name, until it is no fuller than the type that takes them. Those cells then have the stand-in's type and
  pins, and their held inputs are on a constant net of the design (`stand_in_hi`, from a tie cell `stand_in_tie`
  added to it, when it has none), which `def --tie` holds tile by tile. The summary line says how many went
  where ("253 inv_2 on nand2_2 cells"), and the placement records them under `stand_ins`, so every later command
  sees the design as it was placed. A design that fits as it is gets none.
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

| Flag (`repair`) | Description |
|------|-------------|
| `--max-fanout` | Loads one driver sees at most before its net is repeated (default 16) |
| `--top` | The design's module (default: the one Yosys marked as top) |

`repair` cuts every net with too many loads into a tree of spare buffers, so that no driver switches more than
it can:

- **Limit.** `--max-fanout`, or the `max_fanout` of the driver's cell type in the tile file when that is lower
  (8 for a flip-flop). The clock is left to the clock tree, and a net a tie cell holds is left as it is.
- **Buffers.** The cells of the type marked `buffer: true` in the tile file that the placement left free. The
  loads are grouped by where they are and each buffer goes to a free cell near its group, as for the clock tree.
  Every load of a repaired net ends up behind the same number of buffers.
- **Order.** The widest nets first. A net that would need more buffers than are left is reported and left.
- **Output.** A JSON file: for each net that was cut, its pieces, each a list of `[cell, pin]` with the driver
  first. A buffer is named by its fabric cell. The netlist and the placement are not changed.

| Flag (`def`) | Description |
|------|-------------|
| `--clock` | The clock tree `sasic clock` wrote |
| `--repair` | The repair `sasic repair` wrote |
| `--hold` | The padding `sasic hold` wrote |
| `--tie` | Hold every input nothing drives high or low, from a tie cell of its tile |
| `--no-power` | Leave the power grid out of the DEF |
| `--top` | The design's module (default: the one Yosys marked as top) |

`def` writes the fabric's DEF, power grid included, with the design's instance names on the cells it uses and a
`NETS` section. A design with a net named as one of the supply nets is refused.
Cells the design does not use keep their fabric names and are connected to nothing. With `--clock`, the clock
net is cut at the tree's buffers: the pin's net keeps its name and ends at the first buffers, and each buffer
drives a net named after the clock net and the buffer, such as `clk_T8Y5__R5_CB`. With `--repair`, each net
the repair cut is written as its pieces, named the same way (`rst_n_T2Y5__R2_B2R`).

With `--tie`, no input is left open. An input nothing drives has no defined voltage: its cell can draw current
through both its transistors, and its output is unknown. On a fabric most cells are spare, so most inputs are
open (18,307 of them for `arith` on 10 × 10 tiles). Each is put on a net `tie_hi_<tie cell>` or
`tie_lo_<tie cell>`:

- **Level.** `lo`, unless the cell type's `tie_off` in the tile file says `hi`. The tiles give the level each
  cell leaks least at: a buffer's input high, an unused flip-flop held in reset with its clock low.
- **Tie cells.** The cell types with a `hi` or `lo` pin (`conb_1`). A tie wire never leaves its tile: each input
  goes to the nearest tie output of its tile that has room (32 inputs an output), a free output before one the
  design already uses for a constant.
- **The design's constants.** A load of a constant net that sits in another tile than its tie cell is taken off
  the net and held, at the same level, by a tie cell of its own tile. The design's tie cell keeps the loads in
  its own tile and its ports.
- **Too few.** A tile whose tie cells cannot hold its open inputs is an error. The tiles in `fabric/` have
  eleven tie cells, one a row, which is enough for a tile with nothing placed on it.

**A picture.** `sasic draw` writes the placement as an SVG, which any browser opens and which needs no
library to make:

```bash
sasic draw fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json \
  --clock output/6502.clock.json --repair output/6502.repair.json -o output/6502.svg
```

Each tile is a grey field with the design's cells on it; the fabric cells left free are not drawn one by one.
`--clock` adds the clock tree, a line from each driver to what it drives, and its buffers; `--repair` and
`--hold` add the buffers they took. The pins the design uses are marked on the die's edge. Pointing at a cell
or a pin shows its name, and the legend counts what is drawn. The colours follow the viewer's light or dark
setting.

**Hold padding.** A flip-flop fails hold when its data changes too soon after the clock edge. Whether one does
is for a timer to say, with the clock tree and the wires in: `sasic` has no timer. Give `sasic hold` the
timer's answer and it puts spare buffers between each failing endpoint and its net:

```bash
sasic hold fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json sta.log \
  --repair output/6502.repair.json -o output/6502.hold.json
sasic def  fabric/nand2_11x66.yaml designs/synth/6502_nand2_11x66_mapped.json output/6502.place.json \
  --clock output/6502.clock.json --repair output/6502.repair.json --hold output/6502.hold.json --tie \
  -o output/6502.def
```

- **The slacks.** A text file with an endpoint and its hold slack in ns to a line (`cpu.pc_reg/D -0.089`);
  lines that begin with `#` are skipped. A log works as it is when it has lines of the form
  `@@ hold_violation ENDPOINT SLACK`: only those are read. OpenROAD writes instance names without the
  backslashes Yosys gives them, so names are compared without backslashes.
- **How many buffers.** Enough to bring the endpoint up to `--margin` (0 ns) at `--per-buffer` ns each (0.1),
  `--max-buffers` at most (8).
- **Which buffers.** The free buffer cells nearest the endpoint; the worst endpoint chooses first. Give
  `--repair` when the DEF has one: its buffers are not free. Only the endpoint is slowed; the other loads of
  its net see what they saw.
- **What is left.** An endpoint that is not a driven input of one of the design's cells, one on the clock, and
  one there is no free buffer for are reported and left.
- **A second pass.** What a buffer adds is an estimate, so time the padded DEF again. If endpoints still fail,
  give their slacks with `--add HOLD.json`: the new buffers come on top of the ones the file has.
- **Output.** A JSON file: each endpoint as cell and pin, with its buffers in the order the signal passes them.
  In the DEF each buffer drives a net named after the net it pads and the buffer, like a repair's pieces.

`sasic` replaces `gen_fabric_cells_by_tile.py`, `gen_pins_yaml.py`, `check_pin_tracks.py`,
`check_pin_overlap.py` and `place.py`. `visualize_placement.py` read `place.py`'s output and is gone with it;
`sasic draw` draws a placement now. `draw-fp.py` still reads the `pins.yaml` the old pin script
wrote, which nothing produces any more.

---

## Visualization Tools

### draw-tile.py — Tile Layout Visualization

Renders a single tile from the fabric YAML as a color-coded PNG.

```bash
python3 tools/draw-tile.py fabric/fabric_11x66.yaml -o docs/tile_11x66.png
python3 tools/draw-tile.py fabric/nand2b_11x66.yaml -o docs/tile_nand2b_11x66.png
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

### tile_mix.py — Tiles a Design Needs, and a Better Mix

For every design synthesized for a tile it gives the tiles the design needs, the cell type that sets that
number and how much of those tiles' logic area the design then uses. Stand-ins count as `sasic place` uses
them. Several tiles are compared by the geometric mean over the designs all of them have a netlist for.

```bash
./tools/synthesize_all.sh nand2_11x66 && ./tools/synthesize_all.sh nand2b_11x66
python3 tools/tile_mix.py fabric/nand2_11x66.yaml fabric/nand2b_11x66.yaml --live
```

```
design                                     nand2_11x66                      nand2b_11x66
                        tiles       runs out of   used    tiles       runs out of   used
6502                     35.8     inv_2+nand2_2    78%     32.5     nand2_2+inv_2    81%
frv32_soc               726.5           dfbbp_1    84%    645.8           dfrtp_1    84%
...
tiles needed relative to nand2_11x66, geometric mean over 15 designs, cells that drive nothing left out: nand2_11x66 1.00, nand2b_11x66 0.90
```

| Option | |
|--------|---|
| `--synth DIR` | where the mapped netlists are (`designs/synth`) |
| `--live` | leave out cells whose outputs go nowhere. Synthesis leaves buffers like that (268 of the 335 in `tt_spi_pwm` on `nand2_11x66`); `sasic place` gives each a cell all the same |
| `--search` | look for a better mix of the first tile's own cell types within the sites its logic cells take now |

`inv_2+nand2_2` means the two together: every inverter and every NAND gate of that many tiles is in use, some
NAND gates as inverters. The number is a count of cells: it says nothing of routing or timing, and `--search`
does not check that its mix can be laid out in rows. Flow guide, section 1.5.
