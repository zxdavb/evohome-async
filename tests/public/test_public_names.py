"""Test that tests/public uses only the library's public names.

That suite tests the library as a consumer (e.g. Home Assistant) uses it, so a change
to it is a change to the public API. Ruff's check of private names (SLF001) is off for
all of tests/, so this test keeps that suite to public names: no private module (e.g.
_evohome), no private name (e.g. _clear_config), whether imported, read as an attribute,
or patched (by its dotted path, or by patch.object).

A test that needs a private name belongs in tests/internal.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

PUBLIC_SUITE = Path(__file__).parent  # this module included


def _is_private(name: str) -> bool:
    """Return True if a name is private (but not a dunder)."""
    return name.startswith("_") and not name.startswith("__")


def _private_names(tree: ast.Module) -> list[str]:
    """Return the private names that a module uses, each with its line number."""

    found: list[str] = []

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [
                f"{node.lineno}: import {a.name}"
                for a in node.names
                if any(_is_private(p) for p in a.name.split("."))
            ]

        elif isinstance(node, ast.ImportFrom):
            if any(_is_private(p) for p in (node.module or "").split(".")):
                found.append(f"{node.lineno}: from {node.module} import ...")
            found += [
                f"{node.lineno}: import {a.name}"
                for a in node.names
                if _is_private(a.name)
            ]

        elif isinstance(node, ast.Attribute) and _is_private(node.attr):
            found.append(f"{node.lineno}: .{node.attr}")

        # a patch target, e.g. "_evohome.auth.AbstractAuth.request"
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "." in node.value
            and node.value.replace(".", "").replace("_", "").isalnum()
            and any(_is_private(p) for p in node.value.split("."))
        ):
            found.append(f"{node.lineno}: {node.value!r}")

        # e.g. patch.object(zone, "_status")
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "object"
            and len(node.args) > 1
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
            and _is_private(node.args[1].value)
        ):
            found.append(f"{node.lineno}: patch.object(..., {node.args[1].value!r})")

    return found


@pytest.mark.parametrize(
    "path",
    sorted(PUBLIC_SUITE.glob("*.py")),
    ids=lambda p: p.name,
)
def test_public_suite_uses_public_names(path: Path) -> None:
    """Test a module of tests/public uses no private name (of the library)."""

    found = _private_names(ast.parse(path.read_text(), str(path)))
    assert not found, f"{path.name} uses private names:\n" + "\n".join(found)


def test_private_names_are_found() -> None:
    """Test the check finds each kind of private name (so a pass means something)."""

    source = """
import _evohome.helpers
from _evohome import exceptions
from evohomeasync2.schemas import _LocationIdT
ec2._clear_config()
patch("_evohome.auth.AbstractAuth.request")
patch.object(zone, "_status")
"""

    # one per line of the source
    assert len(_private_names(ast.parse(source))) == len(source.strip().splitlines())


def test_public_names_are_not_found() -> None:
    """Test the check finds no false positives (dunders, private names of the test)."""

    source = """
from __future__ import annotations
import evohomeasync2 as evo2
def _helper() -> None: ...
_helper()
evo2.__all__
patch("evohomeasync2.auth.Auth.get")
"""

    assert _private_names(ast.parse(source)) == []
