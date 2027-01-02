"""Share compiled modules between the scratch copies made by a test."""
import os
import sys


def once(folder):
    import _imp
    import hashlib
    import marshal
    from _frozen_importlib_external import SourceFileLoader, SourceLoader

    if SourceFileLoader.source_to_code is not SourceLoader.source_to_code:
        return
    real = SourceLoader.source_to_code

    def source_to_code(self, data, path, **more):
        if not isinstance(data, bytes) or more:
            return real(self, data, path, **more)
        key = hashlib.sha1(data).hexdigest() + "." + sys.implementation.cache_tag + str(sys.flags.optimize)
        file = os.path.join(folder, key)
        try:
            with open(file, "rb") as f:
                digest, body = f.read(20), f.read()
            # Even a damaged file can be a valid marshal stream.
            if hashlib.sha1(body).digest() == digest:
                code = marshal.loads(body)
                _imp._fix_co_filename(code, path)
                return code
        except (OSError, EOFError, ValueError, TypeError):
            pass
        code = real(self, data, path, **more)
        aside = f"{file}.{os.getpid()}.{id(code)}"
        try:
            body = marshal.dumps(code)
            with open(aside, "wb") as f:
                f.write(hashlib.sha1(body).digest())
                f.write(body)
            os.replace(aside, file)
        except OSError:
            pass
        return code

    SourceFileLoader.source_to_code = source_to_code


def next_site():
    import importlib.machinery
    import importlib.util
    here = os.path.dirname(__file__)
    paths = sys.path[sys.path.index(here) + 1:]
    other = importlib.machinery.PathFinder.find_spec(__name__, [p for p in paths if p != here])
    if other and other.loader:
        module = importlib.util.module_from_spec(other)
        sys.modules[__name__] = module
        other.loader.exec_module(module)


if os.environ.get("BENCH_TEST_COMPILED"):
    once(os.environ["BENCH_TEST_COMPILED"])
next_site()
