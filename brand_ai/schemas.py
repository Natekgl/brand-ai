"""Structured outputs for the planner, writer and QA reviewer (validated with pydantic)."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlannerOutput(Strict):
    email_type: Literal["value", "pitch"]
    primary_kb_item_id: str | None = Field(description="Main content item to feature (required for value emails)")
    offer_id: str | None = Field(description="Offer to pitch (required for pitch emails, null for value emails)")
    testimonial_ids: list[str] = Field(description="0-1 testimonial ids from the candidates")
    angle: str = Field(description="One sentence: the hook / angle for this person")
    rationale: str = Field(description="Why this is the best next email for this person, citing their behaviour")
    cta_rationale: str = Field(description="Why the email's single call to action (the offer's CTA, or for a value "
                                           "email the resource or a reply) fits this person's stage, what they own "
                                           "and any question or objection they raised")


class Claim(Strict):
    text: str = Field(description="The exact sentence in the email that makes the claim")
    claim_type: str = Field(description="One of the provided claim types")


class WriterOutput(Strict):
    subject: str
    preheader: str
    body_text: str = Field(description="Plain-text email body including the sign-off. No disclaimers, no unsubscribe line.")
    claims: list[Claim]
    cta_url: str | None
    used_kb_item_ids: list[str]
    used_offer_id: str | None


class QAReview(Strict):
    passed: bool
    issues: list[str] = Field(description="Concrete problems: inaccuracies vs. source material, off-voice, pressure tactics, unflagged claims")
