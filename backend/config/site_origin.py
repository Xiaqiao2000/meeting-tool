from urllib.parse import urlsplit

from django.http.request import split_domain_port

from .mount_path import normalize_base_path


def parse_site_origin(value, *, schemes=("https",)):
    protocols = " 或 ".join(scheme.upper() for scheme in schemes)
    message = f"OPS_PUBLIC_ORIGIN 仅填 {protocols} 来源（主机及可选端口）"
    try:
        url = urlsplit(value)
        host, _ = split_domain_port(url.netloc)
        port = url.port
    except ValueError as error:
        raise ValueError(message) from error
    if (not host or host.startswith(".") or ".." in host or
            url.scheme not in schemes or
            url.path not in ("", "/") or url.query or url.fragment or port == 0 or
            any(char.isspace() for char in value)):
        raise ValueError(message)
    default_port = 443 if url.scheme == "https" else 80
    authority = host if port in (None, default_port) else f"{host}:{port}"
    return host, f"{url.scheme}://{authority}"


def intranet_site_address(env):
    _, origin = parse_site_origin(env.get("OPS_PUBLIC_ORIGIN", ""), schemes=("http",))
    if env.get("OPS_ALLOW_INTRANET_HTTP") != "true":
        raise ValueError("请在内网部署配置中设置 OPS_ALLOW_INTRANET_HTTP=true")
    return origin, normalize_base_path(env.get("OPS_BASE_PATH", ""))
