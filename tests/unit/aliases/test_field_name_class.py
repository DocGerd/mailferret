import pytest

from mailferret.aliases.rules import _FIELD_NAME, validate_header_names

# RFC 5322 ftext (printable ASCII except ':') minus the IMAP atom-specials ( ) { % * " \ ].
_NOT_FTEXT_OR_ATOM_SPECIAL = set(':(){%*"\\]')
_ALLOWED = {chr(c) for c in range(33, 127)} - _NOT_FTEXT_OR_ATOM_SPECIAL


def test_field_name_class_accepts_exactly_the_reference_set_for_every_code_point() -> None:
    assert len(_ALLOWED) == 85
    for cp in range(0x110000):
        ch = chr(cp)
        assert (_FIELD_NAME.fullmatch(ch) is not None) == (ch in _ALLOWED), hex(cp)


def test_field_name_length_bound_and_whole_string_match() -> None:
    assert _FIELD_NAME.fullmatch("a" * 64)
    assert _FIELD_NAME.fullmatch("a" * 65) is None
    assert _FIELD_NAME.fullmatch("") is None
    assert _FIELD_NAME.fullmatch("a\n") is None
    assert _FIELD_NAME.fullmatch("To\n") is None
    assert _FIELD_NAME.match("To\n") is not None
    with pytest.raises(ValueError):
        validate_header_names(["To\n"])
    assert _FIELD_NAME.fullmatch("".join(sorted(_ALLOWED))[:64])
