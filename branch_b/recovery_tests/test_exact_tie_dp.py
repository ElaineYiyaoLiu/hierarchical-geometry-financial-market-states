"""Independent exact D04 oracle tests; NOT EXECUTED before Python 3.14.

The oracle deliberately does not call the DP's merge/state helpers.
Only small synthetic complete graphs are used.
"""

from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
from itertools import combinations, permutations, product

import pytest

from branch_b.fitters.exact_tie_dp import (
    ExactD04DeadlineExpired,
    exact_average_minmax_jacobian,
)


def _oracle(n: int, weights: tuple[float, ...]):
    """Enumerate all orderings, average within labeled trees, then across trees."""
    edges = tuple(combinations(range(n), 2))
    levels = [
        tuple(index for index, weight in enumerate(weights) if weight == level)
        for level in sorted(set(weights))
    ]
    all_orders = product(*(permutations(group) for group in levels))
    # Each full hierarchy owns a list of complete output-to-input controllers.
    by_tree = defaultdict(list)
    count = 0

    for group_order in all_orders:
        strict_order = tuple(index for group in group_order for index in group)
        components = {
            i: (frozenset({i}), (0, i))
            for i in range(n)
        }
        controllers = {}
        for index in strict_order:
            a, b = edges[index]
            group_a = next(obj for obj in components.values() if a in obj[0])
            group_b = next(obj for obj in components.values() if b in obj[0])
            if group_a is group_b:
                continue
            members_a, node_a = group_a
            members_b, node_b = group_b
            for i in members_a:
                for j in members_b:
                    controllers[(min(i, j), max(i, j))] = index
            parent = (1, *sorted((node_a, node_b)))
            merged = (members_a | members_b, parent)
            for i in members_a | members_b:
                components[i] = merged
        hierarchy = components[0][1]
        by_tree[hierarchy].append(tuple(controllers[pair] for pair in edges))
        count += 1

    m = len(edges)
    total_trees = len(by_tree)
    result = [[Fraction(0) for _ in range(m)] for _ in range(m)]
    for assignments in by_tree.values():
        n_assignments = len(assignments)
        for assignment in assignments:
            for row, column in enumerate(assignment):
                result[row][column] += Fraction(1, total_trees * n_assignments)
    return tuple(tuple(row) for row in result), total_trees, count


@pytest.mark.parametrize(
    ("n", "weights"),
    [
        (2, (0.4,)),
        (3, (0.2, 0.5, 0.8)),
        (3, (0.5, 0.5, 0.5)),
        (4, (0.5,) * 6),
        (4, (0.1, 0.1, 0.3, 0.3, 0.4, 0.4)),
        (5, (0.2,) * 4 + (0.3, 0.4, 0.5, 0.6, 0.7, 0.8)),
    ],
)
def test_dp_agrees_with_independent_exact_oracle(n, weights):
    expected, trees, strict_orders = _oracle(n, weights)
    result = exact_average_minmax_jacobian(n, weights)
    assert result.jacobian == expected
    assert result.hierarchy_count == trees
    assert result.strict_order_count == strict_orders
    assert all(sum(row) == 1 for row in result.jacobian)


def test_three_vertex_complete_tie_known_single_row():
    result = exact_average_minmax_jacobian(3, [0.5, 0.5, 0.5])
    # Canonical rows/columns: AB, AC, BC.
    assert result.jacobian[0] == (
        Fraction(2, 3), Fraction(1, 6), Fraction(1, 6)
    )
    assert result.hierarchy_count == 3
    assert result.strict_order_count == 6


def test_actual_deadline_expiry_only():
    with pytest.raises(ExactD04DeadlineExpired):
        exact_average_minmax_jacobian(
            3, [0.2, 0.2, 0.2],
            deadline_monotonic=10.0,
            clock=lambda: 10.0,
        )
    # A nonexpired deadline cannot cause predictive early termination.
    result = exact_average_minmax_jacobian(
        3, [0.2, 0.2, 0.2],
        deadline_monotonic=10.0,
        clock=lambda: 9.0,
    )
    assert result.hierarchy_count == 3


@pytest.mark.parametrize(
    "bad", [(0.1,), (0.0, 0.0), (-0.1, 0.1, 0.2), (float("nan"), 0.1, 0.2)]
)
def test_bad_inputs_rejected(bad):
    with pytest.raises(ValueError):
        exact_average_minmax_jacobian(3, bad)


def test_zero_weights_are_admissible_without_jitter():
    result = exact_average_minmax_jacobian(3, (0.0, 0.0, 0.0))
    assert result.jacobian[0] == (
        Fraction(2, 3), Fraction(1, 6), Fraction(1, 6)
    )


