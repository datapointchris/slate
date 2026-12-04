from pydantic import BaseModel
from pydantic import ConfigDict


class WireModel(BaseModel):
    """The base of each request body and each answer that the API declares.

    An answer carries every field, its defaults included, so the schema of an answer requires each
    one. A client generated from `openapi.json` then decodes a defaulted field as a value rather
    than as an optional pointer. A request's schema still lets the caller leave such a field out.
    """

    model_config = ConfigDict(json_schema_serialization_defaults_required=True)
