"""Helpers shared by all rule types."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from .model import Extraction, ExtractionError, Item, StaleDocument
from .rules import DEFAULT_CLOSURE_NOTICE, CommonRule
from .text import (
    dedupe,
    detect_tags,
    find_dates,
    find_week,
    is_allergen_token,
    is_noise,
    join_lines,
    parse_price,
    split_allergens,
    strip_letter_runs,
    strip_price,
)


@dataclass
class Context:
    fetch_date: dt.date
    label: str | None = None  # link text on the index page
    url: str | None = None
    last_seen: dt.date | None = None  # last import that still found the document online (default: fetch_date)


def clean_lines(texts: list[str], rule: CommonRule) -> list[str]:
    patterns = [re.compile(p) for p in rule.ignore_patterns()]
    out = []
    for t in texts:
        t = strip_letter_runs(re.sub(r"\s+", " ", t).strip())
        if not t or any(p.search(t) for p in patterns):
            continue
        if is_noise(t, rule.price):
            continue
        if rule.min_letters and sum(c.isalpha() for c in t) < rule.min_letters and not all(
            is_allergen_token(tok) for tok in t.split()
        ):
            continue
        out.append(t)
    return out


def build_item(
    lines: list[str],
    rule: CommonRule,
    category: str | None = None,
    description_lines: list[str] | None = None,
) -> Item | None:
    allergens: list[str] = []
    rest: list[str] = []
    price = None
    marked: list[str] = []  # a diet marker on a line of its own (small print next to a wrapped name)
    for marker in rule.tags:
        rx = re.compile(marker.match)
        if any(rx.fullmatch(line.strip()) for line in lines):
            lines = [line for line in lines if not rx.fullmatch(line.strip())]
            marked += [marker.tag] + (["vegetarian"] if marker.tag == "vegan" else [])
    for line in lines:
        if price is None and (p := parse_price(line, rule.price)) is not None:
            price = p
            line = strip_price(line, rule.price)
        text, found = split_allergens(line)
        allergens += found
        if text:
            rest.append(text)
    desc = None
    if description_lines:
        desc_rest = []
        for line in description_lines:
            if price is None and (p := parse_price(line, rule.price)) is not None:
                price = p
                line = strip_price(line, rule.price)
            text, found = split_allergens(line)
            allergens += found
            if text:
                desc_rest.append(text)
        desc = " ".join(join_lines(desc_rest)) or None
    parts = join_lines(rest)
    if not any(c.isalpha() for part in parts for c in part):
        return None  # e.g. a lone "." left in an otherwise empty cell
    name = "\n".join(parts)
    return Item(
        name=name,
        category=category,
        description=desc,
        price_cents=price,
        allergens=sorted(dedupe(allergens)),
        tags=dedupe(detect_tags(name, desc) + marked),
        special=bool(re.search(rule.special, name)),
    )


def weekly_items(text: str, rule: CommonRule) -> list[Item]:
    items = []
    for wp in rule.weekly:
        for m in re.finditer(wp.pattern, text, re.S):
            g = m.groupdict()
            name = re.sub(r"\s+", " ", g.get("name") or "").strip()
            if not name:
                continue
            name, allergens = split_allergens(name)
            if g.get("allergens"):
                allergens += re.findall(r"[A-Z]", g["allergens"])
            desc = re.sub(r"\s+", " ", g["description"]).strip() if g.get("description") else None
            price = parse_price("€ " + g["price"], None) if g.get("price") else None
            items.append(
                Item(
                    name=name,
                    category=g.get("category") or wp.category,
                    description=desc,
                    price_cents=price,
                    allergens=sorted(dedupe(allergens)),
                    tags=detect_tags(name, desc),
                    special=bool(re.search(rule.special, name)),
                )
            )
    return items


def resolve_week(doc_text: str, rule: CommonRule, ctx: Context,
                 ex: Extraction | None = None) -> tuple[dt.date, dt.date]:
    """Dates come from the PDF content; link label and file name are only fallbacks. With `undated: fetch_week`
    a document without any date is valid while it is online (`ex` is marked as undated)."""
    week = find_week(doc_text, ctx.fetch_date, rule.date_range)
    if not week and ctx.label:
        week = find_week(ctx.label, ctx.fetch_date)
    if not week and ctx.url:
        week = find_week(unquote(urlparse(ctx.url).path.rsplit("/", 1)[-1]), ctx.fetch_date)
    if not week and rule.undated == "fetch_week":
        if ex is not None:
            ex.undated = True
        return fetch_week(ctx)
    if not week:
        raise ExtractionError("no date range found in document, link label or file name")
    return week


def fetch_week(ctx: Context) -> tuple[dt.date, dt.date]:
    """From the day an undated document was first seen to the Friday of the week it was last seen; on a weekend
    it counts for the coming week (a new weekly card is usually put online on Saturday or Sunday)."""

    def workday(d: dt.date) -> dt.date:
        return d + dt.timedelta(days=7 - d.weekday()) if d.weekday() >= 5 else d

    start = workday(ctx.fetch_date)
    end = workday(max(ctx.last_seen or ctx.fetch_date, ctx.fetch_date))
    return start, end + dt.timedelta(days=4 - end.weekday())


MAX_CLOSURE_DAYS = 62


def closure_notice(text: str, rule: CommonRule, ctx: Context) -> Extraction | None:
    """A notice in place of the menu ('Weihnachtspause 21.12. – 3.1.'): the weekdays of the first date range in the
    text are closed, the reason is the matched keyword. None if the text has no reason or no range, or if it has a
    price (a menu the rule failed on, e.g. one that is only closed on the holiday)."""
    if not rule.closure_notice or parse_price(text, rule.price) is not None:
        return None
    pattern = DEFAULT_CLOSURE_NOTICE if rule.closure_notice is True else rule.closure_notice
    reason = re.search(pattern, text)
    if not reason:
        return None
    dates = find_dates(text, ctx.fetch_date)
    span = next(((a, b) for a, b in zip(dates, dates[1:]) if 0 < (b - a).days <= MAX_CLOSURE_DAYS), None)
    if not span:
        return None
    label = re.sub(r"\s+", " ", reason.group(0)).strip()
    label = label[:1].upper() + label[1:]
    ex = Extraction(valid_from=span[0], valid_to=span[1])
    for n in range((span[1] - span[0]).days + 1):
        date = span[0] + dt.timedelta(days=n)
        if date.weekday() < 5:
            ex.day(date).closed = label
    if not ex.days:
        return None
    return validate(ex, rule, ctx)


def validate(ex: Extraction, rule: CommonRule, ctx: Context) -> Extraction:
    v = rule.validate_
    if not ex.valid_from:
        raise ExtractionError("no date range")
    if not ex.days and not ex.weekly_items:
        raise ExtractionError("no dishes found")
    distance = abs((ex.valid_from - ctx.fetch_date).days)
    if distance > v.max_days_from_fetch:
        raise StaleDocument(
            f"menu week starts {ex.valid_from.isoformat()}, {distance} days away from fetch date "
            f"(limit {v.max_days_from_fetch}) – stale or mislabeled document?"
        )
    good = [d for d in ex.days.values() if d.closed or len(d.items) >= v.min_items_per_day]
    if len(good) < v.min_days:
        raise ExtractionError(
            f"only {len(good)} day(s) with ≥{v.min_items_per_day} item(s) found, {v.min_days} required"
        )
    if v.min_weekly_items and not all(d.closed for d in ex.days.values()):
        weekly = len(ex.weekly_items) + len({i.name for d in ex.days.values() for i in d.items if i.weekly})
        if weekly < v.min_weekly_items:
            ex.warnings.append(f"{weekly} all-week dish(es) found, {v.min_weekly_items} expected – "
                               "layout of the weekly special changed?")
    return ex


def apply_category_prices(ex: Extraction, text: str, rule: CommonRule) -> None:
    if not rule.category_prices:
        return
    prices = {}
    for m in re.finditer(rule.category_prices, text):
        price = parse_price("€ " + m.group("price"))
        if price is not None:
            prices.setdefault(re.sub(r"\s+", " ", m.group("category")).strip().lower(), price)
    for item in [i for d in ex.days.values() for i in d.items] + ex.weekly_items:
        if item.price_cents is None and item.category and item.category.lower() in prices:
            item.price_cents = prices[item.category.lower()]
