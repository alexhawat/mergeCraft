def upgrade(schema):
    schema.rename_column('items', 'label', 'name')
    return schema
