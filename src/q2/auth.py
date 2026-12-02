import jwt

AUDIENCE = "meeting-agent"


class AuthError(Exception):
    pass


def verify_token(token, secret):
    """Return the claims of an HS256 JWT whose aud is AUDIENCE and that carries exp, sub, dept and roles; raise AuthError otherwise."""
    try:
        return jwt.decode(token, secret, algorithms=["HS256"], audience=AUDIENCE,
                          options={"require": ["exp", "aud", "sub", "dept", "roles"]})
    except jwt.InvalidTokenError as e:
        raise AuthError(f"invalid JWT: {e}") from e


def issue_token(user, secret, now, ttl_seconds=3600):
    """Sign a JWT for `user` ({sub, dept, roles}) with sub, dept, roles, aud, iat, exp. Used by tests and DEV_LOGIN."""
    claims = {"sub": user["sub"], "dept": user["dept"], "roles": user["roles"], "aud": AUDIENCE,
              "iat": now, "exp": now + ttl_seconds}
    return jwt.encode(claims, secret, algorithm="HS256")
