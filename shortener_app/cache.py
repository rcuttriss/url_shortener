import redis

from .config import get_settings

redis_client = redis.Redis.from_url(
    get_settings().redis_url, decode_responses=True
)

def get_redis():
    return redis_client