# shortener_app/main.py

import logging

import redis
import validators
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.datastructures import URL
from apscheduler.schedulers.background import BackgroundScheduler

from . import crud, models, schemas
from .cache import get_redis,redis_client
from .config import get_settings
from .database import SessionLocal, engine

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

app = FastAPI()
scheduler = BackgroundScheduler()
models.Base.metadata.create_all(bind=engine)

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

def raise_bad_request(message):
    raise HTTPException(status_code=400, detail=message)

def raise_not_found(request):
    message = f"URL '{request.url}' doesn't exist"
    raise HTTPException(status_code=404, detail=message)

def get_admin_info(db_url: models.URL) -> schemas.URLInfo:
    base_url = URL(get_settings().base_url)
    admin_endpoint = app.url_path_for(
        "administration info", secret_key=db_url.secret_key
    )
    db_url.url = str(base_url.replace(path=db_url.key))
    db_url.admin_url = str(base_url.replace(path=admin_endpoint))
    return db_url

def flush_clicks_to_db():
    db = SessionLocal()
    flushed = 0
    for key in redis_client.scan_iter("clicks:*"):
        url_key = key.split(":", 1)[1]
        count = int(redis_client.get(key))
        db.query(models.URL).filter(models.URL.key == url_key).update(
            {models.URL.clicks: models.URL.clicks + count}
        )
        redis_client.delete(key)
        flushed += 1
    db.commit()
    db.close()
    logger.info(f"Flushed {flushed} click counter(s) from Redis to the database")

@app.on_event("startup")
def start_scheduler():
    scheduler.add_job(flush_clicks_to_db, "interval", minutes=1)
    scheduler.start()

@app.get("/")
def read_root():
    return "Welcome to the URL shortener API :)"

@app.get("/health/live")
def liveness():
    return {"status": "ok"}

@app.get("/health/ready")
def readiness(db: Session = Depends(get_db), cache: redis.Redis = Depends(get_redis)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        raise HTTPException(status_code=503, detail={"status": "error", "postgres": "unavailable"})
    try:
        cache.ping()
    except Exception:
        raise HTTPException(status_code=503, detail={"status": "error", "redis": "unavailable"})
    return {"status": "ok", "postgres": "ok", "redis": "ok"}

@app.post("/url", response_model=schemas.URLInfo)
def create_url(url: schemas.URLBase, db: Session = Depends(get_db)):
    if not validators.url(url.target_url):
        raise_bad_request(message="Your provided URL is not valid")
    db_url = crud.create_db_url(db=db, url=url)
    return get_admin_info(db_url)

@app.get("/{url_key}")
def forward_to_target_url(
        url_key: str,
        request: Request,
        db: Session = Depends(get_db),
        cache: redis.Redis = Depends(get_redis)
    ):
    if db_url := crud.get_db_url_by_key(db=db, cache=cache, url_key=url_key):
        print(f"HIT: {url_key}, db_url={db_url}")
        cache.incr(f"clicks:{url_key}")
        cache_val = cache.get(f"clicks:{url_key}")
        logging.info(f"cache for {url_key} : {cache_val}")
        return RedirectResponse(db_url)
    else:
        raise_not_found(request)

@app.get(
    "/admin/{secret_key}",
    name="administration info",
    response_model=schemas.URLInfo,
)
def get_url_info(
    secret_key: str, request: Request, db: Session = Depends(get_db)
):
    if db_url := crud.get_db_url_by_secret_key(db, secret_key=secret_key):
        return get_admin_info(db_url)
    else:
        raise_not_found(request)

@app.delete("/admin/{secret_key}")
def delete_url(
    secret_key: str, request: Request, db: Session = Depends(get_db)
):
    if db_url := crud.deactivate_db_url_by_secret_key(db, secret_key=secret_key):
        message = f"Successfully deleted shortened URL for '{db_url.target_url}'"
        return {"detail": message}
    else:
        raise_not_found(request)