"""Тысяча пронумерованных проверок задания по ссылке на товар."""

import json
import unittest
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from html import escape
from itertools import product

from app.core.product_card import ProductCard, ProductFact, parse_price, parse_product_page
from app.core.product_http import ProductPage, product_url
from app.core.purchase_spec import PurchaseSpec, listing_source, prepare_purchase_spec

URL = "https://shop.example.com/products/item"
OBSERVED = datetime(2026, 12, 30, 11, 0, tzinfo=UTC)
PARAMETERS = (
    "Ширина", "Цвет", "Масса", "Высота", "Толщина", "Материал",
    "Длина", "Плотность", "Диаметр", "Комплектность",
)
Case = tuple[str, Callable[[], None]]


def page(body: str) -> ProductPage:
    return ProductPage(URL, body.encode("utf-8"), "utf-8")


def json_page(node: object) -> ProductPage:
    return page(f'<script type="application/ld+json">{json.dumps(node)}</script>')


def jsonld_cases() -> Iterator[Case]:
    offers = (
        ("одна цена", {"price": "13.05", "priceCurrency": "BYN"}, Decimal("13.05")),
        ("четыре знака", {"price": "13.0500", "priceCurrency": "BYN"}, Decimal("13.05")),
        ("без валюты", {"price": "13.05"}, None),
        ("диапазон", {"@type": "AggregateOffer", "lowPrice": "13.05", "priceCurrency": "BYN"}, None),
        ("разные цены", [{"price": 13, "priceCurrency": "BYN"}, {"price": 15, "priceCurrency": "BYN"}], None),
        ("без цены", None, None),
    )
    fields: tuple[tuple[str, dict[str, object], str], ...] = (
        ("текст", {"value": "анодированный сплав"}, "анодированный сплав"),
        ("число", {"value": 4.25, "unitText": "г"}, "4.25 г"),
        ("диапазон", {"minValue": 10, "maxValue": 20, "unitCode": "MMT"}, "10–20 мм"),
        ("вложенное значение", {"value": {"value": 16, "unitCode": "CMT"}}, "16 см"),
        ("логическое", {"value": False}, "Нет"),
    )
    for name, (field, entry, expected), (offer, prices, amount) in product(PARAMETERS, fields, offers):
        def verify(
            name: str = name, entry: dict[str, object] = entry, expected: str = expected,
            prices: object = prices, amount: Decimal | None = amount,
        ) -> None:
            card, = parse_product_page(json_page({"@graph": [{
                "@type": ["Thing", "https://schema.org/Product"], "name": "Проверка товара",
                "additionalProperty": [{"name": name, **entry}], "offers": prices,
            }]}), OBSERVED)
            assert card.facts == (ProductFact(name=name, value=expected, origin="schema"),), card.facts
            assert (card.price.amount if card.price else None) == amount, card.price
            assert card.observed_at == OBSERVED and card.url == URL

        yield f"JSON-LD | {name} | {field} | {offer}", verify


def html_cases() -> Iterator[Case]:
    structures = (
        ("таблица", "<table><tr><th>{name}</th><td>{value}</td></tr></table>"),
        ("список", "<dl><dt>{name}</dt><dd>{value}</dd></dl>"),
        ("ARIA", '<div role="row"><span>{name}</span><span>{value}</span></div>'),
        ("сетка", '<div class="table__body-row"><span>{name}</span><span>{value}</span></div>'),
    )
    headings = (
        "Характеристики", "Технические данные", "Тэхнічныя характарыстыкі",
        "Product specifications", "Technical data", "Technical details",
    )
    for name, (markup, template), heading in product(PARAMETERS, structures, headings):
        def verify(name: str = name, template: str = template, heading: str = heading) -> None:
            value = "5 ± 0,2 мм"
            body = template.format(name=escape(name), value=escape(value))
            card, = parse_product_page(page(
                f"<h1>Проверка карточки</h1><section><h2>{heading}</h2><div>{body}</div></section>"
                "<h2>Похожие товары</h2><table><tr><td>Шум</td><td>99</td></tr></table>",
            ), OBSERVED)
            assert card.facts == (ProductFact(name=name, value=value, origin="table"),), card.facts
            assert card.price is None

        yield f"HTML | {name} | {markup} | {heading}", verify


