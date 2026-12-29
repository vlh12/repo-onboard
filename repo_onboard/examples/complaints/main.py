from fastapi import FastAPI

from routes import router

app = FastAPI(title="Complaint intake demo")
app.include_router(router, prefix="/api")
