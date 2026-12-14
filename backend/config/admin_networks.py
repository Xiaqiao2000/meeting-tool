"""Validate the site administrator's list of management IPs and CIDRs."""
from ipaddress import ip_network


def parse_admin_networks(value):
    message = "OPS_ADMIN_NETWORKS 需要逗号分隔的 IP 或 CIDR 网段，网段须填写网络地址且前缀长度大于 0"
    if not isinstance(value, str) or any(ch in value for ch in "\r\n"):
        raise ValueError(message)
    networks = []
    for part in value.split(","):
        entry = part.strip()
        _, slash, prefix = entry.partition("/")
        if not entry or "%" in entry or (slash and not (prefix.isascii() and prefix.isdecimal())):
            raise ValueError(message)
        try:
            network = ip_network(entry, strict=True)
        except ValueError:
            raise ValueError(message) from None
        if network.prefixlen == 0:
            raise ValueError(message)
        networks.append(network)
    return tuple(networks)