def draft_cases() -> Iterator[Case]:
    counts = (("1", True), ("2,50", True), ("0", False), ("", False))
    for name, mode, listed, (quantity, valid) in product(
        PARAMETERS, ("обычный параметр", "значение с моделью", "конфликт"), (False, True), counts,
    ):
        def verify(
            name: str = name, mode: str = mode, listed: bool = listed, quantity: str = quantity,
            valid: bool = valid,
        ) -> None:
            value = "Аккумулятор AM-42" if mode == "значение с моделью" else "10 мм"
            facts = [ProductFact(name=name, value=value, origin="schema")]
            if mode == "конфликт":
                facts.append(ProductFact(name=name, value="20 мм", origin="table"))
            card = ProductCard(
                title="Товар AM-42", observed_at=OBSERVED, url=URL, model="AM-42",
                category="Товары для офиса", facts=tuple(facts),
                price=parse_price("24.90", "BYN") if listed else None,
            )
            work = prepare_purchase_spec(card, PurchaseSpec(quantity=quantity, unit="шт."))
            assert work.subject == "Товары для офиса" and work.source == card
            assert len(work.requirements) == len(facts)
            ok = mode == "обычный параметр"
            assert bool(work.selected) == ok
            assert PurchaseSpec.model_validate_json(work.model_dump_json()) == work
            if valid and ok:
                assert work.require_export_data() == Decimal(quantity.replace(",", "."))
            else:
                with unittest.TestCase().assertRaises(ValueError):
                    work.require_export_data()

        yield f"Черновик | {name} | {mode} | цена={listed} | количество={quantity!r}", verify


def price_cases() -> Iterator[Case]:
    amounts = (
        ("0.05", "0.05"), ("17", "17"), ("12,6000", "12.60"), ("0", None),
        ("99.999", None), ("-20", None), ("NaN", None), ("19990.48", "19990.48"),
        ("92233720368547758.07", "92233720368547758.07"),
        ("92233720368547758.08", None),
    )
    for (raw, expected), currency, count in product(
        amounts, ("BYN", "USD", "EUR", ""), (Decimal(1), Decimal(5), Decimal("0.5"), Decimal(100)),
    ):
        def verify(
            raw: str = raw, expected: str | None = expected, currency: str = currency, count: Decimal = count,
        ) -> None:
            price = parse_price(raw, currency)
            if not currency or expected is None:
                assert price is None
                return
            assert price and price.amount == Decimal(expected) and price.currency == currency
            card = ProductCard(title="Товар", url=URL, observed_at=OBSERVED, price=price)
            source = listing_source(card, count, "шт.")
            assert source.kind == "listing" and not source.included and source.date_basis == "observed"
            assert source.quantity == count and source.amount == Decimal(expected)
            assert source.unit_price == (Decimal(expected) / count if currency == "BYN" else None)

        yield f"Цена каталога | {raw} | {currency!r} | объём {count}", verify


def url_cases() -> Iterator[Case]:
    authorities = (
        ("https://shop.example.com", "https://shop.example.com"),
        ("https://SHOP.Example.Com.:443", "https://shop.example.com"),
        ("http://catalog.example.by:80", "http://catalog.example.by"),
        ("https://пример.бел", "https://xn--e1afmkfd.xn--90ais"),
        ("https://user@catalog.example.by", None),
        ("https://shop.example.com:9443", None),
        ("file://catalog.example.by", None),
        ("https://127.0.0.1", None),
        ("https://[::1]", None),
        ("http://localhost", None),
    )
    paths = (
        ("", "/"), ("/item", "/item"), ("/item#top", "/item"),
        ("/item?color=blue", "/item?color=blue"), ("/товар", "/товар"),
        ("/item?q=%D0%90#top", "/item?q=%D0%90"),
    )
    for (host, canonical), (path, target) in product(authorities, paths):
        def verify(host: str = host, canonical: str | None = canonical, path: str = path, target: str = target) -> None:
            if canonical is None:
                with unittest.TestCase().assertRaises(ValueError):
                    product_url(host + path)
            else:
                assert product_url(host + path) == canonical + target

        yield f"Адрес | {host}{path}", verify


def load_tests(
    loader: unittest.TestLoader, tests: unittest.TestSuite, pattern: str | None,
) -> unittest.TestSuite:
    cases = [*jsonld_cases(), *html_cases(), *draft_cases(), *price_cases(), *url_cases()]
    assert len(cases) == 1000 and len({description for description, _ in cases}) == 1000
    for number, (description, check) in enumerate(cases, 1):
        check.__name__ = f"purchase_spec_{number:04}"
        tests.addTest(unittest.FunctionTestCase(check, description=f"{number:04} · {description}"))
    return tests
