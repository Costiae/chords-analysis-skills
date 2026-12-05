"""Language selection for human-readable analysis artifacts."""

import argparse
import os


DEFAULT_LANGUAGE = "zh-CN"
LANGUAGE_ENV = "CHORDS_LANG"
LANGUAGES = ("en", "zh-CN")


def normalize_language(value):
    prefix = value.strip().lower().replace("_", "-").split("-", 1)[0]
    return {"en": "en", "zh": "zh-CN"}.get(prefix)


def language_for(value=None):
    return normalize_language(value or os.environ.get(LANGUAGE_ENV, "")) or DEFAULT_LANGUAGE


def add_language_argument(parser):
    def parse_language(value):
        language = normalize_language(value)
        if language is None:
            raise argparse.ArgumentTypeError(f"unsupported language {value!r}; choose en or zh-CN")
        return language

    parser.add_argument("--lang", "--language", dest="lang", type=parse_language,
                        choices=LANGUAGES, default=language_for(),
                        help="Report and page language (default: CHORDS_LANG or zh-CN)")


def translator(language=None):
    english = language_for(language) == "en"

    def translate(en, zh, **values):
        message = en if english else zh
        return message.format(**values) if values else message

    return translate
