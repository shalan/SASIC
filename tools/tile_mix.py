#!/usr/bin/env python3
"""How well does a tile's mix of cells suit the designs?

    python3 tools/tile_mix.py fabric/nand2_11x66.yaml fabric/nand2b_11x66.yaml
    python3 tools/tile_mix.py fabric/nand2b_11x66.yaml --search

For every design synthesized for a tile (designs/synth/<design>_<tile>_mapped.json, as tools/synthesize_all.sh
writes them) it gives the tiles the design needs, the cell type that sets that number, and how much of those
tiles' logic area the design then uses. The tiles needed are counted with the tile's stand-ins (stands_in), as
``sasic place`` uses them, and as a fraction: 35.8 means a fabric of 36 tiles or more.

The last line compares the tiles by the geometric mean of the tiles needed, relative to the first tile given,
over the designs that all of them have a netlist for.

--live leaves out the cells whose outputs go nowhere. ``sasic place`` gives each a cell all the same, so a tile
with few of that type looks short of them. tools/synth.py leaves no such cell; a netlist from elsewhere can
have them (Yosys's insbuf buffers every alias that is left, read or not).

--search looks for a better mix of the first tile's own cell types within the sites its logic cells take now:
the mix with the smallest geometric mean of tiles needed. Tie cells are kept as they are. It counts only the
buffers the designs come with, while fanout repair and hold padding need spare ones on top; and it does not
check that the mix can be laid out in the tile's rows. Both are left to whoever draws the tile.
"""
import argparse
import glob
import itertools
import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from sasic.netlist import load_netlist  # noqa: E402
from sasic.standin import offers  # noqa: E402
from sasic.tile import load_tile  # noqa: E402


def short(typ):
    return typ.rsplit("__", 1)[-1]


def gates(tile):
    """the logic cell types a design's cells go on: not the tie cells"""
    return [name for name, ct in tile.celltypes.items()
            if ct.role == "logic" and not (ct.constant("hi") or ct.constant("lo"))]


def supply(tile):
    count = tile.count()
    return {t: count[t] for t in gates(tile) if count[t]}


def demand(tile, netlist, live=False):
    """{type: cells} of a netlist, tie cells left out; with live, cells whose outputs go nowhere as well"""
    read = set()                                    # the cells with an output something else is on
    if live:
        for terms in netlist.nets.values():
            if len(terms) > 1:
                for inst, pin in terms:
                    ct = tile.celltypes.get(netlist.cells.get(inst))
                    if ct is not None and pin in ct.outputs:
                        read.add(inst)
    need = {}
    for inst, typ in netlist.cells.items():
        ct = tile.celltypes.get(typ)
        if ct is not None and (ct.constant("hi") or ct.constant("lo")):
            continue
        if live and ct is not None and inst not in read:
            continue
        need[typ] = need.get(typ, 0) + 1
    return need


def tiles_needed(need, have, stand_ins):
    """(tiles, the types that set it): the most any group of types needs of the cells that can hold it"""
    best, why = 0.0, ()
    types = [t for t, n in need.items() if n]
    for r in range(1, len(types) + 1):
        for group in itertools.combinations(types, r):
            holders = set(group).union(*(stand_ins.get(t, ()) for t in group))
            room = sum(have.get(t, 0) for t in holders)
            t = sum(need[g] for g in group) / room if room else math.inf
            if t > best:
                best, why = t, group
    return best, why


def sites(tile, counts):
    return sum(tile.celltypes[t].width * n for t, n in counts.items() if t in tile.celltypes)


