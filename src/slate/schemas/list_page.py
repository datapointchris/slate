from typing import Literal

from slate.schemas.wire_model import WireModel


class PageMoved(WireModel):
    """The 410 that a `page_token` answers once the rows before its page moved. A reader reads the list again from its first page."""

    error: str
    message: str
    code: Literal['page_moved']
