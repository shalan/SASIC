"""Simulated annealing over plain data: movable cells on slots of their own class, fixed objects, and nets.

The cost is the total half-perimeter wirelength of the nets, each times its weight. A move takes a random cell to a
random slot of its class within a window of bins, swapping with the cell already there; the window shrinks as fewer
moves are accepted, and the temperature follows VPR's schedule (Betz and Rose). Only the nets a move touches are
recomputed.

Adapted from py-fabplace by Yomna Hisham (https://github.com/yomnahisham/py-fabplace); see NOTICE.
"""
from __future__ import annotations

import math
import random
import statistics
import time
from collections import Counter
from dataclasses import dataclass

# starting temperature is this times the spread of move deltas, VPR uses 20 for a random start but from our constructive start that heat scrambles TWL about 8x, and 0.1 won a sweep from 0.01 to 20 on z80 warp m6502 and arith
WARMUP_T_SCALE = 0.1


def _next_temperature(T, alpha):
    # VPR's update (Betz and Rose): cool fast while almost everything is accepted, slowly in the useful range
    return T * (0.5 if alpha > 0.96 else 0.9 if alpha > 0.8 else 0.95 if alpha > 0.15 else 0.8)


@dataclass
class Problem:
    # objects 0..n_cells-1 are movable cells, fixed objects follow in the order of fixed_x
    n_cells: int
    fixed_x: list
    fixed_y: list
    # per class, the position and bin of every slot
    slot_x: list
    slot_y: list
    slot_bin: list
    bins_x: int
    bins_y: int
    # class and starting slot of every cell
    ctype: list
    slot_of: list
    # object ids per net
    nets: list
    # none means every net weighs 1
    weights: list = None
    # most cells one bin may hold, none means no cap
    bin_cap: int = None
    # per cell, none or one flag per slot of its class saying whether the cell may sit there, none means no cell is limited
    allowed: list = None


def cost(problem, slot_of):
    """weighted TWL of the problem with every cell at slot_of, the full recompute the incremental cost must match"""
    w = problem.weights or [1] * len(problem.nets)
    total = 0
    for k, objs in enumerate(problem.nets):
        pts = [(problem.slot_x[problem.ctype[o]][slot_of[o]], problem.slot_y[problem.ctype[o]][slot_of[o]]) if o < problem.n_cells
               else (problem.fixed_x[o - problem.n_cells], problem.fixed_y[o - problem.n_cells]) for o in objs]
        total += w[k] * (max(x for x, _ in pts) - min(x for x, _ in pts) + max(y for _, y in pts) - min(y for _, y in pts))
    return total


# run keeps a list named cost, so it reaches the function by this name
cost_of = cost


