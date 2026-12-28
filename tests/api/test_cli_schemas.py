"""The JSON Schemas the CLI commits for a weights file and for each `--json` that prints an API answer whole, generated from its model.

`slate weights schema` prints the first, so a deployment's CI checks a file against what the API
accepts. The CLI's suite validates `weights show --json` against the second. A stale file is
rewritten here and the test fails, so the change is committed beside the model.
"""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from slate import schemas

CLI_SCHEMAS = Path(__file__).parents[2] / 'cli' / 'internal' / 'cli'
GENERATED: dict[str, tuple[str, type[BaseModel], Literal['validation', 'serialization']]] = {
    'weights.schema.json': ('urn:slate:weights:file:v1', schemas.WeightsFile, 'validation'),
    'weights-show.schema.json': ('urn:slate:weights:show:v1', schemas.WeightsInForce, 'serialization'),
    'forecast.schema.json': ('urn:slate:forecast:v1', schemas.Forecast, 'serialization'),
    'initiative-steps.schema.json': ('urn:slate:initiative-steps:v1', schemas.InitiativeStepRecommendations, 'serialization'),
    'issue-steps.schema.json': ('urn:slate:issue-steps:v1', schemas.IssueSteps, 'serialization'),
    'pursuit-roadmap.schema.json': ('urn:slate:pursuit-roadmap:v1', schemas.PursuitRoadmap, 'serialization'),
    'initiative-shared-paths.schema.json': ('urn:slate:initiative-shared-paths:v1', schemas.SharedPaths, 'serialization'),
}


def test_the_cli_commits_the_schemas_the_api_models_generate():
    stale = []
    for name, (identifier, model, mode) in GENERATED.items():
        schema = {'$schema': 'https://json-schema.org/draft/2020-12/schema', '$id': identifier, **model.model_json_schema(mode=mode)}
        document = json.dumps(schema, indent=2) + '\n'
        path = CLI_SCHEMAS / name
        if not path.exists() or path.read_text() != document:
            path.write_text(document)
            stale.append(name)
    assert not stale, f'{", ".join(stale)} did not hold what the API models accept and has been rewritten; commit it'
