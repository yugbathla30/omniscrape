"""Page shell and stylesheet shared by most sections of the demo site."""

from __future__ import annotations

import json
from datetime import date
from html import escape

from testsite.content import SITE_NAME, TAGLINE, TOWN

NAV = (
    ("/jobs", "Jobs"),
    ("/products", "Shop"),
    ("/blog", "Journal"),
    ("/spa", "Spaces to rent"),
    ("/infinite", "Noticeboard"),
    ("/tables", "Harbour data"),
    ("/docs/", "Documents"),
    ("/gallery", "Gallery"),
)


def e(value: object) -> str:
    return escape(str(value), quote=True)


def long_date(day: date) -> str:
    return f"{day.day} {day:%B %Y}"


def json_ld(data: dict | list) -> str:
    return f'<script type="application/ld+json">{json.dumps(data, ensure_ascii=False).replace("</", "<\\/")}</script>'


def shell(
    *,
    base: str,
    path: str,
    title: str,
    description: str,
    body: str,
    body_class: str = "",
    canonical: str | None = None,
    head: str = "",
    lang: str = "en",
    image: str = "/media/harbour-dawn.jpg",
    og_type: str = "website",
    languages: bool = False,
    note: str = "",
) -> str:
    """A complete page. `base` is the site's own origin without a trailing slash."""
    links = "\n".join(
        f'          <li class="nav-item"><a class="nav-link{" is-active" if path.startswith(href.rstrip("/")) else ""}" href="{href}">{label}</a></li>'
        for href, label in NAV
    )
    picker = (
        '<ul class="lang-picker" aria-label="Language"><li><a href="/" hreflang="en" lang="en">English</a></li>'
        '<li><a href="/?lang=de" hreflang="de" lang="de">Deutsch</a></li><li><a href="/?lang=fr" hreflang="fr" lang="fr">Français</a></li></ul>'
        if languages
        else '<label class="lang-picker"><span class="sr-only">Language</span><select name="lang"><option selected>English</option><option>Deutsch</option><option>Français</option></select></label>'
    )
    return f"""<!DOCTYPE html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{e(title)} | {SITE_NAME}</title>
  <meta name="description" content="{e(description)}">
  <link rel="canonical" href="{base}{canonical or path}">
  <meta property="og:site_name" content="{SITE_NAME}">
  <meta property="og:type" content="{og_type}">
  <meta property="og:title" content="{e(title)}">
  <meta property="og:description" content="{e(description)}">
  <meta property="og:url" content="{base}{canonical or path}">
  <meta property="og:image" content="{base}{image}">
  <meta name="twitter:card" content="summary_large_image">
  <link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Crect width='16' height='16' rx='3' fill='%23123c4e'/%3E%3Cpath d='M2 10q3-3 6 0t6 0' stroke='%23f0b85c' fill='none' stroke-width='2'/%3E%3C/svg%3E">
  <link rel="alternate" type="application/rss+xml" title="Journal" href="/feed.xml">
  <link rel="stylesheet" href="/static/site.css">
{head}
</head>
<body class="{e(body_class)}">
  <a class="sr-only" href="#main">Skip to content</a>
  <div id="cookie-banner" class="cookie-banner" role="region" aria-label="Cookies"><p>We use two cookies: one remembers your language, one counts visitors. <button type="button" onclick="this.closest('#cookie-banner').remove()">Fine by me</button></p></div>
  <header class="site-header">
    <div class="container flex items-center justify-between">
      <a class="brand" href="/"><img src="/media/logo.png" alt="{SITE_NAME} logo" width="36" height="36"> {SITE_NAME}</a>
      <nav aria-label="Main">
        <ul class="nav">
{links}
        </ul>
      </nav>
      {picker}
    </div>
  </header>
  <main id="main" class="container">
{note}{body}
  </main>
  <footer class="site-footer">
    <div class="container footer-grid">
      <section><h4>Visit</h4><address>{SITE_NAME}<br>7 Slipway Lane, {TOWN}<br><a href="tel:+441632960114">+44 1632 960 114</a><br><a href="mailto:office@tidewater-commons.example">office@tidewater-commons.example</a></address></section>
      <section><h4>Opening hours</h4><ul><li>Mon to Fri: 8 am to 6 pm</li><li>Saturday: 9 am to 1 pm</li><li>Sunday: closed</li></ul></section>
      <section><h4>Members</h4><ul><li><a href="/login-wall">Member sign-in</a></li><li><a rel="nofollow" href="/private/secret">Committee papers</a></li><li><a href="/openapi.json">For developers</a></li></ul></section>
    </div>
    <p class="container small">© 2026 {SITE_NAME}. {TAGLINE}. This is a fictional demo site: no company, person or place on it is real.</p>
  </footer>
</body>
</html>
"""


