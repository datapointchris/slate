"""Replace what a session spent from its report, each moment placed in the span it was spent in, and sum it back.

`replace_amounts` takes a report of amounts by kind: one row per moment in `cost_moments`, and one
per moment and kind in `cost_amounts`. `replace_usage` takes the token report that CLIs released
before it send, and writes `message_tokens`, which a trigger forwards into both. Every read sums
`cost_amounts` over the moments its scope reaches.

A moment belongs to the span whose interval holds its time: from the span's start until it ended,
or until its worklog's claim stopped holding when the span outlived the claim. A moment no span
holds is the session's alone. A session's spans never overlap, so each moment lands once.

A report names every moment the session has spent at. Each one it names is upserted, and a row is
written only when something the report carries for it differs from what slate holds. Each moment it
leaves out is deleted, and so is each kind a moment it names no longer carries. So reporting the
same transcript again writes nothing.

A report replaces only a report it read at least as far as, transcript by transcript. It changes
nothing when its newest moment from the session's own transcript, or from any subagent's slate
holds, is older than the newest slate holds there, or missing. No amount shrinks either. A
transcript only grows, so a smaller read is an earlier one, or one that failed partway.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from collections import defaultdict
from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Sequence

import structlog
from sqlalchemy import Text
from sqlalchemy import all_
from sqlalchemy import and_
from sqlalchemy import any_
from sqlalchemy import bindparam
from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from slate import models
from slate import schemas
from slate.services.cost_amounts import AMOUNT_SUM
from slate.services.cost_amounts import ITS_AMOUNTS
from slate.services.cost_amounts import added
from slate.services.cost_amounts import amounts_of
from slate.services.cost_amounts import tokens_or_none
from slate.services.weights import weights_in_force
from slate.services.worklogs import record_session
from slate.services.write_effects import WriteEffectCode
from slate.services.write_effects import WriteEffects

logger = structlog.get_logger()

# Each kind's column, by the name `TokensByKind` gives it.
TOKEN_COLUMNS = {
    'uncached_input': models.MessageTokens.uncached_input_tokens,
    'cache_write': models.MessageTokens.cache_write_tokens,
    'cache_read': models.MessageTokens.cache_read_tokens,
    'output': models.MessageTokens.output_tokens,
}

# What a report sets on a message's row, so an upsert writes the row only when one of these changed.
REPORTED_COLUMNS = ('written_ts', 'model', 'subagent', *(column.key for column in TOKEN_COLUMNS.values()), 'span_id')
# What an amounts report sets on a moment's row, so an upsert writes the row only when one of these changed.
MOMENT_COLUMNS = ('spent_ts', 'model', 'subagent', 'span_id')


def span_placer(spans: Iterable[models.WorklogSpan], now: dt.datetime) -> Callable[[dt.datetime], int | None]:
    """A function giving the id of the span holding a moment, or None for a moment outside every span."""
    intervals = [(span.started_ts, span.held_until(now), span.id) for span in spans]

    def span_holding(moment: dt.datetime) -> int | None:
        for started, ended, span_id in intervals:
            if started <= moment and (ended is None or moment < ended):
                return span_id
        return None

    return span_holding


def session_spans(session: Session, session_id: str) -> Sequence[models.WorklogSpan]:
    query = (
        select(models.WorklogSpan)
        .where(models.WorklogSpan.session_id == session_id)
        .options(selectinload(models.WorklogSpan.worklog).selectinload(models.Worklog.claim))
        .order_by(models.WorklogSpan.started_ts, models.WorklogSpan.id)
    )
    return session.scalars(query).all()


def replace_usage(
    session: Session, session_id: str, report: schemas.SessionUsageReport, now: dt.datetime, effects: WriteEffects
) -> models.AgentSession:
    """Make the session's messages the report's, each in the span it was spent in.

    The session's row is locked first, so two reports of one session, such as a turn's and the
    session's last, apply one after the other, and the one that read less changes nothing. A message
    another session reported first stays that session's.
    """
    record_session(session, session_id, report.host)
    agent = session.scalars(select(models.AgentSession).where(models.AgentSession.id == session_id).with_for_update()).one()
    newest_held = (
        select(models.MessageTokens.subagent, func.max(models.MessageTokens.written_ts))
        .where(models.MessageTokens.session_id == session_id)
        .group_by(models.MessageTokens.subagent)
    )
    held_through: dict[str | None, dt.datetime] = {subagent: newest for subagent, newest in session.execute(newest_held)}
    read_through: dict[str | None, dt.datetime] = {}
    for message in report.messages:
        read_through[message.subagent] = max(message.written_ts, read_through.get(message.subagent, message.written_ts))
    short = {
        transcript: held for transcript, held in held_through.items() if transcript not in read_through or read_through[transcript] < held
    }
    if short:
        effects.warn(WriteEffectCode.USAGE_STALE, stale_message(agent.id, short, read_through, effects))
        return agent
    if report.messages:
        warn_undeclared(session, set(TOKEN_COLUMNS), effects)
    keys = bindparam('report_keys', [message.key for message in report.messages], type_=ARRAY(Text))
    held_elsewhere = session.execute(
        select(models.MessageTokens.session_id, func.count().label('messages'))
        .where(models.MessageTokens.key == any_(keys), models.MessageTokens.session_id != session_id)
        .group_by(models.MessageTokens.session_id)
        .order_by(models.MessageTokens.session_id)
    ).all()
    if held_elsewhere:
        effects.warn(WriteEffectCode.MESSAGES_HELD_BY_ANOTHER_SESSION, held_elsewhere_message(session_id, held_elsewhere))
    span_holding = span_placer(session_spans(session, session_id), now)
    rows = [
        {
            'session_id': session_id,
            'key': message.key,
            'written_ts': message.written_ts,
            'model': message.model,
            'subagent': message.subagent,
            **{column.key: getattr(message.tokens, kind) for kind, column in TOKEN_COLUMNS.items()},
            'span_id': span_holding(message.written_ts),
        }
        for message in report.messages
    ]
    written = 0
    if rows:
        reported = insert(models.MessageTokens)
        stored = models.MessageTokens.__table__.c
        upsert = reported.on_conflict_do_update(
            index_elements=['key'],
            set_={name: reported.excluded[name] for name in REPORTED_COLUMNS},
            where=and_(
                stored.session_id == reported.excluded.session_id,
                stored.output_tokens <= reported.excluded.output_tokens,
                or_(*(stored[name].is_distinct_from(reported.excluded[name]) for name in REPORTED_COLUMNS)),
            ),
        ).returning(models.MessageTokens.key)
        written = len(session.execute(upsert, rows).all())
    kept = bindparam('kept_keys', [row['key'] for row in rows], type_=ARRAY(Text))
    left_out = delete(models.MessageTokens).where(models.MessageTokens.session_id == session_id, models.MessageTokens.key != all_(kept))
    deleted = len(session.execute(left_out.returning(models.MessageTokens.key)).all())
    if written or deleted:
        agent.usage_reported_ts = now
        logger.info('session_usage_replaced', session_id=session_id, messages=len(rows), written=written, deleted=deleted)
    else:
        effects.warn(WriteEffectCode.USAGE_UNCHANGED, unchanged_message(agent, len(rows), 'messages', effects))
    return agent


def unchanged_message(agent: models.AgentSession, count: int, noun: str, effects: WriteEffects) -> str:
    if agent.usage_reported_ts is None:
        return f'Session {agent.id} reported nothing, and slate holds nothing for it. Nothing changed.'
    reported = effects.moment(agent.usage_reported_ts)
    return f'Session {agent.id} reported the same {count} {noun} it reported at {reported}. Nothing changed.'


def stale_message(
    session_id: str, short: dict[str | None, dt.datetime], read_through: dict[str | None, dt.datetime], effects: WriteEffects
) -> str:
    """Name each transcript the report read less of than slate holds: the session's own, then each subagent's."""
    parts = []
    for transcript in sorted(short, key=lambda subagent: (subagent is not None, subagent or '')):
        name = 'its own transcript' if transcript is None else f"subagent {transcript}'s"
        read = read_through.get(transcript)
        reached = 'none of it' if read is None else f'through {effects.moment(read)}'
        parts.append(f'{name} {reached}, where slate holds it through {effects.moment(short[transcript])}')
    return f'Session {session_id} reported less than an earlier report read, so nothing changed: {"; ".join(parts)}.'


def held_elsewhere_message(session_id: str, held_elsewhere: Sequence) -> str:
    holders = ', '.join(f'{row.messages} by session {row.session_id}' for row in held_elsewhere)
    return f'Session {session_id} reported messages another session reported first, so they count there: {holders}.'


def replace_amounts(
    session: Session, session_id: str, report: schemas.SessionAmountsReport, now: dt.datetime, effects: WriteEffects
) -> models.AgentSession:
    """Make the session's moments the report's, each in the span it was spent in, with the kinds the report names.

    The session's row is locked first, as `replace_usage` locks it. A moment another session
    reported first stays that session's, because its key keys one moment row. No amount shrinks, so
    a read that caught a moment mid-write keeps the figure slate holds. A kind that a moment no longer
    names is deleted. A kind that the weights in force leave out is kept, and warns, because it
    counts at weight 0.
    """
    record_session(session, session_id, report.host)
    agent = session.scalars(select(models.AgentSession).where(models.AgentSession.id == session_id).with_for_update()).one()
    newest_held = (
        select(models.CostMoment.subagent, func.max(models.CostMoment.spent_ts))
        .where(models.CostMoment.session_id == session_id)
        .group_by(models.CostMoment.subagent)
    )
    held_through: dict[str | None, dt.datetime] = {subagent: newest for subagent, newest in session.execute(newest_held)}
    read_through: dict[str | None, dt.datetime] = {}
    for moment in report.moments:
        read_through[moment.subagent] = max(moment.spent_ts, read_through.get(moment.subagent, moment.spent_ts))
    short = {
        transcript: held for transcript, held in held_through.items() if transcript not in read_through or read_through[transcript] < held
    }
    if short:
        effects.warn(WriteEffectCode.USAGE_STALE, stale_message(agent.id, short, read_through, effects))
        return agent
    warn_undeclared(session, {kind for moment in report.moments for kind in moment.amounts}, effects)
    span_holding = span_placer(session_spans(session, session_id), now)
    moments = [
        {
            'key': moment.key,
            'session_id': session_id,
            'spent_ts': moment.spent_ts,
            'model': moment.model,
            'subagent': moment.subagent,
            'span_id': span_holding(moment.spent_ts),
        }
        for moment in report.moments
    ]
    written = 0
    if moments:
        reported = insert(models.CostMoment)
        stored = models.CostMoment.__table__.c
        upsert = reported.on_conflict_do_update(
            index_elements=['key'],
            set_={name: reported.excluded[name] for name in MOMENT_COLUMNS},
            where=and_(
                stored.session_id == reported.excluded.session_id,
                or_(*(stored[name].is_distinct_from(reported.excluded[name]) for name in MOMENT_COLUMNS)),
            ),
        ).returning(models.CostMoment.key)
        written += len(session.execute(upsert, moments).all())
    keys = bindparam('report_keys', [moment.key for moment in report.moments], type_=ARRAY(Text))
    holders = session.execute(select(models.CostMoment.key, models.CostMoment.session_id).where(models.CostMoment.key == any_(keys))).all()
    held = {row.key for row in holders if row.session_id == session_id}
    if elsewhere := Counter(row.session_id for row in holders if row.session_id != session_id):
        effects.warn(
            WriteEffectCode.MOMENTS_HELD_BY_ANOTHER_SESSION,
            f'Session {session_id} reported moments another session reported first, so they count there: '
            + ', '.join(f'{count} by session {holder}' for holder, count in sorted(elsewhere.items()))
            + '.',
        )
    amounts = [
        {'key': moment.key, 'kind': kind, 'amount': amount}
        for moment in report.moments
        if moment.key in held
        for kind, amount in moment.amounts.items()
    ]
    if amounts:
        reported = insert(models.CostAmount)
        stored = models.CostAmount.__table__.c
        upsert = reported.on_conflict_do_update(
            index_elements=['key', 'kind'],
            set_={'amount': func.greatest(stored.amount, reported.excluded.amount)},
            where=stored.amount < reported.excluded.amount,
        ).returning(models.CostAmount.key)
        written += len(session.execute(upsert, amounts).all())
    deleted = len(session.execute(KINDS_LEFT_OUT, kinds_left_out(amounts)).all())
    kept = bindparam('kept_keys', [moment.key for moment in report.moments], type_=ARRAY(Text))
    left_out = delete(models.CostMoment).where(models.CostMoment.session_id == session_id, models.CostMoment.key != all_(kept))
    deleted += len(session.execute(left_out.returning(models.CostMoment.key)).all())
    if written or deleted:
        agent.usage_reported_ts = now
        logger.info('session_amounts_replaced', session_id=session_id, moments=len(report.moments), written=written, deleted=deleted)
    else:
        effects.warn(WriteEffectCode.USAGE_UNCHANGED, unchanged_message(agent, len(report.moments), 'moments', effects))
    return agent


# Each amount of a reported moment in a kind the report no longer names for it.
KINDS_LEFT_OUT = text("""
DELETE FROM cost_amounts AS held
WHERE held.key = ANY(:moment_keys)
  AND NOT EXISTS (
    SELECT FROM unnest(:reported_keys, :reported_kinds) AS reported(key, kind)
    WHERE reported.key = held.key AND reported.kind = held.kind
  )
