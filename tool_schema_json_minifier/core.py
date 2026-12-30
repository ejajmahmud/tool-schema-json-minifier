"""Core JSON Schema minification, $defs hoisting, and constraint verification."""
import copy
import hashlib
import json
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple


VALIDATION_KEYS = {
    "type",
    "properties",
    "required",
    "enum",
    "const",
    "pattern",
    "format",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
    "minItems",
    "maxItems",
    "uniqueItems",
    "items",
    "prefixItems",
    "additionalProperties",
    "anyOf",
    "oneOf",
    "allOf",
    "not",
    "$ref",
    "default",
    "nullable",
}

METADATA_KEYS = {"$schema", "$id", "$comment", "title", "readOnly", "writeOnly", "deprecated"}


class SchemaMinifierError(ValueError):
    """Raised when an input schema or minification config is invalid."""


@dataclass(frozen=True)
class MinifyOptions:
    """Configuration options controlling lossless schema compression."""

    strip_examples: bool = True
    strip_metadata: bool = True
    max_description_chars: Optional[int] = 90
    deduplicate_defs: bool = True
    min_hoist_bytes: int = 48
    compact_whitespace: bool = True

    def __post_init__(self) -> None:
        if self.max_description_chars is not None and self.max_description_chars < 0:
            raise SchemaMinifierError("max_description_chars must be >= 0 or None")
        if self.min_hoist_bytes < 16:
            raise SchemaMinifierError("min_hoist_bytes must be >= 16")


@dataclass(frozen=True)
class MinifyReport:
    """Result and savings metrics from minifying a tool JSON Schema."""

    minified_schema: Dict[str, Any]
    original_bytes: int
    minified_bytes: int
    original_tokens: int
    minified_tokens: int
    token_savings_ratio: float
    hoisted_defs_count: int
    constraints_preserved: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "minified_schema": self.minified_schema,
            "original_bytes": self.original_bytes,
            "minified_bytes": self.minified_bytes,
            "original_tokens": self.original_tokens,
            "minified_tokens": self.minified_tokens,
            "token_savings_ratio": round(self.token_savings_ratio, 6),
            "hoisted_defs_count": self.hoisted_defs_count,
            "constraints_preserved": self.constraints_preserved,
        }


