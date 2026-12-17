"""Short-lived, browser-bound NaCl keys for login and model settings."""
import base64
import json
import secrets
from datetime import timedelta
from hashlib import sha256

from django.conf import settings
from django.contrib.sessions.models import Session
from django.core.signing import BadSignature, TimestampSigner
from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from nacl.exceptions import CryptoError
from nacl.public import Box, PrivateKey, PublicKey

from .http import Problem, require


TTL = 90
INVALID = "登录请求无效或已过期，请重新登录"
SIGNING_SALT = "ops.login.challenge.v1"
MARKER_PREFIX = "login."


def box_key(request, username, challenge):
    cookie = request.COOKIES.get(settings.CSRF_COOKIE_NAME)
    require(cookie, "会话校验失败，请刷新后重试", 403)
    context = json.dumps([request.get_host(), settings.SESSION_COOKIE_NAME, cookie, username, challenge])
    # Independent workers derive the same per-challenge private key. Only its
    # public half leaves the server. Use a distinct purpose from token signing.
    return PrivateKey(salted_hmac("ops.login.box.v1", context, algorithm="sha256").digest())


def issue_challenge(request, username):
    token = TimestampSigner(salt=SIGNING_SALT).sign(secrets.token_urlsafe(24))
    public_key = box_key(request, username, token).public_key
    return {"challenge": token, "public_key": base64.b64encode(bytes(public_key)).decode("ascii")}


def consume_challenge(token):
    # Session PK uniqueness arbitrates concurrent workers. Django-generated
    # browser session IDs never contain a dot. No credentials are stored here.
    now = timezone.now()
    Session.objects.filter(session_key__startswith=MARKER_PREFIX, expire_date__lte=now).delete()
    marker = MARKER_PREFIX + sha256(token.encode("ascii")).hexdigest()[:32]
    try:
        with transaction.atomic():
            Session.objects.create(session_key=marker, session_data="", expire_date=now + timedelta(seconds=TTL + 1))
    except IntegrityError as exc:
        raise Problem(INVALID) from exc


def open_password(request, data, username):
    require("password" not in data, "登录页面已更新，请刷新后重新登录")
    token, sender, ciphertext = (data.get(k) for k in ("challenge", "client_key", "encrypted_password"))
    return open_message(request, username, token, sender, ciphertext)


def open_message(request, scope, token, sender, ciphertext):
    """Only the exact scope, origin and browser used for issuance can open the message."""
    require(isinstance(token, str) and token.isascii() and len(token) <= 128, INVALID)
    require(isinstance(sender, str) and len(sender) == 44 and isinstance(ciphertext, str), INVALID)
    try:
        TimestampSigner(salt=SIGNING_SALT).unsign(token, max_age=TTL)
        sender_key = PublicKey(base64.b64decode(sender, validate=True))
        message = base64.b64decode(ciphertext, validate=True)
        plaintext = Box(box_key(request, scope, token), sender_key).decrypt(message).decode("utf-8")
    except (BadSignature, CryptoError, ValueError) as exc:
        raise Problem(INVALID) from exc
    consume_challenge(token)
    return plaintext
