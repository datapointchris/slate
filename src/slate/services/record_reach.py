"""The records a record's work reaches through to, which every total of that work counts.

A record always reaches itself. An issue reaches every issue under it, at any depth, because a
parent is work too large for one issue, split into its children. An initiative reaches every
issue in it, and every issue under those. A child does not take its
parent's initiative, so without that walk an issue's work could exceed its initiative's. A
pursuit reaches each idea and initiative in it, and what each of those initiatives reaches.

This is not membership. An issue is in an initiative when its `initiative_id` names it, which is
what an initiative's counts by status and the queue read. Reach is the wider set its work spans.
"""

from __future__ import annotations

from sqlalchemy import ColumnElement
from sqlalchemy import CompoundSelect
from sqlalchemy import Select
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import union
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import SQLCoreOperations

from slate import models
from slate.models.record import Kind


def issue_tree_numbers(roots: Select) -> Select:
    """The numbers of the issues whose ids `roots` selects, and of every issue under them.

    `UNION` rather than `UNION ALL`, so a cycle in the parent links ends the walk.
    """
    tree = select(models.Issue.id, models.Issue.number).where(models.Issue.id.in_(roots)).cte('issue_tree', recursive=True)
    child = aliased(models.Issue)
    tree = tree.union(select(child.id, child.number).join(tree, child.parent_id == tree.c.id))
    return select(tree.c.number)


def initiatives_reach(initiatives: Select, number: SQLCoreOperations[int]) -> ColumnElement[bool]:
    """Whether `number` names an initiative whose id `initiatives` selects, or an issue in its tree."""
    chosen = select(models.Initiative.number).where(models.Initiative.id.in_(initiatives))
    issues = select(models.Issue.id).where(models.Issue.initiative_id.in_(initiatives))
    return or_(number.in_(chosen), number.in_(issue_tree_numbers(issues)))


def within_reach(record: models.Record, number: SQLCoreOperations[int]) -> ColumnElement[bool]:
    """Whether `number` names the record or one the record's work reaches through to."""
    match record.kind:
        case Kind.IDEA:
            return number == record.number
        case Kind.ISSUE:
            return number.in_(issue_tree_numbers(select(models.Issue.id).where(models.Issue.number == record.number)))
        case Kind.INITIATIVE:
            return initiatives_reach(select(models.Initiative.id).where(models.Initiative.number == record.number), number)
        case Kind.PURSUIT:
            members = (
                select(models.RecordPursuit.record_number)
                .join(models.Pursuit, models.Pursuit.id == models.RecordPursuit.pursuit_id)
                .where(models.Pursuit.number == record.number)
            )
            initiatives = select(models.Initiative.id).where(models.Initiative.number.in_(members))
            return or_(number == record.number, number.in_(members), initiatives_reach(initiatives, number))


def reach_pairs() -> CompoundSelect:
    """Each issue, initiative and idea paired with each record its work reaches, itself included, as `(number, reached)` rows.

    The batch form of `within_reach` for those three kinds, for a read that sums the work of every
    record at once. `UNION` ends the walk at a cycle in the parent links, as `issue_tree_numbers` does.
    """
    trees = select(models.Issue.number.label('root'), models.Issue.id, models.Issue.number).cte('issue_trees', recursive=True)
    child = aliased(models.Issue)
    trees = trees.union(select(trees.c.root, child.id, child.number).join(trees, child.parent_id == trees.c.id))
    issues = select(trees.c.root.label('number'), trees.c.number.label('reached'))
    initiatives = (
        select(models.Initiative.number.label('number'), trees.c.number.label('reached'))
        .join(models.Issue, models.Issue.initiative_id == models.Initiative.id)
        .join(trees, trees.c.root == models.Issue.number)
    )
    selves = select(models.Record.number.label('number'), models.Record.number.label('reached')).where(
        models.Record.kind.in_([Kind.INITIATIVE, Kind.IDEA])
    )
    return union(issues, initiatives, selves)
