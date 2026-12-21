"""Alias: el código vive en la librería petra-comun (db)."""
import sys

from petra_comun import db as _m

sys.modules[__name__] = _m
