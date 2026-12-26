"""Trust one public PEM in the throwaway Linux Chromium profile only."""
import ctypes as c
from pathlib import Path
import ssl


def import_certificate(home: Path, path: Path):
    # Linux Chromium uses either of these paths, depending on its version.
    database = home / ".pki/nssdb"
    database.mkdir(parents=True)
    data = home / ".local/share"
    data.mkdir(parents=True)
    (data / "pki").symlink_to(database.parent)
    pem = path.read_text("ascii").strip()
    if pem.count("-----BEGIN ") != 1:
        raise ValueError("expected one public certificate")
    der = ssl.PEM_cert_to_DER_cert(pem)
    nss = c.CDLL("libnss3.so")
    smime = c.CDLL("libsmime3.so")

    def call(function, result, *args):
        function.restype = result
        value = function(*args)
        if (result == c.c_int and value != 0) or (result == c.c_void_p and not value):
            raise RuntimeError(function.__name__)
        return c.c_void_p(value) if result == c.c_void_p else value

    call(nss.NSS_InitReadWrite, c.c_int, f"sql:{database}".encode())
    try:
        slot = call(nss.PK11_GetInternalKeySlot, c.c_void_p)
        try:
            call(nss.PK11_InitPin, c.c_int, slot, None, b"")
            cert = call(smime.CERT_DecodeCertFromPackage, c.c_void_p, der, len(der))
            try:
                call(nss.PK11_ImportCert, c.c_int, slot, cert, c.c_ulong(0), b"sg-test", 0)
                trust = (c.c_uint * 3)()  # CERTCertTrust: SSL, email, object signing
                call(nss.CERT_DecodeTrustString, c.c_int, trust, b"C,,")
                handle = call(nss.CERT_GetDefaultCertDB, c.c_void_p)
                call(nss.CERT_ChangeCertTrust, c.c_int, handle, cert, trust)
            finally:
                nss.CERT_DestroyCertificate(cert)
        finally:
            nss.PK11_FreeSlot(slot)
    finally:
        call(nss.NSS_Shutdown, c.c_int)

