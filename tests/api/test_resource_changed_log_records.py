"""A committed write reaches the OTLP collector as one `slate.resource_changed` record per resource it changed."""

import copy
import gzip

from fastapi import status
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest

from slate.api.main import create_api
from slate.config import ResourceChangedLogSettings
from slate.logger import new_logger_provider
from slate.services.change_feed import Cursor
from tests.api.test_hard_to_read_sentence_checks import Received
from tests.api.test_hard_to_read_sentence_checks import serving
from tests.conftest import TEST_PERSON
from tests.conftest import transactional_api_client
from tests.session_database import test_settings
from tests.util import show_status_and_response


def resource_changed_records(received: list[Received]) -> list[tuple[str, dict[str, str | int]]]:
    """Each `slate.resource_changed` record the collector took, as its event name and its attributes."""
    found = []
    for request in received:
        body = gzip.decompress(request.body) if request.headers.get('content-encoding') == 'gzip' else request.body
        for resource_logs in ExportLogsServiceRequest.FromString(body).resource_logs:
            for scope_logs in resource_logs.scope_logs:
                for record in scope_logs.log_records:
                    attributes = {kv.key: kv.value.string_value or kv.value.int_value for kv in record.attributes}
                    if attributes.get('fleet.kind') == 'slate.resource_changed':
                        found.append((record.event_name, attributes))
    return found


def test_a_committed_write_reaches_the_collector_with_its_cloudevents_attributes_and_flow(monkeypatch):
    monkeypatch.setenv('EXPORT_RESOURCE_CHANGED_LOGS', 'true')
    settings = copy.copy(test_settings)
    settings.resource_changed_logs = ResourceChangedLogSettings()
    with serving({('POST', '/v1/logs'): lambda _r: (200, b'')}) as (collector_url, collector):
        logger_provider = new_logger_provider([OTLPLogExporter(endpoint=f'{collector_url}/v1/logs')])
        api = create_api(settings, logger_provider=logger_provider)
        with transactional_api_client(api, caller=lambda: TEST_PERSON) as (client, _session):
            created = client.post('/issues', json={'title': 'Export each write'})
            assert created.status_code == status.HTTP_201_CREATED, show_status_and_response(created)
            number = created.json()['issue']['number']
            epoch = Cursor.parse(client.get('/records').headers['slate-feed-cursor']).epoch
            [trail_row] = [row for row in client.get(f'/records/{number}/changes').json() if row['table_name'] == 'issues']
            refused = client.patch(f'/issues/{number}', json={'status': 'no-such-status'})
            assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
        logger_provider.force_flush()
        logger_provider.shutdown()

    records = resource_changed_records(collector)
    event_id = f'{epoch}.{trail_row["id"]}/records/{number}'
    own = [attributes for _, attributes in records if attributes['cloudevents.event_id'] == event_id]
    assert len(own) == 1, records
    assert {name for name, _ in records} == {'slate.resource_changed'}
    actor = {'fleet.actor': trail_row['actor']} if trail_row['actor'] else {}
    assert own[0] == actor | {
        'fleet.kind': 'slate.resource_changed',
        'fleet.schema_version': '1',
        'cloudevents.event_id': event_id,
        'cloudevents.event_source': 'slate',
        'cloudevents.event_spec_version': '1.0',
        'cloudevents.event_type': 'slate.resource_changed',
        'cloudevents.event_subject': f'slate/records/{number}',
        'fleet.issue': number,
        'fleet.flow.id': trail_row['flow_id'],
    }
