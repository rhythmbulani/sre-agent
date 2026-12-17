"""payments: fake payment processing. No dependencies of its own."""

import uuid

from pydantic import BaseModel, Field

from common.app import create_app

app = create_app(
    "payments",
    fault_error_message="payment processor error: upstream card network timeout",
)


class ChargeRequest(BaseModel):
    order_ref: str
    amount: float = Field(gt=0)


@app.post("/charge")
def charge(req: ChargeRequest) -> dict:
    return {"payment_id": str(uuid.uuid4()), "order_ref": req.order_ref, "status": "captured"}
