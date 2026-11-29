"""Lossless adapter from SQLite REAL accounting to discrete token counts."""
import math

def logical_count(value):
    if type(value) is int and value>=0:return value
    if type(value) is float and math.isfinite(value) and value>=0 and value<=2**53-1 and value.is_integer():return int(value)
    raise ValueError('logical token count must be a nonnegative exact integer')
