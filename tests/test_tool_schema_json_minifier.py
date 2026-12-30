import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tool_schema_json_minifier import (
    MinifyOptions,
    SchemaMinifierError,
    minify_tool_schema,
    minify_tool_suite,
    verify_constraints_preserved,
)
from tool_schema_json_minifier.cli import main


class TestToolSchemaJsonMinifier(unittest.TestCase):
    def _coord(self):
        return {
            "type": "object",
            "properties": {
                "lat": {"type": "number", "minimum": -90, "maximum": 90, "examples": [37.77]},
                "lon": {"type": "number", "minimum": -180, "maximum": 180, "examples": [-122.41]},
            },
            "required": ["lat", "lon"],
            "additionalProperties": False,
        }

    def test_hoists_duplicate_subschemas_and_preserves_constraints(self):
        schema = {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "title": "TripInput",
            "type": "object",
            "properties": {
                "start": self._coord(),
                "end": self._coord(),
                "waypoints": {"type": "array", "items": self._coord(), "minItems": 0},
            },
            "required": ["start", "end"],
        }
        rep = minify_tool_schema(schema, MinifyOptions(deduplicate_defs=True))
        self.assertTrue(rep.constraints_preserved)
        self.assertEqual(rep.hoisted_defs_count, 1)
        self.assertIn("$defs", rep.minified_schema)
        self.assertLess(rep.minified_tokens, rep.original_tokens)

    def test_truncates_descriptions_and_strips_examples(self):
        schema = {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "A   very   long   search   query string with lots of redundant prose for testing truncation.",
                    "examples": ["hello world", "foo bar"],
                    "minLength": 2,
                }
            },
            "required": ["query"],
        }
        rep = minify_tool_schema(schema, MinifyOptions(max_description_chars=30, strip_examples=True))
        q = rep.minified_schema["properties"]["query"]
        self.assertLessEqual(len(q["description"]), 30)
        self.assertNotIn("examples", q)
        self.assertEqual(q["minLength"], 2)
        self.assertTrue(verify_constraints_preserved(schema, rep.minified_schema))

    def test_constraint_verifier_detects_missing_constraint(self):
        orig = {"type": "object", "properties": {"age": {"type": "integer", "minimum": 0}}, "required": ["age"]}
        broken = {"type": "object", "properties": {"age": {"type": "integer"}}, "required": ["age"]}
        self.assertFalse(verify_constraints_preserved(orig, broken))

    def test_minify_tool_suite_handles_mcp_and_openai_shapes(self):
        tools = [
            {
                "name": "search_docs",
                "description": "Search internal documentation.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"q": {"type": "string", "examples": ["auth"]}},
                    "required": ["q"],
                },
            }
        ]
        res = minify_tool_suite(tools)
        self.assertTrue(res["all_constraints_preserved"])
        self.assertLess(res["minified_tokens"], res["original_tokens"])

    def test_validation_errors(self):
        with self.assertRaises(SchemaMinifierError):
            minify_tool_schema({})
        with self.assertRaises(SchemaMinifierError):
            MinifyOptions(max_description_chars=-1)
        with self.assertRaises(SchemaMinifierError):
            minify_tool_suite([])

    def test_cli_demo_and_input_file(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = main(["--demo", "--json"])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertTrue(out["demo"])
        self.assertTrue(out["constraints_preserved"])

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "schema.json"
            p.write_text(
                json.dumps({"schema": {"type": "object", "properties": {"a": self._coord(), "b": self._coord()}}}),
                encoding="utf-8",
            )
            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = main(["--input", str(p), "--json"])
            self.assertEqual(rc2, 0)
            self.assertTrue(json.loads(out2.getvalue())["constraints_preserved"])


if __name__ == "__main__":
    unittest.main()
