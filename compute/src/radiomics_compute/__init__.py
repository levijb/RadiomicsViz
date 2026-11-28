"""Scientific extraction and bundle export for RadiomicsViz."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("radiomics-compute")
except PackageNotFoundError:
    __version__ = "0+unknown"
