"""Единая нормализация запросов к закупкам."""


def norm(value: str) -> str:
    return " ".join(value.casefold().replace("ё", "е").split())
