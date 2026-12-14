"""Check application-managed references at ORM writes and schema reuse."""
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management.base import CommandError
from django.db.models.signals import m2m_changed, pre_save

from .apps import PREFIX


def foreign_keys(model):
    return [field for field in model._meta.local_fields if field.many_to_one or field.one_to_one]


def check_saved_references(sender, instance, using, update_fields, **kwargs):
    for field in foreign_keys(sender):
        if update_fields is not None and {field.name, field.attname}.isdisjoint(update_fields):
            continue
        value = getattr(instance, field.attname)
        if value is not None and not field.remote_field.model._base_manager.using(using).filter(
            **{field.target_field.name: value}
        ).exists():
            raise ValidationError(f"{field.name} 引用的记录不存在")


def check_added_links(sender, instance, action, model, pk_set, using, **kwargs):
    if action != "pre_add" or not pk_set:
        return
    if not type(instance)._base_manager.using(using).filter(pk=instance.pk).exists():
        raise ValidationError("关联的源记录不存在")
    if model._base_manager.using(using).filter(pk__in=pk_set).count() != len(pk_set):
        raise ValidationError("关联的目标记录不存在")


def register_checks():
    for model in apps.get_models():
        if not model._meta.db_table.startswith(PREFIX):
            continue
        if foreign_keys(model):
            pre_save.connect(check_saved_references, sender=model)
        for relation in model._meta.local_many_to_many:
            m2m_changed.connect(check_added_links, sender=relation.remote_field.through)


def check_existing_references(connection, cursor):
    quote = connection.ops.quote_name
    for model in apps.get_models(include_auto_created=True):
        if not model._meta.db_table.startswith(PREFIX):
            continue
        child = quote(model._meta.db_table)
        for field in foreign_keys(model):
            col = quote(field.column)
            parent = quote(field.remote_field.model._meta.db_table)
            key = quote(field.target_field.column)
            cursor.execute(f"SELECT 1 FROM {child} c WHERE c.{col} IS NOT NULL AND NOT EXISTS "
                           f"(SELECT 1 FROM {parent} p WHERE p.{key} = c.{col}) LIMIT 1")
            if cursor.fetchone():
                raise CommandError(f"{child}.{col} 存在引用缺失，请核对后重试。")
