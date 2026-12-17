"""A small, dependency-free JSON Schema validator for tool arguments.

The runtime has no third-party dependencies (``pyproject.toml``: ``dependencies
= []``), and an audited runtime should not grow one just to validate a tool
argument. This module implements the subset an MCP ``inputSchema`` actually
uses:

* ``type`` (one type or a list), including ``integer`` vs ``number``;
* ``properties`` / ``required`` / ``additionalProperties`` (bool or schema);
* ``items`` / ``prefixItems`` / ``minItems`` / ``maxItems`` / ``uniqueItems``;
* ``enum`` / ``const``;
* ``anyOf`` / ``oneOf`` / ``allOf`` / ``not``;
* ``minimum`` / ``maximum`` / ``exclusiveMinimum`` / ``exclusiveMaximum``;
* ``minLength`` / ``maxLength`` / ``pattern``;
* local ``$ref`` (``#/$defs/Name``, ``#/definitions/Name``).

Unknown keywords are ignored, which is what JSON Schema itself specifies: a
schema written for a newer draft must not make a tool unusable. What is *not*
ignored is a ``$ref`` that points outside the document — that cannot be
resolved offline, so the schema is refused at import instead of silently
validating nothing.

Two runtime-specific rules, because the evidence chain cannot hash floats
(``core/hashing.py``) and cannot carry arbitrary Python objects:

* an ``integer`` field accepts a whole-number float and normalises it to an
  int; a non-integral float is refused with a message that names the field;
* the validated value is returned as plain JSON data (dict/list/str/int/bool/
  None), with a depth cap and a serialised-size cap.
"""

from __future__ import annotations

import json
import re
from typing import Any

__all__ = [
    "MAX_SCHEMA_DEPTH",
    "MAX_VALUE_BYTES",
    "SchemaError",
    "check_value_size",
    "compile_schema",
    "validate_value",
]

MAX_SCHEMA_DEPTH = 16
#: A single argument larger than this is refused before dispatch: it would
#: bloat the event chain and the prompt re-rendering of the same call.
MAX_VALUE_BYTES = 64 * 1024

_TYPE_CHECKS = {
    "string": lambda value: isinstance(value, str),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "boolean": lambda value: isinstance(value, bool),
    "object": lambda value: isinstance(value, dict),
    "array": lambda value: isinstance(value, list),
    "null": lambda value: value is None,
}


class SchemaError(Exception):
    """A validated refusal: ``message`` is shown to the caller verbatim."""

    def __init__(self, message: str, *, path: str = "") -> None:
        self.path = path
        self.message = f"{path}: {message}" if path else message
        super().__init__(self.message)


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _child_path(path: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]" if path else f"[{key}]"
    return f"{path}.{key}" if path else key


def _describe(schema: dict[str, Any]) -> str:
    if "enum" in schema:
        return "one of " + json.dumps(schema["enum"], ensure_ascii=False)
    kind = schema.get("type")
    if isinstance(kind, list):
        return " or ".join(str(item) for item in kind)
    return str(kind or "value")


