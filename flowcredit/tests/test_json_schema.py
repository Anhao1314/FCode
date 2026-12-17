"""离线 JSON Schema 校验器：嵌套、union、引用、整型归一与拒绝路径。

网关以前只会校验扁平参数；MCP 的 ``inputSchema`` 一旦出现嵌套 object、
对象数组或 union，整件工具就被拒绝导入。校验器补上这一层，同时保持一个
运行时约束：证据链不能哈希浮点，所以整数值的浮点归一成整数，其余浮点拒绝。
"""

from __future__ import annotations

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from flowagent.tools.json_schema import (  # noqa: E402
    MAX_VALUE_BYTES,
    SchemaError,
    check_value_size,
    compile_schema,
    validate_value,
)

NESTED = {
    "type": "object",
    "required": ["query"],
    "properties": {
        "query": {"type": "string", "minLength": 1, "maxLength": 20},
        "filters": {
            "type": "object",
            "properties": {
                "tags": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                "mode": {"enum": ["fast", "deep"]},
            },
            "additionalProperties": False,
        },
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["id"],
                "properties": {"id": {"type": "string"}, "score": {"type": "number"}},
            },
        },
    },
}


class ValidateTests(unittest.TestCase):
    def test_nested_object_round_trips(self) -> None:
        value = {"query": "q", "filters": {"tags": ["a"], "limit": 5, "mode": "deep"},
                 "items": [{"id": "x", "score": 2.5}]}
        self.assertEqual(validate_value(value, NESTED, root=NESTED), value)

    def test_whole_floats_become_ints_and_other_floats_are_refused(self) -> None:
        self.assertEqual(
            validate_value({"query": "q", "filters": {"limit": 2.0}}, NESTED, root=NESTED)["filters"]["limit"],
            2,
        )
        with self.assertRaises(SchemaError) as ctx:
            validate_value({"query": "q", "filters": {"limit": 2.5}}, NESTED, root=NESTED)
        self.assertIn("filters.limit", ctx.exception.message)

    def test_every_refusal_names_the_path(self) -> None:
        cases = (
            ({"filters": {}}, "query"),
            ({"query": "q", "filters": {"unknown": 1}}, "filters.unknown"),
            ({"query": "q", "filters": {"mode": "slow"}}, "filters.mode"),
            ({"query": "q", "filters": {"limit": 101}}, "filters.limit"),
            ({"query": "q", "filters": {"tags": ["a", "b", "c", "d"]}}, "filters.tags"),
            ({"query": "q", "items": [{"score": 1}]}, "items[0].id"),
            ({"query": ""}, "query"),
            ({"query": "x" * 21}, "query"),
        )
        for value, expected in cases:
            with self.subTest(value=value), self.assertRaises(SchemaError) as ctx:
                validate_value(value, NESTED, root=NESTED)
            self.assertIn(expected, ctx.exception.message)

    def test_unions(self) -> None:
        either = {"anyOf": [{"type": "string"}, {"type": "integer"}]}
        self.assertEqual(validate_value("a", either, root=either), "a")
        self.assertEqual(validate_value(3, either, root=either), 3)
        with self.assertRaises(SchemaError):
            validate_value(3.5, either, root=either)
        exactly = {"oneOf": [{"type": "number"}, {"type": "integer"}]}
        with self.assertRaises(SchemaError):
            validate_value(1, exactly, root=exactly)
        self.assertEqual(validate_value(1.5, exactly, root=exactly), 1.5)

    def test_local_ref(self) -> None:
        doc = {
            "$defs": {"Point": {"type": "object", "required": ["x", "y"],
                                "properties": {"x": {"type": "integer"}, "y": {"type": "integer"}}}},
            "type": "object",
            "properties": {"p": {"$ref": "#/$defs/Point"}},
        }
        compile_schema(doc)
        self.assertEqual(validate_value({"p": {"x": 1, "y": 2}}, doc, root=doc), {"p": {"x": 1, "y": 2}})
        with self.assertRaises(SchemaError) as ctx:
            validate_value({"p": {"x": 1}}, doc, root=doc)
        self.assertIn("p.y", ctx.exception.message)

    def test_an_external_ref_is_refused_at_compile(self) -> None:
        with self.assertRaises(SchemaError) as ctx:
            compile_schema({"$ref": "https://example.test/s.json"})
        self.assertIn("local references", ctx.exception.message)

    def test_unknown_keywords_are_ignored_like_the_spec_says(self) -> None:
        schema = {"type": "object", "title": "x", "x-new-draft-keyword": True,
                  "properties": {"a": {"type": "string", "$comment": "hi"}}}
        self.assertEqual(validate_value({"a": "ok"}, schema, root=schema), {"a": "ok"})

    def test_bare_object_schema_accepts_json_without_floats(self) -> None:
        schema = {"type": "object"}
        self.assertEqual(validate_value({"a": [1, {"b": "c"}]}, schema, root=schema),
                         {"a": [1, {"b": "c"}]})
        with self.assertRaises(SchemaError):
            validate_value({"a": 1.25}, schema, root=schema)

    def test_depth_cap(self) -> None:
        deep: dict = {}
        node = deep
        for _ in range(20):
            nxt: dict = {}
            node["properties"] = {"x": nxt}
            node = nxt
        with self.assertRaises(SchemaError):
            compile_schema(deep)

    def test_value_size_cap(self) -> None:
        check_value_size({"a": "x" * 10})
        with self.assertRaises(SchemaError):
            check_value_size({"a": "x" * (MAX_VALUE_BYTES + 1)})

    def test_none_against_a_nullable_union(self) -> None:
        schema = {"type": ["string", "null"]}
        self.assertIsNone(validate_value(None, schema, root=schema))
        plain = {"type": "string"}
        with self.assertRaises(SchemaError):
            validate_value(None, plain, root=plain)

    def test_prefix_items(self) -> None:
        schema = {"type": "array", "prefixItems": [{"type": "string"}, {"type": "integer"}]}
        self.assertEqual(validate_value(["a", 2], schema, root=schema), ["a", 2])
        with self.assertRaises(SchemaError):
            validate_value([2, "a"], schema, root=schema)


