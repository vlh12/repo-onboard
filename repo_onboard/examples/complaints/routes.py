from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from service import list_complaints, record_complaint, source_channel

router = APIRouter(prefix="/complaints")


class Complaint(BaseModel):
    message: str = Field(min_length=1, max_length=500)


@router.post("", status_code=201)
def create_complaint(complaint: Complaint, source: Annotated[str, Depends(source_channel)]):
    """Receive a complaint and return its assigned reference."""
    return record_complaint(complaint.message, source)


@router.get("")
def get_complaints():
    """Return complaints recorded during this process."""
    return list_complaints()
