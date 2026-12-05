"""Deterministic ORM model discovery for Alembic metadata registration.

Domain modules place their SQLAlchemy models in ``nexa_ai.<module>.models``.
Calling ``discover_models()`` imports every existing module ``models`` package
so all ``Base`` subclasses register on ``Base.metadata`` before Alembic runs.
"""

import importlib
import importlib.util
from collections.abc import Iterable

from nexa_ai.core.registry import ARCHITECTURAL_MODULES


def iter_candidate_model_modules(
    package_names: Iterable[str] | None = None,
) -> tuple[str, ...]:
    """Return candidate ``nexa_ai.<module>.models`` import paths in deterministic order."""
    if package_names is None:
        names = [descriptor.name for descriptor in ARCHITECTURAL_MODULES]
    else:
        names = list(package_names)
    return tuple(f"nexa_ai.{name}.models" for name in sorted(set(names)))


def discover_models(
    *,
    package_names: Iterable[str] | None = None,
    extra_modules: Iterable[str] = (),
) -> tuple[str, ...]:
    """Import all present ORM model modules so their tables register on ``Base.metadata``.

    Missing ``<module>.models`` modules are skipped cleanly; genuine syntax or
    import errors inside an existing ``models`` module are raised immediately.
    """
    candidates = list(iter_candidate_model_modules(package_names))
    candidates.extend(extra_modules)

    imported: list[str] = []
    seen: set[str] = set()

    for module_path in candidates:
        if module_path in seen or module_path == __name__:
            continue
        seen.add(module_path)
        if importlib.util.find_spec(module_path) is not None:
            importlib.import_module(module_path)
            imported.append(module_path)

    return tuple(imported)
