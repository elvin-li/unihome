"""Central hub client identity: CN, key type, subject, renewal, client id."""
import datetime
import hashlib

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives import hashes
from cryptography.x509.oid import NameOID

from unihome.transports.cloud.account import (
    CENTRAL_CERT_RENEW_MARGIN, cert_needs_renewal, default_central_cn, make_csr, new_client_id,
)
from unihome.account_providers import mijia_root_from


def test_cn_uses_full_sha1_of_client_id():
    cid = "1234567890123456789"
    cn = default_central_cn("42", cid)
    assert cn == f"mips.42.{hashlib.sha1(cid.encode()).hexdigest()}.2"
    assert len(cn.split(".")[2]) == 40


def test_csr_is_ed25519_with_expected_subject():
    _key, csr_pem = make_csr("mips.42.abc.2")
    csr = x509.load_pem_x509_csr(csr_pem)
    assert isinstance(csr.public_key(), ed25519.Ed25519PublicKey)
    assert csr.is_signature_valid
    subj = {a.oid: a.value for a in csr.subject}
    assert subj[NameOID.COUNTRY_NAME] == "CN"
    assert subj[NameOID.ORGANIZATION_NAME] == "Mijia Device"
    assert subj[NameOID.COMMON_NAME] == "mips.42.abc.2"


def test_client_id_is_64bit_decimal_and_random():
    a, b = new_client_id(), new_client_id()
    assert a.isdigit() and int(a) < 2 ** 64 and a != b


def _cert(days_left: float) -> str:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "t")])
    now = datetime.datetime.now(datetime.timezone.utc)
    c = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
         .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
         .not_valid_after(now + datetime.timedelta(days=days_left)).sign(key, hashes.SHA256()))
    from cryptography.hazmat.primitives import serialization
    return c.public_bytes(serialization.Encoding.PEM).decode()


def test_renewal_window_is_three_days():
    assert CENTRAL_CERT_RENEW_MARGIN == 3 * 24 * 3600
    assert cert_needs_renewal(None)
    assert cert_needs_renewal(_cert(2))
    assert not cert_needs_renewal(_cert(30))
    assert cert_needs_renewal("not a cert")


def test_unknown_root_is_not_accepted_as_mijia_root():
    assert mijia_root_from(_cert(30)) == b""
    assert mijia_root_from(None) == b""
