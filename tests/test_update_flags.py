"""The drafted customer update's checks (investigate.update_flags): what it flags, and that the email check takes time
linear in the text, so a long draft cannot stall an investigation."""
import random
import re
import time

import investigate

# the pattern before it was anchored: the same matches, in time growing with the square of a long word's length
_OLD_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


def test_an_email_address_a_link_and_a_system_name_are_flagged():
    flags = investigate.update_flags("Write to ops.team+x@example.co.uk or see https://status.example.com; "
                                     "catalogue-db is slow", ["catalogue-db", "checkout"])
    assert flags == ["mentions catalogue-db, also an internal service name", "contains a link",
                     "contains an email address"]


def test_a_plain_update_is_not_flagged():
    assert investigate.update_flags("Checkout is slow for some customers; we are on it.", ["checkout"]) == []
    assert investigate.update_flags(None, ["checkout"]) == []


def test_the_email_check_finds_what_the_unanchored_pattern_found():
    random.seed(2026)
    alphabet = "ab.+-@_ 1é"
    for _ in range(50_000):
        text = "".join(random.choice(alphabet) for _ in range(random.randint(0, 20)))
        assert bool(investigate._EMAIL.search(text)) == bool(_OLD_EMAIL.search(text)), text


def test_a_long_word_with_no_address_is_checked_quickly():
    text = "a" * 100_000
    started = time.perf_counter()
    assert investigate.update_flags(text, ["checkout"]) == []
    assert time.perf_counter() - started < 1.0  # the unanchored pattern took about 30 s here
