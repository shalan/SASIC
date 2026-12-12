SRC_DIR      = designs/src
SYNTH_DIR    = designs/synth

.PHONY: all synth clean fabric place test gen-tile-images

all: synth

synth:
	./tools/synthesize_all.sh

# Build a fabric DEF (rows, cells, pins, power grid) from a tile description
# Usage: make fabric FABRIC=fabric/nand2_11x66.yaml [COLS=10 ROWS=10] [RINGS=1]
# RINGS=1 widens the margin to what the power grid's rings need, here and in make place
fabric:
	@test -n "$(FABRIC)" || (echo "Usage: make fabric FABRIC=fabric/<name>.yaml [COLS=n ROWS=m] [RINGS=1]" && exit 1)
	@mkdir -p output
	python3 -m sasic fabric $(FABRIC) $(if $(COLS),--cols $(COLS)) $(if $(ROWS),--rows $(ROWS)) $(if $(RINGS),--rings) \
		-o output/$(notdir $(basename $(FABRIC))).def

# Place a synthesized design, build its clock tree, repeat its widest nets, write the placed fabric as a DEF
# with every open input tied, and draw a picture of it
# Usage: make place DESIGN=arith [FABRIC=fabric/nand2_11x66.yaml COLS=10 ROWS=10] [RINGS=1]
PLACE_FABRIC = $(or $(FABRIC),fabric/nand2_11x66.yaml)
place:
	@test -n "$(DESIGN)" || (echo "Usage: make place DESIGN=<name> [FABRIC=fabric/<name>.yaml COLS=n ROWS=m] [RINGS=1]" && exit 1)
	@mkdir -p output
	python3 -m sasic place $(PLACE_FABRIC) $(SYNTH_DIR)/$(DESIGN)_$(notdir $(basename $(PLACE_FABRIC)))_mapped.json \
		$(if $(COLS),--cols $(COLS)) $(if $(ROWS),--rows $(ROWS)) $(if $(RINGS),--rings) -o output/$(DESIGN).place.json
	python3 -m sasic clock $(PLACE_FABRIC) $(SYNTH_DIR)/$(DESIGN)_$(notdir $(basename $(PLACE_FABRIC)))_mapped.json \
		output/$(DESIGN).place.json -o output/$(DESIGN).clock.json
	python3 -m sasic repair $(PLACE_FABRIC) $(SYNTH_DIR)/$(DESIGN)_$(notdir $(basename $(PLACE_FABRIC)))_mapped.json \
		output/$(DESIGN).place.json -o output/$(DESIGN).repair.json
	python3 -m sasic def $(PLACE_FABRIC) $(SYNTH_DIR)/$(DESIGN)_$(notdir $(basename $(PLACE_FABRIC)))_mapped.json \
		output/$(DESIGN).place.json --clock output/$(DESIGN).clock.json --repair output/$(DESIGN).repair.json --tie \
		-o output/$(DESIGN).def
	python3 -m sasic draw $(PLACE_FABRIC) $(SYNTH_DIR)/$(DESIGN)_$(notdir $(basename $(PLACE_FABRIC)))_mapped.json \
		output/$(DESIGN).place.json --clock output/$(DESIGN).clock.json --repair output/$(DESIGN).repair.json \
		-o output/$(DESIGN).svg

test:
	python3 -m unittest discover -s tests

# Generate tile layout images for all fabric definitions
gen-tile-images:
	python3 tools/draw-tile.py fabric/fabric_11x66.yaml -o docs/tile_11x66.png
	python3 tools/draw-tile.py fabric/nand2_11x66.yaml -o docs/tile_nand2_11x66.png
	python3 tools/draw-tile.py fabric/nand2b_11x66.yaml -o docs/tile_nand2b_11x66.png

clean:
	rm -rf $(SYNTH_DIR) *.log techmap_whitelist.v __pycache__ tools/__pycache__
