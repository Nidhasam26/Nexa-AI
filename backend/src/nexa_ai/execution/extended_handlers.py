"""Sandboxed handlers for math evaluation, memory, research inspection, code, and documents."""

from __future__ import annotations

import ast
import json
import math
import operator
import re
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Final

if TYPE_CHECKING:
    from nexa_ai.memory import MemoryService
    from nexa_ai.research import ResearchIntelligenceService

from nexa_ai.core.text import compute_tabular_highlights
from nexa_ai.execution.contracts import (
    ExecutionRecordCallback,
    ToolHandlerContext,
)
from nexa_ai.execution.engine import (
    DEFAULT_MAX_CONCURRENT_EXECUTIONS,
    DEFAULT_MAX_QUEUED_EXECUTIONS,
    ToolExecutionEngine,
)
from nexa_ai.execution.knowledge_handlers import (
    _sanitize_text,
    register_knowledge_tool_handlers,
)
from nexa_ai.knowledge import (
    KnowledgeGraphService,
    KnowledgeInferenceService,
    KnowledgeService,
    SemanticSearchService,
)
from nexa_ai.tools.errors import ToolDisabledError, ToolValidationError
from nexa_ai.tools.extended_definitions import (
    CODE_ANALYZE_TOOL,
    DOCUMENT_ANALYZE_TOOL,
    MATH_EVALUATE_TOOL,
    MEMORY_LOOKUP_TOOL,
    MEMORY_PROPOSE_SAVE_TOOL,
    RESEARCH_INSPECT_URL_TOOL,
    create_all_executable_tool_specs,
)
from nexa_ai.tools.registry import ToolRegistry

MAX_AST_NODES: Final[int] = 64
MAX_ABS_OPERAND: Final[float] = 1e12
MAX_EXPONENT: Final[float] = 64.0

_BINARY_OPS: Final[dict[type[ast.operator], Callable[[float, float], float]]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}

_SAFE_MATH_FUNCS: Final[dict[str, Callable[..., float]]] = {
    "abs": lambda x: abs(float(x)),
    "round": lambda x, ndigits=0: round(float(x), int(ndigits)),
    "min": lambda *args: min(float(a) for a in args),
    "max": lambda *args: max(float(a) for a in args),
    "sqrt": lambda x: math.sqrt(float(x)),
    "pow": lambda x, y: math.pow(float(x), float(y)),
    "floor": lambda x: float(math.floor(float(x))),
    "ceil": lambda x: float(math.ceil(float(x))),
}


