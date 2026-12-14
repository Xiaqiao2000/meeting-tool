"""用员工本人的凭据绑定企业 AD，只返回目录确认的域账号。"""
import os
import re
import ssl
from urllib.parse import urlsplit

import ldap3
from ldap3.utils.conv import escape_filter_chars


ACCOUNT_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,127}")


class InvalidDomainAccount(Exception):
    """Credentials or the returned identity did not match the allowed directory."""


def authenticate(username: str, password: str) -> str:
    if not password or not ACCOUNT_PATTERN.fullmatch(username):
        raise InvalidDomainAccount("账号或密码错误")

    address = urlsplit(os.getenv("LDAP_URL", ""))
    base = os.getenv("LDAP_BASE_DN", "")
    if not base or not address.hostname or address.scheme not in {"ldap", "ldaps"}:
        raise RuntimeError("LDAP 尚未配置")
    encrypted = address.scheme == "ldaps"
    if not encrypted and os.getenv("LDAP_START_TLS", "false").lower() != "true":
        raise RuntimeError("LDAP 必须启用 TLS")
    bind_format = os.getenv("LDAP_BIND_FORMAT", "{username}")
    remainder = bind_format.replace("{username}", "")
    if bind_format.count("{username}") != 1 or "{" in remainder or "}" in remainder:
        raise RuntimeError("LDAP 绑定格式必须包含一个 {username}")

    ciphers = None
    if os.getenv("LDAP_TLS_ALLOW_LEGACY_SIGNATURES", "false").lower() == "true":
        names = [cipher["name"] for cipher in ssl.create_default_context().get_ciphers()]
        ciphers = ":".join([*names, "@SECLEVEL=0"])
    tls = ldap3.Tls(
        validate=ssl.CERT_REQUIRED,
        ca_certs_file=os.getenv("LDAP_CA_FILE") or None,
        ciphers=ciphers,
        ssl_options=[ssl.OP_NO_TLSv1, ssl.OP_NO_TLSv1_1],
        sni=address.hostname,
    )
    server = ldap3.Server(address.hostname, port=address.port or (636 if encrypted else 389),
                          use_ssl=encrypted, connect_timeout=5, get_info=ldap3.NONE, tls=tls)
    connection = ldap3.Connection(
        server, user=bind_format.replace("{username}", username), password=password,
        receive_timeout=10, auto_referrals=False, read_only=True,
    )
    try:
        if not encrypted and not connection.start_tls():
            raise RuntimeError("LDAP TLS 连接失败")
        if not connection.bind():
            if connection.result.get("result") == 49:
                raise InvalidDomainAccount("账号或密码错误")
            raise RuntimeError("LDAP 连接失败")
        connection.search(base, f"(&(objectClass=user)(sAMAccountName={escape_filter_chars(username)}))",
                          attributes=["sAMAccountName"], size_limit=2)
        if connection.result.get("result") not in (0, 4):  # 4: server size limit
            raise RuntimeError("LDAP 查询失败")
        if connection.result["result"] != 0 or len(connection.entries) != 1:
            raise InvalidDomainAccount("该账号不在允许的登录范围")
        account = str(connection.entries[0].sAMAccountName)
        if account.casefold() != username.casefold():
            raise InvalidDomainAccount("账号身份不匹配")
        return account
    finally:
        connection.unbind()
