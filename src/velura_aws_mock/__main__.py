"""CLI entrypoint to run velura_aws_mock on 127.0.0.1:9297."""

from __future__ import annotations

import argparse
import signal
import sys
import threading
from pathlib import Path

from velura_aws_mock.server import EmulatorConfig, VeluraAwsMockServer


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run VELURA aws-emulator-compatible local mock server"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9297)
    parser.add_argument("--http", action="store_true", help="Disable TLS (serve plain HTTP)")
    parser.add_argument("--cert-dir", type=Path, default=None)
    parser.add_argument(
        "--simulate-501-stubs",
        action="store_true",
        help="Simulate aws-emulator 501 stubs for ec2:CreateSubnet and kms:TagResource",
    )
    args = parser.parse_args(argv)

    cfg = EmulatorConfig(
        host=args.host,
        port=args.port,
        use_https=not args.http,
        cert_dir=args.cert_dir,
        simulate_501_stubs=args.simulate_501_stubs,
    )
    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)

    with VeluraAwsMockServer(cfg) as srv:
        print(f"AWS_ENDPOINT_URL={srv.endpoint_url}", flush=True)
        if srv.cert_path:
            print(f"VELURA_EMULATOR_CA_BUNDLE={srv.cert_path}", flush=True)
        stop_event.wait()

    return 0


if __name__ == "__main__":
    sys.exit(main())
