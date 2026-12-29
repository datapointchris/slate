"""What the API's OpenAPI document adds to FastAPI's: each field group, and each media type a route answers beside plain JSON."""

from typing import Any

from fastapi import FastAPI

from slate.api.cloudevents_answers import add_cloudevents_answers
from slate.api.field_selection import add_selected_field_answers
from slate.api.openapi_field_groups import add_field_groups
from slate.api.resource_answers import add_resource_answers


class APIPublishingFieldGroupsAndMediaTypeAnswers(FastAPI):
    """The API, whose document adds each field group, and each answer under the resource, CloudEvents and selected-fields types."""

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is None:
            document = super().openapi()
            add_field_groups(document)
            add_resource_answers(document, self)
            add_cloudevents_answers(document, self)
            add_selected_field_answers(document, self)
        return super().openapi()
