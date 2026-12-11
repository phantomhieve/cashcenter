from user.models import UserGroup

_MISSING = object()


def getUserGroup(user):
    """
    Get the user group for a given user (cached per-request on the user instance).

    Returns the UserGroup instance if the user is a primary_user or main_user,
    otherwise returns None.
    """
    cached = getattr(user, '_cached_user_group', _MISSING)
    if cached is not _MISSING:
        return cached

    group = None
    try:
        group = user.main_user
    except UserGroup.DoesNotExist:
        try:
            group = user.primary_user
        except UserGroup.DoesNotExist:
            group = None

    try:
        user._cached_user_group = group
    except AttributeError:
        pass
    return group


def getUsersFromGroup(user):
    """
    Get all users in the same group as the given user.
    
    Returns a list containing the primary_user and main_user if they exist,
    otherwise returns a list with just the user.
    """
    user_group = getUserGroup(user)
    if user_group:
        return [
            user_group.primary_user,
            user_group.main_user
        ]
    return [user]
