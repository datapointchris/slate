"""A committed write reaches the OTLP collector as one `slate.resource_changed` record per resource it changed."""

import copy
import gzip
from typing import NamedTuple

from fastapi import status
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.proto.collector.logs.v1.logs_service_pb2 import ExportLogsServiceRequest
from opentelemetry.sdk.trace import TracerProvider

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


class ResourceChangedRecord(NamedTuple):
    event_name: str
    attributes: dict[str, str | int]
    trace_id: str
    span_id: str


def resource_changed_records(received: list[Received]) -> list[ResourceChangedRecord]:
    """Each `slate.resource_changed` record the collector took."""
    found = []
    for request in received:
        body = gzip.decompress(request.body) if request.headers.get('content-encoding') == 'gzip' else request.body
        for resource_logs in ExportLogsServiceRequest.FromString(body).resource_logs:
            for scope_logs in resource_logs.scope_logs:
                for record in scope_logs.log_records:
                    attributes = {kv.key: kv.value.string_value or kv.value.int_value for kv in record.attributes}
                    if attributes.get('fleet.kind') == 'slate.resource_changed':
                        found.append(ResourceChangedRecord(record.event_name, attributes, record.trace_id.hex(), record.span_id.hex()))
    return found


def scope_names(received: list[Received]) -> set[str]:
    """The instrumentation scope of each record the collector took."""
    names: set[str] = set()
    for request in received:
        body = gzip.decompress(request.body) if request.headers.get('content-encoding') == 'gzip' else request.body
        for resource_logs in ExportLogsServiceRequest.FromString(body).resource_logs:
            names.update(scope_logs.scope.name for scope_logs in resource_logs.scope_logs)
    return names


def test_a_committed_write_reaches_the_collector_with_its_cloudevents_attributes_and_flow(monkeypatch):
    monkeypatch.setenv('SLATE_EXPORT_RESOURCE_CHANGED_LOGS', 'true')
    settings = copy.copy(test_settings)
    settings.resource_changed_logs = ResourceChangedLogSettings()
    with serving({('POST', '/v1/logs'): lambda _r: (200, b'')}) as (collector_url, collector):
        logger_provider = new_logger_provider([OTLPLogExporter(endpoint=f'{collector_url}/v1/logs')])
        api = create_api(settings, logger_provider=logger_provider)
        with transactional_api_client(api, caller=lambda: TEST_PERSON) as (client, _session):
            created = client.post('/issues', json={'autofix': False, 'title': 'Export each write'})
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
    own = [record.attributes for record in records if record.attributes['cloudevents.event_id'] == event_id]
    assert len(own) == 1, records
    assert {record.event_name for record in records} == {'slate.resource_changed'}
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


def test_an_export_sends_each_named_event_again_as_its_commit_did_and_answers_an_unknown_id_unsent(monkeypatch):
    """The re-sent record matches the live one in its attributes and in the write's trace."""
    monkeypatch.setenv('SLATE_EXPORT_RESOURCE_CHANGED_LOGS', 'true')
    settings = copy.copy(test_settings)
    settings.resource_changed_logs = ResourceChangedLogSettings()
    with serving({('POST', '/v1/logs'): lambda _r: (200, b'')}) as (collector_url, collector):
        logger_provider = new_logger_provider([OTLPLogExporter(endpoint=f'{collector_url}/v1/logs')])
        resend_exporters = [OTLPLogExporter(endpoint=f'{collector_url}/v1/logs')]
        api = create_api(settings, TracerProvider(), logger_provider, resend_exporters)
        with transactional_api_client(api, caller=lambda: TEST_PERSON) as (client, _session):
            numbers = [
                client.post('/issues', json={'autofix': False, 'title': title}).json()['issue']['number']
                for title in ('Send it', 'Send it again')
            ]
            epoch = Cursor.parse(client.get('/records').headers['slate-feed-cursor']).epoch
            logger_provider.force_flush()
            live = {str(record.attributes['cloudevents.event_id']): record for record in resource_changed_records(collector)}
            ids = [next(event_id for event_id, record in live.items() if record.attributes['fleet.issue'] == number) for number in numbers]
            unknown = f'{epoch}.999999999/records/{numbers[0]}'
            before = len(collector)
            exported = client.post('/changes/export', json={'ids': [*ids, unknown, ids[0]]})
            assert exported.status_code == status.HTTP_200_OK, show_status_and_response(exported)
            resent = resource_changed_records(collector[before:])
            resent_scopes = scope_names(collector[before:])
        logger_provider.shutdown()

    assert exported.json() == {'sent': ids, 'unknown': [unknown]}
    assert resent == [live[event_id] for event_id in ids]
    assert all(int(live[event_id].trace_id, 16) for event_id in ids)
    assert resent_scopes == {'slate.changes.export'}


def test_an_export_answers_502_where_the_collector_refuses_the_records(monkeypatch):
    monkeypatch.setenv('SLATE_EXPORT_RESOURCE_CHANGED_LOGS', 'true')
    settings = copy.copy(test_settings)
    settings.resource_changed_logs = ResourceChangedLogSettings()
    with serving({('POST', '/v1/logs'): lambda _r: (400, b'')}) as (collector_url, _collector):
        logger_provider = new_logger_provider([])
        api = create_api(settings, logger_provider=logger_provider, resend_exporters=[OTLPLogExporter(endpoint=f'{collector_url}/v1/logs')])
        with transactional_api_client(api, caller=lambda: TEST_PERSON) as (client, _session):
            number = client.post('/issues', json={'autofix': False, 'title': 'Refused downstream'}).json()['issue']['number']
            epoch = Cursor.parse(client.get('/records').headers['slate-feed-cursor']).epoch
            [trail_row] = [row for row in client.get(f'/records/{number}/changes').json() if row['table_name'] == 'issues']
            refused = client.post('/changes/export', json={'ids': [f'{epoch}.{trail_row["id"]}/records/{number}']})
        logger_provider.shutdown()

    assert refused.status_code == status.HTTP_502_BAD_GATEWAY, show_status_and_response(refused)


def test_an_export_answers_409_where_the_export_is_off(txn_api_logged_in):
    client, _session = txn_api_logged_in
    refused = client.post('/changes/export', json={'ids': ['1.1/records/1']})
    assert refused.status_code == status.HTTP_409_CONFLICT, show_status_and_response(refused)
