"""The tracer for a request's own spans, from the provider that made its server span.

`create_api` keeps the provider it was given on `app.state`, else None for the process's global one.
A test hands the API a provider of its own, so a tracer from the global provider would make spans
that the test's exporter never sees.
"""

from typing import Annotated

from fastapi import Depends
from fastapi import Request
from opentelemetry import trace
from opentelemetry.trace import Tracer

INSTRUMENTATION_SCOPE = 'slate'


def request_tracer(request: Request) -> Tracer:
    return trace.get_tracer(INSTRUMENTATION_SCOPE, tracer_provider=request.app.state.tracer_provider)


RequestTracer = Annotated[Tracer, Depends(request_tracer)]
