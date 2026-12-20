"""Subprocess-scoped TLS and CA bundle utilities for aws-emulator / velura_aws_mock.

Preserves any host proxy ``AWS_CA_BUNDLE`` globally by passing ``VELURA_EMULATOR_CA_BUNDLE``
and setting ``AWS_CA_BUNDLE`` only on explicit subprocess environment dictionaries or
per-client ``verify=`` arguments.
"""

from __future__ import annotations

import ipaddress
import os
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
from botocore.config import Config
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


def generate_self_signed_cert(
    output_dir: str | os.PathLike[str],
    common_name: str = "127.0.0.1",
) -> tuple[Path, Path]:
    """Generate a self-signed TLS cert+key valid for 127.0.0.1 and localhost."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    cert_path = out / "velura-emulator-ca.pem"
    key_path = out / "velura-emulator-key.pem"
    if cert_path.exists() and key_path.exists():
        return cert_path, key_path

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.COUNTRY_NAME, "VN"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VELURA Local Emulator"),
            x509.NameAttribute(NameOID.COMMON_NAME, common_name),
        ]
    )
    now = datetime.now(UTC)
    san = x509.SubjectAlternativeName(
        [
            x509.DNSName("localhost"),
            x509.DNSName("aws-emulator-host"),
            x509.DNSName("aws-emulator-host.banking-core.svc.cluster.local"),
            x509.DNSName("aws-emulator-host.streaming-data.svc.cluster.local"),
            x509.DNSName("aws-emulator-host.aiops-agents.svc.cluster.local"),
            x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=365))
        .add_extension(san, critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    os.chmod(key_path, 0o600)
    return cert_path, key_path


def build_emulator_env(
    endpoint_url: str,
    ca_bundle_path: str | os.PathLike[str] | None = None,
    base_env: Mapping[str, str] | None = None,
    region: str = "ap-southeast-1",
) -> dict[str, str]:
    """Build an isolated subprocess environment targeting AWS_ENDPOINT_URL.

    Never mutates ``os.environ``; strips proxy vars for localhost emulator calls and
    applies ``VELURA_EMULATOR_CA_BUNDLE`` -> ``AWS_CA_BUNDLE`` inside the returned copy only.
    """
    env = dict(os.environ if base_env is None else base_env)
    env["AWS_ENDPOINT_URL"] = endpoint_url
    env["AWS_DEFAULT_REGION"] = region
    env["AWS_REGION"] = region
    env.setdefault("AWS_ACCESS_KEY_ID", "velura-emulator-key")
    env.setdefault("AWS_SECRET_ACCESS_KEY", "velura-emulator-secret")
    env["EMULATOR_TELEMETRY"] = "off"

    # Avoid routing 127.0.0.1 emulator traffic through corporate/sandbox HTTP(S)_PROXY.
    existing_no_proxy = env.get("NO_PROXY") or env.get("no_proxy") or ""
    bypass = ["127.0.0.1", "localhost"]
    merged = [x.strip() for x in existing_no_proxy.split(",") if x.strip()]
    for host in bypass:
        if host not in merged:
            merged.append(host)
    no_proxy_val = ",".join(merged)
    env["NO_PROXY"] = no_proxy_val
    env["no_proxy"] = no_proxy_val

    resolved_ca = (
        str(ca_bundle_path)
        if ca_bundle_path is not None
        else env.get("VELURA_EMULATOR_CA_BUNDLE")
    )
    if resolved_ca:
        env["VELURA_EMULATOR_CA_BUNDLE"] = resolved_ca
        env["AWS_CA_BUNDLE"] = resolved_ca
        env["SSL_CERT_FILE"] = resolved_ca

    return env


def emulator_boto3_client(
    service_name: str,
    endpoint_url: str | None = None,
    ca_bundle: str | os.PathLike[str] | bool | None = None,
    region_name: str = "ap-southeast-1",
    use_path_style: bool = True,
) -> Any:
    """Create a boto3 client scoped to the local emulator without mutating global env."""
    target_endpoint = endpoint_url or os.environ.get(
        "AWS_ENDPOINT_URL", "https://127.0.0.1:9297"
    )
    if ca_bundle is None:
        env_ca = os.environ.get("VELURA_EMULATOR_CA_BUNDLE")
        verify_arg: str | bool = env_ca if env_ca else True
    elif isinstance(ca_bundle, os.PathLike):
        verify_arg = str(ca_bundle)
    else:
        verify_arg = ca_bundle

    s3_cfg = Config(
        s3={"addressing_style": "path"} if use_path_style else {},
        proxies={"http": None, "https": None},
    )
    return boto3.client(
        service_name,
        region_name=region_name,
        endpoint_url=target_endpoint,
        aws_access_key_id=os.environ.get("AWS_ACCESS_KEY_ID", "velura-emulator-key"),
        aws_secret_access_key=os.environ.get(
            "AWS_SECRET_ACCESS_KEY", "velura-emulator-secret"
        ),
        verify=verify_arg,
        config=s3_cfg,
    )
