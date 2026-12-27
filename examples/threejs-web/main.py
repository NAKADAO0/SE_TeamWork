import sqlite3

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse

app = FastAPI()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/api/palette")
def palette():
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE materials (name TEXT PRIMARY KEY, color TEXT NOT NULL)")
        db.executemany("INSERT INTO materials VALUES (?, ?)", [("knot", "#157985"), ("cube", "#dd563c")])
        return dict(db.execute("SELECT name, color FROM materials"))
    finally:
        db.close()


@app.get("/")
def index():
    return FileResponse("static/index.html")


app.mount("/static", StaticFiles(directory="static"))