def _eval_math_node(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _eval_math_node(node.body)
    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ToolValidationError("Only numeric constants are allowed in math expressions.")
        val = float(node.value)
        if not math.isfinite(val) or abs(val) > MAX_ABS_OPERAND:
            raise ToolValidationError("Numeric operand exceeds safe arithmetic bounds.")
        return val
    if isinstance(node, ast.UnaryOp):
        operand = _eval_math_node(node.operand)
        if isinstance(node.op, ast.UAdd):
            return operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise ToolValidationError("Unsupported unary arithmetic operator.")
    if isinstance(node, ast.BinOp):
        left = _eval_math_node(node.left)
        right = _eval_math_node(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(right) > MAX_EXPONENT:
                raise ToolValidationError("Exponent exceeds safe calculation ceiling (64).")
            res = float(math.pow(left, right))
        elif type(node.op) in _BINARY_OPS:
            if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0.0:
                raise ToolValidationError("Division or modulo by zero is not permitted.")
            res = float(_BINARY_OPS[type(node.op)](left, right))
        else:
            raise ToolValidationError("Unsupported binary arithmetic operator.")
        if not math.isfinite(res) or abs(res) > 1e18:
            raise ToolValidationError("Arithmetic result overflowed finite bounds.")
        return res
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.keywords:
            raise ToolValidationError("Only named pure math function calls are permitted.")
        func_name = node.func.id
        fn = _SAFE_MATH_FUNCS.get(func_name)
        if fn is None:
            raise ToolValidationError(f"Unsupported math function '{func_name}'.")
        if not node.args or len(node.args) > 8:
            raise ToolValidationError("Invalid argument count for math function.")
        args = [_eval_math_node(arg) for arg in node.args]
        try:
            res = float(fn(*args))
        except (ValueError, OverflowError) as exc:
            raise ToolValidationError("Invalid domain for math function evaluation.") from exc
        if not math.isfinite(res):
            raise ToolValidationError("Non-finite math function output.")
        return res
    raise ToolValidationError("Unsupported syntax construct in math expression.")


def safe_evaluate_math_expression(expression: str) -> dict[str, Any]:
    """Deterministically evaluate a bounded arithmetic expression using AST whitelisting."""
    cleaned = expression.strip().replace("^", "**")
    if not cleaned or len(cleaned) > 256:
        raise ToolValidationError("Math expression must be 1..256 characters.")
    try:
        tree = ast.parse(cleaned, mode="eval")
    except SyntaxError as exc:
        raise ToolValidationError("Invalid mathematical expression syntax.") from exc

    node_count = sum(1 for _ in ast.walk(tree))
    if node_count > MAX_AST_NODES:
        raise ToolValidationError("Mathematical expression exceeds maximum AST complexity.")

    result = _eval_math_node(tree)
    formatted = str(int(result)) if result.is_integer() else f"{result:.10g}"
    return {
        "expression": _sanitize_text(expression.strip(), 256),
        "result": result,
        "formatted": formatted,
    }


def analyze_code_snippet(*, language: str, code: str) -> dict[str, Any]:
    """Perform safe static syntax, symbol, and hygiene checks on bounded source code."""
    lines = code.splitlines() or [code]
    symbols: list[str] = []
    warnings: list[str] = []
    syntax_valid = True

    if language == "python":
        try:
            tree = ast.parse(code)
            with_open_ids: set[int] = set()
            for node in ast.walk(tree):
                if isinstance(node, (ast.With, ast.AsyncWith)):
                    for item in node.items:
                        if isinstance(item.context_expr, ast.Call):
                            with_open_ids.add(id(item.context_expr))

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    symbols.append(_sanitize_text(node.name, 80))
                    # Bug check: mutable default arguments (list/dict/set/comprehension)
                    all_defaults = [*node.args.defaults, *node.args.kw_defaults]
                    for default_val in all_defaults:
                        if isinstance(
                            default_val,
                            (ast.List, ast.Dict, ast.Set, ast.ListComp, ast.SetComp, ast.DictComp),
                        ):
                            warnings.append(
                                f"Line {node.lineno}: function '{_sanitize_text(node.name, 48)}' "
                                "uses a mutable default argument (shared across calls)."
                            )
                    # Bug check: unused locals & unreachable code within function scope
                    assigned_lines: dict[str, int] = {}
                    loaded_names: set[str] = set()
                    scope_stack: list[ast.AST] = list(node.body)
                    while scope_stack:
                        sub = scope_stack.pop()
                        if isinstance(
                            sub, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                        ):
                            continue
                        if isinstance(sub, ast.Name):
                            if isinstance(sub.ctx, ast.Store) and not sub.id.startswith("_"):
                                assigned_lines.setdefault(sub.id, sub.lineno)
                            elif isinstance(sub.ctx, (ast.Load, ast.Del)):
                                loaded_names.add(sub.id)
                        for block_attr in ("body", "orelse", "finalbody"):
                            block = getattr(sub, block_attr, None)
                            if isinstance(block, list) and len(block) >= 2:
                                for pos, stmt in enumerate(block[:-1]):
                                    if isinstance(stmt, (ast.Return, ast.Raise)):
                                        nxt = block[pos + 1]
                                        term = (
                                            "return"
                                            if isinstance(stmt, ast.Return)
                                            else "raise"
                                        )
                                        warnings.append(
                                            f"Line {nxt.lineno}: unreachable code after {term}."
                                        )
                                        break
                        scope_stack.extend(ast.iter_child_nodes(sub))
                    for pos, stmt in enumerate(node.body[:-1]):
                        if isinstance(stmt, (ast.Return, ast.Raise)):
                            nxt = node.body[pos + 1]
                            warnings.append(
                                f"Line {nxt.lineno}: unreachable code after "
                                f"{'return' if isinstance(stmt, ast.Return) else 'raise'}."
                            )
                            break
                    for var_name, v_line in assigned_lines.items():
                        if var_name not in loaded_names:
                            warnings.append(
                                f"Line {v_line}: local variable '{_sanitize_text(var_name, 40)}' "
                                "is assigned but never read."
                            )
                elif isinstance(node, ast.ClassDef):
                    symbols.append(_sanitize_text(node.name, 80))
                elif isinstance(node, ast.ExceptHandler) and node.type is None:
                    warnings.append(
                        f"Line {node.lineno}: bare 'except:' catches BaseException/"
                        "KeyboardInterrupt; catch a specific Exception subclass."
                    )
                elif isinstance(node, ast.Compare):
                    for op, comp in zip(node.ops, node.comparators, strict=False):
                        if (
                            isinstance(op, (ast.Eq, ast.NotEq))
                            and isinstance(comp, ast.Constant)
                            and comp.value in (None, True, False)
                        ):
                            warnings.append(
                                f"Line {node.lineno}: use 'is'/'is not' when comparing to "
                                f"{comp.value!r}."
                            )
                elif (
                    isinstance(node, ast.Assert)
                    and isinstance(node.test, ast.Tuple)
                    and node.test.elts
                ):
                    warnings.append(
                        f"Line {node.lineno}: 'assert (...)' asserts a non-empty tuple, "
                        "which is always True."
                    )
                elif (
                    isinstance(node, ast.BinOp)
                    and isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod))
                    and isinstance(node.right, ast.Constant)
                    and isinstance(node.right.value, (int, float))
                    and node.right.value == 0
                ):
                    warnings.append(
                        f"Line {node.lineno}: division or modulo by literal zero raises "
                        "ZeroDivisionError."
                    )
                elif isinstance(node, ast.Call):
                    if isinstance(node.func, ast.Name) and node.func.id in {"eval", "exec"}:
                        warnings.append(
                            f"Line {node.lineno}: avoid dynamic '{node.func.id}()' execution."
                        )
                    elif (
                        isinstance(node.func, ast.Name)
                        and node.func.id == "open"
                        and id(node) not in with_open_ids
                    ):
                        warnings.append(
                            f"Line {node.lineno}: 'open()' used without a 'with' context manager."
                        )
                    elif isinstance(node.func, ast.Attribute) and node.func.attr == "system":
                        warnings.append(
                            f"Line {node.lineno}: avoid shell execution via '.system()'."
                        )
                    elif isinstance(node.func, ast.Attribute) and node.func.attr == "loads":
                        warnings.append(
                            f"Line {node.lineno}: verify untrusted deserialization safety."
                        )
        except (SyntaxError, RecursionError, ValueError) as exc:
            syntax_valid = False
            detail = getattr(exc, "msg", None) or str(exc) or type(exc).__name__
            lineno = getattr(exc, "lineno", None) or 1
            warnings.append(
                f"Syntax error at line {lineno}: {_sanitize_text(str(detail), 120)}"
            )
    elif language == "json":
        try:
            json.loads(code)
        except ValueError as exc:
            syntax_valid = False
            warnings.append(f"Invalid JSON syntax: {_sanitize_text(str(exc), 140)}")
    elif language in {"typescript", "javascript"}:
        if code.count("{") != code.count("}") or code.count("(") != code.count(")"):
            syntax_valid = False
            warnings.append("Unbalanced braces or parentheses detected.")
        for match in re.findall(
            r"\b(?:function|class|const|interface)\s+([A-Za-z_][A-Za-z0-9_]*)", code
        ):
            symbols.append(_sanitize_text(match, 80))
        if re.search(r"\b(?:eval|Function|innerHTML)\b", code):
            warnings.append("Potential unsafe DOM/eval construct detected; prefer safe rendering.")
    elif language == "sql":
        upper = code.upper()
        for match in re.findall(
            r"\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+([A-Za-z_][A-Za-z0-9_.]*)", code, re.IGNORECASE
        ):
            symbols.append(_sanitize_text(match, 80))
        if "SELECT *" in upper:
            warnings.append("Avoid 'SELECT *'; list explicit columns for schema stability.")
        if re.search(r"\b(?:DELETE|UPDATE)\b", upper) and "WHERE" not in upper:
            warnings.append("DELETE/UPDATE statement without a WHERE clause affects all rows.")

    dedup_symbols: list[str] = []
    seen_sym: set[str] = set()
    for sym in symbols:
        if sym and sym not in seen_sym:
            seen_sym.add(sym)
            dedup_symbols.append(sym)
            if len(dedup_symbols) >= 30:
                break

    return {
        "language": language,
        "syntax_valid": syntax_valid,
        "line_count": max(1, len(lines)),
        "symbols": dedup_symbols,
        "warnings": warnings[:20],
    }


