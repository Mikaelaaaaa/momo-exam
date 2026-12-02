AUDIENCE = "meeting-agent"


class AuthError(Exception):
    pass


def verify_token(token, secret):
    """Return the claims of an HS256 JWT whose aud is AUDIENCE and that carries exp and sub; raise AuthError otherwise."""
    raise NotImplementedError


def issue_token(user, secret, now, ttl_seconds=3600):
    """Sign a JWT for `user` ({sub, dept, roles}) with sub, dept, roles, aud, iat, exp. Used by tests and DEV_LOGIN."""
    raise NotImplementedError