def _resolve_ref(ref: str, root: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(ref, str) or not ref.startswith("#/"):
        raise SchemaError(f"refusing an external $ref {ref!r}: only local references are resolvable")
    target: Any = root
    for part in ref[2:].split("/"):
        if not isinstance(target, dict) or part not in target:
            raise SchemaError(f"unresolvable $ref {ref!r}")
        target = target[part]
    if not isinstance(target, dict):
        raise SchemaError(f"$ref {ref!r} does not point at a schema")
    return target


def compile_schema(schema: Any, *, root: dict[str, Any] | None = None, depth: int = 0) -> dict[str, Any]:
    """Check that a schema is usable offline; returns it unchanged.

    The compile pass is deliberately shallow — it walks every nested schema
    once to refuse unresolvable ``$ref``s and absurd nesting, then validation
    reuses the same document. It never rewrites the caller's schema.
    """
    if depth > MAX_SCHEMA_DEPTH:
        raise SchemaError(f"schema nests deeper than {MAX_SCHEMA_DEPTH} levels")
    if not isinstance(schema, dict):
        raise SchemaError("a schema must be an object")
    root = root if root is not None else schema
    ref = schema.get("$ref")
    if ref is not None:
        if not isinstance(ref, str):
            raise SchemaError("$ref must be a string")
        target = _resolve_ref(ref, root)
        if target is schema:
            raise SchemaError("$ref points at itself")
    for key in ("allOf", "anyOf", "oneOf"):
        subs = schema.get(key)
        if subs is not None:
            if not isinstance(subs, list) or not subs:
                raise SchemaError(f"{key} must be a non-empty list")
            for sub in subs:
                compile_schema(sub, root=root, depth=depth + 1)
    if "not" in schema:
        compile_schema(schema["not"], root=root, depth=depth + 1)
    properties = schema.get("properties")
    if properties is not None:
        if not isinstance(properties, dict):
            raise SchemaError("properties must be an object")
        for sub in properties.values():
            compile_schema(sub, root=root, depth=depth + 1)
    items = schema.get("items")
    if isinstance(items, dict):
        compile_schema(items, root=root, depth=depth + 1)
    elif isinstance(items, list):
        for sub in items:
            compile_schema(sub, root=root, depth=depth + 1)
    prefix = schema.get("prefixItems")
    if prefix is not None:
        if not isinstance(prefix, list):
            raise SchemaError("prefixItems must be a list")
        for sub in prefix:
            compile_schema(sub, root=root, depth=depth + 1)
    additional = schema.get("additionalProperties")
    if isinstance(additional, dict):
        compile_schema(additional, root=root, depth=depth + 1)
    return schema


def validate_value(value: Any, schema: dict[str, Any], *, root: dict[str, Any] | None = None,
                   path: str = "", depth: int = 0) -> Any:
    """Validate and normalise ``value``; raises :class:`SchemaError` on refusal.

    Returns the normalised value (whole-number floats become ints, tuples
    become lists). Never mutates the input.
    """
    if depth > MAX_SCHEMA_DEPTH * 4:
        raise SchemaError("value nests too deeply")
    if not isinstance(schema, dict):
        raise SchemaError("schema must be an object", path=path)
    root = root if root is not None else schema
    if isinstance(schema.get("$ref"), str):
        return validate_value(value, _resolve_ref(schema["$ref"], root), root=root, path=path, depth=depth + 1)
    if "const" in schema and value != schema["const"]:
        raise SchemaError(f"must equal {json.dumps(schema['const'], ensure_ascii=False)}", path=path)
    if "enum" in schema and value not in schema["enum"]:
        raise SchemaError(f"must be one of {json.dumps(schema['enum'], ensure_ascii=False)}", path=path)
    if "allOf" in schema:
        for sub in schema["allOf"]:
            value = validate_value(value, sub, root=root, path=path, depth=depth + 1)
    if "anyOf" in schema:
        value = _first_match(value, schema["anyOf"], root, path, depth, one=False)
    if "oneOf" in schema:
        value = _first_match(value, schema["oneOf"], root, path, depth, one=True)
    if "not" in schema:
        try:
            validate_value(value, schema["not"], root=root, path=path, depth=depth + 1)
        except SchemaError:
            pass
        else:
            raise SchemaError("must not match the forbidden schema", path=path)

    declared = schema.get("type")
    if declared is not None:
        kinds = declared if isinstance(declared, list) else [declared]
        kinds = [str(kind) for kind in kinds]
        if not any(_type_matches(value, kind) for kind in kinds):
            raise SchemaError(f"must be {_describe(schema)}, got {_json_type(value)}", path=path)
        if "integer" in kinds and not _type_matches(value, "integer"):
            # A whole-number float is an integer written hesitantly: accept and
            # normalise, because the chain cannot carry a float.
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            else:
                raise SchemaError(f"must be an integer, got {_json_type(value)}", path=path)

    if isinstance(value, str):
        value = _validate_string(value, schema, path)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        value = _validate_number(value, schema, path)
    elif isinstance(value, list):
        value = _validate_array(value, schema, root, path, depth)
    elif isinstance(value, dict):
        value = _validate_object(value, schema, root, path, depth)
    elif value is None and "null" not in (declared if isinstance(declared, list) else [declared or "null"]):
        raise SchemaError("must not be null", path=path)
    return value


def _type_matches(value: Any, kind: str) -> bool:
    check = _TYPE_CHECKS.get(kind)
    if check is None:
        return True  # an unknown type name cannot be checked; the rest still can
    if kind == "integer" and isinstance(value, float):
        return value.is_integer()
    return check(value)


def _first_match(value: Any, subs: list[Any], root: dict[str, Any], path: str, depth: int, *, one: bool) -> Any:
    matches = []
    errors = []
    for sub in subs:
        try:
            matches.append(validate_value(value, sub, root=root, path=path, depth=depth + 1))
        except SchemaError as error:
            errors.append(error.message)
    if not matches:
        raise SchemaError("matches none of the allowed shapes: " + "; ".join(errors[:3]), path=path)
    if one and len(matches) > 1:
        raise SchemaError("matches more than one of the allowed shapes", path=path)
    return matches[0]


def _validate_string(value: str, schema: dict[str, Any], path: str) -> str:
    if "minLength" in schema and len(value) < int(schema["minLength"]):
        raise SchemaError(f"must be at least {schema['minLength']} characters", path=path)
    if "maxLength" in schema and len(value) > int(schema["maxLength"]):
        raise SchemaError(f"must be at most {schema['maxLength']} characters", path=path)
    pattern = schema.get("pattern")
    if isinstance(pattern, str):
        try:
            matched = re.search(pattern, value)
        except re.error as error:
            raise SchemaError(f"schema pattern is not a valid regex: {error}") from error
        if not matched:
            raise SchemaError(f"must match /{pattern}/", path=path)
    return value


def _validate_number(value: int | float, schema: dict[str, Any], path: str) -> int | float:
    if "minimum" in schema and value < schema["minimum"]:
        raise SchemaError(f"must be >= {schema['minimum']}", path=path)
    if "maximum" in schema and value > schema["maximum"]:
        raise SchemaError(f"must be <= {schema['maximum']}", path=path)
    if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
        raise SchemaError(f"must be > {schema['exclusiveMinimum']}", path=path)
    if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
        raise SchemaError(f"must be < {schema['exclusiveMaximum']}", path=path)
    if isinstance(value, float) and value.is_integer():
        # Keep the chain float-free wherever the value is actually whole.
        return int(value)
    return value


def _validate_array(value: list[Any], schema: dict[str, Any], root: dict[str, Any], path: str, depth: int) -> list[Any]:
    if "minItems" in schema and len(value) < int(schema["minItems"]):
        raise SchemaError(f"must have at least {schema['minItems']} items", path=path)
    if "maxItems" in schema and len(value) > int(schema["maxItems"]):
        raise SchemaError(f"must have at most {schema['maxItems']} items", path=path)
    # prefixItems (draft 2020-12) wins; the older tuple form ``items: [..]``
    # is the same idea under the old name. A dict ``items`` applies to the
    # rest.
    prefix: list[dict[str, Any]] = []
    declared_prefix = schema.get("prefixItems")
    if isinstance(declared_prefix, list):
        prefix = [sub for sub in declared_prefix if isinstance(sub, dict)]
    elif isinstance(schema.get("items"), list):
        prefix = [sub for sub in schema["items"] if isinstance(sub, dict)]
    items_schema = schema.get("items") if isinstance(schema.get("items"), dict) else None
    out: list[Any] = []
    for index, item in enumerate(value):
        sub = prefix[index] if index < len(prefix) else items_schema
        out.append(validate_value(item, sub, root=root, path=_child_path(path, index), depth=depth + 1)
                   if sub is not None else item)
    if schema.get("uniqueItems") is True:
        seen = []
        for item in out:
            key = json.dumps(item, sort_keys=True, ensure_ascii=False, default=str)
            if key in seen:
                raise SchemaError("items must be unique", path=path)
            seen.append(key)
    return out


def _validate_object(value: dict[str, Any], schema: dict[str, Any], root: dict[str, Any], path: str,
                     depth: int) -> dict[str, Any]:
    properties = schema.get("properties") or {}
    required = schema.get("required") or []
    if not isinstance(properties, dict):
        raise SchemaError("properties must be an object", path=path)
    if not isinstance(required, list):
        raise SchemaError("required must be a list", path=path)
    for name in required:
        if name not in value:
            raise SchemaError(f"is required", path=_child_path(path, str(name)))
    additional = schema.get("additionalProperties", True)
    out: dict[str, Any] = {}
    for name, item in value.items():
        if not isinstance(name, str):
            raise SchemaError("object keys must be strings", path=path)
        child = _child_path(path, name)
        if name in properties:
            out[name] = validate_value(item, properties[name], root=root, path=child, depth=depth + 1)
        elif additional is False:
            raise SchemaError("is not an accepted property", path=child)
        elif isinstance(additional, dict):
            out[name] = validate_value(item, additional, root=root, path=child, depth=depth + 1)
        else:
            out[name] = _plain(item, child, depth + 1)
    return out


def _plain(value: Any, path: str, depth: int = 0) -> Any:
    """A JSON-safe copy with floats that are whole normalised to ints."""
    if depth > MAX_SCHEMA_DEPTH * 4:
        raise SchemaError("value nests too deeply", path=path)
    if isinstance(value, dict):
        return {str(key): _plain(item, _child_path(path, str(key)), depth + 1) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item, _child_path(path, index), depth + 1) for index, item in enumerate(value)]
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    raise SchemaError(f"unsupported value of type {type(value).__name__}", path=path)


def check_value_size(value: Any) -> None:
    """Refuse an argument too large to carry through the event chain."""
    try:
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as error:
        raise SchemaError(f"value is not JSON-serialisable: {error}") from error
    if len(encoded) > MAX_VALUE_BYTES:
        raise SchemaError(f"value is {len(encoded)} bytes; the limit is {MAX_VALUE_BYTES}")