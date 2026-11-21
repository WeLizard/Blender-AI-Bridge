# SPDX-License-Identifier: GPL-3.0-or-later
"""AST gate and restricted globals for agent-authored bpy scripts.

This reduces accidents. It is not a security boundary: bpy itself can read and
write files through operators, so only run scripts from agents you trust.
"""

from __future__ import annotations

import ast
import builtins as _builtins
import importlib

ALLOWED_MODULES = {
    "bpy", "bmesh", "bpy_extras", "mathutils", "math", "random", "json", "re",
    "time", "datetime", "collections", "itertools", "functools", "colorsys",
    "statistics", "uuid", "hashlib", "base64", "struct", "numpy",
}

BLOCKED_NAMES = {
    "eval", "exec", "compile", "open", "input", "__import__", "globals",
    "locals", "vars", "breakpoint", "help", "exit", "quit", "memoryview",
}

BLOCKED_OPERATORS = {
    "quit_blender", "read_homefile", "open_mainfile", "save_mainfile",
    "save_as_mainfile", "save_homefile", "reload",
}

SAFE_BUILTIN_NAMES = (
    "abs", "all", "any", "ascii", "bin", "bool", "bytearray", "bytes",
    "callable", "chr", "dict", "dir", "divmod", "enumerate", "filter", "float",
    "format", "frozenset", "getattr", "hasattr", "hash", "hex", "int",
    "isinstance", "issubclass", "iter", "len", "list", "map", "max", "min",
    "next", "object", "oct", "ord", "pow", "range", "repr", "reversed",
    "round", "set", "setattr", "slice", "sorted", "str", "sum", "tuple",
    "type", "zip", "Exception", "ValueError", "TypeError", "RuntimeError",
    "KeyError", "IndexError", "AttributeError", "StopIteration",
    "NotImplementedError", "ArithmeticError", "ZeroDivisionError",
)

MAX_NODES = 20000


class SandboxError(ValueError):
    pass


def _chain(node):
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def validate(code, max_bytes=32 * 1024):
    if not isinstance(code, str):
        raise SandboxError("Script must be a string")
    if len(code.encode("utf-8")) > max_bytes:
        raise SandboxError(f"Script exceeds {max_bytes // 1024} KB")
    try:
        tree = ast.parse(code, filename="<agent>", mode="exec")
    except SyntaxError as exc:
        raise SandboxError(f"SyntaxError: {exc.msg} (line {exc.lineno})") from exc

    for count, node in enumerate(ast.walk(tree), start=1):
        if count > MAX_NODES:
            raise SandboxError(f"Script exceeds {MAX_NODES} AST nodes")
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check_module(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                raise SandboxError("Relative imports are not allowed")
            _check_module(node.module or "")
        elif isinstance(node, ast.Name) and node.id in BLOCKED_NAMES:
            raise SandboxError(f"Use of '{node.id}' is not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__"):
                raise SandboxError(f"Access to '{node.attr}' is not allowed")
            chain = _chain(node)
            if chain.startswith("bpy.ops.") and chain.rsplit(".", 1)[-1] in BLOCKED_OPERATORS:
                raise SandboxError(f"Operator '{chain}' is blocked")
    return tree


def _check_module(name):
    root = name.split(".", 1)[0]
    if root not in ALLOWED_MODULES:
        raise SandboxError(f"Module '{name}' is not allowed")


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level:
        raise ImportError("Relative imports are not allowed")
    root = name.split(".", 1)[0]
    if root not in ALLOWED_MODULES:
        raise ImportError(f"Module '{name}' is not allowed")
    return importlib.import_module(name)


def safe_builtins(print_fn):
    namespace = {name: getattr(_builtins, name) for name in SAFE_BUILTIN_NAMES}
    namespace["print"] = print_fn
    namespace["__import__"] = _safe_import
    return namespace


def run(code, print_fn, max_bytes=32 * 1024, extra_globals=None):
    tree = validate(code, max_bytes=max_bytes)
    globals_dict = {"__builtins__": safe_builtins(print_fn), "__name__": "__agent__"}
    # Owner-enabled trusted helpers (e.g. agent_desk ``ws``); their own code is not gated.
    globals_dict.update(extra_globals or {})
    exec(compile(tree, "<agent>", "exec"), globals_dict)
    return globals_dict
