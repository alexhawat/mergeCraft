def retries_for(settings):
    return settings.get('retry_count', 0) + 1
