"""Формат результатов и ссылок на первоисточники."""

from decimal import Decimal

from pydantic import BaseModel, Field


class Block(BaseModel):
    location: str
    text: str
    ocr: bool = False


class Source(BaseModel):
    name: str
    parent: str
    blocks: list[Block] = Field(default_factory=list)
    issues: list[str] = Field(default_factory=list)


class Position(BaseModel):
    lot: str
    name: str
    quantity: Decimal | None = None
    unit: str = ""
    okrb: str = ""
    source: str
    location: str
    component: bool = False


class Evidence(BaseModel):
    kind: str
    source: str
    location: str
    quote: str
    trigger: str
    lots: tuple[str, ...] = ()
    value: str = ""
    days: int | None = None
    scope: str = "Закупка"
    negated: bool = False
    ocr: bool = False


class Factor(BaseModel):
    name: str
    points: int
    reason: str


class Coverage(BaseModel):
    name: str
    parent: str
    chars: int
    ocr_pages: int
    issues: list[str]


class Report(BaseModel):
    title: str
    number: str = ""
    url: str = ""
    budget_byn: Decimal | None = None
    deadline: str = ""
    summary: str = ""
    score: int = Field(default=50, ge=1, le=100)
    recommendation: str = ""
    factors: list[Factor] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    findings: list[Evidence] = Field(default_factory=list)
    positions: list[Position] = Field(default_factory=list)
    coverage: list[Coverage] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    ai_note: str = ""
    signature: str = ""
