"""aws-emulator-protocol-compatible local AWS test server backed by Moto.

Supports S3, KMS (CreateKey, TagResource, Encrypt, Decrypt, DescribeKey), STS, IAM,
and EC2 (CreateVpc, CreateSubnet, CreateRouteTable, CreateVpcEndpoint) behind
AWS_ENDPOINT_URL, with optional HTTPS self-signed TLS and optional simulation of
aws-emulator's documented 501 NotImplemented stubs (ec2:CreateSubnet, kms:TagResource).
"""

from __future__ import annotations

import io
import json
import tempfile
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Any, Self

from moto.moto_api._internal.models import moto_api_backend
from moto.server import DomainDispatcherApplication, create_backend_app
from werkzeug.serving import BaseWSGIServer, make_server

from velura_aws_mock.tls import build_emulator_env, generate_self_signed_cert


@dataclass(frozen=True)
class EmulatorConfig:
    host: str = "127.0.0.1"
    port: int = 0
    use_https: bool = True
    cert_dir: Path | None = None
    simulate_501_stubs: bool = False
    reset_on_start: bool = True
    region: str = "ap-southeast-1"


def _make_stub_middleware(
    app: Callable[[dict[str, Any], Callable[..., Any]], Any],
    simulate_501_stubs: bool,
) -> Callable[[dict[str, Any], Callable[..., Any]], Any]:
    if not simulate_501_stubs:
        return app

    def middleware(environ: dict[str, Any], start_response: Callable[..., Any]) -> Any:
        amz_target = environ.get("HTTP_X_AMZ_TARGET", "")
        if amz_target == "TrentService.TagResource":
            body = json.dumps(
                {
                    "__type": "NotImplementedException",
                    "message": "kms:TagResource is not implemented in aws-emulator stub mode",
                }
            ).encode("utf-8")
            start_response(
                "501 Not Implemented",
                [
                    ("Content-Type", "application/x-amz-json-1.1"),
                    ("Content-Length", str(len(body))),
                ],
            )
            return [body]

        method = environ.get("REQUEST_METHOD", "GET").upper()
        if method == "POST":
            length = int(environ.get("CONTENT_LENGTH") or 0)
            raw_body = environ["wsgi.input"].read(length) if length > 0 else b""
            # Re-wrap wsgi.input so downstream Moto still reads the body.
            environ["wsgi.input"] = io.BytesIO(raw_body)
            if b"Action=CreateSubnet" in raw_body:
                xml_body = (
                    b"<Response><Errors><Error>"
                    b"<Code>NotImplemented</Code>"
                    b"<Message>ec2:CreateSubnet is not implemented in aws-emulator stub mode</Message>"
                    b"</Error></Errors><RequestID>velura-stub-501</RequestID></Response>"
                )
                start_response(
                    "501 Not Implemented",
                    [
                        ("Content-Type", "text/xml"),
                        ("Content-Length", str(len(xml_body))),
                    ],
                )
                return [xml_body]

        return app(environ, start_response)

    return middleware


class VeluraAwsMockServer:
    """In-process threaded HTTPS/HTTP AWS emulator-compatible mock server."""

    def __init__(self, config: EmulatorConfig | None = None) -> None:
        self.config = config or EmulatorConfig()
        self._tmp_dir: tempfile.TemporaryDirectory[str] | None = None
        self.cert_path: Path | None = None
        self.key_path: Path | None = None
        self._server: BaseWSGIServer | None = None
        self._thread: threading.Thread | None = None
        self.port: int = self.config.port

    @property
    def endpoint_url(self) -> str:
        scheme = "https" if self.config.use_https else "http"
        return f"{scheme}://{self.config.host}:{self.port}"

    def subprocess_env(
        self, base_env: dict[str, str] | None = None
    ) -> dict[str, str]:
        return build_emulator_env(
            endpoint_url=self.endpoint_url,
            ca_bundle_path=self.cert_path,
            base_env=base_env,
            region=self.config.region,
        )

    def start(self) -> Self:
        if self._server is not None:
            return self

        if self.config.reset_on_start:
            moto_api_backend.reset()

        ssl_ctx: tuple[str, str] | None = None
        if self.config.use_https:
            if self.config.cert_dir is None:
                self._tmp_dir = tempfile.TemporaryDirectory(prefix="velura-aws-mock-")
                cert_dir = Path(self._tmp_dir.name)
            else:
                cert_dir = Path(self.config.cert_dir)
            self.cert_path, self.key_path = generate_self_signed_cert(
                cert_dir, common_name=self.config.host
            )
            ssl_ctx = (str(self.cert_path), str(self.key_path))

        base_app = DomainDispatcherApplication(create_backend_app)
        wsgi_app = _make_stub_middleware(base_app, self.config.simulate_501_stubs)

        self._server = make_server(
            self.config.host,
            self.config.port,
            wsgi_app,
            threaded=True,
            ssl_context=ssl_ctx,
        )
        self.port = self._server.server_port
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="velura-aws-mock",
            daemon=True,
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
        if self._tmp_dir is not None:
            self._tmp_dir.cleanup()
            self._tmp_dir = None

    def __enter__(self) -> Self:
        return self.start()

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.stop()
