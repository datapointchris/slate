"""The derivations a read composes beside its record's own rows, so a read that selects fields runs only those it needs.

`api/field_selection.py` says which derivation each selected path needs. A composer takes the set
and skips each derivation outside it, standing in an empty one where its view reads it anyway.
The fields that the stand-in leaves wrong are outside the selection, so the cut answer never
carries them.
"""

from enum import StrEnum


class Derivation(StrEnum):
    """One part of an answer that a read computes beyond its record's columns."""

    SCORE = 'score'
    ESTIMATE = 'estimate'
    READINESS = 'readiness'
    PARTS = 'parts'
    CHANGES = 'changes'
    ISSUES = 'issues'
    INITIATIVES = 'initiatives'
    PULL_REQUESTS = 'pull_requests'
    SPEND = 'spend'


# What a read that selects nothing composes: every derivation its answer carries.
EVERY_DERIVATION = frozenset(Derivation)
