"""Compile the bundled v2 schema and its local requirement definitions."""

import json
from functools import cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from referencing import Registry, Resource

SCHEMAS = Path(__file__).parent / "schemas"


@cache
def validator_for(kind: str) -> Draft202012Validator:
    """Resolve every schema reference locally and close native node metadata."""
    schema: dict[str, Any] = json.loads((SCHEMAS / "flow-contract-v2.schema.json").read_bytes())
    requirements: dict[str, Any] = json.loads((SCHEMAS / "c51-contracts.schema.json").read_bytes())
    if kind == "viewtrace-ui-contract":
        schema["$id"] = "urn:viewtrace:ui-contract:v2"
        schema["properties"]["kind"] = {"const": kind}
        schema["$defs"]["node"]["properties"]["content_kind"] = {
            "enum": ["semantic", "inherited", "decorative"]
        }
    registry = Registry().with_resource(requirements["$id"], Resource.from_contents(requirements))
    return Draft202012Validator(schema, registry=registry)
