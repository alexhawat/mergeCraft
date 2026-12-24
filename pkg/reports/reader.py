def read_items(db):
    sql = 'SELECT id, label FROM items WHERE active = 1'
    return [row[1] for row in db.execute(sql)]
