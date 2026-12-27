"""The same closed JSON Schema is used by HTTP handlers and strict Pydantic adapters."""

import json
from functools import lru_cache
from pathlib import Path
from typing import Any
from jsonschema import Draft202012Validator, FormatChecker
from pydantic import RootModel, model_validator

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    return json.loads((ROOT / "contracts" / f"{name}.json").read_text())


SCHEMA = load("domain.schema")
API = load("openapi")
VERSION = API["info"]["version"]
OWNER_COOKIE = API["components"]["securitySchemes"]["ownerSession"]["name"]
M4_COOKIE = API["components"]["securitySchemes"]["m4OwnerSession"]["name"]
# This marker is not a grant. It lets a CLI select the correct cookie on restore.
M4_SESSION_PREFIX = "m4."
MATRIX = load("commands")["commands"]
STATES = load("states")["transitions"]
ERRORS = {name: int(code) for code, names in API["x-error-map"].items() for name in names}
fmt = FormatChecker()


@lru_cache(None)
def validator(name):
    return Draft202012Validator({**SCHEMA, "$ref": "#/$defs/" + name}, format_checker=fmt)


def adapter(name):
    class Wire(RootModel[Any]):
        @model_validator(mode="before")
        @classmethod
        def match(cls, value):
            error = next(validator(name).iter_errors(value), None)
            if error is not None:
                raise ValueError(f"{name}: {error.json_path} {error.validator}")
            return value

    Wire.__name__ = name
    return Wire


types = {name: adapter(name) for name in SCHEMA["$defs"]}


def check(name, value):
    return types[name].model_validate(value).root
