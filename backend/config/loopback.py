from ipaddress import IPv4Address, IPv6Address
from socket import INADDR_LOOPBACK


LOOPBACK_V4 = str(IPv4Address(INADDR_LOOPBACK))
LOOPBACK_V6 = str(IPv6Address(1))
