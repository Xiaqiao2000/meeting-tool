from copy import copy

from mysql.connector.django.base import DatabaseWrapper as ConnectorWrapper


class DatabaseFeatures(ConnectorWrapper.features_class):
    supports_foreign_keys = False


class DatabaseSchemaEditor(ConnectorWrapper.SchemaEditorClass):
    def _field_should_be_indexed(self, model, field):
        # InnoDB normally supplies an index when a physical FK is created.
        # Apply the driver's normal index rules for unconstrained FK fields.
        if field.is_relation and getattr(field, "db_constraint", False):
            field = copy(field)
            field.db_constraint = False
        return super()._field_should_be_indexed(model, field)


class DatabaseWrapper(ConnectorWrapper):
    features_class = DatabaseFeatures
    SchemaEditorClass = DatabaseSchemaEditor
