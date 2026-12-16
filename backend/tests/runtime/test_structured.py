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


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("no json here", "not valid JSON"),
        ("[1, 2]", "not an object"),
        ('```json\n["a"]\n```', "not an object"),
        ('{"name": "a"}', "does not match the schema"),
    ],
)
def test_rejects_invalid_answers(text, message):
    with pytest.raises(StructuredOutputError, match=message):
        parse_json_object(text, Item)
