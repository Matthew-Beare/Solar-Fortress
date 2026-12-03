"""Explicit installation network configuration for the isolated edge.

No default household subnet, server address, or public network access.
No trust in proxy headers. Missing or invalid values disable the associated
network-dependent operation without changing the electrical controller.
"""
import ipaddress
import os
from urllib.parse import urlsplit

_PRIVATE = tuple(ipaddress.ip_network(s) for s in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"
))


def private_ipv4(value, *, loopback=False):
    try:
        address = ipaddress.IPv4Address(value)
    except (ValueError, TypeError):
        return None
    if loopback and address.is_loopback:
        return address
    return address if any(address in net for net in _PRIVATE) else None


def private_http_origin(value, *, loopback=False):
    if not isinstance(value, str) or not value or any(c.isspace() for c in value):
        return ""
    try:
        parsed = urlsplit(value)
        port = parsed.port
        address = private_ipv4(parsed.hostname, loopback=loopback)
        if (parsed.scheme != "http" or address is None or port is None
                or parsed.username is not None or parsed.password is not None
                or parsed.path or parsed.query or parsed.fragment
                or not 1 <= port <= 65535):
            return ""
        canonical = "http://%s:%d" % (address, port)
        return canonical if canonical == value else ""
    except (ValueError, TypeError):
        return ""


def trusted_network(value):
    try:
        net = ipaddress.IPv4Network(value, strict=True)
    except (ValueError, TypeError):
        return None
    # Do not accept all of RFC1918, a public subnet, or an unrestricted prefix.
    return net if net.prefixlen >= 24 and any(net.subnet_of(p) for p in _PRIVATE) else None


def operator_origin():
    return private_http_origin(os.environ.get("SF_OPERATOR_ORIGIN", ""), loopback=True)


def analytics_origin():
    origin = private_http_origin(os.environ.get("SF_ANALYTICS_ORIGIN", ""))
    if not origin:
        raise ValueError("Private analytics endpoint is not configured")
    return origin


def operator_allowed(handler):
    origin = operator_origin()
    network = trusted_network(os.environ.get("SF_TRUSTED_LAN", ""))
    if not origin or network is None or handler.headers.get("Host", "") != urlsplit(origin).netloc:
        return False
    peer = handler.client_address[0]
    if peer in ("127.0.0.1", "::1"):
        return True
    address = private_ipv4(peer)
    return (address is not None and address in network
            and address != network.network_address and address != network.broadcast_address)


def sync_allowed(handler):
    origin = operator_origin()
    server = private_ipv4(os.environ.get("SF_ANALYTICS_PEER", ""))
    peer = private_ipv4(handler.client_address[0])
    return (bool(origin) and server is not None and peer == server
            and handler.headers.get("Host", "") == urlsplit(origin).netloc)


def operator_host():
    origin = operator_origin()
    if not origin:
        raise ValueError("Operator origin is not configured")
    return urlsplit(origin).netloc