def test_vertex_relabeling_invariance():
    n = 4
    weights = (0.1, 0.1, 0.3, 0.3, 0.4, 0.4)
    permutation = (2, 0, 3, 1)

    edges = tuple(combinations(range(n), 2))
    edge_index = {edge: i for i, edge in enumerate(edges)}
    original = exact_average_minmax_jacobian(n, weights)

    def old_edge_index(new_edge):
        a, b = new_edge
        old_pair = tuple(sorted((permutation[a], permutation[b])))
        return edge_index[old_pair]

    indices = tuple(old_edge_index(edge) for edge in edges)
    relabeled_weights = tuple(weights[i] for i in indices)
    relabeled = exact_average_minmax_jacobian(n, relabeled_weights)

    for new_row, old_row in enumerate(indices):
        for new_col, old_col in enumerate(indices):
            assert (
                relabeled.jacobian[new_row][new_col]
                == original.jacobian[old_row][old_col]
            )

    assert relabeled.hierarchy_count == original.hierarchy_count
    assert relabeled.strict_order_count == original.strict_order_count


def test_multiple_tied_components_exact_oracle():
    # Canonical edge order: AB, AC, AD, BC, BD, CD.
    weights = (0.1, 0.5, 0.5, 0.5, 0.5, 0.1)
    expected, trees, strict_orders = _oracle(4, weights)
    result = exact_average_minmax_jacobian(4, weights)

    assert result.jacobian == expected
    assert result.hierarchy_count == trees
    assert result.strict_order_count == strict_orders
    assert all(sum(row) == 1 for row in result.jacobian)


def test_independent_tie_blocks_factor_before_the_graph_connects():
    from math import factorial

    n = 18
    pairs = tuple(combinations(range(n), 2))
    bridge_weights = {(a, a + 1): (a + 1) / n for a in range(2, n - 1, 3)}
    weights = tuple(
        0.0 if a // 3 == b // 3 else bridge_weights.get((a, b), 1.0)
        for a, b in pairs
    )
    result = exact_average_minmax_jacobian(n, weights)

    triangle_edges = n
    redundant_edges = len(pairs) - triangle_edges - len(bridge_weights)
    assert result.hierarchy_count == 3 ** (n // 3)
    assert result.strict_order_count == factorial(triangle_edges) * factorial(redundant_edges)
    assert result.jacobian[0][0] == Fraction(2, 3)
    assert result.jacobian[0][pairs.index((0, 2))] == Fraction(1, 6)
    assert result.jacobian[0][pairs.index((1, 2))] == Fraction(1, 6)
    assert all(sum(row) == 1 for row in result.jacobian)


def test_parallel_edges_split_credit_equally_between_two_components():
    n = 12
    pairs = tuple(combinations(range(n), 2))
    bridges = {(a, a + 1): (a + 1) / n for a in range(n - 1) if a != 5}
    weights = tuple(
        1.0 if a < 6 <= b else bridges.get((a, b), 0.99)
        for a, b in pairs
    )
    result = exact_average_minmax_jacobian(n, weights)
    row = result.jacobian[pairs.index((0, 11))]
    assert result.hierarchy_count == 1
    assert row == tuple(Fraction(1, 36) if a < 6 <= b else Fraction(0) for a, b in pairs)


def test_tied_star_tree_exactly_averages_root_splits():
    from math import factorial

    n = 12
    pairs = tuple(combinations(range(n), 2))
    weights = tuple(0.0 if a == 0 else 1.0 for a, b in pairs)
    result = exact_average_minmax_jacobian(n, weights)

    assert result.hierarchy_count == factorial(n - 1)
    assert result.strict_order_count == factorial(n - 1) * factorial(len(pairs) - n + 1)
    pair = pairs.index((1, 2))
    assert result.jacobian[pair][:2] == (Fraction(1, 2), Fraction(1, 2))
    assert sum(result.jacobian[pair]) == 1


def test_long_tied_path_counts_root_splits_without_prefix_diagnostics():
    from math import comb
    from branch_b.fitters.exact_tie_dp import exact_average_minmax_jacobian_sparse

    def catalan(k):
        return comb(2 * k, k) // (k + 1)

    n = 21
    pairs = tuple(combinations(range(n), 2))
    weights = tuple(0.0 if b == a + 1 else 1.0 for a, b in pairs)
    result = exact_average_minmax_jacobian_sparse(n, weights, track_prefix_states=False)
    row = pairs.index((0, n - 1))
    assert result.hierarchy_count == catalan(n - 1)
    assert result.maximum_stage_states is None
    assert tuple(result.entries.get((row, column), Fraction()) for column in range(len(pairs))) == tuple(
        Fraction(catalan(a) * catalan(n - 2 - a), catalan(n - 1))
        if b == a + 1 else Fraction()
        for a, b in pairs
    )


def test_tied_tree_ancestor_counts_match_shape_oracle():
    from branch_b.fitters.exact_tie_dp import _solve_tied_tree, _solve_tree_spines

    edges = [(0, 0, 1), (1, 1, 2), (2, 1, 3), (3, 3, 4), (4, 3, 5)]
    def no_deadline():
        pass

    assert _solve_tree_spines(edges, no_deadline) == _solve_tied_tree(
        edges, no_deadline, track_prefix_states=False
    )
