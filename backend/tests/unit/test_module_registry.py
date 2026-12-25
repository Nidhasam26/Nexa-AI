"""Unit tests verifying all 14 real architectural modules exist and report active status."""

import importlib
import subprocess
import sys

import pytest

from nexa_ai.core.registry import ARCHITECTURAL_MODULES

pytestmark = pytest.mark.unit

EXPECTED_MODULE_NAMES = {
    "api",
    "core",
    "intelligence",
    "inference",
    "memory",
    "knowledge",
    "tools",
    "execution",
    "reflection",
    "research",
    "communication",
    "agents",
    "security",
    "monitoring",
}


def test_all_architectural_modules_are_registered_and_importable() -> None:
    registered_names = {module.name for module in ARCHITECTURAL_MODULES}
    assert registered_names == EXPECTED_MODULE_NAMES

    for descriptor in ARCHITECTURAL_MODULES:
        assert descriptor.status == "active"
        imported = importlib.import_module(f"nexa_ai.{descriptor.name}")
        assert getattr(imported, "MODULE_STATUS", None) == "active"
        assert descriptor.status == imported.MODULE_STATUS


def test_every_architectural_module_imports_cleanly_in_isolated_subprocess() -> None:
    """Verify no package triggers import-order circular ImportError when imported first."""
    procs = [
        (
            descriptor.name,
            subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    f"import nexa_ai.{descriptor.name} as m; assert m.MODULE_STATUS == 'active'",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ),
        )
        for descriptor in ARCHITECTURAL_MODULES
    ]
    for name, proc in procs:
        _out, err = proc.communicate(timeout=25)
        assert proc.returncode == 0, f"Isolated import failed for nexa_ai.{name}: {err}"
