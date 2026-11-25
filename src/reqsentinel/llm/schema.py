"""Turn a pydantic model into a compact, self-contained JSON Schema for structured model output."""
from __future__ import annotations

from pydantic import BaseModel

_DROP_KEYS = {"title", "default", "examples"}


def response_schema(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def resolve(node):
        if isinstance(node, dict):
            if "$ref" in node:
                name = node["$ref"].rsplit("/", 1)[-1]
                merged = {**definitions[name], **{key: value for key, value in node.items() if key != "$ref"}}
                return resolve(merged)
            return {key: resolve(value) for key, value in node.items() if key not in _DROP_KEYS or not _is_meta(key, value)}
        if isinstance(node, list):
            return [resolve(item) for item in node]
        return node

    return resolve(schema)


def _is_meta(key: str, value) -> bool:
    """`title`/`default` are metadata unless they are property NAMES (then the value is a schema dict)."""
    return not isinstance(value, dict) or key == "default"
