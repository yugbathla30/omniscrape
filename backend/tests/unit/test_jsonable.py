import json

from omniscrape.extraction.validate import fingerprint
from omniscrape.jsonable import dumps, plain

SUPPLY = 420_690_000_000_000_000_000_123


def test_every_digit_of_a_large_number_survives():
    assert json.loads(dumps({"b": SUPPLY, "a": 1}, sort_keys=True)) == {"a": 1, "b": SUPPLY}
    assert plain({"supply": SUPPLY, "name": "Pepe\x00"}) == {"supply": SUPPLY, "name": "Pepe"}
    assert plain({"id": 9_223_372_036_854_775_808}) == {"id": 9_223_372_036_854_775_808}


def test_records_with_large_numbers_have_a_fingerprint():
    seen = {fingerprint("coin", {"supply": value}) for value in (SUPPLY, SUPPLY + 1, 4.2069e23, 1.0)}
    assert len(seen) == 4
    assert fingerprint("coin", {"supply": 4.2069e23}) == fingerprint("coin", {"supply": 4.2069e23})
