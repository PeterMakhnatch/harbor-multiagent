from pydantic import BaseModel


class VerifierResult(BaseModel):
    rewards: dict[str, float | int] | None = None

    model_config = {"allow_inf_nan": False}
