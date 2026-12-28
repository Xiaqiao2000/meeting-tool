import json
import re
from datetime import UTC, date, datetime, time, timedelta
from functools import wraps

from django.contrib.sessions.models import Session
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db import IntegrityError, OperationalError
from django.http import HttpResponse, JsonResponse
from django.utils import timezone

from .models import Audit, Person


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def require(condition, message, status=400):
    if not condition:
        raise Problem(message, status)


def csrf_failure(request, reason=""):
    return JsonResponse({"error": "会话校验失败，请刷新后重试"}, status=403)


def endpoint(methods, public=False, *, json_body=True, allow_pending=False):
    def decorate(fn):
        @wraps(fn)
        def call(request, *args, **kwargs):
            try:
                require(request.method in methods.split(), "请求方法不支持", 405)
                require(public or request.user.is_authenticated, "请先登录", 401)
                if not public and not allow_pending:
                    permit(request.user.effective_role in ("admin", "sre", "member"))
                for name in ("pk", "project_id"):
                    if name in kwargs:
                        require(0 < kwargs[name] <= 2**63 - 1, "记录不存在", 404)
                data = {}
                if json_body:
                    try:
                        data = json.loads(request.body or b"{}")
                    except (ValueError, UnicodeError):
                        raise Problem("无效的 JSON")
                    require(isinstance(data, dict), "请求体应为对象")
                result = fn(request, data, *args, **kwargs)
                if isinstance(result, HttpResponse):
                    return result
                status = 200
                if isinstance(result, tuple):
                    result, status = result
                if status == 204:
                    return HttpResponse(status=204)
                return JsonResponse(
                    result,
                    safe=False,
                    status=status,
                    json_dumps_params={"ensure_ascii": False},
                )
            except Problem as exc:
                return JsonResponse({"error": str(exc)}, status=exc.status)
            except ObjectDoesNotExist:
                return JsonResponse({"error": "记录不存在"}, status=404)
            except ValidationError as exc:
                return JsonResponse({"error": "；".join(exc.messages)}, status=400)
            except IntegrityError:
                return JsonResponse(
                    {"error": "记录存在关联或重复，请刷新后重试"}, status=409
                )
            except OperationalError as exc:
                msg = str(exc)
                code = exc.args[0] if exc.args else None
                if code in (1205, 1213) or "1213" in msg or "1205" in msg or "Deadlock" in msg or "Lock wait timeout" in msg:
                    return JsonResponse(
                        {"error": "当前多人同时操作存在并发冲突，请稍后重试"}, status=409
                    )
                raise

        return call

    return decorate


def text_field(data, key, old="", limit=2000, required=False):
    value = data.get(key, old)
    require(isinstance(value, str) and len(value) <= limit, f"{key} 长度或格式不正确")
    require(
        all(
            c in "\r\n\t"
            or ord(c) >= 32
            and not (0xD800 <= ord(c) <= 0xDFFF or ord(c) in (0xFFFE, 0xFFFF))
            for c in value
        ),
        f"{key} 含无效字符",
    )
    value = value.strip()
    require(value or not required, f"请填写 {key}")
    return value


def mobile_field(data):
    value = text_field(data, "mobile", limit=16)
    require(not value or re.fullmatch(r"\+?[0-9]{7,15}", value), "请输入有效手机号")
    return value


def choice(data, key, old, options):
    value = data.get(key, old)
    require(value in options, f"{key} 取值无效")
    return value


def integer(value, key, minimum=1, maximum=2**63 - 1):
    require(type(value) is int and value >= minimum, f"{key} 应为整数")
    require(value <= maximum, f"{key} 数值过大")
    return value


def positive_query_int(value, field):
    require(isinstance(value, str) and value.isascii() and value.isdecimal() and len(value) <= 19,
            f"{field} 应为正整数")
    return integer(int(value), field)


def boolean(value, key):
    require(type(value) is bool, f"{key} 应为布尔值")
    return value


def date_field(value):
    if value is None or value == "":
        return None
    try:
        parsed = date.fromisoformat(value)
    except (ValueError, TypeError):
        raise Problem("日期格式应为 YYYY-MM-DD")
    require(parsed.isoformat() == value and parsed.year >= 1000, "日期格式应为 YYYY-MM-DD")
    return parsed


