from numba import jit


def _compile(fun, options):
    try:
        return jit(**{**options, "cache": True})(fun)
    except RuntimeError:
        return jit(**{**options, "cache": False})(fun)


def maybe_jit(*jit_args, **jit_kwargs):
    options = {**jit_kwargs, "nopython": True}

    def wrapper(fun):
        return _compile(fun, options)

    return wrapper
