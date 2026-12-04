"""The name template of each collection that slate's resources name, read from the library's copy.

`fleet_library_copies/service-resource-collections-schema.json` owns each collection's
`x-name-template`. Copy the library's file again rather than spell a name here.
"""

import json
from pathlib import Path

COLLECTIONS_COPY = Path(__file__).parent / 'fleet_library_copies' / 'service-resource-collections-schema.json'
COLLECTIONS: dict[str, dict] = json.loads(COLLECTIONS_COPY.read_text())['$defs']

RECORD_NAME_TEMPLATE: str = COLLECTIONS['slate-records']['x-name-template']
WORKLOG_NAME_TEMPLATE: str = COLLECTIONS['slate-worklogs']['x-name-template']
PULL_REQUEST_NAME_TEMPLATE: str = COLLECTIONS['github-pulls']['x-name-template']
