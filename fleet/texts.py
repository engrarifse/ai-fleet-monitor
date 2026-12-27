"""Turns findings into sentences."""
from pathlib import Path

import yaml

from .store import moment

TEXTS = yaml.safe_load((Path(__file__).parent / "texts.yaml").read_text(encoding="utf-8"))


def day(text, language):
    return moment(text).astimezone().strftime("%d.%m.%Y %H:%M" if language == "de" else "%d %b %Y %H:%M") if text else "?"


def number(value, language):
    text = f"{value:.2f}" if abs(value) < 100 else f"{value:.0f}"
    return text.replace(".", ",") if language == "de" else text


def sentence(key, facts, language, currency="EUR"):
    shown = {"currency": currency}
    for name, value in facts.items():
        if name == "since":
            shown[name] = day(value, language)
        elif isinstance(value, float):
            shown[name] = number(value, language)
            shown[f"{name}_percent"] = f"{value:.0%}".replace("%", " %")
        else:
            shown[name] = value
    return TEXTS[language][key].format(**shown)


def length(start, end, language):
    words, minutes = TEXTS[language]["words"], int((moment(end) - moment(start)).total_seconds() // 60)
    if minutes >= 2880:
        return f"{minutes // 1440} {words['days']}"
    return f"{minutes // 60} {words['hours']}" if minutes >= 120 else f"{minutes} {words['minutes']}"
