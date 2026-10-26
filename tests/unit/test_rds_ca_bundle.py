"""
La imagen confía solo en las CA de RDS de us-east-2 para conectarse con
sslmode=verify-full (tds-gx-2s2026/udesa-x#254). La instancia usa
rds-ca-rsa4096-g1.
"""

import ssl
import time
from pathlib import Path

BUNDLE = Path(__file__).resolve().parents[2] / "config" / "rds" / "us-east-2-bundle.pem"


def _ca_certs():
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=BUNDLE)
    return context.get_ca_certs()


def _common_name(cert):
    for rdn in cert["subject"]:
        for key, value in rdn:
            if key == "commonName":
                return value
    return ""


def test_includes_the_current_root_of_the_instance():
    roots = [c for c in _ca_certs() if _common_name(c) == "Amazon RDS us-east-2 Root CA RSA4096 G1"]

    assert len(roots) == 1
    assert ssl.cert_time_to_seconds(roots[0]["notBefore"]) <= time.time()
    assert ssl.cert_time_to_seconds(roots[0]["notAfter"]) > time.time()


def test_trusts_only_rds_authorities_of_us_east_2():
    names = [_common_name(c) for c in _ca_certs()]

    assert names
    assert all(name.startswith("Amazon RDS us-east-2 ") for name in names)
