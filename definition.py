"""Read and compile the shared PromptRetailer definition contract."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
import re


MAX_DEFINITION_BYTES = 16 * 1024 * 1024
MAX_EXTERNAL_CHARS = 262_144
WHITESPACE = re.compile(r"[\u0009-\u000d\u0020\u0085\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+")
WEIGHTED_FRAGMENT = re.compile(r"\(([^,:()]+): *[+-]?[0-9]+(?:\.[0-9]+)? *\)")
PROFILE_ID = re.compile(r"[a-z0-9_]{1,80}")
RESERVED = frozenset({"con", "prn", "aux", "nul"} | {f"{name}{n}" for name in ("com", "lpt") for n in range(10)})
SCHEMA = json.loads((Path(__file__).parent / "contract" / "definition.schema.json").read_text(encoding="utf-8"))


class DefinitionError(ValueError):
    pass


def normalize(text):
    tokens = []
    for fragment in text.split(","):
        value = WHITESPACE.sub(" ", fragment).strip(" ")
        match = WEIGHTED_FRAGMENT.fullmatch(value)
        if match and match[1].strip(" "):
            value = match[1].strip(" ")
        if value:
            tokens.append(value)
    return tuple(tokens)


def valid_profile_id(value):
    return bool(PROFILE_ID.fullmatch(value)) and value not in RESERVED


def _unique_properties(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DefinitionError(f"Duplicate JSON property: {key}")
        result[key] = value
    return result


def _invalid_number(value):
    raise DefinitionError(f"Invalid JSON number: {value}")


def read_json(content):
    if len(content) > MAX_DEFINITION_BYTES:
        raise DefinitionError("JSON exceeds the 16 MiB limit.")
    try:
        return json.loads(content.decode("utf-8-sig"), object_pairs_hook=_unique_properties, parse_constant=_invalid_number)
    except (UnicodeError, ValueError, RecursionError) as error:
        raise DefinitionError(str(error)) from error


def _finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _validate(value, schema, path):
    """Validate the keywords used by the bundled, trusted schema."""
    if "$ref" in schema:
        schema = SCHEMA["$defs"][schema["$ref"].split("/")[-1]]
    kind = schema["type"]
    valid_type = {
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
        "string": lambda: isinstance(value, str),
        "boolean": lambda: type(value) is bool,
        "integer": lambda: _finite_number(value) and int(value) == value,
        "number": lambda: _finite_number(value),
    }
    if not valid_type[kind]():
        raise DefinitionError(f"{path}: expected {kind}.")
    if ("const" in schema and value != schema["const"]) or ("enum" in schema and value not in schema["enum"]):
        raise DefinitionError(f"{path}: unsupported value.")
    if kind == "object":
        if len(value) < schema.get("minProperties", 0) or len(value) > schema.get("maxProperties", math.inf):
            raise DefinitionError(f"{path}: unsupported property count.")
        for key in schema.get("required", ()):
            if key not in value:
                raise DefinitionError(f"{path}.{key}: required property.")
        for key, child in value.items():
            if "propertyNames" in schema:
                _validate(key, schema["propertyNames"], f"{path}.{key}")
            definition = schema.get("properties", {}).get(key, schema.get("additionalProperties"))
            if definition is False:
                raise DefinitionError(f"{path}.{key}: unknown property.")
            if isinstance(definition, dict):
                _validate(child, definition, f"{path}.{key}")
    elif kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema["maxItems"]:
            raise DefinitionError(f"{path}: unsupported item count.")
        for index, child in enumerate(value):
            _validate(child, schema["items"], f"{path}[{index}]")
        if schema.get("uniqueItems") and len(value) != len(set(value)):
            raise DefinitionError(f"{path}: duplicate item.")
    elif kind == "string":
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", math.inf):
            raise DefinitionError(f"{path}: unsupported string length.")
        if "pattern" in schema and not re.fullmatch(schema["pattern"], value):
            raise DefinitionError(f"{path}: invalid format.")
        if any(0xD800 <= ord(char) <= 0xDFFF for char in value):
            raise DefinitionError(f"{path}: invalid Unicode.")
    elif "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
        raise DefinitionError(f"{path}: number must be positive.")


@dataclass(frozen=True)
class Match:
    tokens: tuple
    choices: tuple
    covers: str
    explicit: bool = False


@dataclass(frozen=True)
class Definition:
    profile_id: str
    updated_at: str
    digest: str
    categories: dict
    candidates: dict
    components: tuple
    matches: dict
    partials: dict
    enabled: dict
    providers: dict


def _connect(graph, left, right):
    graph[left].add(right)
    graph[right].add(left)


def components(graph):
    order = {name: index for index, name in enumerate(graph)}
    visited = set()
    for first in graph:
        if first in visited:
            continue
        pending = [first]
        group = {first}
        while pending:
            for name in graph[pending.pop()] - group:
                group.add(name)
                pending.append(name)
        visited.update(group)
        yield tuple(sorted(group, key=order.__getitem__))


def compile_definition(content, expected_id=None):
    data = read_json(content)
    _validate(data, SCHEMA, "$")
    profile = data["profile_id"]
    if not valid_profile_id(profile) or (expected_id is not None and profile != expected_id):
        raise DefinitionError("Invalid profile ID or definition filename does not match profile_id.")
    try:
        datetime.fromisoformat(data["updated_at"])
    except ValueError as error:
        raise DefinitionError("updated_at is not a valid UTC timestamp.") from error

    categories = {category["id"]: category for category in data["categories"]}
    if len(categories) != len(data["categories"]):
        raise DefinitionError("Duplicate category ID.")
    order = {name: index for index, name in enumerate(categories)}
    graph = {name: set() for name in categories}
    candidates = {}
    enabled = {}
    providers = defaultdict(set)
    enabled_providers = defaultdict(set)
    match_keys = set()
    matches = defaultdict(list)
    partials = defaultdict(set)
    tags = data["semantic_tags"].keys()

    def add_match(match):
        if not match.tokens or match.tokens in match_keys:
            raise DefinitionError(f"Empty or duplicate normalized key: {', '.join(match.tokens)}")
        match_keys.add(match.tokens)
        matches[match.tokens[0]].append(match)

    for name, category in categories.items():
        options = {candidate["id"]: candidate for candidate in category["candidates"]}
        if len(options) != len(category["candidates"]):
            raise DefinitionError(f"{name}: duplicate candidate ID.")
        candidates[name] = options
        enabled[name] = tuple(candidate for candidate in options.values() if candidate.get("enabled", True))
        for key, candidate in options.items():
            label = f"{name}.{key}"
            tokens = normalize(candidate["prompt"])
            add_match(Match(tokens, ((name, key),), name))
            if len(tokens) > 1:
                for token in tokens:
                    partials[token].add(name)
            provide = set(candidate.get("provide", ()))
            require = set(candidate.get("require", ()))
            forbid = set(candidate.get("forbid", ()))
            if (provide | require | forbid) - tags or require & forbid or provide & forbid:
                raise DefinitionError(f"{label}: unknown or contradictory semantic tags.")
            for tag in provide:
                providers[tag].add(name)
                if candidate.get("enabled", True):
                    enabled_providers[name].add(tag)
            for target in candidate.get("generate", ()):
                if target not in order or order[target] <= order[name] or categories[target]["selection"] != "on_demand":
                    raise DefinitionError(f"{label}: generate must target a later on_demand category.")
                _connect(graph, name, target)
            values = candidate.get("render_values", {})
            if values.keys() != set(category.get("render_keys", ())) or any(not normalize(value) for value in values.values()):
                raise DefinitionError(f"{label}: render_values must supply every declared render key.")
            if render := candidate.get("render"):
                target = render["from_category"]
                template = render["template"]
                literal = template.replace("{value}", "")
                if (target == name or target not in categories
                        or render["value_key"] not in categories[target].get("render_keys", ())
                        or template.count("{value}") != 1 or "{" in literal or "}" in literal):
                    raise DefinitionError(f"{label}: invalid render reference or template.")
                _connect(graph, name, target)

    for name, options in candidates.items():
        for key, candidate in options.items():
            for tag in candidate.get("require", ()):
                if not providers[tag]:
                    raise DefinitionError(f"{name}.{key}: no provider for {tag}.")
            for tag in (*candidate.get("require", ()), *candidate.get("forbid", ())):
                for provider in providers[tag]:
                    _connect(graph, name, provider)

    for binding in data.get("external_bindings", ()):
        choices = tuple(binding["select"].items())
        covers = binding["covers"]
        if covers not in binding["select"] or any(key not in candidates.get(name, {}) for name, key in choices):
            raise DefinitionError(f"Invalid external binding: {binding['match']}")
        add_match(Match(normalize(binding["match"]), choices, covers, explicit=True))
        for name, _ in choices:
            _connect(graph, covers, name)

    return Definition(
        profile, data["updated_at"], hashlib.sha256(content).hexdigest(), categories, candidates,
        tuple(components(graph)), dict(matches), dict(partials), enabled,
        {name: frozenset(enabled_providers[name]) for name in categories},
    )
