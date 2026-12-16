# FIPS 140-3

The OpenEBS LocalPV-RawFile (rawfile-localpv) image, `docker.io/openebs/rawfile-localpv`, can run in FIPS 140-3 mode:
it's built on Red Hat's Hummingbird FIPS Python image, where OpenSSL is the only cryptography provider and is FIPS-only
by default. It's off by default in the Helm chart, as in previous releases (see
[Enabling FIPS mode](#enabling-fips-mode)).

FIPS 140-3 mode is available from rawfile-localpv **v0.16.0**: images of earlier versions don't support it.

> [!IMPORTANT]
> OpenEBS doesn't run any FIPS 140-3 validation itself, and rawfile-localpv isn't a validated module. We only aim to use
> FIPS approved algorithms, from modules validated by their vendors (CMVP certificates) where possible.
>
> **Whether that meets your own compliance requirements is for you/your organization to assess.**
>
> Of the images the rawfile-localpv Helm chart deploys, the only one the OpenEBS rawfile-localpv project builds for FIPS
> is its own image, `docker.io/openebs/rawfile-localpv` (see [Images](#images)). The other images, and any other
> external dependencies, aren't covered: their FIPS compliance is the responsibility of you/your organization.

## Images

The images the rawfile-localpv Helm chart deploys, from their default registries:

| Image | Runs in | Built by | FIPS 140-3 mode |
|---|---|---|---|
| `docker.io/openebs/rawfile-localpv` | node DaemonSet and controller Deployment (CSI driver, and API server when enabled) | OpenEBS rawfile-localpv | yes, with `security.fips.enabled` |
| `registry.k8s.io/sig-storage/csi-node-driver-registrar` | node DaemonSet | Kubernetes SIG Storage | no |
| `registry.k8s.io/sig-storage/csi-provisioner` | node DaemonSet | Kubernetes SIG Storage | no |
| `registry.k8s.io/sig-storage/csi-snapshotter` | node DaemonSet | Kubernetes SIG Storage | no |
| `registry.k8s.io/sig-storage/snapshot-controller` | node DaemonSet | Kubernetes SIG Storage | no |
| `registry.k8s.io/sig-storage/csi-resizer` | controller Deployment | Kubernetes SIG Storage | no |

## Cryptographic module

| Module | Used by | Version | CMVP certificate |
|---|---|---|---|
| Red Hat Enterprise Linux 9 - OpenSSL FIPS Provider | all of rawfile-localpv's cryptography | `3.0.7-395c1a240fbfffd8` (Hummingbird `openssl-fips-provider-so-3.0.7-1.1.hum1`) | [#5573](https://csrc.nist.gov/projects/cryptographic-module-validation-program/certificate/5573) |

- The image pins this validated build of the RHEL 9 OpenSSL FIPS provider. The Hummingbird runtime image ships a later
  build, `3.0.7-1.4.hum1` (module `3.0.7-cda111b5812c30d4`), which Red Hat rebuilt to fix CVE-2026-31790 and submitted
  to NIST, but which isn't validated yet. The validated build doesn't have that fix (rated Moderate by Red Hat).
- OpenSSL itself is 3.5.9: in FIPS mode, all approved algorithms come from the FIPS provider.

A module version doesn't contain its CMVP certificate number: NIST assigns it after the module is frozen, and it can
change (#5573 was formerly #4857). The status above is maintained by hand from
[NIST's CMVP](https://csrc.nist.gov/projects/cryptographic-module-validation-program) and
[Red Hat's FIPS compliance page](https://access.redhat.com/compliance/fips).

## How FIPS mode is enforced

- Hummingbird's `/etc/pki/tls/openssl.d/fips-provider-enable.cnf` activates only the FIPS (and base) providers, with
  `default_properties = fips=yes`, and the crypto policy is `FIPS`. Non-approved algorithms can't be used, even when
  asked for explicitly.
- Python's `ssl` and `hashlib` use the image's OpenSSL: e.g. `hashlib.md5()` and `hashlib.blake2b()` fail, while
  SHA-2 and SHA-3 work. rawfile only uses MD5 for task IDs, marked `usedforsecurity=False`, which FIPS allows.
- gRPC's PyPI wheels bundle BoringSSL, which isn't validated and ignores OpenSSL's config, so the image builds `grpcio`
  from source against the image's OpenSSL instead.
- The image build fails if `grpcio` isn't linked against the image's OpenSSL, if MD5 is usable for security, or if
  `openssl-fips-test` fails.

## Self-tests

As FIPS 140-3 requires of a validated module, the OpenSSL FIPS provider tests itself:

- When a process loads it, it checks its own integrity (an HMAC-SHA256 of `fips.so`) and runs known-answer tests of its
  algorithms. If either fails, the provider doesn't load and no cryptography is available, so rawfile-localpv can't
  make TLS connections.
- While running, it tests every key pair it generates (pairwise consistency) and continuously health-tests its random
  number generator.

Red Hat's build embeds the integrity checksum in `fips.so` and has no `fipsmodule.cnf`, so unlike upstream OpenSSL the
self-tests run every time the provider is loaded, rather than once at install time.

The self-tests only run in FIPS mode: with `security.fips.enabled=false` the FIPS provider isn't loaded, unless the
host is in FIPS mode (see [Hosts in FIPS mode](#hosts-in-fips-mode)).

## Enabling FIPS mode

Set it in the Helm chart:

```console
helm install rawfile-localpv rawfile-localpv/rawfile-localpv -n openebs --create-namespace \
  --set security.fips.enabled=true
```

`security.fips.enabled` sets `OPENSSL_CONF` on the rawfile-localpv containers, and with FIPS mode passes them
`--enable-fips=true`:

| Value | Default | Effect |
|---|---|---|
| `security.fips.enabled` | `false` | `true`: `OPENSSL_CONF=/etc/pki/tls/openssl.cnf`, the image's FIPS-only default config, and `--enable-fips=true`. `false`: `OPENSSL_CONF=/etc/pki/tls/openssl-no-fips.cnf`, the same config without the `openssl.d` include that enables the FIPS provider, so OpenSSL uses its default provider. |
| `global.security.fips.enabled` | unset | Takes precedence over `security.fips.enabled` when set, e.g. by an umbrella chart. |

`--enable-fips=true` makes rawfile check OpenSSL's FIPS mode on startup, and exit with an error if it isn't in FIPS
mode (e.g. if `OPENSSL_CONF` was overridden). Images which don't know the flag fail to start with
`unrecognized arguments: --enable-fips=true`, rather than possibly running without FIPS mode: e.g. when the chart's
`image.tag` is pinned to an older version. `--enable-fips=false` likewise checks that OpenSSL isn't in FIPS mode.
Without the flag, the FIPS mode isn't checked, which is what the chart does when FIPS mode is off, so the chart still
works with older images then.

With FIPS mode off, the `FIPS` crypto policy still applies to TLS (its protocol versions and cipher suites), as it's
part of both configs.

### Hosts in FIPS mode

Red Hat's OpenSSL switches to FIPS mode when the kernel is in FIPS mode (`/proc/sys/crypto/fips_enabled` is `1`),
whatever its config. So on a FIPS-mode host, rawfile-localpv runs in FIPS mode even with `security.fips.enabled=false`.
Set it to `true` there so the chart reflects that.

## Where cryptography is used

| Connection | Encryption |
|---|---|
| rawfile to the Kubernetes API server (lightkube) | TLS, with the FIPS crypto policy's protocol versions and cipher suites |
| Analytics to Google Analytics, when enabled | TLS, with the FIPS crypto policy's protocol versions and cipher suites |
| CSI calls from kubelet and the sidecars | none: local unix socket |
| rawfile's node-to-node gRPC (internal port) | none: plaintext, authenticated by a shared token sent as gRPC metadata |
| rawfile's API server (uvicorn) | none: plaintext HTTP |

So only the TLS connections use cryptography, which FIPS mode restricts to the FIPS provider. The internal gRPC and
API server traffic isn't encrypted, whether in FIPS mode or not.

## Checking FIPS mode

In a running pod, Python reports OpenSSL's version, and with `security.fips.enabled=true` a non-approved algorithm
fails:

```console
$ kubectl exec -n openebs <rawfile-node-pod> -c csi-driver -- python -c \
    'import hashlib, ssl; print(ssl.OPENSSL_VERSION); hashlib.md5(b"x")'
OpenSSL 3.5.9 29 Sep 2026
...
_hashlib.UnsupportedDigestmodError: [digital envelope routines] unsupported
```

Without FIPS mode, the same command exits without an error.

The image also ships Chainguard's [openssl-fips-test](https://github.com/chainguard-sandbox/openssl-fips-test), which
checks that the FIPS provider is available, used by default and blocks non-approved algorithms, and reports the
provider's version and certificate:

```console
$ kubectl exec -n openebs <rawfile-node-pod> -c csi-driver -- openssl-fips-test
...
FIPS cryptographic module provider details (fips.so):
	name:     	Red Hat Enterprise Linux 9 - OpenSSL FIPS Provider
	version:  	3.0.7-395c1a240fbfffd8
	build:    	3.0.7-395c1a240fbfffd8

Locate applicable certificate(s) at: CMVP #5573
```

It uses the OpenSSL config the pod runs with, so it only passes with `security.fips.enabled=true`.

CI also runs Red Hat's container certification checks (preflight) on the image, which don't check FIPS.

## Updating the module

The FIPS provider is pinned to `openssl-fips-provider-3.0.7-1.1.hum1` in [Dockerfile](../Dockerfile)'s rootfs
install. The Hummingbird images it's installed into are pinned by digest in [Dockerfile](../Dockerfile) and
[Dockerfile.base](../Dockerfile.base), and bumped together by Dependabot. When Red Hat's
[FIPS compliance page](https://access.redhat.com/compliance/fips) lists a newer validated module, move the pin to the
Hummingbird build carrying it, and update this document.
