"""Allow the shared reader to live in a second next package on the import path."""
from pkgutil import extend_path

__path__ = extend_path(__path__, __name__)
