import os

import psycopg
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

app = FastAPI()


class Device(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class Reservation(Device):
    slot: str = Field(min_length=1, max_length=40)


def database():
    return psycopg.connect(os.environ["WF_DB_URL"], connect_timeout=3)


@app.get("/health")
def health():
    with database() as db:
        db.execute("SELECT 1 FROM booking LIMIT 1")
    return {"ready": True}


@app.get("/devices")
def devices():
    with database() as db:
        return [row[0] for row in db.execute("SELECT name FROM device ORDER BY name")]


@app.post("/devices", status_code=201)
def publish(device: Device):
    with database() as db:
        inserted = db.execute(
            "INSERT INTO device(name) VALUES (%s) ON CONFLICT DO NOTHING", (device.name,)
        )
        if not inserted.rowcount:
            raise HTTPException(409, "已发布")
    return device


@app.post("/bookings", status_code=201)
def reserve(item: Reservation):
    with database() as db:
        result = db.execute(
            "INSERT INTO booking(device, slot) SELECT name, %s FROM device "
            "WHERE name = %s ON CONFLICT DO NOTHING",
            (item.slot, item.name),
        )
        if not result.rowcount:
            raise HTTPException(409, "不可预约")
    return item
