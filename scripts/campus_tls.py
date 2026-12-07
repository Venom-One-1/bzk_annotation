"""Create the dedicated IP certificate once. The signing key never leaves memory."""
from datetime import datetime, timedelta, timezone
import argparse
import ipaddress
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

os.umask(0o077)
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("destination", type=Path, help="新建的证书目录")
tls = parser.parse_args().destination
tls.mkdir(mode=0o700)
now = datetime.now(timezone.utc)
ip = ipaddress.ip_address("10.77.110.126")
root_key = ec.generate_private_key(ec.SECP256R1())
leaf_key = ec.generate_private_key(ec.SECP256R1())
ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BZK260824 Reader 126 Private CA")])
leaf_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, str(ip))])
def base(subject, key, days):
    return (x509.CertificateBuilder().serial_number(x509.random_serial_number())
            .issuer_name(ca_name).subject_name(subject).public_key(key.public_key())
            .not_valid_before(now-timedelta(days=1)).not_valid_after(now+timedelta(days=days))
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False))
ca = (base(ca_name, root_key, 366)
      .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
      .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True)
      .add_extension(x509.NameConstraints(permitted_subtrees=[x509.IPAddress(ipaddress.ip_network("10.77.110.126/32"))], excluded_subtrees=None), critical=True)
      .sign(root_key, hashes.SHA256()))
leaf = (base(leaf_name, leaf_key, 365)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, False, False, False, False), critical=True)
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip)]), critical=False)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(root_key, hashes.SHA256()))
(tls / "server.key").write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
(tls / "server.pem").write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
(tls / "reader-ca.pem").write_bytes(ca.public_bytes(serialization.Encoding.PEM))
(tls / "BZK-reader-126.cer").write_bytes(ca.public_bytes(serialization.Encoding.DER))
print("终端信任证书（DER）SHA-256:", ca.fingerprint(hashes.SHA256()).hex())
print("服务器证书有效至", leaf.not_valid_after_utc.date())
