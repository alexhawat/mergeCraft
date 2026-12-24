from pkg.accounts.delete import delete_account

def remove_account_route(user, account_id):
    return delete_account(user, account_id)

ACCOUNT_ROUTE = 'delete'