CSS = """
:root { --ink: #1c2b33; --deep: #123c4e; --sand: #f6f2ea; --line: #dcd5c6; --lamp: #b8671d; --muted: #5f6d73; }
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.6 Georgia, 'Times New Roman', serif; color: var(--ink); background: var(--sand); }
h1, h2, h3, h4, .nav, .badge, .btn, table, label, .meta { font-family: 'Avenir Next', 'Segoe UI', Verdana, sans-serif; }
h1 { font-size: 2.1rem; line-height: 1.15; letter-spacing: -0.02em; margin: 1.6rem 0 0.6rem; }
h2 { font-size: 1.3rem; margin: 0 0 0.4rem; } h3 { font-size: 1.05rem; margin: 0 0 0.3rem; } h4 { margin: 0 0 0.5rem; }
a { color: #0d5a78; } a:hover { color: var(--lamp); }
img { max-width: 100%; height: auto; }
.container { max-width: 1120px; margin: 0 auto; padding: 0 20px; }
.flex { display: flex; gap: 16px; flex-wrap: wrap; } .items-center { align-items: center; } .justify-between { justify-content: space-between; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.small, .muted { color: var(--muted); font-size: 0.88rem; }
.cookie-banner { background: #fff7e2; border-bottom: 1px solid var(--line); font-size: 0.88rem; padding: 6px 20px; } .cookie-banner p { margin: 0; }
.site-header { background: #fff; border-bottom: 3px solid var(--deep); padding: 12px 0; }
.brand { display: inline-flex; gap: 10px; align-items: center; font-weight: 700; color: var(--deep); text-decoration: none; }
.nav { display: flex; flex-wrap: wrap; gap: 4px 16px; list-style: none; margin: 0; padding: 0; font-size: 0.92rem; }
.nav-link { text-decoration: none; padding: 4px 0; } .nav-link.is-active { border-bottom: 2px solid var(--lamp); }
.lang-picker { font-size: 0.85rem; list-style: none; display: flex; gap: 8px; margin: 0; padding: 0; }
.site-footer { background: var(--deep); color: #dfe8ea; margin-top: 56px; padding: 32px 0 20px; } .site-footer a { color: #f0c78a; } .site-footer ul { padding-left: 18px; margin: 0; }
.footer-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 24px; } .site-footer .small { color: #a9bcc2; margin-top: 24px; }
.with-sidebar { display: grid; grid-template-columns: minmax(0, 1fr) 260px; gap: 36px; } @media (max-width: 800px) { .with-sidebar { grid-template-columns: minmax(0, 1fr); } }
.sidebar { font-size: 0.92rem; border-left: 1px solid var(--line); padding-left: 20px; } .sidebar ul { padding-left: 18px; }
.card, .product-tile, .section-tile { background: #fff; border: 1px solid var(--line); padding: 16px 18px; margin: 0 0 14px; }
.badge { font-size: 0.75rem; background: #e2ecee; padding: 2px 8px; border-radius: 3px; white-space: nowrap; } .badge--sale { background: #f7dfc4; }
.meta { list-style: none; padding: 0; margin: 6px 0; display: flex; flex-wrap: wrap; gap: 4px 18px; font-size: 0.9rem; color: var(--muted); }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 16px; } .price { font-weight: 700; } .price del { font-weight: 400; color: var(--muted); }
.btn { display: inline-block; background: var(--deep); color: #fff; padding: 10px 18px; text-decoration: none; border: 0; } .btn:hover { background: var(--lamp); color: #fff; }
.pagination { display: flex; gap: 12px; list-style: none; padding: 0; margin: 24px 0; }
table { border-collapse: collapse; background: #fff; margin: 0 0 28px; font-size: 0.92rem; } th, td { border: 1px solid var(--line); padding: 7px 12px; text-align: left; } thead th { background: #e2ecee; } caption { text-align: left; font-weight: 700; padding: 6px 0; }
.prose { max-width: 66ch; } .prose blockquote { border-left: 3px solid var(--lamp); margin: 20px 0; padding-left: 16px; font-style: italic; }
.comment { border-top: 1px solid var(--line); padding: 12px 0; } .comment.is-reply { margin-left: 32px; } .comment-list { list-style: none; padding: 0; }
figure { margin: 0 0 24px; } figcaption { font-size: 0.9rem; color: var(--muted); }
.facts dt { font-weight: 700; } .facts dd { margin: 0 0 8px; } .review { border-top: 1px solid var(--line); padding: 10px 0; }
.notice { background: #fff; border: 1px solid var(--line); padding: 20px; margin-bottom: 14px; min-height: 130px; } .narrow { max-width: 480px; }
input { padding: 8px; width: 100%; margin: 4px 0 12px; border: 1px solid var(--line); }
"""
