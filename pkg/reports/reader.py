def read_items(db):
    sql = 'SELECT id, label FROM items'
    return [row[1].strip() for row in db.execute(sql)]
