"""Language registry, resolution order, catalogs, escaping and locale formatting."""

from __future__ import annotations

import datetime as dt
import json
from zoneinfo import ZoneInfo

import pytest

from local_ai_infra import i18n
from local_ai_infra.i18n import catalog, extract
from local_ai_infra.i18n.languages import BY_CODE, LANGUAGES, match_tag

NON_SOURCE = [code for code in i18n.AVAILABLE_LANGUAGES if code != i18n.SOURCE_LANGUAGE]


# -- registry ------------------------------------------------------------------------------
def test_registry_interface() -> None:
    assert i18n.AVAILABLE_LANGUAGES == (
        "en", "fr", "es", "pt", "it", "nl", "de", "zh-Hant", "ru", "ja", "ko", "id",
    )  # fmt: skip
    assert i18n.DEFAULT_LANGUAGE == "en"
    assert i18n.LANGUAGE_NAMES["fr"] == "Français"
    assert i18n.LANGUAGE_NAMES["zh-Hant"] == "繁體中文"
    assert i18n.LANGUAGE_NAMES["ja"] == "日本語"
    assert set(i18n.LANGUAGE_NAMES) == set(i18n.AVAILABLE_LANGUAGES)


def test_registry_has_no_heavy_import() -> None:
    import subprocess  # noqa: PLC0415
    import sys  # noqa: PLC0415

    code = (
        "import sys, local_ai_infra.i18n; "
        "print(any(m.split('.')[0] in ('jinja2', 'fastapi', 'starlette') for m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "False"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("en", [1, 0, 1, 1]),  # n = 0, 1, 2, 5
        ("de", [1, 0, 1, 1]),
        ("es", [1, 0, 1, 1]),
        ("pt", [1, 0, 1, 1]),
        ("it", [1, 0, 1, 1]),
        ("nl", [1, 0, 1, 1]),
        ("id", [0, 0, 0, 0]),
        ("fr", [0, 0, 1, 1]),
        ("ja", [0, 0, 0, 0]),
        ("ko", [0, 0, 0, 0]),
        ("zh-Hant", [0, 0, 0, 0]),
    ],
)
def test_plural_rules(code: str, expected: list[int]) -> None:
    lang = BY_CODE[code]
    assert [lang.plural(n) for n in (0, 1, 2, 5)] == expected
    assert all(0 <= lang.plural(n) < lang.nplurals for n in range(250))


def test_russian_plural_rule() -> None:
    plural = BY_CODE["ru"].plural
    assert BY_CODE["ru"].nplurals == 3
    assert [plural(n) for n in (1, 21, 101)] == [0, 0, 0]
    assert [plural(n) for n in (2, 3, 4, 22, 104)] == [1, 1, 1, 1, 1]
    assert [plural(n) for n in (0, 5, 11, 12, 14, 25, 111, 112)] == [2] * 8


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("fr-FR,fr;q=0.9,en;q=0.8", "fr"),
        ("de-AT", "de"),
        ("pt-BR", "pt"),
        ("pt-PT", "pt"),
        ("zh-TW", "zh-Hant"),
        ("zh-HK", "zh-Hant"),
        ("zh-MO", "zh-Hant"),
        ("zh-Hant-TW", "zh-Hant"),
        ("zh-hant", "zh-Hant"),
        ("zh", None),
        ("zh-CN", None),
        ("zh-Hans", None),
        ("zh-CN,ja;q=0.5", "ja"),
        ("in", "id"),
        ("id-ID", "id"),
        ("ko-KR,ko;q=0.9", "ko"),
        ("ru;q=0.5,nl;q=0.8", "nl"),
        ("es;q=0,it", "it"),
        ("*", None),
        ("xx-YY", None),
        ("", None),
        ("en;q=abc,fr", "fr"),
    ],
)
def test_accept_language_mapping(header: str, expected: str | None) -> None:
    assert catalog.negotiate(header) == expected


def test_match_tag_exact_and_base() -> None:
    assert match_tag("JA-jp") == "ja"
    assert match_tag("sv") is None


@pytest.mark.parametrize(
    ("preference", "cookie", "accept", "expected"),
    [
        ("de", "fr", "ja", "de"),  # user preference first
        (None, "fr", "ja", "fr"),  # then the cookie
        (None, "xx", "ja", "ja"),  # invalid cookie ignored, then Accept-Language
        (None, None, "zh-CN", "ko"),  # nothing acceptable: the default setting
        (None, None, None, "ko"),
        ("bogus", None, None, "ko"),
    ],
)
def test_resolution_order(
    preference: str | None, cookie: str | None, accept: str | None, expected: str
) -> None:
    assert catalog.resolve_language(preference, cookie, accept, "ko") == expected


def test_settings_default_language_validated() -> None:
    from local_ai_infra.settings.chat import ChatSettings  # noqa: PLC0415
    from local_ai_infra.settings.web import WebSettings  # noqa: PLC0415

    assert WebSettings().default_language == "en"
    assert ChatSettings(default_language="ZH-hant").default_language == "zh-Hant"
    with pytest.raises(ValueError, match="unknown language"):
        WebSettings(default_language="xx")
    with pytest.raises(ValueError, match="language"):
        ChatSettings(default_language="")


# -- catalogs ------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def messages() -> dict[str, extract.Message]:
    return extract.extract()


def test_extraction_is_deterministic(messages: dict[str, extract.Message]) -> None:
    again = extract.extract()
    assert list(again) == list(messages) == sorted(messages)
    assert len(messages) > 100


