import hashlib, hmac, json, time
from urllib.parse import parse_qsl
from fastapi import HTTPException


def verify_init_data(init_data: str, token: str, max_age: int = 3 * 86400) -> dict:
    """Telegram Mini App initData imzosini tekshiradi va user'ni qaytaradi."""
    err = HTTPException(401, "Mini App'ni bot orqali oching")
    if not init_data or not token:
        raise err
    pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    got = pairs.pop("hash", None)
    if not got:
        raise err
    check = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    calc = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(calc, got):
        raise err
    try:
        if time.time() - int(pairs.get("auth_date", "0")) > max_age:
            raise err
        return json.loads(pairs["user"])
    except HTTPException:
        raise
    except Exception:
        raise err
