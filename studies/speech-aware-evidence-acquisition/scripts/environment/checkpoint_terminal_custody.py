"""Fail-closed seam for terminal checkpoint and FIT custody verification."""


def validate_terminal_custody(*, cfg, candidate, plan, data):
    raise ValueError('terminal custody verifier is not implemented; finalize is held')
