def upgrade(schema):
    schema.rename_column('items', 'label', 'name', preserve_indexes=False)
    schema.rebuild_indexes('items')
    return schema
