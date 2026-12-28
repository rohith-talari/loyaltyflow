"""Fixed-window rate limiter backed by Redis or in-memory TTL cache."""
from functools import wraps
import time
from flask import current_app, jsonify, request

try:
    from redis.exceptions import RedisError
except Exception:  # pragma: no cover
    class RedisError(Exception):
        pass


def client_ip() -> str:
    forwarded = request.headers.get("X-Forwarded-For", "")
    if forwarded and current_app.config.get("TRUST_PROXY_COUNT", 0) > 0:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def check_rate_limit(key: str, limit: int, window_seconds: int) -> tuple[bool, int, int]:
    now = int(time.time())
    bucket = now // window_seconds
    reset_at = (bucket + 1) * window_seconds
    redis_key = f"rl:{key}:{bucket}"
    redis_client = current_app.extensions["redis"]
    try:
        pipe = redis_client.pipeline()
        pipe.incr(redis_key)
        pipe.expire(redis_key, window_seconds + 2)
        count, _ = pipe.execute()
        remaining = max(0, limit - int(count))
        return int(count) <= limit, remaining, reset_at
    except RedisError:
        current_app.logger.warning("rate_limit_cache_unavailable", extra={"fields": {"key": key}})
        return False, 0, reset_at


def rate_limit(limit: int, window_seconds: int, prefix: str, key_fn=None, fail_open: bool = False):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_app.config.get("RATE_LIMIT_ENABLED", True):
                return fn(*args, **kwargs)
            identifier = key_fn() if key_fn else client_ip()
            key = f"{prefix}:{identifier}"
            now = int(time.time())
            bucket = now // window_seconds
            reset_at = (bucket + 1) * window_seconds
            redis_key = f"rl:{key}:{bucket}"
            redis_client = current_app.extensions["redis"]
            try:
                pipe = redis_client.pipeline()
                pipe.incr(redis_key)
                pipe.expire(redis_key, window_seconds + 2)
                count, _ = pipe.execute()
                allowed = int(count) <= limit
                remaining = max(0, limit - int(count))
            except RedisError:
                current_app.logger.warning("rate_limit_cache_unavailable", extra={"fields": {"prefix": prefix}})
                if fail_open:
                    return fn(*args, **kwargs)
                resp = jsonify({"error": "Rate limiting service temporarily unavailable"})
                resp.status_code = 503
                return resp

            if not allowed:
                retry_after = max(1, reset_at - now)
                resp = jsonify({"error": "Too many requests. Please try again later."})
                resp.status_code = 429
                resp.headers["Retry-After"] = str(retry_after)
                resp.headers["X-RateLimit-Limit"] = str(limit)
                resp.headers["X-RateLimit-Remaining"] = "0"
                resp.headers["X-RateLimit-Reset"] = str(reset_at)
                return resp

            result = fn(*args, **kwargs)
            response = current_app.make_response(result)
            response.headers["X-RateLimit-Limit"] = str(limit)
            response.headers["X-RateLimit-Remaining"] = str(remaining)
            response.headers["X-RateLimit-Reset"] = str(reset_at)
            return response

        return wrapper

    return decorator
