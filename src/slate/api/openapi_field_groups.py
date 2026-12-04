"""The field groups that many answers carry flat, published in the OpenAPI document as schemas of their own.

Pydantic copies a base class's fields into each answer that derives from it, so no route names
`ScoreStanding` or `BoardCounts` as a schema. Unpublished, each group would reach the generated
client only through its own copy of the field names. Published, each group becomes one generated
type. Renaming a field in the group renames it in that type and in every answer alike.
"""

from typing import Any

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.openapi.models import Schema
from pydantic import BaseModel
from pydantic.json_schema import models_json_schema

from slate.api.cloudevents_answers import add_cloudevents_answers
from slate.api.resource_answers import add_resource_answers
from slate.schemas.focus import PursuitFigures
from slate.schemas.initiative_board import BoardCounts
from slate.schemas.initiative_board import BoardGroupingRollup
from slate.schemas.record_parts import RecordParts
from slate.schemas.record_scores import OwnBenefitAndCost
from slate.schemas.record_scores import ScoreStanding

FIELD_GROUPS: tuple[type[BaseModel], ...] = (
    OwnBenefitAndCost,
    ScoreStanding,
    BoardCounts,
    BoardGroupingRollup,
    RecordParts,
    PursuitFigures,
)

REF_TEMPLATE = '#/components/schemas/{model}'


def add_field_groups(document: dict[str, Any]) -> None:
    """Add each group, and each schema it names, to the document's components.

    A schema that the routes already publish under the same name must match, or a reference would
    point at a different shape.
    """
    published = document.setdefault('components', {}).setdefault('schemas', {})
    _, groups = models_json_schema([(group, 'serialization') for group in FIELD_GROUPS], ref_template=REF_TEMPLATE)
    for name, generated in groups['$defs'].items():
        # FastAPI writes its document through this model, which leaves out every null, such as a
        # `default` of None.
        schema = jsonable_encoder(Schema.model_validate(generated), by_alias=True, exclude_none=True)
        if published.setdefault(name, schema) != schema:
            raise ValueError(f'the routes publish {name} in another shape than its field group names it')


class APIPublishingFieldGroupsAndMediaTypeAnswers(FastAPI):
    """The API, whose document adds each field group, and each route's answer under the resource and CloudEvents media types."""

    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is None:
            document = super().openapi()
            add_field_groups(document)
            add_resource_answers(document, self)
            add_cloudevents_answers(document, self)
        return super().openapi()