def datetime_field(value, message):
    if value is None or value == "":
        return None
    require(isinstance(value, str) and len(value) > 10, message)
    try:
        parsed = datetime.fromisoformat(value)
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed)
        # MySQL stores UTC, while display and reporting use the local calendar.
        require(parsed.astimezone(UTC).year >= 1000 and timezone.localtime(parsed).year >= 1000, message)
    except (ValueError, OverflowError) as exc:
        raise Problem(message) from exc
    return parsed


def local_date_bounds(start, end):
    require(end < date.max, "结束日期超出支持范围")
    return (
        timezone.make_aware(datetime.combine(start, time.min)),
        timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min)),
    )


def dates(obj, data, mandatory=False):
    for key in ("start_date", "end_date"):
        if key in data:
            setattr(obj, key, date_field(data[key]))
    require(not mandatory or (obj.start_date and obj.end_date), "请选择周期起止日期")
    require(
        not (obj.start_date and obj.end_date and obj.start_date > obj.end_date),
        "开始日期晚于结束日期",
    )


def stamp(value):
    return value.isoformat() if value else None


def person(name):
    require(isinstance(name, str) and name, "请选择人员")
    user = Person.objects.select_for_update().filter(username=name, is_active=True).exclude(role="pending").first()
    require(user and user.username.casefold() == name.casefold(), "人员不存在或已停用")
    return user


def people(names):
    require(
        isinstance(names, list) and names and all(isinstance(n, str) for n in names),
        "请至少选择一名有效人员",
    )
    users = list(Person.objects.filter(username__in=names, is_active=True).exclude(role="pending"))
    require(len(users) == len(names) and {u.username.casefold() for u in users} == {n.casefold() for n in names},
            "存在无效或重复的人员")
    return users


def version(obj, data):
    require(
        type(data.get("version")) is int and data["version"] == obj.version,
        "数据已变更，请刷新后重试",
        409,
    )


def save_change(obj):
    obj.version += 1
    obj.save()


def manager(user):
    return user.effective_role in ("sre", "admin")


def permit(ok):
    require(ok, "当前账号无权执行此操作", 403)


def dedicated_admin(request, *, lock=False):
    user = request.user
    permit(user.effective_role == "admin")
    users = Person.objects.filter(pk=user.pk, username="admin", role="admin", is_active=True)
    permit((users.select_for_update() if lock else users).exists())
    require(Session.objects.filter(session_key=request.session.session_key,
                                   expire_date__gt=timezone.now()).exists(), "请重新登录", 401)


# Fields whose changes belong in business audit history.
AUDIT_UPDATE_FIELDS = {
    "Person": ("name", "role", "active", "dept", "email", "mobile"),
    "Project": ("name", "reporter", "followers", "group_id", "status", "start_date", "end_date", "risk",
                "event_system_ids", "sprint_active", "sprint_target_date", "sprint_scope"),
    "Todo": ("title", "milestone_id", "assignee", "status", "priority", "start_date", "end_date", "block_reason",
             "progress", "outcome", "impact", "next_steps"),
    "Milestone": ("assignee", "start_date", "end_date", "title"),
    "ProjectGroup": ("name", "active"),
}


def audit(
    user, action, obj, identity=None, *, before=None, after=None, result="success"
):
    if action in ("update", "import") and before is not None and after is not None:
        fields = AUDIT_UPDATE_FIELDS.get(type(obj).__name__)
        if fields is None:
            fields = before.keys() - {"version", "updated_at"}
        if not any(before.get(key) != after.get(key) for key in fields):
            return
    if isinstance(obj, Person) and after is not None and "mobile" in after:
        changed = (before or {}).get("mobile", "") != after["mobile"]
        if before is not None:
            before = {key: value for key, value in before.items() if key != "mobile"}
        after = {key: value for key, value in after.items() if key != "mobile"}
        if changed:
            after["mobile_changed"] = True
    Audit.objects.create(
        actor=user.username if isinstance(user, Person) else user,
        action=action,
        object_type=obj.__class__.__name__,
        before=before,
        after=after,
        result=result,
        object_id=str(identity if identity is not None else obj.pk),
    )
