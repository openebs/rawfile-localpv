import _hashlib


def fips_enabled() -> bool:
    """Whether OpenSSL is in FIPS mode, i.e. only fetches FIPS approved algorithms."""
    return bool(_hashlib.get_fips_mode())


def check_fips(enable: bool):
    """Raises if OpenSSL's FIPS 140-3 mode isn't the one requested by --supports-fips.

    The mode can't be changed at runtime: OpenSSL sets it up from OPENSSL_CONF.
    """
    if fips_enabled() == enable:
        return
    if enable:
        raise RuntimeError(
            "--supports-fips=true, but OpenSSL isn't in FIPS 140-3 mode: "
            "set OPENSSL_CONF=/etc/pki/tls/openssl.cnf"
        )
    raise RuntimeError(
        "--supports-fips=false, but OpenSSL is in FIPS 140-3 mode: "
        "set OPENSSL_CONF=/etc/pki/tls/openssl-no-fips.cnf"
    )
