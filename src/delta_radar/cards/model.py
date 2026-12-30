"""A paper's card, as a view reads it. Its text is untrusted: the paper's or a model's."""

from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, model_validator

_MODEL = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class Claim(BaseModel):
    """Exists only for a claim that passed every check."""

    model_config = _MODEL

    text: str
    sid: str
    section: str
    sentence: str
    anchor: str | None
    checked_by: Literal["key", "agent"]


class Card(BaseModel):
    model_config = _MODEL

    paper_id: str
    paper_version: int
    state: Literal["ready", "few_claims"]
    one_liner: str
    plain: str
    what_to_try: tuple[str, ...]
    read_first: tuple[str, ...]
    claims: tuple[Claim, ...]
    written: int
    """How many claims the model wrote."""
    model: str | None
    made_at: AwareDatetime

    @model_validator(mode="after")
    def _shape(self) -> Self:
        if self.state == "ready" and len(self.claims) < 2:
            raise ValueError("A ready card needs 2 claims or more.")
        shown = (self.claims, self.one_liner, self.plain, self.what_to_try, self.read_first)
        if self.state == "few_claims" and any(shown):
            raise ValueError("A card with too few claims has no claims and no text.")
        return self
