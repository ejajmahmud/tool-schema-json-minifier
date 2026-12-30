"""Tool Schema JSON Minifier for lossless JSON Schema compression."""
from .core import (
    MinifyOptions,
    MinifyReport,
    SchemaMinifierError,
    estimate_json_tokens,
    minify_from_payload,
    minify_tool_schema,
    minify_tool_suite,
    verify_constraints_preserved,
)

__version__ = "0.1.0"
__all__ = [
    "MinifyOptions",
    "MinifyReport",
    "SchemaMinifierError",
    "estimate_json_tokens",
    "minify_from_payload",
    "minify_tool_schema",
    "minify_tool_suite",
    "verify_constraints_preserved",
]
