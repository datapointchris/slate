from uuid import UUID

from pydantic import Field

from slate.schemas.wire_model import WireModel

AUTOFIXABLE_FILTER = "True for issues whose own, initiative's and parents' autofix are all on, false for the rest"

FREE_FILTER = 'True for free issues, which sit in no initiative, false for the issues in one'

TAG_FILTER = "A tag's name: only records carrying it, an issue also through its initiative's"

PURSUIT_FILTER = "A pursuit's number or exact name: only ideas and initiatives in it, and the issues of those initiatives"

REF_PREFIX_FILTER = "A ref prefix, such as 'capture/': only records carrying a ref that starts with it"


class RecordGroupings(WireModel):
    """The filters that narrow every kind of record: the tag it carries, the pursuit it is in and the refs it names.

    `narrowed_to_groupings` in `services/record_groupings.py` applies each field, and a queue filter
    not declared here narrows only issues.
    """

    tag: str | None = Field(None, description=TAG_FILTER)
    pursuit: int | str | None = Field(None, description=PURSUIT_FILTER)
    ref: str | None = Field(None, description=REF_PREFIX_FILTER)


class ReadyFilter(RecordGroupings):
    """The filters on ready issues: fields of holding the queue's head, and the base of `GET /queue`'s query."""

    repo: str | None = Field(None, description='A repo name, or an empty string for issues on no repo')
    type: str | None = Field(None, description='An issue type')
    label: str | None = Field(None, description='A label slug')
    initiative: UUID | int | str | None = Field(
        None, description='An initiative, by any reference GET /initiatives/{id} accepts: its UUID, number or name'
    )
    autofixable: bool | None = Field(None, description=AUTOFIXABLE_FILTER)
    free: bool | None = Field(None, description=FREE_FILTER)
