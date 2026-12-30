"""CLI entrypoint for tool-schema-json-minifier."""
import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .core import SchemaMinifierError, minify_from_payload


def _demo_payload() -> Dict[str, Any]:
    coord_schema = {
        "type": "object",
        "description": "Geographic WGS84 coordinate pair used for routing calculations and waypoint lookup.",
        "properties": {
            "lat": {"type": "number", "minimum": -90, "maximum": 90, "examples": [37.7749]},
            "lon": {"type": "number", "minimum": -180, "maximum": 180, "examples": [-122.4194]},
        },
        "required": ["lat", "lon"],
        "additionalProperties": False,
    }
    return {
        "options": {"max_description_chars": 60, "deduplicate_defs": True},
        "schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "RouteToolInput",
            "type": "object",
            "properties": {
                "origin": coord_schema,
                "destination": coord_schema,
                "mode": {"type": "string", "enum": ["drive", "walk", "transit"], "default": "drive"},
            },
            "required": ["origin", "destination"],
        },
    }


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tool-schema-json-minifier",
        description="Compress verbose JSON Schema tool specs while preserving validation constraints.",
    )
    parser.add_argument("--demo", action="store_true", help="Run built-in schema minification demo")
    parser.add_argument("--input", type=str, help="Path to JSON file with schema or tools list")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    if args.demo:
        res = minify_from_payload(_demo_payload())
        if args.json:
            print(json.dumps({"demo": True, **res}, indent=2))
        else:
            print(
                f"tokens={res['original_tokens']}->{res['minified_tokens']} "
                f"savings={res['token_savings_ratio']:.1%} hoisted={res['hoisted_defs_count']} "
                f"preserved={res['constraints_preserved']}"
            )
        return 0

    if not args.input:
        parser.error("Provide --input <path> or --demo")

    try:
        payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
        res = minify_from_payload(payload)
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, SchemaMinifierError) as exc:
        print(json.dumps({"error": str(exc)}), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print(
            f"tokens={res['original_tokens']}->{res['minified_tokens']} "
            f"savings={res['token_savings_ratio']:.1%}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