RETURNING held.key
""").bindparams(
    bindparam('moment_keys', type_=ARRAY(Text)),
    bindparam('reported_keys', type_=ARRAY(Text)),
    bindparam('reported_kinds', type_=ARRAY(Text)),
)


def kinds_left_out(amounts: Sequence[dict]) -> dict[str, list[str]]:
    return {
        'moment_keys': sorted({row['key'] for row in amounts}),
        'reported_keys': [row['key'] for row in amounts],
        'reported_kinds': [row['kind'] for row in amounts],
    }


def warn_undeclared(session: Session, kinds: set[str], effects: WriteEffects) -> None:
    """Warn of each reported kind that the weights in force leave out, which counts at weight 0."""
    if undeclared := sorted(kinds - weights_in_force(session).kinds.keys()):
        effects.warn(
            WriteEffectCode.KINDS_UNDECLARED,
            f'The weights in force declare no {", ".join(undeclared)}, so each counts at weight 0 until a weights file declares it.',
        )


def session_view(session: Session, agent: models.AgentSession, now: dt.datetime) -> schemas.AgentSession:
    """The session with what it spent in all, in each span, and outside every worklog, as it last reported it.

    A sum over no reported moment is None, so a span nobody reported for never reads as having spent nothing.
    """
    rows = session.execute(
        select(models.CostMoment.span_id, models.CostAmount.kind, AMOUNT_SUM)
        .join(models.CostAmount, ITS_AMOUNTS)
        .where(models.CostMoment.session_id == agent.id)
        .group_by(models.CostMoment.span_id, models.CostAmount.kind)
    ).all()
    moments = session.scalar(select(func.count()).where(models.CostMoment.session_id == agent.id))
    held: dict[int | None, list] = defaultdict(list)
    for row in rows:
        held[row.span_id].append(row)
    by_span = {span_id: amounts_of(span_rows) for span_id, span_rows in held.items()}
    outside = by_span.get(None, {}) if rows else None
    total = added(by_span.values())
    spans = [
        schemas.SessionSpan(
            worklog=span.worklog.name,
            record_number=span.worklog.record_number,
            started_ts=span.started_ts,
            ended_ts=span.held_until(now),
            tokens=tokens_or_none(by_span.get(span.id)),
            amounts=by_span.get(span.id),
        )
        for span in session_spans(session, agent.id)
    ]
    return schemas.AgentSession(
        id=agent.id,
        host=agent.host,
        first_seen_ts=agent.first_seen_ts,
        usage_reported_ts=agent.usage_reported_ts,
        message_count=moments or 0,
        tokens=tokens_or_none(total),
        tokens_outside_worklogs=tokens_or_none(outside),
        amounts=total,
        amounts_outside_worklogs=outside,
        spans=spans,
    )