def estimate_json_tokens(obj: Any) -> int:
    """Deterministic compact JSON token estimator (~3.6 chars/token for JSON punctuation)."""
    serialized = json.dumps(obj, separators=(",", ":"), sort_keys=True)
    return max(1, (len(serialized) + 3) // 4)


def _canonical_json(node: Any) -> str:
    return json.dumps(node, separators=(",", ":"), sort_keys=True)


def _prune_node(node: Any, options: MinifyOptions) -> Any:
    if isinstance(node, list):
        return [_prune_node(item, options) for item in node]
    if not isinstance(node, dict):
        return node

    out: Dict[str, Any] = {}
    for key, val in node.items():
        if options.strip_examples and key in {"examples", "example"}:
            continue
        if options.strip_metadata and key in METADATA_KEYS:
            continue
        if key == "description" and isinstance(val, str):
            cleaned = " ".join(val.split())
            if options.max_description_chars == 0:
                continue
            if options.max_description_chars is not None and len(cleaned) > options.max_description_chars:
                cleaned = cleaned[: max(1, options.max_description_chars - 3)].rstrip() + "..."
            if not cleaned:
                continue
            out[key] = cleaned
            continue
        if key == "properties" and isinstance(val, dict):
            out[key] = {pk: _prune_node(pv, options) for pk, pv in val.items()}
            continue
        if key in {"$defs", "definitions"} and isinstance(val, dict):
            out[key] = {dk: _prune_node(dv, options) for dk, dv in val.items()}
            continue
        if key == "required" and isinstance(val, list):
            out[key] = list(dict.fromkeys(val))
            continue
        out[key] = _prune_node(val, options)
    return out


def _is_hoistable_schema(node: Any, min_bytes: int) -> bool:
    if not isinstance(node, dict):
        return False
    if "$ref" in node and len(node) == 1:
        return False
    if "properties" not in node and "enum" not in node and "anyOf" not in node and "oneOf" not in node:
        return False
    return len(_canonical_json(node)) >= min_bytes


def _hoist_duplicate_subschemas(root: Dict[str, Any], min_bytes: int) -> Tuple[Dict[str, Any], int]:
    """Find structurally identical subschemas appearing >=2 times and hoist to $defs."""
    counts: Dict[str, int] = {}
    samples: Dict[str, Dict[str, Any]] = {}

    def count_walk(node: Any, is_root: bool = False, in_defs: bool = False) -> None:
        if isinstance(node, list):
            for it in node:
                count_walk(it, False, in_defs)
            return
        if not isinstance(node, dict):
            return
        if not is_root and not in_defs and _is_hoistable_schema(node, min_bytes):
            sig = hashlib.sha256(_canonical_json(node).encode("utf-8")).hexdigest()[:12]
            counts[sig] = counts.get(sig, 0) + 1
            samples.setdefault(sig, node)
        for k, v in node.items():
            if k in {"$defs", "definitions"} and isinstance(v, dict):
                for dv in v.values():
                    count_walk(dv, False, True)
            else:
                count_walk(v, False, in_defs)

    count_walk(root, is_root=True, in_defs=False)
    dup_sigs = [sig for sig, cnt in sorted(counts.items()) if cnt >= 2]
    if not dup_sigs:
        return root, 0

    working = copy.deepcopy(root)
    existing_defs = dict(working.get("$defs", {}))
    sig_to_ref: Dict[str, str] = {}
    seq = 1
    for sig in dup_sigs:
        # Only hoist if replacing N occurrences saves bytes
        sample_len = len(_canonical_json(samples[sig]))
        ref_name = f"S{seq}"
        while ref_name in existing_defs:
            seq += 1
            ref_name = f"S{seq}"
        ref_len = len(f'{{"$ref":"#/$defs/{ref_name}"}}')
        n_occ = counts[sig]
        saved = (n_occ * sample_len) - (sample_len + len(ref_name) + 4 + n_occ * ref_len)
        if saved > 0:
            existing_defs[ref_name] = copy.deepcopy(samples[sig])
            sig_to_ref[sig] = f"#/$defs/{ref_name}"
            seq += 1

    if not sig_to_ref:
        return root, 0

    def rewrite(node: Any, is_root: bool = False, in_defs: bool = False) -> Any:
        if isinstance(node, list):
            return [rewrite(it, False, in_defs) for it in node]
        if not isinstance(node, dict):
            return node
        if not is_root and not in_defs and _is_hoistable_schema(node, min_bytes):
            sig = hashlib.sha256(_canonical_json(node).encode("utf-8")).hexdigest()[:12]
            if sig in sig_to_ref:
                return {"$ref": sig_to_ref[sig]}
        rebuilt: Dict[str, Any] = {}
        for k, v in node.items():
            if k in {"$defs", "definitions"} and isinstance(v, dict):
                rebuilt[k] = {dk: rewrite(dv, False, True) for dk, dv in v.items()}
            else:
                rebuilt[k] = rewrite(v, False, in_defs)
        return rebuilt

    result = rewrite(working, is_root=True, in_defs=False)
    result["$defs"] = existing_defs
    return result, len(sig_to_ref)


def _extract_constraint_signature(schema: Dict[str, Any]) -> Dict[str, Any]:
    """Resolve $refs and collect validation constraints for equivalence checking."""
    defs: Dict[str, Any] = {}
    for container in ("$defs", "definitions"):
        if isinstance(schema.get(container), dict):
            defs.update(schema[container])

    def norm(node: Any, depth: int = 0) -> Any:
        if depth > 20:
            return node
        if isinstance(node, list):
            return [norm(i, depth + 1) for i in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node and isinstance(node["$ref"], str):
            ref = node["$ref"]
            for prefix in ("#/$defs/", "#/definitions/"):
                if ref.startswith(prefix):
                    target = defs.get(ref[len(prefix) :])
                    if isinstance(target, dict):
                        merged = dict(target)
                        for k, v in node.items():
                            if k != "$ref":
                                merged[k] = v
                        return norm(merged, depth + 1)
        out: Dict[str, Any] = {}
        for k in sorted(node.keys()):
            if k in VALIDATION_KEYS:
                if k == "properties" and isinstance(node[k], dict):
                    out[k] = {pk: norm(node[k][pk], depth + 1) for pk in sorted(node[k].keys())}
                elif k == "required" and isinstance(node[k], list):
                    out[k] = sorted(set(node[k]))
                else:
                    out[k] = norm(node[k], depth + 1)
        return out

    return norm(schema)


def verify_constraints_preserved(original: Dict[str, Any], minified: Dict[str, Any]) -> bool:
    """Verify all JSON Schema validation constraints remain identical after minification."""
    return _extract_constraint_signature(original) == _extract_constraint_signature(minified)


def minify_tool_schema(
    schema: Dict[str, Any],
    options: Optional[MinifyOptions] = None,
) -> MinifyReport:
    """Minify a single JSON Schema tool definition and report byte/token savings."""
    if not isinstance(schema, dict) or not schema:
        raise SchemaMinifierError("schema must be a non-empty JSON Schema object")
    if options is None:
        options = MinifyOptions()

    orig_pretty = json.dumps(schema, indent=2, sort_keys=True)
    orig_bytes = len(orig_pretty.encode("utf-8"))
    orig_tokens = max(1, (orig_bytes + 3) // 4)

    pruned = _prune_node(schema, options)
    hoisted_count = 0
    if options.deduplicate_defs:
        pruned, hoisted_count = _hoist_duplicate_subschemas(pruned, options.min_hoist_bytes)

    if options.compact_whitespace:
        min_str = json.dumps(pruned, separators=(",", ":"), sort_keys=True)
    else:
        min_str = json.dumps(pruned, indent=2, sort_keys=True)

    min_bytes = len(min_str.encode("utf-8"))
    min_tokens = max(1, (min_bytes + 3) // 4)
    preserved = verify_constraints_preserved(schema, pruned)
    savings_ratio = max(0.0, (orig_tokens - min_tokens) / float(orig_tokens))

    return MinifyReport(
        minified_schema=pruned,
        original_bytes=orig_bytes,
        minified_bytes=min_bytes,
        original_tokens=orig_tokens,
        minified_tokens=min_tokens,
        token_savings_ratio=savings_ratio,
        hoisted_defs_count=hoisted_count,
        constraints_preserved=preserved,
    )


def minify_tool_suite(
    tools: Sequence[Dict[str, Any]],
    options: Optional[MinifyOptions] = None,
) -> Dict[str, Any]:
    """Minify a list of tool definitions (with 'inputSchema' or 'parameters') in batch."""
    if not tools:
        raise SchemaMinifierError("tools sequence must not be empty")
    results = []
    total_orig = 0
    total_min = 0
    all_preserved = True

    for tool in tools:
        if not isinstance(tool, dict):
            raise SchemaMinifierError("Each tool entry must be a JSON object")
        schema_key = "inputSchema" if "inputSchema" in tool else ("parameters" if "parameters" in tool else None)
        if schema_key is None:
            rep = minify_tool_schema(tool, options=options)
            results.append(rep.minified_schema)
        else:
            rep = minify_tool_schema(tool[schema_key], options=options)
            updated_tool = copy.deepcopy(tool)
            updated_tool[schema_key] = rep.minified_schema
            if options is None or options.max_description_chars != 0:
                if "description" in updated_tool and isinstance(updated_tool["description"], str):
                    max_c = (options.max_description_chars if options else 90)
                    desc = " ".join(updated_tool["description"].split())
                    if max_c is not None and len(desc) > max_c:
                        desc = desc[: max(1, max_c - 3)].rstrip() + "..."
                    updated_tool["description"] = desc
            results.append(updated_tool)
        total_orig += rep.original_tokens
        total_min += rep.minified_tokens
        all_preserved = all_preserved and rep.constraints_preserved

    return {
        "tools": results,
        "original_tokens": total_orig,
        "minified_tokens": total_min,
        "token_savings_ratio": round(max(0.0, (total_orig - total_min) / float(total_orig)), 6),
        "all_constraints_preserved": all_preserved,
    }


def minify_from_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Parse payload containing either 'schema' or 'tools' and optional 'options'."""
    if not isinstance(payload, dict):
        raise SchemaMinifierError("Payload must be a JSON object")
    raw_opts = payload.get("options", {})
    if not isinstance(raw_opts, dict):
        raise SchemaMinifierError("'options' must be a JSON object")
    opts = MinifyOptions(
        strip_examples=bool(raw_opts.get("strip_examples", True)),
        strip_metadata=bool(raw_opts.get("strip_metadata", True)),
        max_description_chars=raw_opts.get("max_description_chars", 90),
        deduplicate_defs=bool(raw_opts.get("deduplicate_defs", True)),
        min_hoist_bytes=int(raw_opts.get("min_hoist_bytes", 48)),
        compact_whitespace=bool(raw_opts.get("compact_whitespace", True)),
    )
    if "tools" in payload:
        return minify_tool_suite(payload["tools"], options=opts)
    if "schema" in payload:
        return minify_tool_schema(payload["schema"], options=opts).to_dict()
    raise SchemaMinifierError("Payload must provide either 'schema' or 'tools'")
