import datetime as dt

from slate.schemas.record import RecordModel


class FootprintMember(RecordModel):
    """One repo an issue's change reaches, with the paths it changes there.

    `joined_by` is `declared` where a person or a filing named it, and otherwise the sha of the
    commit whose link added it. `joined_ts` is when it joined. An issue's members come in footprint
    order: declared members in the order a write named them, and a commit's member after the last held.
    """

    repo: str
    paths: list[str]
    joined_by: str
    joined_ts: dt.datetime
