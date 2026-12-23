"""Exceptions with a class the rest of the system can act on, plus the advice shown to people."""

from __future__ import annotations

from omniscrape.enums import TRANSIENT_ERRORS, ErrorClass


class OmniError(Exception):
    """Base for every expected failure."""

    def __init__(
        self,
        message: str,
        error_class: ErrorClass = ErrorClass.INTERNAL,
        *,
        status_code: int | None = None,
        retry_after: float | None = None,
        url: str | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.error_class = error_class
        self.status_code = status_code
        self.retry_after = retry_after
        self.url = url

    @property
    def transient(self) -> bool:
        return self.error_class in TRANSIENT_ERRORS


class FetchError(OmniError):
    """A request that did not produce a usable response."""


class SsrfError(FetchError):
    """The destination is private, local, reserved or otherwise not allowed."""

    def __init__(self, message: str, *, url: str | None = None):
        super().__init__(message, ErrorClass.SSRF_BLOCKED, url=url)


class ExtractionError(OmniError):
    """Content was fetched but could not be read."""


class LLMError(OmniError):
    """The configured model failed or returned something unusable."""

    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message, ErrorClass.LLM_ERROR, status_code=status_code)


# Reason and permitted alternative for every failure class. None of these suggests a bypass.
ADVICE: dict[ErrorClass, str] = {
    ErrorClass.TIMEOUT: "The server took too long. Raise the page timeout or lower the concurrency, then rerun.",
    ErrorClass.CONNECTION: "The connection dropped. Check that the site is up, then rerun.",
    ErrorClass.DNS: "The domain name did not resolve. Check the spelling of the address.",
    ErrorClass.TLS: "The site's certificate could not be verified. Contact the site owner, or use the correct hostname.",
    ErrorClass.RATE_LIMITED: "The site asked for fewer requests. Raise the crawl delay and lower the concurrency.",
    ErrorClass.SERVER_ERROR: "The site returned a server error. Try again later.",
    ErrorClass.NOT_FOUND: "The page no longer exists. Start from a page that links to current content or from the sitemap.",
    ErrorClass.CLIENT_ERROR: "The site did not accept this request. Check the address, and look for a documented API.",
    ErrorClass.REFUSED: "The site turns automated visitors away, which is never worked around. Use its official API or a data export, or ask for access.",
    ErrorClass.ROBOTS_DISALLOWED: "robots.txt disallows this path. Use an allowed section, the sitemap, or a documented API, or ask the site owner.",
    ErrorClass.SSRF_BLOCKED: "The address points at a private or reserved network, which is never fetched. Use a public address.",
    ErrorClass.OUT_OF_SCOPE: "The page is outside the allowed domains. Add the domain to the crawl if you may collect it.",
    ErrorClass.AUTH_REQUIRED: "The page needs a sign-in. If you have authorized access, add an API credential for this domain, or use a public page.",
    ErrorClass.CAPTCHA: "A check like this, a CAPTCHA for example, is never bypassed. Use the site's official API or a data export, or ask for access.",
    ErrorClass.PAYWALL: "The content is behind a paywall, which is never bypassed. Use the publisher's licensed feed or API.",
    ErrorClass.TOO_LARGE: "The file is over the download limit. An administrator can raise OMNI_MAX_DOCUMENT_BYTES.",
    ErrorClass.TOO_MANY_REDIRECTS: "The page redirects in a loop. Start from the final address instead.",
    ErrorClass.UNSUPPORTED_CONTENT: "This file type has no extractor yet. Look for an HTML, PDF, CSV or JSON version.",
    ErrorClass.NEEDS_JAVASCRIPT: "The page builds its content with JavaScript. Add the Browser bot or set rendering to automatic.",
    ErrorClass.PARSE_ERROR: "The content is damaged or not in the format it claims. Try another version of the page or file.",
    ErrorClass.NO_DATA: "Nothing matched the requested fields. Add CSS selectors to the fields, loosen required fields, or connect a model.",
    ErrorClass.LLM_ERROR: "The language model call failed. Extraction carried on with built-in rules. Check the model settings.",
    ErrorClass.BROWSER_ERROR: "The browser could not open the page. If the page also works without JavaScript, turn rendering off.",
    ErrorClass.INTERNAL: "Something went wrong inside the bot. The log has the details.",
}


def advice_for(error_class: ErrorClass | str) -> str:
    try:
        return ADVICE[ErrorClass(error_class)]
    except ValueError:
        return ADVICE[ErrorClass.INTERNAL]