def analyze_document_text(*, title: str, content: str) -> dict[str, Any]:
    """Perform deterministic structure and summary point extraction on bounded text."""
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    words = re.findall(r"[A-Za-z0-9_-]+", content)
    headings = [
        _sanitize_text(line.lstrip("# ").strip(), 120) for line in lines if line.startswith("#")
    ][:15]
    numeric_highlights = compute_tabular_highlights(lines)
    highlights: list[str] = list(numeric_highlights)
    for line in lines:
        if line.startswith("#"):
            continue
        clean = _sanitize_text(line, 240)
        if len(clean) >= 20:
            highlights.append(clean)
        if len(highlights) >= 8:
            break
    return {
        "title": _sanitize_text(title, 160) or "Attached Document",
        "word_count": len(words),
        "line_count": len(content.splitlines()),
        "headings": headings,
        "highlights": highlights[:8],
    }


def create_full_tool_execution_engine(
    *,
    knowledge_service: KnowledgeService,
    graph_service: KnowledgeGraphService,
    inference_service: KnowledgeInferenceService,
    semantic_search_service: SemanticSearchService | None = None,
    memory_service: MemoryService | None = None,
    research_service: ResearchIntelligenceService | None = None,
    max_concurrent_executions: int = DEFAULT_MAX_CONCURRENT_EXECUTIONS,
    max_queued_executions: int = DEFAULT_MAX_QUEUED_EXECUTIONS,
    on_execution_record: ExecutionRecordCallback | None = None,
) -> ToolExecutionEngine:
    """Build a ``ToolExecutionEngine`` hosting all read-only knowledge + Milestone 10/11 tools."""
    registry = ToolRegistry(create_all_executable_tool_specs())
    engine = ToolExecutionEngine(
        registry,
        max_concurrent_executions=max_concurrent_executions,
        max_queued_executions=max_queued_executions,
        on_execution_record=on_execution_record,
    )
    register_knowledge_tool_handlers(
        engine,
        knowledge_service=knowledge_service,
        graph_service=graph_service,
        inference_service=inference_service,
        semantic_search_service=semantic_search_service,
    )

    async def handle_math(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        del ctx
        return safe_evaluate_math_expression(validated_input["expression"])

    async def handle_memory_lookup(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        if memory_service is None:
            return {"count": 0, "items": []}
        raw_query = validated_input.get("query") or None
        raw_limit = validated_input.get("limit", 10)
        items = await ctx.run_blocking(
            memory_service.list_memories,
            ctx.actor_user_id,
            query=raw_query,
            limit=raw_limit,
        )
        return {
            "count": len(items),
            "items": [
                {
                    "category": item.category,
                    "memory_key": item.memory_key,
                    "content": _sanitize_text(item.content, 500),
                }
                for item in items[:20]
            ],
        }

    async def handle_memory_save(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        if memory_service is None:
            raise ToolValidationError("Memory persistence service is not configured.")
        write_res = await ctx.run_blocking(
            memory_service.create_memory,
            ctx.actor_user_id,
            category=validated_input["category"],
            memory_key=validated_input["memory_key"],
            content=validated_input["content"],
            provenance="assistant_proposed_approved",
            overwrite_existing=bool(validated_input.get("overwrite_existing", False)),
        )
        return {
            "id": str(write_res.item.id),
            "memory_key": write_res.item.memory_key,
            "deduplicated": write_res.deduplicated,
        }

    async def handle_research_url(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        del ctx
        if research_service is None or not research_service.is_enabled:
            raise ToolDisabledError(
                RESEARCH_INSPECT_URL_TOOL.name,
                availability="disabled",
            )
        hit = await research_service.fetch_public_url(validated_input["url"])
        return {
            "title": _sanitize_text(hit.title, 160),
            "url": hit.url[:1024],
            "domain": _sanitize_text(hit.domain, 128),
            "snippet": _sanitize_text(hit.snippet, 800),
        }

    async def handle_code_analyze(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        del ctx
        return analyze_code_snippet(
            language=validated_input["language"],
            code=validated_input["code"],
        )

    async def handle_document_analyze(
        validated_input: Mapping[str, Any],
        ctx: ToolHandlerContext,
    ) -> Mapping[str, Any]:
        del ctx
        return analyze_document_text(
            title=validated_input.get("title") or "Attached Document",
            content=validated_input["content"],
        )

    engine.register_handler(MATH_EVALUATE_TOOL.name, handle_math)
    engine.register_handler(MEMORY_LOOKUP_TOOL.name, handle_memory_lookup)
    engine.register_handler(MEMORY_PROPOSE_SAVE_TOOL.name, handle_memory_save)
    engine.register_handler(RESEARCH_INSPECT_URL_TOOL.name, handle_research_url)
    engine.register_handler(CODE_ANALYZE_TOOL.name, handle_code_analyze)
    engine.register_handler(DOCUMENT_ANALYZE_TOOL.name, handle_document_analyze)
    return engine


__all__ = [
    "analyze_code_snippet",
    "analyze_document_text",
    "create_full_tool_execution_engine",
    "safe_evaluate_math_expression",
]