class GateIntegrationTests(unittest.TestCase):
    """A schema-carrying Param is enforced by the same gate validator."""

    def test_validate_arguments_uses_the_attached_schema(self) -> None:
        from flowagent.core.contracts import AgentError
        from flowagent.tools.base import Param, ToolSpec, validate_arguments

        spec = ToolSpec(
            name="mcp__fake__blob", summary="", effect="write",
            params=(Param(name="payload", kind="object", required=True, schema=NESTED),),
            handler=lambda _: {},
        )
        value = {"query": "q", "filters": {"limit": 3}}
        self.assertEqual(
            validate_arguments(spec, {"payload": value})["payload"], value,
        )
        with self.assertRaises(AgentError) as ctx:
            validate_arguments(spec, {"payload": {"filters": {}}})
        self.assertEqual(ctx.exception.code, "TOOL_ARGUMENTS_INVALID")
        self.assertIn("query", ctx.exception.message)

    def test_the_model_facing_schema_is_the_provider_schema(self) -> None:
        from flowagent.providers.tool_schema import to_openai_tools
        from flowagent.tools.base import Param, ToolSpec
        from flowagent.tools.registry import ToolRegistry

        spec = ToolSpec(
            name="mcp__fake__blob", summary="", effect="write",
            params=(Param(name="payload", kind="object", required=True, schema=NESTED),),
            handler=lambda _: {},
        )
        tools = to_openai_tools(ToolRegistry([spec]))
        shown = tools[0]["function"]["parameters"]["properties"]["payload"]
        self.assertEqual(shown, NESTED, "模型看到的必须是提供方原样的 schema")
        self.assertEqual(tools[0]["function"]["parameters"]["required"], ["payload"])

    def test_flat_params_keep_their_old_rendering(self) -> None:
        from flowagent.providers.tool_schema import to_openai_tools
        from flowagent.tools.base import Param, ToolSpec
        from flowagent.tools.registry import ToolRegistry

        spec = ToolSpec(
            name="echo", summary="", effect="read",
            params=(Param(name="tags", kind="array", maximum=3),), handler=lambda _: {},
        )
        shown = to_openai_tools(ToolRegistry([spec]))[0]["function"]["parameters"]["properties"]["tags"]
        self.assertEqual(shown["items"], {"type": "string"})
        self.assertEqual(shown["maxItems"], 3)


if __name__ == "__main__":
    unittest.main()