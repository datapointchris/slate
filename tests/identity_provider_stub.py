"""A minimal Authelia stand-in: a discovery document and a JWKS for one RSA key, and access tokens signed with it.

The OIDC tests start it in-process. Run as a script, it stands in for Authelia in front of a local
API, so a person or a service reaches that API with a token it signed:

    uv run python tests/identity_provider_stub.py serve --key-file <path> --port 9400 \\
        --client-id slate-cli-local --username river
    uv run python tests/identity_provider_stub.py token --key-file <path> --issuer http://127.0.0.1:9400 \\
        --client-id slate-svc-fleet-runs --scope slate.records.read --scope slate.claims.write

`serve` makes the key file where it is missing, serves until interrupted, and first prints the
issuer it serves as on stderr. Given `--client-id`, it prints one token on stdout. `token` signs
one with the key file and exits. Each token prints as `{"access_token": ..., "expires_in": ...}`,
the line a slate config's `token_command` hands the CLI. Both take `--issuer` where the API reaches
the stub by another address than the one it binds, as a container reaches its host.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

KEY_ID = 'main'
CLI_CLIENT_ID = 'slate-cli-macmini'
SERVICE_CLIENT_ID = 'slate-svc-worker'
SERVICE_SCOPE = 'slate.records.read'
TOKEN_SECONDS = 3600


class IdentityProviderStub:
    """Serves `/.well-known/openid-configuration` and `/jwks.json` for one RSA key, and signs tokens with it."""

    def __init__(self, key: rsa.RSAPrivateKey, host: str = '127.0.0.1', port: int = 0, issuer: str | None = None) -> None:
        self.key = key
        idp = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802  (BaseHTTPRequestHandler's required spelling)
                if self.path == '/.well-known/openid-configuration':
                    body = {'issuer': idp.url, 'jwks_uri': idp.url + '/jwks.json'}
                elif self.path == '/jwks.json':
                    body = idp.jwks()
                else:
                    self.send_error(404)
                    return
                payload = json.dumps(body).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args):
                """Silence the default stderr access log."""

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.url = issuer or f'http://{host}:{self.server.server_port}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def jwks(self) -> dict:
        public_jwk = RSAAlgorithm.to_jwk(self.key.public_key(), as_dict=True)
        return {'keys': [{**public_jwk, 'kid': KEY_ID, 'alg': 'RS256', 'use': 'sig'}]}

    def valid_claims(self, client_id: str = CLI_CLIENT_ID) -> dict:
        now = int(time.time())
        return {'iss': self.url, 'sub': 'authelia-user-uuid', 'client_id': client_id, 'iat': now - 60, 'exp': now + TOKEN_SECONDS}

    def service_claims(self, client_id: str = SERVICE_CLIENT_ID, scopes: list[str] | None = None) -> dict:
        """What Authelia 4.39 issues through the client-credentials grant: no `sub`, and `scp` as a list."""
        now = int(time.time())
        return {'iss': self.url, 'client_id': client_id, 'scp': scopes or [SERVICE_SCOPE], 'aud': [], 'iat': now, 'exp': now + 300}

    def sign(self, claims: dict, token_type: str = 'at+jwt', key: rsa.RSAPrivateKey | None = None) -> str:
        return jwt.encode(claims, key or self.key, algorithm='RS256', headers={'typ': token_type, 'kid': KEY_ID})

    def shutdown(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def signed_token(key: rsa.RSAPrivateKey, issuer: str, client_id: str, scopes: list[str], username: str | None, seconds: int) -> str:
    """A token for `client_id`, as Authelia signs a person's device login or a service's client-credentials grant.

    A person's carries a `sub` and its `preferred_username`. A service's carries its scopes as `scp`.
    """
    now = int(time.time())
    claims: dict = {'iss': issuer, 'client_id': client_id, 'iat': now - 60, 'exp': now + seconds}
    if scopes:
        claims['scp'] = scopes
    if username is not None:
        claims |= {'sub': f'{username}-subject', 'preferred_username': username}
    elif not scopes:
        claims['sub'] = 'authelia-user-uuid'
    return jwt.encode(claims, key, algorithm='RS256', headers={'typ': 'at+jwt', 'kid': KEY_ID})


def read_or_make_key(path: Path) -> rsa.RSAPrivateKey:
    if path.exists():
        loaded = serialization.load_pem_private_key(path.read_bytes(), password=None)
        if not isinstance(loaded, rsa.RSAPrivateKey):
            raise SystemExit(f'{path} holds no RSA private key')
        return loaded
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as written:
        written.write(pem)
    return key


def token_line(token: str, seconds: int) -> str:
    return json.dumps({'access_token': token, 'expires_in': seconds})


def add_token_arguments(parser: argparse.ArgumentParser, required: bool) -> None:
    parser.add_argument('--client-id', required=required, help='slate-cli-<name> signs a person, slate-svc-<name> a service')
    parser.add_argument('--scope', action='append', default=[], help='A scope the token carries as scp, once per scope')
    parser.add_argument('--username', help="A person's preferred_username, which the API signs its writes with")
    parser.add_argument('--seconds', type=int, default=TOKEN_SECONDS, help='How long the token lasts')


def main(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    verbs = parser.add_subparsers(dest='verb', required=True)
    serve = verbs.add_parser('serve', help='Serve the discovery document and JWKS until interrupted')
    serve.add_argument('--key-file', type=Path, required=True, help='The RSA key in PEM, made where it is missing')
    serve.add_argument('--host', default='127.0.0.1', help='The address to bind')
    serve.add_argument('--port', type=int, default=9400)
    serve.add_argument('--issuer', help='The issuer URL the API reaches the stub at (default http://<host>:<port>)')
    add_token_arguments(serve, required=False)
    token = verbs.add_parser('token', help='Print one token signed with the key file, and exit')
    token.add_argument('--key-file', type=Path, required=True, help='The RSA key in PEM that serve made')
    token.add_argument('--issuer', required=True, help='The issuer URL that serve serves as')
    add_token_arguments(token, required=True)
    args = parser.parse_args(argv)

    key = read_or_make_key(args.key_file)
    if args.verb == 'token':
        print(token_line(signed_token(key, args.issuer, args.client_id, args.scope, args.username, args.seconds), args.seconds))
        return
    stub = IdentityProviderStub(key, args.host, args.port, args.issuer)
    print(f'serving issuer {stub.url} from {args.host}:{stub.server.server_port}', file=sys.stderr, flush=True)
    if args.client_id:
        print(token_line(signed_token(key, stub.url, args.client_id, args.scope, args.username, args.seconds), args.seconds), flush=True)
    try:
        stub.thread.join()
    except KeyboardInterrupt:
        stub.shutdown()


if __name__ == '__main__':
    main(sys.argv[1:])
