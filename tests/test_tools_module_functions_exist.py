"""Version-skew guard, MODULE side: a tool must not call a lib function absent from the
PINNED oto-core.

`test_tools_client_methods_exist.py` covers a client CLASS (`_client().m()`). A connector
whose lib client is a module of functions (`from oto.tools.supabase import client as sb`,
then `sb.run_query(...)`) escaped it: the import succeeds, the attribute is only looked up
at call time, so a tool merged ahead of its lib tag passed CI and would have raised
`AttributeError` at its first call in prod.

This guard reads every `tools/*.py` statically: each `from oto.tools.<pkg> import <name>
[as <alias>]` whose target is a MODULE, then each `<alias>.<attr>` used in the file, and
checks the attribute exists on the module installed — in CI, the pinned tag.
"""
from __future__ import annotations

import ast
import importlib
import pathlib
import types

TOOLS = pathlib.Path(__file__).resolve().parents[1] / "oto_mcp" / "tools"


def _module_aliases(tree: ast.AST) -> dict[str, str]:
    """`{alias: "oto.tools.pkg.name"}` for every `from oto.tools… import name` that
    resolves to a module (a function or class imported by name is not this guard's)."""
    out: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("oto.tools"):
            for a in node.names:
                try:
                    obj = getattr(importlib.import_module(node.module), a.name, None)
                except ImportError:
                    continue  # an optional extra not installed: not this guard's to judge
                if isinstance(obj, types.ModuleType):
                    out[a.asname or a.name] = obj.__name__
    return out


def _missing() -> list[str]:
    missing = []
    for path in sorted(TOOLS.glob("*.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        aliases = _module_aliases(tree)
        if not aliases:
            continue
        for node in ast.walk(tree):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                    and node.value.id in aliases):
                mod = importlib.import_module(aliases[node.value.id])
                if not hasattr(mod, node.attr):
                    missing.append(f"{path.name}: {mod.__name__}.{node.attr}")
    return sorted(set(missing))


def test_every_lib_module_function_a_tool_calls_exists_at_the_pin():
    missing = _missing()
    assert not missing, (
        "tools call lib functions the installed (pinned) oto-core does not have — bump the "
        f"pin to a tag that carries them: {missing}")


def test_the_guard_covers_supabase():
    """Not vacuous: the Supabase tools are module-of-functions clients, read here."""
    tree = ast.parse((TOOLS / "supabase_act.py").read_text())
    assert _module_aliases(tree) == {"sb": "oto.tools.supabase.client"}
