from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

Access = Literal[
    "open",  # open data or a public API meant for programs
    "feed",  # the publisher offers a public feed of headlines and summaries
    "api_key",  # an official API that needs a key, free or paid
    "pages",  # public pages only; robots.txt and the site's terms decide what may be collected
    "licensed",  # the terms rule out automated collection; the owner sells or licenses the data
    "account",  # the useful data is behind a customer login, which is never automated
]
Category = Literal[
    "filings",
    "macro",
    "exchange",
    "crypto",
    "news",
    "markets",
    "funds",
    "ratings",
    "commodities",
    "private_companies",
    "brokerage",
    "banking",
]


class Link(BaseModel):
    label: str
    url: str


class Need(BaseModel):
    """Something the user has to provide before a preset works."""

    kind: Literal["identity", "credential"]
    text: str
    url: str | None = None  # where to get it
    domain: str | None = None  # credentials: prefilled when the user adds one
    scheme: str | None = None
    name: str | None = None  # header or URL parameter


class Preset(BaseModel):
    """Ready-made settings for the crawl form."""

    id: str
    label: str
    description: str
    config: dict[str, Any]  # contracts.JobConfig fields
    needs: list[Need] = Field(default_factory=list)


class Source(BaseModel):
    id: str
    name: str
    region: str
    category: Category
    access: Access
    homepage: str
    domains: list[str]
    summary: str = Field(description="What can be collected, and how")
    note: str = Field("", description="Limits people should know about before they start")
    presets: list[Preset] = Field(default_factory=list)
    links: list[Link] = Field(
        default_factory=list, description="Official documentation, data products and terms"
    )
