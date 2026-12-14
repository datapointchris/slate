"""a release checks its step only when the holder says it finished

Revision ID: 16eaf4a7677b
Revises: c588ca8a658f
Create Date: 2026-12-13 19:47:57.949672

A bare release hands its step back unfinished, so `released` checks no step. A release naming its
step finished ends the worklog `finished`. Each release before this one checked its step, whether
or not the step was done. So the upgrade marks a past `released` worklog with a step `finished`
only on evidence that the step was passed: a later worklog on the same record took a later step,
or the record completed. A later go at the same step means the release handed it on partway, so
that worklog stays `released`. So does a build handoff that no next go has taken up yet.

The release before reads `finished` as checked, as it reads `released`, so it serves the rewritten
rows as it served them before. The downgrade marks `released` again each worklog that ended
`finished` at the moment its claim ended `released`. The release before reads both as checked, so
the downgrade leaves every step it reads as it was.
"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = '16eaf4a7677b'
down_revision = 'c588ca8a658f'
branch_labels = None
depends_on = None

FINISH_EACH_RELEASE_A_LATER_STEP_PASSED = """
UPDATE worklogs AS released
SET outcome = 'finished'
FROM worklog_steps AS its_step
WHERE released.outcome = 'released'
  AND its_step.name = released.step
  AND NOT EXISTS (
      SELECT 1 FROM worklogs AS again
      WHERE again.record_number = released.record_number
        AND again.step = released.step
        AND again.sequence > released.sequence
  )
  AND (
      EXISTS (
          SELECT 1 FROM worklogs AS later
          JOIN worklog_steps AS later_step ON later_step.name = later.step
          WHERE later.record_number = released.record_number
            AND later.sequence > released.sequence
            AND later_step.position > its_step.position
      )
      OR EXISTS (SELECT 1 FROM initiatives WHERE number = released.record_number AND status = 'completed')
      OR EXISTS (SELECT 1 FROM issues WHERE number = released.record_number AND status = 'completed')
  )
"""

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
    op.execute(FINISH_EACH_RELEASE_A_LATER_STEP_PASSED)
    sign_as('')


def downgrade() -> None:
    sign_as(ACTOR)
    op.execute(RELEASE_EACH_FINISHED_WITH_ITS_CLAIM)
    sign_as('')
