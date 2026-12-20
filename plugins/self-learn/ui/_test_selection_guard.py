"""The CLI's selection guard, for `-p _test_selection_guard` in this package.

One copy lives in ../cli/_test_selection_guard.py, beside the accepted skip
reasons; this loads it by path, without putting the CLI folder on sys.path
(its conftest.py would then shadow this package's).
"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_spec = spec_from_file_location(
    "_cli_test_selection_guard", Path(__file__).resolve().parents[1] / "cli" / "_test_selection_guard.py"
)
_guard = module_from_spec(_spec)
_spec.loader.exec_module(_guard)

pytest_addoption = _guard.pytest_addoption
pytest_configure = _guard.pytest_configure
