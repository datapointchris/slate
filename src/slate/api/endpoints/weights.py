"""The weights in force, setting a weights file as a new row, and every row applied before it. `docs/weights.md` says why."""

import structlog
from fastapi import APIRouter
from fastapi import status

from slate import schemas
from slate.api.callers import CurrentCaller
from slate.api.callers import DbSession
from slate.api.callers import caller_actor
from slate.api.read_declarations import versioned
from slate.services.row_limit import RowLimit
from slate.services.weights import in_force
from slate.services.weights import set_weights
from slate.services.weights import weights_history
from slate.services.weights import weights_in_force
from slate.services.weights import weights_in_force_view
from slate.services.weights import weights_view
from slate.services.write_effects import Effects
from slate.services.write_effects import WriteEffectCode

logger = structlog.get_logger()
router = APIRouter()


@router.get('', response_model=schemas.WeightsInForce, status_code=status.HTTP_200_OK)
@versioned(reads={'cost_amounts'})
def read_in_force(session: DbSession) -> schemas.WeightsInForce:
    """The newest applied weights, or slate's defaults where none was applied: unit `units`, one kind at weight 1.

    `undeclared_kinds` lists each kind some session reported that they leave out, so it counts at weight 0.
    """
    return weights_in_force_view(session, weights_in_force(session))


@router.get('/history', response_model=list[schemas.Weights], status_code=status.HTTP_200_OK)
@versioned()
def read_history(session: DbSession, limit: RowLimit = None) -> list[schemas.Weights]:
    """Every applied row, the newest first. The defaults are no row, so they are never listed."""
    return [weights_view(in_force(row)) for row in weights_history(session, limit)]


@router.put('', response_model=schemas.WeightsWritten, status_code=status.HTTP_200_OK)
def set_(body: schemas.WeightsSet, session: DbSession, caller: CurrentCaller, effects: Effects) -> schemas.WeightsWritten:
    """Apply a weights file as the row in force, keeping every earlier one. The row stores the sha256 of the file's UTF-8 bytes.

    A file whose digest matches the row in force writes nothing and warns `weights_unchanged`. A file leaving out a kind
    some session reported warns `kinds_undeclared`, because that kind counts at weight 0 while it is in force.
    """
    weights = set_weights(session, body, caller_actor(caller), effects)
    session.commit()
    view = weights_in_force_view(session, weights)
    if view.undeclared_kinds:
        effects.warn(
            WriteEffectCode.KINDS_UNDECLARED,
            f'These weights declare no {", ".join(kind.kind for kind in view.undeclared_kinds)}, so each counts at weight 0.',
        )
    return effects.answer(schemas.WeightsWritten, weights=view)
