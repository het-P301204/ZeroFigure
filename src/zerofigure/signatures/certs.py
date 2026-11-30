"""Certificate helpers: PKCS#12 inspection and self-signed test certificates.

``load_p12_info`` never returns or logs key material or passwords; ``create_self_signed_p12``
creates an RSA (2048/3072/4096) / SHA-256 certificate with key usage digitalSignature +
nonRepudiation, protected with the strongest PKCS#12 encryption ``cryptography`` offers
(AES-256-CBC, PBKDF2).
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from zerofigure.security.paths import AtomicOutput, long_path, validate_input_file, validate_output_path
from zerofigure.workers.types import OperationError

MAX_P12_BYTES = 2 * 1024 * 1024
P12_EXTENSIONS = (".p12", ".pfx")

_KU_NAMES = (
    ("digital_signature", "digitalSignature"), ("content_commitment", "nonRepudiation"),
    ("key_encipherment", "keyEncipherment"), ("data_encipherment", "dataEncipherment"),
    ("key_agreement", "keyAgreement"), ("key_cert_sign", "keyCertSign"), ("crl_sign", "cRLSign"),
)


def _utc(dt: _dt.datetime) -> _dt.datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=_dt.timezone.utc)


def _name_str(name) -> str:
    try:
        return name.rfc4514_string()
    except Exception:
        return str(name)


def _cn(name) -> str:
    from cryptography.x509.oid import NameOID
    try:
        attrs = name.get_attributes_for_oid(NameOID.COMMON_NAME)
        if attrs:
            return str(attrs[0].value)
    except Exception:
        pass
    return ""


def _is_self_signed(cert) -> bool:
    if cert.subject != cert.issuer:
        return False
    try:
        cert.verify_directly_issued_by(cert)
        return True
    except Exception:
        return False


def cert_info(cert) -> dict[str, Any]:
    """Display information about a ``cryptography`` X.509 certificate."""
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import dsa, ec, ed448, ed25519, rsa

    nb = _utc(cert.not_valid_before_utc)
    na = _utc(cert.not_valid_after_utc)
    now = _dt.datetime.now(_dt.timezone.utc)
    der = cert.public_bytes(serialization.Encoding.DER)
    key_usage: list[str] = []
    try:
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        for attr, label in _KU_NAMES:
            if getattr(ku, attr):
                key_usage.append(label)
    except x509.ExtensionNotFound:
        pass
    except Exception:
        pass
    eku: list[str] = []
    try:
        ext = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        eku = [getattr(o, "_name", None) or o.dotted_string for o in ext]
    except Exception:
        pass
    pub = cert.public_key()
    if isinstance(pub, rsa.RSAPublicKey):
        key_type = f"RSA {pub.key_size}"
    elif isinstance(pub, ec.EllipticCurvePublicKey):
        key_type = f"EC {pub.curve.name}"
    elif isinstance(pub, ed25519.Ed25519PublicKey):
        key_type = "Ed25519"
    elif isinstance(pub, ed448.Ed448PublicKey):
        key_type = "Ed448"
    elif isinstance(pub, dsa.DSAPublicKey):
        key_type = f"DSA {pub.key_size}"
    else:
        key_type = type(pub).__name__
    try:
        sig_alg = cert.signature_hash_algorithm.name if cert.signature_hash_algorithm else ""
    except Exception:
        sig_alg = ""
    return {
        "subject": _name_str(cert.subject),
        "common_name": _cn(cert.subject),
        "issuer": _name_str(cert.issuer),
        "serial": format(cert.serial_number, "X"),
        "not_before": nb.isoformat(),
        "not_after": na.isoformat(),
        "sha256": hashlib.sha256(der).hexdigest().upper(),
        "self_signed": _is_self_signed(cert),
        "key_usage": key_usage,
        "extended_key_usage": eku,
        "key_type": key_type,
        "signature_hash": sig_alg,
        "expired": now > na,
        "not_yet_valid": now < nb,
    }


def _load_p12(path, password: str | None):
    from cryptography.hazmat.primitives.serialization import pkcs12

    p = validate_input_file(path, kind="p12")
    if p.suffix.lower() not in P12_EXTENSIONS:
        raise OperationError("The certificate must be a .p12 or .pfx file.", code="invalid_input")
    size = os.path.getsize(long_path(p))
    if size > MAX_P12_BYTES:
        raise OperationError("The certificate file is unexpectedly large.", code="invalid_input")
    with open(long_path(p), "rb") as fh:
        data = fh.read()
    if password is not None and not isinstance(password, str):
        raise OperationError("The certificate password must be text.", code="invalid_params")
    pw = password.encode("utf-8") if password else None
    try:
        bundle = pkcs12.load_pkcs12(data, pw)
    except ValueError:
        if pw is None:
            raise OperationError("The certificate file is password protected. Enter its password.",
                                 code="needs_password") from None
        raise OperationError("The certificate password is incorrect, or the file is not a valid "
                             "PKCS#12 (.p12/.pfx) file.", code="bad_password") from None
    except Exception as exc:
        raise OperationError(f"The certificate file could not be read ({type(exc).__name__}).",
                             code="bad_certificate") from None
    if bundle.cert is None:
        raise OperationError("The certificate file contains no certificate.", code="bad_certificate")
    return p, bundle


def load_p12_info(path, password: str | None) -> dict[str, Any]:
    """Inspect a PKCS#12 file. Raises OperationError (``bad_password``...) on failure."""
    p, bundle = _load_p12(path, password)
    cert = bundle.cert.certificate
    info = cert_info(cert)
    info["has_private_key"] = bundle.key is not None
    info["chain_length"] = 1 + len(bundle.additional_certs or [])
    try:
        info["friendly_name"] = (bundle.cert.friendly_name or b"").decode("utf-8", "replace")
    except Exception:
        info["friendly_name"] = ""
    usable, reason = True, ""
    if bundle.key is None:
        usable, reason = False, "The file contains no private key."
    elif info["expired"]:
        usable, reason = False, "The certificate has expired."
    elif info["not_yet_valid"]:
        usable, reason = False, "The certificate is not valid yet."
    elif info["key_usage"] and not ({"digitalSignature", "nonRepudiation"} & set(info["key_usage"])):
        usable, reason = False, "The certificate's key usage does not allow signing."
    info["usable_for_signing"] = usable
    info["unusable_reason"] = reason
    info["path"] = str(p)
    return info


