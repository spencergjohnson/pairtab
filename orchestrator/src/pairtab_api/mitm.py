from __future__ import annotations

import datetime
import hashlib
import json
import os
from pathlib import Path
from typing import Any

CA_KEY_CERT = "mitmproxy-ca.pem"  # key + cert; mitmdump's confdir file
CA_CERT = "mitmproxy-ca-cert.pem"  # cert only; trusted in the browser
FLOWS_FILE = "flows.jsonl"
RECORDING_FLAG = "recording"


def ensure_ca(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / CA_KEY_CERT).is_file() and (directory / CA_CERT).is_file():
        return directory
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "Pairtab MITM CA"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Pairtab"),
        ]
    )
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=2))
        .not_valid_after(now + datetime.timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    # Created 0600 so the private key is never readable by others, even briefly.
    key_path = directory / CA_KEY_CERT
    key_path.unlink(missing_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key_pem + cert_pem)
    (directory / CA_CERT).write_bytes(cert_pem)
    return directory


def reset_flows(path: Path, *, recording: bool) -> None:
    flag = path.parent / RECORDING_FLAG
    path.parent.mkdir(parents=True, exist_ok=True)
    if recording:
        flag.touch()
    else:
        flag.unlink(missing_ok=True)
    path.write_bytes(b"")


def read_flows(path: Path, offset: int) -> tuple[list[dict[str, Any]], int]:
    try:
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read()
    except OSError:
        return [], offset
    end = data.rfind(b"\n") + 1  # a partly written last line waits for the next read
    rows = []
    for line in data[:end].splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows, offset + end


def row_to_entry(row: dict[str, Any], ordinal: int) -> dict[str, Any] | None:
    method = str(row.get("method") or "").upper()
    url = str(row.get("url") or "").strip()
    if not method or not url:
        return None
    ts = row.get("ts") or None
    error = row.get("error") or None
    post = str(row.get("request_body") or "")
    digest = hashlib.sha1(
        f"{ts}|{method}|{url}|{ordinal}".encode("utf-8", "replace")
    ).hexdigest()[:16]
    return {
        "request_id": f"mitm:{digest}",
        "method": method,
        "url": url,
        "page_url": url if row.get("resource_type") == "Document" else None,
        "headers": row.get("request_headers") or {},
        "response_headers": row.get("response_headers") or {},
        "post_data": post or None,
        "has_post_data": bool(post),
        "resource_type": row.get("resource_type") or "Other",
        "timestamp": ts,
        "wall_time": ts,
        "response_wall_time": row.get("ts_response"),
        "finished_wall_time": row.get("ts_end"),
        "status": row.get("status"),
        "status_text": row.get("status_text") or None,
        "protocol": row.get("http_version") or None,
        "remote_ip": row.get("remote_ip") or None,
        "mime_type": row.get("mime_type") or None,
        "response_body": row.get("response_body") or None,
        "response_body_base64": bool(row.get("response_body_base64")),
        "response_body_truncated": bool(row.get("response_body_truncated")),
        "loading_failed": bool(error),
        "error_text": error,
        "source": "mitm",
    }
