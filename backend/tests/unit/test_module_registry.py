"""Unit tests verifying all 19 architectural modules exist and report honest status."""

import importlib

import pytest

from nexa_ai.core.registry import ARCHITECTURAL_MODULES

pytestmark = pytest.mark.unit

EXPECTED_MODULE_NAMES = {
    "api",
    "core",
    "perception",
    "input_processing",
    "intelligence",
    "reasoning",
    "inference",
    "memory",
    "knowledge",
    "planning",
    "decision",
    "tools",
    "execution",
    "learning",
    "reflection",
    "communication",
    "agents",
    "security",
    "monitoring",
}


def test_all_architectural_modules_are_registered_and_importable() -> None:
    registered_names = {module.name for module in ARCHITECTURAL_MODULES}
    assert registered_names == EXPECTED_MODULE_NAMES

    for descriptor in ARCHITECTURAL_MODULES:
        imported = importlib.import_module(f"nexa_ai.{descriptor.name}")
        assert hasattr(imported, "MODULE_STATUS")
        assert descriptor.status == imported.MODULE_STATUS
