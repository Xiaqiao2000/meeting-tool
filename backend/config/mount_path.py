"""Normalize the public URL prefix shared by Django and the deployment tools."""
import re


def normalize_base_path(value: str) -> str:
    if value in ("", "/"):
        return ""
    if not re.fullmatch(r"/?[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?", value):
        raise ValueError("OPS_BASE_PATH 仅支持由单个 / 分隔的英文字母、数字、下划线和短横线")
    return "/" + value.strip("/")
