"""What a read of several records derives once for all of them, so each item's composer reads its share.

A read of one record derives each of these for itself. `services/record_batches.py` derives them
for a whole batch and hands them to the same composers.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from slate import models
from slate import schemas
from slate.services.issue_readiness import IssueReadiness
from slate.services.record_scores import Scores


@dataclass(frozen=True)
class BatchDerivations:
    """The batch's scores and readiness, and each item's row of its kind, parts, view and child issues, by record number."""

    scores: Scores
    readiness: IssueReadiness
    rows: Mapping[int, models.Issue | models.Initiative | models.Idea | models.Pursuit]
    parts: Mapping[int, schemas.RecordParts]
    issues: Mapping[int, schemas.Issue]
    children: Mapping[int, list[schemas.IssueSummary]]
    initiatives: Mapping[int, schemas.Initiative]
