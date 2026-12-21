"""Alias: el código vive en la librería petra-comun (interno)."""
import sys

from petra_comun import interno as _m

sys.modules[__name__] = _m
