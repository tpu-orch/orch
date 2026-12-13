import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError, InterfaceError, TimeoutError as DatabaseTimeout

from src.handler import ApiError, router
from src.infra.db.db import create_engine
from src.infra.db.tables import metadata
from src.infra.kafka import run_worker
from src.infra.repos.pg_repo import PostgresBookingRepository


@asynccontextmanager
async def lifespan(app: FastAPI):
    brokers = os.environ["KAFKA_BOOTSTRAP_SERVERS"]
    group = os.getenv("KAFKA_GROUP_ID", "travel-orchestrator")
    timeout = int(os.getenv("PROVIDER_RESPONSE_TIMEOUT", "60"))
    retry = int(os.getenv("PROVIDER_RETRY_INTERVAL", "10"))
    if not 0 < retry < timeout:
        raise ValueError("Require 0 < PROVIDER_RETRY_INTERVAL < PROVIDER_RESPONSE_TIMEOUT")
    engine = create_engine(os.environ["DATABASE_URL"])
    try:
        async with engine.begin() as connection:
            await connection.run_sync(metadata.create_all)
        app.state.repo = PostgresBookingRepository(engine)
        worker = asyncio.create_task(run_worker(app.state.repo, brokers, group,
                                               timedelta(seconds=timeout), timedelta(seconds=retry)))
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker
    finally:
        await engine.dispose()


app = FastAPI(title="Travel Orchestrator", lifespan=lifespan)
app.include_router(router)


@app.exception_handler(ApiError)
async def api_error(_: Request, exc: ApiError):
    return JSONResponse(status_code=exc.status, content=exc.error.model_dump())


@app.exception_handler(RequestValidationError)
async def validation_error(_: Request, exc: RequestValidationError):
    return JSONResponse(status_code=400, content={"code": "INVALID_REQUEST", "message": exc.errors()[0]["msg"]})


async def database_unavailable(_: Request, exc: Exception):
    logging.getLogger(__name__).error("Booking database unavailable", exc_info=exc)
    return JSONResponse(status_code=503, content={"code": "DEPENDENCY_UNAVAILABLE", "message": "Booking database unavailable"})


for error in (OperationalError, InterfaceError, DatabaseTimeout, OSError):
    app.add_exception_handler(error, database_unavailable)
