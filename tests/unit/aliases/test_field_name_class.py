import re

from mailferret.aliases.rules import _FIELD_NAME

# The class as first written, with ranges spanning punctuation; kept as the reference.
_REFERENCE = re.compile(r"[!#$&'+-9;-\[^-z|-~]{1,64}")
_NOT_FTEXT_OR_ATOM_SPECIAL = set(':(){%*"\\]')


def test_field_name_class_matches_the_reference_for_every_code_point() -> None:
    for cp in range(0x110000):
        ch = chr(cp)
        assert (_FIELD_NAME.fullmatch(ch) is None) == (_REFERENCE.fullmatch(ch) is None), hex(cp)


def test_field_name_class_is_printable_ascii_minus_colon_and_atom_specials() -> None:
    allowed = {chr(c) for c in range(33, 127)} - _NOT_FTEXT_OR_ATOM_SPECIAL
    accepted = {chr(c) for c in range(0x110000) if _FIELD_NAME.fullmatch(chr(c))}
    assert accepted == allowed
