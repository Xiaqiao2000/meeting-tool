import warnings
from getpass import GetPassWarning, getpass

from django.contrib.auth.hashers import identify_hasher
from django.contrib.auth.models import Group
from django.contrib.auth.password_validation import CommonPasswordValidator, MinimumLengthValidator
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from ops.authentication import EMERGENCY_GROUP, enrolled_admin
from ops.http import audit
from ops.models import Person

MIN_PASSWORD_LENGTH = 8


class Command(BaseCommand):
    help = "在管理主机交互设置本地应急 admin 的密码"

    def add_arguments(self, parser):
        parser.add_argument("--if-missing", action="store_true", help="已有可用的应急 admin 时直接继续")

    def existing_admin(self, person, if_missing):
        if not enrolled_admin(person):
            raise CommandError("已有同名人员，请先人工核实；未覆盖其资料或密码")
        if if_missing:
            try:
                identify_hasher(person.password)
            except ValueError as exc:
                raise CommandError("应急 admin 的密码不可用，请单独执行 setup_local_admin") from exc
            if not person.is_active:
                raise CommandError("应急 admin 已停用，请先核实并由管理员处理")
            self.stdout.write("已保留现有的本地应急管理员")

    def handle(self, *args, **options):
        if_missing = options["if_missing"]
        if if_missing:
            try:
                person = Person.objects.get(username__iexact="admin")
            except Person.DoesNotExist:
                pass
            except Person.MultipleObjectsReturned as exc:
                raise CommandError("有多名人员与 admin 同名，请先人工核实") from exc
            else:
                self.existing_admin(person, if_missing)
                return
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", GetPassWarning)
                password = getpass(f"本地应急 admin 密码（至少 {MIN_PASSWORD_LENGTH} 位）：")
                if password != getpass("再次输入："):
                    raise CommandError("两次输入不一致")
        except (EOFError, GetPassWarning) as exc:
            raise CommandError("请在交互终端中输入应急 admin 密码") from exc
        try:
            MinimumLengthValidator(MIN_PASSWORD_LENGTH).validate(password)
            CommonPasswordValidator().validate(password)
        except ValidationError as exc:
            raise CommandError("；".join(exc.messages)) from exc
        with transaction.atomic():
            person, created = Person.objects.select_for_update().get_or_create(
                username__iexact="admin", defaults={"username": "admin", "role": "admin"}
            )
            if created:
                group, _ = Group.objects.get_or_create(name=EMERGENCY_GROUP)
                person.groups.add(group)
            else:
                self.existing_admin(person, if_missing)
                if if_missing:
                    return
            person.set_password(password)
            person.is_active = True
            person.save(update_fields=["password", "is_active"])
            audit("local-console", "emergency_setup" if created else "emergency_reset", person)
        self.stdout.write("本地应急管理员已设置")
