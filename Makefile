SRC_DIR      = designs/src
SYNTH_DIR    = designs/synth

.PHONY: all synth clean fabric test gen-tile-images

all: synth

synth:
	./tools/synthesize_all.sh

# Build a fabric DEF (rows, cells, pins) from a tile description
# Usage: make fabric FABRIC=fabric/nand2_11x66.yaml [COLS=10 ROWS=10]
fabric:
	@test -n "$(FABRIC)" || (echo "Usage: make fabric FABRIC=fabric/<name>.yaml [COLS=n ROWS=m]" && exit 1)
	@mkdir -p output
	python3 -m sasic fabric $(FABRIC) $(if $(COLS),--cols $(COLS)) $(if $(ROWS),--rows $(ROWS)) \
		-o output/$(notdir $(basename $(FABRIC))).def

test:
	python3 -m unittest discover -s tests

# Generate tile layout images for all fabric definitions
gen-tile-images:
	python3 tools/draw-tile.py fabric/fabric_11x66.yaml -o docs/tile_11x66.png
	python3 tools/draw-tile.py fabric/nand2_11x66.yaml -o docs/tile_nand2_11x66.png

clean:
	rm -rf $(SYNTH_DIR) *.log techmap_whitelist.v __pycache__ tools/__pycache__