@pytest.mark.parametrize("code", NON_SOURCE)
def test_catalog_complete_and_consistent(code: str, messages: dict[str, extract.Message]) -> None:
    """Every key used in templates, Python and scripts is translated; no unused key; same
    placeholders and markup; plural lists of the right length; a review-status header."""
    problems = extract.check(code, messages)
    assert problems == [], "\n".join(problems[:40]) + f"\n... {len(problems)} problem(s)"


@pytest.mark.parametrize("code", NON_SOURCE)
def test_catalog_files_are_canonical_json(code: str) -> None:
    files = catalog.catalog_files(code)
    assert files, f"no catalog for {code}"
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        meta = data["@meta"]
        assert meta["language"] == code
        assert "needs native review" in meta["review_status"]


def test_same_catalog_files_for_every_language() -> None:
    names = {code: [p.name for p in catalog.catalog_files(code)] for code in NON_SOURCE}
    assert len({tuple(v) for v in names.values()}) == 1, names


def test_templates_have_no_literal_text() -> None:
    problems = extract.lint()
    assert problems == [], "\n".join(problems[:60]) + f"\n... {len(problems)} problem(s)"


# -- gettext ------------------------------------------------------------------------------------
def test_gettext_and_plural_in_french() -> None:
    with i18n.use_language("fr"):
        assert i18n.gettext("Sign out") != "Sign out"
        assert i18n.get_language() == "fr"
    assert i18n.get_language() == "en"
    assert i18n.gettext("Sign out") == "Sign out"


def test_plural_selection_uses_the_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = {"%(num)d file": ["%(num)d fichier", "%(num)d fichiers"]}
    monkeypatch.setattr(catalog, "lookup", lambda msgid, record=True: fake.get(msgid))
    with i18n.use_language("fr"):
        assert i18n.ngettext("%(num)d file", "%(num)d files", 0) == "0 fichier"
        assert i18n.ngettext("%(num)d file", "%(num)d files", 2) == "2 fichiers"
    fake_ru = {"%(num)d file": ["%(num)d файл", "%(num)d файла", "%(num)d файлов"]}
    monkeypatch.setattr(catalog, "lookup", lambda msgid, record=True: fake_ru.get(msgid))
    with i18n.use_language("ru"):
        assert [i18n.ngettext("%(num)d file", "%(num)d files", n) for n in (1, 3, 5)] == [
            "1 файл", "3 файла", "5 файлов",
        ]  # fmt: skip
    with i18n.use_language("en"):
        assert i18n.ngettext("%(num)d file", "%(num)d files", 1) == "1 file"


def test_unknown_text_is_returned_unchanged() -> None:
    with i18n.use_language("fr"):
        assert i18n.translate_known("disk /dev/sda1 is full") == "disk /dev/sda1 is full"


def test_placeholders() -> None:
    assert catalog.placeholders("%(a)s and %(b)d, 50%%") == ["%", "a", "b"]


# -- Jinja: escaping is preserved ----------------------------------------------------------------
def _env() -> object:
    from jinja2 import Environment  # noqa: PLC0415

    from local_ai_infra.i18n import web  # noqa: PLC0415

    env = Environment(autoescape=True)
    web.install(env)
    return env


@pytest.mark.parametrize("code", ["en", "fr", "ja"])
def test_parameters_are_escaped_in_every_language(code: str) -> None:
    env = _env()
    template = env.from_string(  # type: ignore[attr-defined]
        '{{ _("Signed in as") }} {{ _("Error %(status)s", status=value) }}'
    )
    with i18n.use_language(code):
        html = template.render(value="<script>alert(1)</script>")
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_dynamic_value_passed_to_gettext_is_escaped() -> None:
    env = _env()
    template = env.from_string("{{ _(value) }}")  # type: ignore[attr-defined]
    with i18n.use_language("fr"):
        html = template.render(value='<img src=x onerror="alert(1)">')
    assert "<img" not in html


def test_time_tag_and_formats() -> None:
    from local_ai_infra.i18n import web  # noqa: PLC0415

    stamp = dt.datetime(2026, 12, 15, 9, 30, tzinfo=dt.UTC)
    with i18n.use_language("fr"), catalog.use_time(ZoneInfo("Europe/Paris")):
        assert i18n.format_datetime(stamp) == "15/12/2026 10:30:00 CET"
        assert i18n.format_decimal(12.5, 1) == "12,5"
        tag = str(web.time_tag(stamp.timestamp()))
        assert 'datetime="2026-12-15T09:30:00Z"' in tag
        assert "15/12/2026 10:30:00 CET" in tag
        assert "data-local" not in tag
    with i18n.use_language("de"), catalog.use_time(dt.UTC, "browser"):
        assert i18n.format_datetime("2026-12-15T09:30:00Z") == "15.12.2026 09:30:00 UTC"
        assert "data-local" in str(web.time_tag("2026-12-15T09:30:00Z"))
    assert i18n.format_datetime(None) == "-"


def test_time_display_falls_back_to_utc() -> None:
    from local_ai_infra.i18n import web  # noqa: PLC0415

    class Broken:
        settings = None

    tz, mode = web.TimeDisplay(Broken()).get()
    assert mode == "server"
    assert isinstance(tz, dt.tzinfo)


def test_every_language_has_formats() -> None:
    for lang in LANGUAGES:
        assert lang.decimal in ".,"
        assert dt.datetime(2026, 1, 2).strftime(lang.date_format)
