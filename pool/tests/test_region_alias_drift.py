"""Regression checks for the region alias vocabulary across service boundaries.

``storage_base.py`` keeps a local dictionary for releases that predate the
shared package. These tests inspect that fallback directly, because importing
the module in the monorepo intentionally replaces it with ``mango_shared``.
The hourly checker has its own production copy for the system-python release;
it is checked as a value-compatible subset without changing that behavior.
"""

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if not (ROOT / "shared" / "mango_shared").is_dir() or not (ROOT / "share" / "src").is_dir():
    pytest.skip("monorepo sibling directories shared/ and share/src/ not present", allow_module_level=True)

sys.path.insert(0, str(ROOT / "shared"))
sys.path.insert(0, str(ROOT / "share" / "src"))

import ingress  # noqa: E402
from mango_shared.region import REGION_ALIASES as SHARED_ALIASES  # noqa: E402


def _literal_assignment(path: Path, name: str) -> dict:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
            value = ast.literal_eval(node.value)
            assert isinstance(value, dict), f"{path}:{name} must be a dictionary"
            return value
    raise AssertionError(f"{name} assignment not found in {path}")


def test_storage_fallback_matches_shared_region_aliases():
    storage_aliases = _literal_assignment(
        ROOT / "pool" / "core" / "storage_base.py", "REGION_ALIASES")
    assert storage_aliases == dict(SHARED_ALIASES)


def test_hourly_aliases_are_a_documented_shared_subset():
    hourly_aliases = _literal_assignment(
        ROOT / "pool" / "scripts" / "hourly_conn_check.py", "_REGION_ALIASES")
    assert all(SHARED_ALIASES.get(alias) == value
               for alias, value in hourly_aliases.items())
    assert set(SHARED_ALIASES) - set(hourly_aliases) == {
        "hong_kong", "south_korea", "united_kingdom", "united_states",
    }


def test_share_ingress_uses_every_shared_alias():
    for alias, canonical in SHARED_ALIASES.items():
        assert ingress.canonical_region(alias) == canonical
        assert ingress.canonical_region(alias.upper()) == canonical
