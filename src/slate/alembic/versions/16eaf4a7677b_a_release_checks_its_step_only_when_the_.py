"""a release checks its step only when the holder says it finished

Revision ID: 16eaf4a7677b
Revises: c588ca8a658f
Create Date: 2026-12-13 19:47:57.949672

A release hands its step back unfinished, so `released` checks no step, and a release naming its
step finished ends the worklog `finished`. Each release before this one checked its step. Such a
worklog with a step becomes `finished`, unless a later worklog on the same record took the same
step. A later go at that step means the release handed it on partway, as a build coordinator does
at each phase's end. A release worklog naming no step checked nothing, so it stays `released`.

The release before reads `finished` as checked, as it reads `released`, so it serves the rewritten
rows as it served them before.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '16eaf4a7677b'
down_revision = 'c588ca8a658f'
branch_labels = None
depends_on = None

FINISH_EACH_RELEASE_NO_LATER_GO_TOOK_UP = """
UPDATE worklogs AS released
SET outcome = 'finished'
WHERE released.outcome = 'released'
  AND released.step IS NOT NULL
  AND NOT EXISTS (
      SELECT 1 FROM worklogs AS later
      WHERE later.record_number = released.record_number
        AND later.step = released.step
        AND later.sequence > released.sequence
  )
"""

# A release that finished its step ends the claim `released` and the worklog `finished` at one moment.
RELEASE_EACH_FINISHED_WITH_ITS_CLAIM = """
UPDATE worklogs AS worklog
SET outcome = 'released'
FROM claims AS claim
WHERE claim.id = worklog.claim_id
  AND claim.ending = 'released'
  AND worklog.outcome = 'finished'
  AND worklog.ended_ts = claim.ended_ts
"""

ACTOR = 'alembic/16eaf4a7677b'


def sign_as(actor: str) -> None:
    # The setting lasts the run's transaction, so the caller clears it before the next migration in the run.
    op.execute(sa.select(sa.func.set_config('audit.actor', actor, True)))


def upgrade() -> None:
    sign_as(ACTOR)
    op.execute(FINISH_EACH_RELEASE_NO_LATER_GO_TOOK_UP)
    sign_as('')


def downgrade() -> None:
    sign_as(ACTOR)
    op.execute(RELEASE_EACH_FINISHED_WITH_ITS_CLAIM)
    sign_as('')
