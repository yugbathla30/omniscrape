"""`omniscrape check-sources`: does every preset of the catalog still work today?"""

from __future__ import annotations

import asyncio
import time

import typer
from pydantic import ValidationError

from omniscrape.config import get_settings
from omniscrape.contracts import JobConfig
from omniscrape.enums import ErrorClass
from omniscrape.errors import OmniError, advice_for
from omniscrape.net.fetcher import SafeFetcher
from omniscrape.sources.catalog import SOURCES
from omniscrape.sources.live import read_live
from omniscrape.sources.models import Preset, Source

SECONDS = 40.0
AT_ONCE = 6
_BEFORE = (
    "title",
    "name",
    "Symbol",
    "symbol",
    "display_name",
    "record_date",
    "open_time",
    "entityName",
    "form",
)


async def check_all(only: list[str], identity: str) -> tuple[int, int]:
    """Prints a line for every preset. Returns how many worked and how many failed."""
    if unknown := set(only) - set(SOURCES):
        raise typer.BadParameter(f"Not in the catalog: {', '.join(sorted(unknown))}")
    try:
        JobConfig(start_urls=["https://example.com"], identity=identity)
    except ValidationError as exc:
        raise typer.BadParameter(exc.errors()[0]["msg"].removeprefix("Value error, ")) from None
    work = [(s, p) for s in SOURCES.values() for p in s.presets if not only or s.id in only]
    slots = asyncio.Semaphore(AT_ONCE)
    started = time.monotonic()
    good = bad = 0
    for done in asyncio.as_completed([_one(source, preset, identity, slots) for source, preset in work]):
        worked, line = await done
        good, bad = good + (worked is True), bad + (worked is False)
        color = {True: typer.colors.GREEN, False: typer.colors.RED, None: typer.colors.YELLOW}[worked]
        typer.secho(line, fg=color)
    typer.echo(
        f"\n{good} work, {bad} don't, {len(work) - good - bad} skipped. {time.monotonic() - started:.0f} s"
    )
    return good, bad


async def _one(
    source: Source, preset: Preset, identity: str, slots: asyncio.Semaphore
) -> tuple[bool | None, str]:
    name = f"{source.name}, {preset.label}"[:54].ljust(55)
    needs = {need.kind for need in preset.needs}
    if "credential" in needs:
        return None, f"skip  {name} needs your own API key. Save it in the dashboard and check there"
    if "identity" in needs and not identity:
        return None, f"skip  {name} add --identity 'Your Company you@company.com'"
    settings = get_settings().for_identity(identity)
    url = preset.config["start_urls"][0]
    async with slots:
        try:
            async with asyncio.timeout(SECONDS), SafeFetcher(settings) as fetcher:
                read = await read_live(url, fetcher, preset)
        except TimeoutError:
            return False, f"FAIL  {name} no answer within {SECONDS:.0f} seconds"
        except OmniError as exc:
            advice = "" if exc.error_class == ErrorClass.NO_DATA else f". {advice_for(exc.error_class)}"
            return False, f"FAIL  {name} {exc.message.rstrip('.')}{advice}"
    first = next((str(read.sample[key]) for key in _BEFORE if read.sample.get(key)), "")
    first = first or next((str(value) for value in read.sample.values()), "")
    count = f"{read.records:,}{'+' if read.more else ''} records"
    return True, f"ok    {name} {count:<16} {read.elapsed_ms:>5} ms  {first[:60]}"
