"""Small deliberately broken query-string parser for the environment smoke test."""

from urllib.parse import parse_qs


def parse_query(query: str) -> dict:
    return {key: values[0] for key, values in parse_qs(query).items()}