def gmean(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


def search(tile, needs):
    """the mix of the tile's cell types, within the sites they take now, with the lowest geometric mean of tiles"""
    have, stand_ins = supply(tile), offers(tile)
    free = list(have)
    width = {t: tile.celltypes[t].width for t in have}
    budget = sum(width[t] * have[t] for t in free)
    cost = lambda s: sum(math.log(tiles_needed(n, s, stand_ins)[0]) for n in needs)
    s, cur = dict(have), cost(have)
    while True:
        moves = []
        used = sum(width[t] * s[t] for t in free)
        for a in free:
            if used + width[a] <= budget:
                moves.append({**s, a: s[a] + 1})
            for b in free:
                if a != b and s[b] > 1:
                    for k in (1, 2):
                        n = {**s, a: s[a] + k, b: s[b] - 1}
                        while sum(width[t] * n[t] for t in free) > budget and n[b] > 1:
                            n[b] -= 1
                        if sum(width[t] * n[t] for t in free) <= budget:
                            moves.append(n)
        nxt = min(moves, key=cost, default=None)
        if nxt is None or cost(nxt) >= cur - 1e-9:
            return s
        s, cur = nxt, cost(nxt)


def main():
    ap = argparse.ArgumentParser(description="Tiles each design needs of a tile, and a search for a better mix.")
    ap.add_argument("tiles", nargs="+", help="tile descriptions (YAML); the first is the one the others are compared to")
    ap.add_argument("--synth", default="designs/synth", help="where the mapped netlists are (default designs/synth)")
    ap.add_argument("--live", action="store_true", help="leave out the cells whose outputs go nowhere")
    ap.add_argument("--search", action="store_true", help="look for a better mix of the first tile's cell types")
    a = ap.parse_args()

    tiles = [load_tile(p) for p in a.tiles]
    needs = {}
    for tile in tiles:
        tail = f"_{tile.name}_mapped.json"
        for path in sorted(glob.glob(os.path.join(a.synth, "*" + tail))):
            needs.setdefault(os.path.basename(path)[:-len(tail)], {})[tile.name] = demand(tile, load_netlist(path), a.live)
        if not any(tile.name in d for d in needs.values()):
            sys.exit(f"tile_mix: no netlists for {tile.name} in {a.synth} (run tools/synthesize_all.sh {tile.name})")

    for tile in tiles:
        mix = ", ".join(f"{n} {short(t)}" for t, n in sorted(supply(tile).items(), key=lambda kv: -kv[1]))
        print(f"{tile.name}: {mix}; {sites(tile, supply(tile))} sites of logic")
    print()
    print(f"{'design':20}" + "".join(f"{t.name:>34}" for t in tiles))
    print(f"{'':20}" + "".join(f"{'tiles':>9} {'runs out of':>17} {'used':>6}" for _ in tiles))
    rel = {t.name: [] for t in tiles}
    for design, by_tile in sorted(needs.items()):
        row, got = f"{design:20}", {}
        for tile in tiles:
            need = by_tile.get(tile.name)
            if need is None:
                row += f"{'-':>34}"
                continue
            n, why = tiles_needed(need, supply(tile), offers(tile))
            got[tile.name] = n
            used = sites(tile, need) / (n * sites(tile, supply(tile)))
            row += f"{n:9.1f} {'+'.join(short(t) for t in why):>17} {100 * used:5.0f}%"
        print(row)
        if len(got) == len(tiles):
            for name, n in got.items():
                rel[name].append(n / got[tiles[0].name])
    n = len(rel[tiles[0].name])
    print(f"\ntiles needed relative to {tiles[0].name}, geometric mean over {n} designs"
          f"{', cells that drive nothing left out' if a.live else ''}: "
          + ", ".join(f"{t.name} {gmean(rel[t.name]):.2f}" for t in tiles))

    if a.search:
        tile = tiles[0]
        mine = [d[tile.name] for d in needs.values() if tile.name in d]
        best = search(tile, mine)
        score = lambda s: gmean([tiles_needed(d, s, offers(tile))[0] for d in mine])
        print(f"\nbest mix of {tile.name}'s cell types in the same sites: "
              + ", ".join(f"{n} {short(t)}" for t, n in sorted(best.items(), key=lambda kv: -kv[1]))
              + f" ({sites(tile, best)} sites): {score(best) / score(supply(tile)):.2f} of the tiles it needs now")


if __name__ == "__main__":
    main()
