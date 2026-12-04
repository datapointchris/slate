"""Print the OpenAPI document that the API serves at `/api/v1/openapi.json`, built from its code with no server.

`tools/write-api-spec` commits what this prints as `openapi.json`, and the Go client and its server
interface are generated from that file. The document reads no setting, so each one that `Settings` refuses
to start without gets a placeholder. The sentence checks and the metadata route stay off.
"""

import json
import os
import sys
from typing import Any

from slate.api.main import create_api
from slate.config import Settings

REQUIRED_SETTINGS = ('OIDC_ISSUER', 'POSTGRES_HOST', 'POSTGRES_USERNAME', 'POSTGRES_PASSWORD', 'POSTGRES_DB')


def openapi_document() -> dict[str, Any]:
    for name in REQUIRED_SETTINGS:
        os.environ.setdefault(name, 'unused-by-the-document')
    settings = Settings()
    settings.fastapi.public_url = None
    settings.hard_to_read_sentences.url = None
    return create_api(settings).openapi()


def main() -> None:
    sys.stdout.write(json.dumps(openapi_document(), indent=2, ensure_ascii=False) + '\n')


if __name__ == '__main__':
    main()
