"""Minimum-cost assignment of rows to distinct columns, by the Hungarian method.

From py-fabplace by Yomna Hisham (https://github.com/yomnahisham/py-fabplace); see NOTICE.
"""


def assign(cost):
    """column for each row of an n x m matrix with n <= m, all distinct, with the smallest total cost"""
    n = len(cost)
    if n == 0:
        return []
    m = len(cost[0])
    if n > m:
        raise ValueError(f"{n} rows but only {m} columns")
    inf = float("inf")
    # shortest augmenting path with potentials u (rows) and v (columns), 1-based with 0 as a sentinel
    u, v = [0] * (n + 1), [0] * (m + 1)
    owner, way = [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        owner[0] = i
        j0 = 0
        best = [inf] * (m + 1)
        done = [False] * (m + 1)
        while True:
            done[j0] = True
            i0, delta, j1 = owner[j0], inf, 0
            row = cost[i0 - 1]
            for j in range(1, m + 1):
                if not done[j]:
                    cur = row[j - 1] - u[i0] - v[j]
                    if cur < best[j]:
                        best[j], way[j] = cur, j0
                    if best[j] < delta:
                        delta, j1 = best[j], j
            for j in range(m + 1):
                if done[j]:
                    u[owner[j]] += delta
                    v[j] -= delta
                else:
                    best[j] -= delta
            j0 = j1
            if owner[j0] == 0:
                break
        # walk the augmenting path back and flip it
        while j0:
            j1 = way[j0]
            owner[j0] = owner[j1]
            j0 = j1
    cols = [0] * n
    for j in range(1, m + 1):
        if owner[j]:
            cols[owner[j] - 1] = j - 1
    return cols
