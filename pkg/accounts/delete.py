def delete_account(user, account_id):
    if not user.is_admin:
        raise PermissionError('admin required')
    return store.remove(account_id)
