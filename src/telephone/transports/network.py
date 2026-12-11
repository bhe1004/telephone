"""Host selection helpers for phone-accessible LAN endpoints."""

from __future__ import annotations

import ipaddress
import socket

from telephone.errors import ConfigurationError, TransportError


def select_advertised_host(explicit_host: str | None) -> str:
    """Return the configured host or the IPv4 address selected by the default route."""
    if explicit_host is not None:
        return _validate_advertised_host(explicit_host, allow_loopback=True)

    candidates: list[str] = []
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError:
        probe = None
    if probe is not None:
        try:
            # UDP connect selects a route without sending application data.
            probe.connect(("192.0.2.1", 9))
            candidates.append(str(probe.getsockname()[0]))
        except OSError:
            pass
        finally:
            probe.close()

    try:
        candidates.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass

    for candidate in candidates:
        try:
            return _validate_advertised_host(candidate, allow_loopback=False)
        except ConfigurationError:
            continue
    raise TransportError(
        "Telephone could not determine a phone-accessible LAN address.",
        hint=(
            "Set native_control.advertised_host in config.json to this PC's Wi-Fi or Ethernet address."
        ),
    )


def format_endpoint_host(host: str) -> str:
    """Bracket an IPv6 literal for use in an authority component."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    return f"[{host}]" if address.version == 6 else host


def _validate_advertised_host(host: str, *, allow_loopback: bool) -> str:
    if not isinstance(host, str) or not host.strip():
        raise ConfigurationError("Native control advertised host must be non-empty.")
    normalized = host.strip()
    if normalized in {"0.0.0.0", "::", "localhost"} or "/" in normalized or "://" in normalized:
        raise ConfigurationError("Native control advertised host is not phone-accessible.")
    try:
        address = ipaddress.ip_address(normalized)
    except ValueError:
        return normalized
    if address.is_unspecified or address.is_multicast or (address.is_loopback and not allow_loopback):
        raise ConfigurationError("Native control advertised address is not phone-accessible.")
    return normalized