def create_self_signed_p12(path, common_name: str, password: str, days: int = 365, *,
                           key_size: int = 3072, organization: str | None = None,
                           email: str | None = None, country: str | None = None) -> dict[str, Any]:
    """Create a self-signed signing certificate + private key as a password-protected PKCS#12 file.

    Returns the :func:`load_p12_info` dictionary (including the final ``path``; an existing file is
    never overwritten - a unique name is chosen instead).
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    out = validate_output_path(path, ext=None)
    if out.suffix.lower() not in P12_EXTENSIONS:
        raise OperationError("The certificate file must use the .p12 or .pfx extension.", code="invalid_output")
    if not isinstance(common_name, str) or not common_name.strip():
        raise OperationError("Enter a name for the certificate.", code="invalid_params")
    common_name = re.sub(r"[\x00-\x1f\x7f]", "", common_name).strip()[:64]
    if not isinstance(password, str) or not password:
        raise OperationError("A password is required to protect the private key.", code="invalid_params")
    try:
        days = int(days)
    except (TypeError, ValueError):
        raise OperationError("The validity period must be a number of days.", code="invalid_params") from None
    if not 1 <= days <= 3650:
        raise OperationError("The validity period must be between 1 and 3650 days.", code="invalid_params")
    if key_size not in (2048, 3072, 4096):
        raise OperationError("The key size must be 2048, 3072 or 4096 bits.", code="invalid_params")

    attrs = [x509.NameAttribute(NameOID.COMMON_NAME, common_name)]
    if organization:
        attrs.append(x509.NameAttribute(NameOID.ORGANIZATION_NAME, str(organization).strip()[:64]))
    if country:
        c = str(country).strip().upper()
        if not re.fullmatch(r"[A-Z]{2}", c):
            raise OperationError("The country must be a two-letter code.", code="invalid_params")
        attrs.append(x509.NameAttribute(NameOID.COUNTRY_NAME, c))
    if email:
        attrs.append(x509.NameAttribute(NameOID.EMAIL_ADDRESS, str(email).strip()[:128]))
    name = x509.Name(attrs)

    key = rsa.generate_private_key(public_exponent=65537, key_size=key_size)
    now = _dt.datetime.now(_dt.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(name).issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - _dt.timedelta(minutes=5))
        .not_valid_after(now + _dt.timedelta(days=days))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=True, key_encipherment=False,
                                     data_encipherment=False, key_agreement=False, key_cert_sign=False,
                                     crl_sign=False, encipher_only=False, decipher_only=False), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
    )
    if email:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.RFC822Name(str(email).strip()[:128])]),
                                        critical=False)
    cert = builder.sign(key, hashes.SHA256())
    data = pkcs12.serialize_key_and_certificates(
        common_name.encode("utf-8"), key, cert, None,
        serialization.BestAvailableEncryption(password.encode("utf-8")))
    with AtomicOutput(out) as ao:
        with open(ao.tmp_str, "wb") as fh:
            fh.write(data)
        # verify: loads with the password and contains the same certificate
        _, bundle = _load_p12_from_bytes_check(ao.tmp_str, password)
        if bundle.cert is None or bundle.cert.certificate != cert or bundle.key is None:
            raise OperationError("The certificate file could not be verified.", code="verification_failed")
        final = ao.commit()
    info = load_p12_info(final, password)
    info["path"] = str(final)
    return info


def _load_p12_from_bytes_check(tmp_path: str, password: str):
    from cryptography.hazmat.primitives.serialization import pkcs12
    with open(tmp_path, "rb") as fh:
        data = fh.read()
    try:
        return Path(tmp_path), pkcs12.load_pkcs12(data, password.encode("utf-8"))
    except Exception:
        raise OperationError("The certificate file could not be verified.", code="verification_failed") from None
