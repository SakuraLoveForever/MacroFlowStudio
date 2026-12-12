"""Prepare local imports in the disposable Python source workers."""
from importlib.machinery import PathFinder, SourceFileLoader
import os
from pathlib import Path
import sys


class _FreshSourceLoader(SourceFileLoader):
    def get_code(self, fullname):
        # A timestamp-based cache can hide a same-size edit in the same second.
        return self.source_to_code(self.get_data(self.path), self.path)


class _LocalSourceFinder(PathFinder):
    def __init__(self, directory: Path):
        self.directory = directory

    def find_spec(self, fullname, path=None, target=None):
        spec = PathFinder.find_spec(fullname, path, target)
        if (spec is not None and type(spec.loader) is SourceFileLoader
                and Path(spec.loader.path).is_relative_to(self.directory)):
            spec.loader = _FreshSourceLoader(fullname, spec.loader.path)
        return spec


def prepare_python_source(directory: Path) -> None:
    """Resolve sibling modules from source in the current worker process."""
    os.chdir(directory)
    sys.path.insert(0, str(directory))
    if PathFinder in sys.meta_path:
        sys.meta_path[sys.meta_path.index(PathFinder)] = _LocalSourceFinder(directory)
