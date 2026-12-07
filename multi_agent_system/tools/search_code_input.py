from pydantic import BaseModel, Field


class SearchCodeInput(BaseModel):
    query: str = Field(
        ...,
        description="Symbol, tên hàm, tên class, hoặc biến DUY NHẤT. Input chỉ nhận 1 từ khóa duy nhất ",
    )
