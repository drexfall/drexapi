from pydantic import BaseModel


class SubmissionWrite(BaseModel):
    data: dict
