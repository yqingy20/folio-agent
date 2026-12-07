"""Domain-tool contracts. Customer identity comes from the controller."""

from typing import Literal, NotRequired, TypedDict


class OrderArgs(TypedDict):
    order_id: str


class RefundArgs(OrderArgs):
    cents: int


class PolicyArgs(TypedDict):
    topic: str


class OrderFacts(TypedDict):
    id: str
    status: str
    edition: str
    delivered: str | None
    version: int
    title: str
    author: str
    book: int
    paid: int
    opened: str | None
    arrived: str | None
    refunded: int


class PolicySection(TypedDict):
    id: str
    version: str
    body: str
    rules: dict


class WriteArgs(OrderArgs):
    cents: NotRequired[int]


WriteStatus = Literal["done", "stale", "refused"]
WriteResult = tuple[WriteStatus, str]
