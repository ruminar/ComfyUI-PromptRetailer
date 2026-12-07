"""Constraint search and projection of one job's selected candidates."""

from collections import defaultdict
from dataclasses import dataclass
import math
import random

from .definition import MAX_EXTERNAL_CHARS, components, normalize


@dataclass(frozen=True)
class Selection:
    category: str
    candidate: str
    external: bool


@dataclass(frozen=True)
class Result:
    mode: str
    outputs: tuple = ()
    selections: tuple = ()
    suppressed: tuple = ()
    diagnostics: tuple = ()
    definition: tuple = ()


def diagnostic(code, categories=(), **details):
    return {"code": code, "categories": list(categories), **details}


def _external_matches(definition, tokens):
    matched = []
    by_position = defaultdict(set)
    candidates = defaultdict(set)
    for index, first in enumerate(tokens):
        for match in definition.matches.get(first, ()):
            end = index + len(match.tokens)
            if tokens[index:end] != match.tokens:
                continue
            matched.append(match)
            for position in range(index, end):
                by_position[position].add(match.covers)
            for name, key in match.choices:
                candidates[name].add(key)

    conflicts = {name for name, options in candidates.items() if len(options) > 1}
    overlap_groups = {frozenset(names) for names in by_position.values() if len(names) > 1}
    for group in overlap_groups:
        conflicts.update(group)

    fixed = {}
    covered = defaultdict(set)
    explicitly_covered = set()
    for match in matched:
        if any(name in conflicts for name, _ in match.choices):
            continue
        fixed.update(match.choices)
        if match.explicit:
            explicitly_covered.add(match.covers)
        else:
            covered[match.covers].add(match.tokens)

    protected = set()
    for index, token in enumerate(tokens):
        if index not in by_position:
            protected.update(definition.partials.get(token, ()))
    protected.difference_update(fixed, conflicts)
    return fixed, covered, explicitly_covered, protected, conflicts, overlap_groups, candidates


def _groups(definition, overlaps):
    graph = {name: set() for name in definition.categories}
    for group in (*definition.components, *overlaps):
        first, *rest = group
        for name in rest:
            graph[first].add(name)
            graph[name].add(first)
    return components(graph)


def _weighted_order(options, rng):
    options = list(options)
    if len(options) < 2:
        return options
    if all(option.get("weight", 1) == 1 for option in options):
        rng.shuffle(options)
        return options

    def priority(option):
        # Log-domain exponential race avoids overflow for extreme finite weights.
        sample = rng.random() or 2**-53
        return math.log(-math.log1p(-sample)) - math.log(option.get("weight", 1))

    return sorted(options, key=priority)


class _SearchLimit(Exception):
    pass


def _solve_group(definition, group, fixed, protected, rng, limit):
    selected = {name: definition.candidates[name][fixed[name]] for name in group if name in fixed}
    provided = frozenset(tag for candidate in selected.values() for tag in candidate.get("provide", ()))
    required = frozenset(tag for candidate in selected.values() for tag in candidate.get("require", ()))
    forbidden = frozenset(tag for candidate in selected.values() for tag in candidate.get("forbid", ()))
    requested = frozenset(target for candidate in selected.values() for target in candidate.get("generate", ()))
    remaining = [name for name in group if name not in selected]
    future_tags = [frozenset()] * (len(remaining) + 1)
    for index in range(len(remaining) - 1, -1, -1):
        name = remaining[index]
        available = frozenset() if name in protected else definition.providers[name]
        future_tags[index] = future_tags[index + 1] | available
    attempts = 0

    def search(index, facts, needs, bans, demands):
        nonlocal attempts
        if facts & bans or not needs.issubset(facts | future_tags[index]):
            return False
        if index == len(remaining):
            return True
        name = remaining[index]
        if definition.categories[name]["selection"] == "on_demand" and name not in demands:
            return search(index + 1, facts, needs, bans, demands)
        if name in protected:
            return False
        for candidate in _weighted_order(definition.enabled[name], rng):
            if attempts == limit:
                raise _SearchLimit
            attempts += 1
            selected[name] = candidate
            if search(
                index + 1, facts.union(candidate.get("provide", ())), needs.union(candidate.get("require", ())),
                bans.union(candidate.get("forbid", ())), demands.union(candidate.get("generate", ())),
            ):
                return True
            del selected[name]
        return False

    try:
        if search(0, provided, required, forbidden, requested):
            return selected, None
    except _SearchLimit:
        return {}, diagnostic("SEARCH_LIMIT", group, limit=limit)
    return {}, diagnostic("NO_SOLUTION", group, fixed={name: fixed[name] for name in group if name in fixed})


def draw(definition, external="", *, mode="continue", rng=None, trial_limit=10000, initial_diagnostics=()):
    if len(external) > MAX_EXTERNAL_CHARS:
        diagnostics = (*initial_diagnostics, diagnostic("EXTERNAL_INPUT_TOO_LARGE"))
        return Result(mode, suppressed=tuple(definition.categories), diagnostics=diagnostics,
                      definition=(definition.profile_id, definition.updated_at, definition.digest))

    tokens = normalize(external)
    fixed, covered, explicit, protected, conflicts, overlaps, claimed = _external_matches(definition, tokens)
    rng = random.Random() if rng is None else rng
    diagnostics = list(initial_diagnostics)
    if protected:
        diagnostics.append(diagnostic("PARTIAL_MATCH", sorted(protected)))
    selected = {}
    suppressed = set()
    for group in _groups(definition, overlaps):
        if conflicts.intersection(group):
            diagnostics.append(diagnostic(
                "EXTERNAL_CONFLICT", group,
                candidates={name: sorted(claimed[name]) for name in group if name in conflicts},
            ))
            suppressed.update(group)
            continue
        resolved, error = _solve_group(definition, group, fixed, protected, rng, trial_limit)
        if error:
            diagnostics.append(error)
            suppressed.update(group)
        else:
            selected.update(resolved)

    outputs = {}
    selections = []
    for name in definition.categories:
        output = ""
        if candidate := selected.get(name):
            selections.append(Selection(name, candidate["id"], name in fixed))
            output = candidate["prompt"]
            if render := candidate.get("render"):
                if reference := selected.get(render["from_category"]):
                    value = reference["render_values"][render["value_key"]]
                    output = render["template"].replace("{value}", value)
            if name in explicit or normalize(output) in covered.get(name, ()):
                output = ""
        outputs[name] = output

    return Result(
        mode, tuple(outputs.items()), tuple(selections),
        tuple(name for name in definition.categories if name in suppressed), tuple(diagnostics),
        (definition.profile_id, definition.updated_at, definition.digest),
    )
