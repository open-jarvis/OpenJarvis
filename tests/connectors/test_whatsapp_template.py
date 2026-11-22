from openjarvis.connectors.whatsapp_template import (
    TemplateDecode,
    decode_template_metadata,
)


def _varint(value: int) -> bytes:
    """Protobuf varint. Field 24's key is 194, which does not fit in one byte."""
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _pb_string(field: int, text: str) -> bytes:
    data = text.encode("utf-8")
    return _varint((field << 3) | 2) + _varint(len(data)) + data


def _pb_msg(field: int, inner: bytes) -> bytes:
    return _varint((field << 3) | 2) + _varint(len(inner)) + inner


def test_decode_body_and_category():
    # 24 -> 24.1 -> body field 6 + category at 24.7
    inner_1 = _pb_string(6, "Your order ships tomorrow")
    wrapper_24 = _pb_msg(1, inner_1) + _pb_string(7, "UTILITY")
    blob = _pb_msg(24, wrapper_24)
    result = decode_template_metadata(blob)
    assert result.body == "Your order ships tomorrow"
    assert result.category == "UTILITY"


def test_force_nested_even_when_utf8():
    # Regression from spike: path 24 must recurse even if bytes decode as text
    inner_1 = _pb_string(6, "Body text here ok")
    wrapper_24 = _pb_msg(1, inner_1) + _pb_string(7, "MARKETING")
    blob = _pb_msg(24, wrapper_24)
    result = decode_template_metadata(blob)
    assert result.category == "MARKETING"
    assert "Body" in result.body


def test_force_nested_when_wrapper_bytes_are_readable_text():
    # "Body text here ok" is 17 bytes, so its length tag is a control byte and
    # the wrapper fails the spike's printable-ratio check. A body of 34 chars
    # makes every tag in path 24 printable ASCII, which is the misread the
    # force-nested set exists to prevent.
    body = "Body" + (" text" * 6)
    assert len(body) == 34
    inner_1 = _pb_string(6, body)
    wrapper_24 = _pb_msg(1, inner_1) + _pb_string(7, "MARKETING")
    blob = _pb_msg(24, wrapper_24)
    result = decode_template_metadata(blob)
    assert result.category == "MARKETING"
    assert result.body == body


def test_empty_blob_returns_empty():
    result = decode_template_metadata(b"")
    assert result.body == ""
    assert result.category == ""


def test_truncated_blob_returns_empty():
    # Field 24 (two-byte key), length-delimited, length runs past the buffer.
    result = decode_template_metadata(_varint((24 << 3) | 2) + bytes([5, 1, 2]))
    assert result == TemplateDecode(body="", category="", button_texts=[])


def test_button_labels_exclude_payload_and_url():
    quick = _pb_string(1, "Track") + _pb_string(2, '{"order":"1"}')
    url = _pb_string(1, "Details") + _pb_string(2, "https://example.com/o")
    inner_1 = (
        _pb_string(6, "Your order ships tomorrow")
        + _pb_msg(8, _pb_msg(1, quick))
        + _pb_msg(8, _pb_msg(2, url))
    )
    wrapper_24 = _pb_msg(1, inner_1) + _pb_string(7, "UTILITY")
    blob = _pb_msg(24, wrapper_24)
    result = decode_template_metadata(blob)
    assert result.button_texts == ["Track", "Details"]
    assert result.body == "Your order ships tomorrow"
    assert result.category == "UTILITY"