def run(problem, seed=1, seconds=60.0, moves=None, trace=None, *, improve=False, start_window=None, heat=None,
        _check_every=None, _full_cost=None):
    """anneals with move and swap inside a shrinking bin window, returns the final slot of every cell

    heat scales the starting temperature (WARMUP_T_SCALE when left out); a start that is already good wants less"""
    # with moves set the run is deterministic and seconds is ignored, otherwise it stops at the wall clock deadline
    t_start = time.time()
    rng = random.Random(seed)
    N = problem.n_cells
    if N == 0:
        return list(problem.slot_of)

    ox = [0] * N + list(problem.fixed_x)
    oy = [0] * N + list(problem.fixed_y)
    net_objs = problem.nets
    cell_nets = [[] for _ in range(N)]
    for k, objs in enumerate(net_objs):
        for o in objs:
            if o < N:
                cell_nets[o].append(k)

    slot_x, slot_y, slot_bin = problem.slot_x, problem.slot_y, problem.slot_bin
    slots_at = []
    for bins in slot_bin:
        at = {}
        for s, b in enumerate(bins):
            at.setdefault(b, []).append(s)
        slots_at.append(at)
    occupant = [[-1] * len(xs) for xs in slot_x]
    ctype, slot_of = list(problem.ctype), list(problem.slot_of)
    used = Counter()
    for c in range(N):
        ti, s = ctype[c], slot_of[c]
        occupant[ti][s] = c
        ox[c], oy[c] = slot_x[ti][s], slot_y[ti][s]
        used[slot_bin[ti][s]] += 1
    cap = problem.bin_cap
    allowed = problem.allowed
    TX, TY = problem.bins_x, problem.bins_y
    # unweighted runs keep integer costs so the fabric path stays exactly as before
    w = problem.weights or [1] * len(net_objs)

    # every net keeps its bounding box and cost so a move only touches the nets it changes
    def bbox(k):
        objs = net_objs[k]
        xs = [ox[o] for o in objs]
        ys = [oy[o] for o in objs]
        return (min(xs), max(xs), min(ys), max(ys))

    bb = [bbox(k) for k in range(len(net_objs))]
    cost = [w[k] * (b[1] - b[0] + b[3] - b[2]) for k, b in enumerate(bb)]
    total = sum(cost)

    def evaluate(c, s2):
        """try moving c to slot s2 of its class, swapping any occupant, positions stay updated until undo or commit"""
        ti, s1 = ctype[c], slot_of[c]
        other = occupant[ti][s2]
        if other == c:
            return None
        if allowed is not None:
            # a limited cell only goes where it may sit, and a swap sends the other cell to s1
            ok = allowed[c]
            if ok is not None and not ok[s2]:
                return None
            if other >= 0:
                ok = allowed[other]
                if ok is not None and not ok[s1]:
                    return None
        if other < 0 and cap is not None:
            t1, t2 = slot_bin[ti][s1], slot_bin[ti][s2]
            if t1 != t2 and used[t2] >= cap:
                return None
        moved = [(c, ox[c], oy[c], slot_x[ti][s2], slot_y[ti][s2])]
        if other >= 0:
            moved.append((other, ox[other], oy[other], slot_x[ti][s1], slot_y[ti][s1]))
        for o, _, _, nx, ny in moved:
            ox[o], oy[o] = nx, ny
        touched = {}
        for o, ax, ay, nx, ny in moved:
            for k in cell_nets[o]:
                # a net holding both swapped cells gets a full rescan
                touched[k] = None if k in touched else (ax, ay, nx, ny)
        new, delta = {}, 0
        for k, mv in touched.items():
            x0, x1, y0, y1 = bb[k]
            if mv is not None and x0 < mv[0] < x1 and y0 < mv[1] < y1:
                # the old point was inside the box so the box can only grow
                nx, ny = mv[2], mv[3]
                b = (min(x0, nx), max(x1, nx), min(y0, ny), max(y1, ny))
            else:
                b = bbox(k)
            new[k] = b
            delta += w[k] * (b[1] - b[0] + b[3] - b[2]) - cost[k]
        return delta, new, other, moved

    def undo(moved):
        for o, ax, ay, _, _ in moved:
            ox[o], oy[o] = ax, ay

    def commit(c, s2, other, new):
        ti, s1 = ctype[c], slot_of[c]
        for k, b in new.items():
            bb[k] = b
            cost[k] = w[k] * (b[1] - b[0] + b[3] - b[2])
        occupant[ti][s2] = c
        slot_of[c] = s2
        if other >= 0:
            occupant[ti][s1] = other
            slot_of[other] = s1
        else:
            occupant[ti][s1] = -1
            used[slot_bin[ti][s1]] -= 1
            used[slot_bin[ti][s2]] += 1

    # ponytail: one window R for every class, give each class its own if one class's cost lags
    def propose(R):
        """a random cell and a random slot of its class within R bins, None when that bin has no such slot"""
        c = rng.randrange(N)
        ti = ctype[c]
        tx, ty = slot_bin[ti][slot_of[c]]
        tile = (rng.randint(max(0, tx - R), min(TX - 1, tx + R)),
                rng.randint(max(0, ty - R), min(TY - 1, ty + R)))
        lst = slots_at[ti].get(tile)
        return (c, lst[rng.randrange(len(lst))]) if lst else None

    def check():
        full = (_full_cost or (lambda so: cost_of(problem, so)))(slot_of)
        # weighted float sums drift by rounding, so they only have to agree closely
        assert math.isclose(total, sum(cost), rel_tol=1e-9, abs_tol=1e-6) and math.isclose(total, full, rel_tol=1e-9, abs_tol=1e-6), "incremental cost drifted"

    # sample move deltas without keeping them to pick the starting temperature
    R_max = max(TX, TY)
    start_total, start_slots = total, list(slot_of)
    if improve:
        # refining a good placement, so the window starts small and never grows
        R_max = min(R_max, start_window or 2)
    Rf = float(R_max)
    deltas = []
    for _ in range(min(N, 2000)):
        m = propose(R_max)
        r = m and evaluate(*m)
        if r:
            deltas.append(r[0])
            undo(r[3])
    sd = statistics.pstdev(deltas) if len(deltas) > 1 else 0
    T = (WARMUP_T_SCALE if heat is None else heat) * sd if sd > 0 else 1.0
    n_nets = len(net_objs)

    # the last 5% of the budget is a greedy quench that only takes improving moves
    if moves is not None:
        budget_left = lambda: done < moves
        anneal_left = lambda: 0.95 * moves - done
    else:
        deadline = t_start + seconds
        t_loop = time.time()
        budget_left = lambda: time.time() < deadline
        anneal_left = lambda: (t_start + 0.95 * seconds - time.time()) * done / max(time.time() - t_loop, 1e-6)
    per_temp = max(100, (moves // 100) if moves is not None else 10 * N)

    done, quench = 0, False
    while budget_left():
        accepted = tried = 0
        R = max(1, round(Rf))
        for i in range(per_temp):
            if i % 1000 == 0 and i and not budget_left():
                break
            done += 1
            tried += 1
            m = propose(R)
            r = m and evaluate(*m)
            if not r:
                continue
            delta, new, other, moved = r
            if delta <= 0 or (not quench and rng.random() < math.exp(-delta / T)):
                commit(m[0], m[1], other, new)
                total += delta
                accepted += 1
            else:
                undo(moved)
            if _check_every and done % _check_every == 0:
                check()
        alpha = accepted / tried if tried else 0.0
        if trace:
            trace(0.0 if quench else T, total, R)
        if quench:
            continue
        T_old, T = T, _next_temperature(T, alpha)
        Rf = min(max(Rf * (1 - 0.44 + alpha), 1.0), Rf if improve else float(R_max))
        T_freeze = 0.005 * total / n_nets if n_nets else T
        left = anneal_left()
        if T <= T_freeze or left <= 0:
            quench = True
            continue
        # spread the moves that are left over the temperatures still needed to reach freezing
        temps_left = max(1.0, math.log(T / T_freeze) / -math.log(T / T_old))
        per_temp = max(100, int(left / temps_left))
    if _check_every:
        check()
    # an improvement run never hands back worse than it was given
    if improve and total > start_total:
        return start_slots
    return slot_of
