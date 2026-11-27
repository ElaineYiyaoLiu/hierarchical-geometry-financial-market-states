"""Exact D04 min-max Jacobian averaging for a complete weighted graph.

UNVERIFIED DEVELOPMENT IMPLEMENTATION. Do not use for scientific/pilot fitting
until reviewed and tested under the project's required Python 3.14 environment.

Equal total weight is assigned to each distinct labeled binary hierarchy
realizable by strict edge orderings within exactly tied input-weight levels.
Within each hierarchy, its strict edge orderings have equal weight.

No stochastic tie breaking, sampling, premature complexity cutoff, or
fabricated timeout is used. This module is standalone: it does not change the
existing unimplemented scientific fitter or failure-code registry.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from functools import cache
from itertools import combinations
from math import comb, factorial, isfinite
from time import monotonic
from typing import Callable, TypeAlias

# Every leaf and internal node is tagged, permitting unambiguous total-order
# comparison and preserving original labeled hierarchy structure.
Node: TypeAlias = tuple
Forest: TypeAlias = tuple[Node, ...]
StateKey: TypeAlias = tuple[int, Forest]
SparseJacobian: TypeAlias = dict[tuple[int, int, int], int]


@dataclass
class _Accumulator:
    count: int
    jacobian_sum: SparseJacobian


@dataclass(frozen=True)
class ExactD04Result:
    """All rows/columns use lexicographic canonical pairs (i,j), i<j."""

    jacobian: tuple[tuple[Fraction, ...], ...]
    hierarchy_count: int
    strict_order_count: int
    maximum_stage_states: int
    processed_weight_levels: int


@dataclass(frozen=True)
class ExactD04SparseResult:
    """Nonzero rational Jacobian entries and complete exact-order accounting."""

    pair_count: int
    entries: dict[tuple[int, int], Fraction]
    hierarchy_count: int
    strict_order_count: int
    maximum_stage_states: int
    processed_weight_levels: int


class ExactD04DeadlineExpired(TimeoutError):
    """Raised ONLY when the supplied actual monotonic deadline has elapsed."""

    def __init__(self, *, processed_weight_levels: int, maximum_stage_states: int):
        self.processed_weight_levels = processed_weight_levels
        self.maximum_stage_states = maximum_stage_states
        super().__init__("exact D04 computation reached the actual monotonic deadline")


def _leaves(node: Node) -> tuple[int, ...]:
    if node[0] == 0:
        return (node[1],)
    return _leaves(node[1]) + _leaves(node[2])


def _merge(forest: Forest, a: int, b: int) -> tuple[Forest, tuple[int, ...], tuple[int, ...]] | None:
    """Merge components containing a,b; return None for a redundant edge."""
    positions: dict[int, int] = {}
    component_leaves: list[tuple[int, ...]] = []
    for index, node in enumerate(forest):
        members = _leaves(node)
        component_leaves.append(members)
        for member in members:
            positions[member] = index

    ia, ib = positions[a], positions[b]
    if ia == ib:
        return None

    left, right = sorted((forest[ia], forest[ib]))
    parent: Node = (1, left, right)
    next_forest = tuple(sorted(
        [node for i, node in enumerate(forest) if i != ia and i != ib] + [parent]
    ))
    return next_forest, component_leaves[ia], component_leaves[ib]


def _check_input(n: int, weights: tuple[float, ...]) -> tuple[tuple[int, int], ...]:
    if type(n) is not int or n < 2:
        raise ValueError("n must be an integer >= 2")
    edges = tuple(combinations(range(n), 2))
    if len(weights) != len(edges):
        raise ValueError("weights must align with every canonical complete-graph edge")
    if any(
        isinstance(weight, bool)
        or not isinstance(weight, (int, float))
        or not isfinite(weight)
        or weight < 0
        for weight in weights
    ):
        raise ValueError("edge weights must be finite nonnegative real numbers")
    return edges


def exact_average_minmax_jacobian(
    n: int,
    edge_weights: tuple[float, ...] | list[float],
    *,
    deadline_monotonic: float | None = None,
    clock: Callable[[], float] = monotonic,
) -> ExactD04Result:
    """Materialize the exact canonical Jacobian for diagnostics and references."""
    result = exact_average_minmax_jacobian_sparse(
        n, edge_weights, deadline_monotonic=deadline_monotonic, clock=clock,
    )
    zero = Fraction(0)
    rows = []
    for row in range(result.pair_count):
        if deadline_monotonic is not None and clock() >= deadline_monotonic:
            raise ExactD04DeadlineExpired(
                processed_weight_levels=result.processed_weight_levels,
                maximum_stage_states=result.maximum_stage_states,
            )
        rows.append(tuple(
            result.entries.get((row, col), zero) for col in range(result.pair_count)
        ))
    return ExactD04Result(
        jacobian=tuple(rows),
        hierarchy_count=result.hierarchy_count,
        strict_order_count=result.strict_order_count,
        maximum_stage_states=result.maximum_stage_states,
        processed_weight_levels=result.processed_weight_levels,
    )


def _connected_edge_blocks(edges):
    """Group a tied level by connectivity of the lower-weight components."""
    parents = {}

    def root(vertex):
        parents.setdefault(vertex, vertex)
        while parents[vertex] != vertex:
            parents[vertex] = parents[parents[vertex]]
            vertex = parents[vertex]
        return vertex

    for _, a, b in edges:
        parents[root(a)] = root(b)
    blocks = defaultdict(list)
    for edge in edges:
        blocks[root(edge[1])].append(edge)
    return blocks.values()


def _prefix_counts(left, right):
    counts = [0] * (len(left) + len(right) - 1)
    for i, a in enumerate(left):
        for j, b in enumerate(right):
            counts[i + j] += a * b
    return counts


def _binomial_prefix_counts(size: int) -> list[int]:
    counts = [1]
    for used in range(1, size + 1):
        counts.append(counts[-1] * (size - used + 1) // used)
    return counts


def _solve_tied_tree(edges, check_deadline):
    """Use the unique last-edge split of every hierarchy on a tree."""
    adjacent = defaultdict(int)
    for index, (_, a, b) in enumerate(edges):
        adjacent[a] |= 1 << index
        adjacent[b] |= 1 << index

    def component(mask, vertex):
        vertices = {vertex}
        visited = 0
        pending = [vertex]
        while pending:
            available = adjacent[pending.pop()] & mask & ~visited
            while available:
                bit = available & -available
                available ^= bit
                visited |= bit
                _, a, b = edges[bit.bit_length() - 1]
                for node in (a, b):
                    if node not in vertices:
                        vertices.add(node)
                        pending.append(node)
        return visited, vertices

    @cache
    def solve(mask):
        check_deadline()
        count = 0
        counts = defaultdict(int)
        candidates = mask
        while candidates:
            bit = candidates & -candidates
            candidates ^= bit
            column, a, b = edges[bit.bit_length() - 1]
            rest = mask ^ bit
            left_mask, left = component(rest, a)
            right_mask, right = component(rest, b)
            left_count, left_entries = solve(left_mask)
            right_count, right_entries = solve(right_mask)
            root_count = left_count * right_count
            count += root_count
            for pair, value in left_entries.items():
                counts[pair] += value * right_count
            for pair, value in right_entries.items():
                counts[pair] += value * left_count
            for i in left:
                for j in right:
                    counts[min(i, j), max(i, j), column] += root_count
        return count if mask else 1, counts

    full = (1 << len(edges)) - 1
    total, entries = solve(full)
    prefix_counts = [0] * (len(edges) + 1)
    for mask in range(full + 1):
        check_deadline()
        remaining = mask
        count = 1
        while remaining:
            bit = remaining & -remaining
            _, a, _ = edges[bit.bit_length() - 1]
            subtree, _ = component(remaining, a)
            count *= solve(subtree)[0]
            remaining ^= subtree
        prefix_counts[mask.bit_count()] += count
    return total, prefix_counts, {pair: Fraction(value, total) for pair, value in entries.items()}


def _solve_tied_block(edges, nodes, check_deadline):
    """Average exact local derivatives for a connected tied multigraph."""
    if len(nodes) == 2:
        # The first parallel edge merges the two components. Each edge is
        # first in the same number of strict orders.
        a, b = sorted(nodes)
        size = len(edges)
        share = Fraction(1, size)
        entries = {(a, b, column): share for column, _, _ in edges}
        return 1, _binomial_prefix_counts(size), entries

    # Connected blocks with one fewer edge than nodes are trees. Keep
    # exhaustive prefix diagnostics bounded here; larger blocks use the
    # general exact implementation below.
    if len(edges) == len(nodes) - 1 and len(edges) <= 15:
        return _solve_tied_tree(edges, check_deadline)

    forest: Forest = tuple((0, node) for node in sorted(nodes))
    states = {(0, forest): _Accumulator(count=1, jacobian_sum={})}
    prefix_counts = [1]
    for _ in edges:
        next_states: dict[StateKey, _Accumulator] = {}
        for (mask, forest), acc in states.items():
            check_deadline()
            for local_index, (column, a, b) in enumerate(edges):
                bit = 1 << local_index
                if mask & bit:
                    continue
                check_deadline()
                merged = _merge(forest, a, b)
                new_forest = forest if merged is None else merged[0]
                key = (mask | bit, new_forest)
                target = next_states.get(key)
                if target is None:
                    target = _Accumulator(count=0, jacobian_sum={})
                    next_states[key] = target
                target.count += acc.count
                for location, value in acc.jacobian_sum.items():
                    target.jacobian_sum[location] = (
                        target.jacobian_sum.get(location, 0) + value
                    )
                if merged is not None:
                    _, left, right = merged
                    for i in left:
                        for j in right:
                            location = (min(i, j), max(i, j), column)
                            target.jacobian_sum[location] = (
                                target.jacobian_sum.get(location, 0) + acc.count
                            )
        states = next_states
        prefix_counts.append(len(states))

    hierarchy_count = len(states)
    jacobian: dict[tuple[int, int, int], Fraction] = defaultdict(Fraction)
    for (_, forest), acc in states.items():
        check_deadline()
        if len(forest) != 1:
            raise AssertionError("tied block was not connected")
        for location, value in acc.jacobian_sum.items():
            jacobian[location] += Fraction(value, acc.count * hierarchy_count)
    return hierarchy_count, prefix_counts, jacobian


def exact_average_minmax_jacobian_sparse(
    n: int,
    edge_weights: tuple[float, ...] | list[float],
    *,
    deadline_monotonic: float | None = None,
    clock: Callable[[], float] = monotonic,
) -> ExactD04SparseResult:
    """Average exactly over labeled hierarchies and their strict orders.

    At each weight level the lower-weight component partition is fixed. A
    connected block of the quotient graph contributes its own labeled merges.
    Expanding the quotient leaves recovers a unique hierarchy across levels.
    Choices in different blocks and levels therefore form a Cartesian product.
    Interleaving independent blocks or redundant edges multiplies the number
    of realizations of each local strict ordering by the same factor. Local
    hierarchy-balanced averages thus give the global average for every pair.
    """
    weights = tuple(edge_weights)
    edges = _check_input(n, weights)
    if deadline_monotonic is not None and not isfinite(deadline_monotonic):
        raise ValueError("deadline_monotonic must be finite or None")

    pair_to_row = {pair: index for index, pair in enumerate(edges)}
    levels: dict[float, list[int]] = defaultdict(list)
    for column, weight in enumerate(weights):
        levels[weight].append(column)

    labels = list(range(n))
    members = {vertex: (vertex,) for vertex in range(n)}
    hierarchy_count = 1
    strict_order_count = 1
    maximum_stage_states = 1
    processed_levels = 0
    entries: dict[tuple[int, int], Fraction] = {}

    def check_deadline():
        if deadline_monotonic is not None and clock() >= deadline_monotonic:
            raise ExactD04DeadlineExpired(
                processed_weight_levels=processed_levels,
                maximum_stage_states=maximum_stage_states,
            )

    check_deadline()
    for level in sorted(levels):
        check_deadline()
        columns = levels[level]
        active = [
            (column, labels[a], labels[b]) for column in columns
            for a, b in (edges[column],) if labels[a] != labels[b]
        ]
        redundant = len(columns) - len(active)
        strict_order_count *= factorial(len(columns))
        previous_hierarchies = hierarchy_count

        if not active:
            peak_prefix_count = comb(redundant, redundant // 2)
        else:
            prefix_counts = [1]
            for block in _connected_edge_blocks(active):
                check_deadline()
                nodes = {node for _, a, b in block for node in (a, b)}
                count, local_counts, jacobian = _solve_tied_block(block, nodes, check_deadline)
                prefix_counts = _prefix_counts(prefix_counts, local_counts)
                hierarchy_count *= count

                for (a, b, column), value in jacobian.items():
                    for i in members[a]:
                        for j in members[b]:
                            row = pair_to_row[min(i, j), max(i, j)]
                            entries[row, column] = value

                label = min(nodes)
                merged = tuple(vertex for node in sorted(nodes) for vertex in members.pop(node))
                members[label] = merged
                for vertex in merged:
                    labels[vertex] = label

            if redundant:
                prefix_counts = _prefix_counts(
                    prefix_counts, _binomial_prefix_counts(redundant)
                )
            peak_prefix_count = max(prefix_counts)

        maximum_stage_states = max(
            maximum_stage_states, previous_hierarchies * peak_prefix_count
        )
        processed_levels += 1

    check_deadline()
    if len(members) != 1:
        raise AssertionError("complete-graph Kruskal forest was not connected")
    return ExactD04SparseResult(
        pair_count=len(edges),
        entries=entries,
        hierarchy_count=hierarchy_count,
        strict_order_count=strict_order_count,
        maximum_stage_states=maximum_stage_states,
        processed_weight_levels=processed_levels,
    )
