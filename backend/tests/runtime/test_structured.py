import pytest
from pydantic import BaseModel

from app.agents import StructuredOutputError, parse_json_object


class Item(BaseModel):
    name: str
    count: int


@pytest.mark.parametrize(
    "text",
    [
        '{"name": "a", "count": 1}',
        '```json\n{"name": "a", "count": 1}\n```',
        'Here is the plan:\n{"name": "a", "count": 1}\nHope it helps.',
    ],
)
def test_extracts_json_object(text):
    assert parse_json_object(text, Item) == Item(name="a", count=1)


def test_plain_json_with_fences_inside_strings_is_parsed_as_is():
    text = '{"name": "use ```python\\nprint(1)\\n``` here", "count": 2}'
    assert parse_json_object(text, Item).name == "use ```python\nprint(1)\n``` here"


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no json here", "not valid JSON"),
        ("[1, 2]", "not an object"),
        ('[{"name": "a", "count": 1}]', "not an object"),
        ('```json\n["a"]\n```', "not an object"),
        ('{"name": "a"}', "does not match the schema"),
    ],
)
def test_rejects_invalid_answers(text, message):
    with pytest.raises(StructuredOutputError, match=message):
        parse_json_object(text, Item)


def test_fenced_json_with_fences_inside_strings():
    text = 'Plan:\n```json\n{"name": "see ```bash\\nls\\n```", "count": 3}\n```\nDone.'
    assert parse_json_object(text, Item).count == 3
    whole = '```json\n{"name": "see ```bash\\nls\\n```", "count": 4}\n```'
    assert parse_json_object(whole, Item).count == 4


def test_oversized_integer_is_a_structured_output_error():
    with pytest.raises(StructuredOutputError):
        parse_json_object('{"name": "a", "count": ' + "9" * 5000 + "}", Item)


def test_schema_errors_do_not_echo_values():
    with pytest.raises(StructuredOutputError) as info:
        parse_json_object('{"name": "SECRET-CONTENT", "count": "SECRET-COUNT"}', Item)
    assert "count" in str(info.value)
    assert "SECRET" not in str(info.value)
