"""Generate typed i18n constants from the shared catalog.

The source of truth is ``i18n/locales/he.json``, plus ``i18n/brand.json`` for the
app's name. This script emits:

* ``frontend/src/shared/lib/generated/i18n-catalog.ts`` for TypeScript callers,
  including ``APP_NAME`` and an ``appName`` term every locale inherits.
* ``frontend/src/shared/lib/generated/code-catalog.ts`` — the backend message
  texts in every language. Only the frontend's server code imports it.
* ``frontend/src/shared/lib/generated/ui-catalog.ts`` — the ``MessageKey`` type
  of every UI string.
* ``frontend/src/shared/lib/generated/ui-catalogs.json`` — the UI strings of every
  locale (``i18n/locales/ui/<locale>.json``), keyed by locale tag.
* ``frontend/src/shared/lib/generated/effort-words.ts`` — each reasoning effort's
  name in every UI language, to read a model tag written in another language.
* ``backend/core/i18n_keys.py`` for Python callers.
* ``backend/core/brand.py`` — ``APP_NAME`` for backend user-facing text.
* ``backend/core/i18n_locales/he.json`` — in-package copy so wheel installs
  ship the catalog inside ``core`` without depending on the repo-root file.
* ``desktop/src/main/generated/messages.json`` — the ``desktop.`` texts of each
  locale, for the native menus of the desktop app.
* ``ios/App/Generated/Localizable.xcstrings`` — the Apple String Catalog of the
  iOS app. Git ignores it, so ``--check`` renders it but compares no file.

It intentionally does not extract or translate copy. It only turns the shared
catalog into stable, typo-resistant constants for both runtimes.

Pass ``--check`` to run in dry-run mode: the artefacts are regenerated in
memory and compared against what is on disk; the script exits non-zero (1)
if any artefact is out of sync, without touching the working tree.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

try:
    import jsonschema
except ImportError:
    jsonschema = None

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "i18n" / "locales" / "he.json"
EN_CATALOG_PATH = ROOT / "i18n" / "locales" / "en.json"
# Hebrew is the complete backend base; every other i18n/locales/<locale>.json is
# an additive overlay merged at runtime via the registry fallback chain.
BACKEND_BASE_LOCALE = "he"
SCHEMA_PATH = ROOT / "i18n" / "schema.json"
TS_OUT = ROOT / "frontend" / "src" / "shared" / "lib" / "generated" / "i18n-catalog.ts"
PY_OUT = ROOT / "backend" / "core" / "i18n_keys.py"
PY_CATALOG_OUT = ROOT / "backend" / "core" / "i18n_locales" / "he.json"
BRAND_PATH = ROOT / "i18n" / "brand.json"
PY_BRAND_OUT = ROOT / "backend" / "core" / "brand.py"
# The brand is a name, not vocabulary: it is never translated, so it is added
# to the Hebrew base terms after the "English translates every term" check and
# every locale inherits it through the fallback chain.
APP_NAME_TERM = "appName"

# Frontend UI strings live in a separate per-locale catalog tree so backend
# wheels never ship UI copy. ``he.json`` is the complete base; every other
# ``<locale>.json`` is an overlay merged at runtime via the registry fallback
# chain.
UI_CATALOG_DIR = ROOT / "i18n" / "locales" / "ui"
UI_TS_OUT = ROOT / "frontend" / "src" / "shared" / "lib" / "generated" / "ui-catalog.ts"
UI_JSON_OUT = UI_TS_OUT.with_name("ui-catalogs.json")
EFFORT_WORDS_TS_OUT = UI_TS_OUT.with_name("effort-words.ts")
CODE_TS_OUT = UI_TS_OUT.with_name("code-catalog.ts")
EFFORT_KEY_PREFIX = "agent.model_menu.effort_"
# "none" is an effort but no tag can carry it, so it has no entry here.
EFFORT_LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
UI_BASE_LOCALE = "he"

LOCALE_TS_PATH = ROOT / "frontend" / "src" / "shared" / "lib" / "locale.ts"
XCSTRINGS_OUT = ROOT / "ios" / "App" / "Generated" / "Localizable.xcstrings"
XCSTRINGS_SOURCE_LOCALE = "en"
MOBILE_KEY_PREFIX = "mobile."
# The web catalog has every other ``mobile.`` key left out: the browser loads the
# full catalog of its locale, and only the iOS app reads those keys.
WEB_MOBILE_KEY_PREFIX = "mobile.nav."
# Only the main process of the desktop app reads these keys, for its native texts.
DESKTOP_KEY_PREFIX = "desktop."
DESKTOP_JSON_OUT = ROOT / "desktop" / "src" / "main" / "generated" / "messages.json"
# Every key under these prefixes ships in the iOS app. Add a prefix only when an
# iOS screen reads it.
IOS_KEY_PREFIXES = (MOBILE_KEY_PREFIX, "clipboard.", "errors.")
PLURAL_CATEGORIES = frozenset({"zero", "one", "two", "few", "many", "other"})

MESSAGE_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")
# UI keys include auto-extracted, digit-leading segments (``...literal.16``),
# so they use a looser dotted-identifier rule than the backend message keys.
UI_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)+$")


def _load_catalog() -> dict[str, Any]:
    """Read and validate the catalog file against ``i18n/schema.json``.

    When the ``jsonschema`` package is installed, the full schema is enforced.
    Otherwise a structural fallback verifies that ``terms`` and ``messages``
    are dict sections so downstream emitters cannot crash on the wrong shape.

    Returns:
        Parsed catalog mapping with ``terms`` and ``messages`` confirmed to
        exist as dicts.

    Raises:
        ValueError: When the catalog fails JSON Schema validation.
        TypeError: When ``terms`` or ``messages`` is missing or not a dict
            (structural fallback used when ``jsonschema`` is unavailable).
    """
    catalog = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if jsonschema is not None:
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        try:
            jsonschema.validate(catalog, schema)
        except jsonschema.ValidationError as exc:
            raise ValueError(f"{CATALOG_PATH} fails schema {SCHEMA_PATH}: {exc.message}") from exc
    else:
        for section in ("terms", "messages"):
            if not isinstance(catalog.get(section), dict):
                raise TypeError(f"{CATALOG_PATH} must contain object section {section!r}")
    # Enforce the naming convention even when jsonschema is unavailable so a
    # malformed key never sneaks through.
    bad_keys = [k for k in catalog["messages"] if not MESSAGE_KEY_PATTERN.fullmatch(k)]
    if bad_keys:
        raise ValueError(
            f"messages keys must match {MESSAGE_KEY_PATTERN.pattern!r}; offenders: {sorted(bad_keys)}"
        )
    return catalog


def _load_brand() -> dict[str, str]:
    """Read and validate ``i18n/brand.json``, the one place the app's name is written.

    Returns:
        Mapping with a non-empty ``appName`` string.

    Raises:
        ValueError: When the file is not an object of strings or lacks ``appName``.
    """
    brand = json.loads(BRAND_PATH.read_text(encoding="utf-8"))
    if not isinstance(brand, dict) or not all(isinstance(v, str) for v in brand.values()):
        raise ValueError(f"{BRAND_PATH} must be a JSON object of string values")
    if not brand.get("appName", "").strip():
        raise ValueError(f"{BRAND_PATH} must set a non-empty appName")
    return brand


def _load_backend_overlays() -> dict[str, dict[str, dict[str, str]]]:
    """Load every per-locale backend overlay from ``i18n/locales/<locale>.json``.

    Globs all ``*.json`` except the Hebrew base (``he.json``). Each overlay
    mirrors the base catalog's ``terms`` and ``messages`` sections but may
    translate only a subset — missing keys fall back through the registry chain
    at runtime, so a partial file (e.g. a regional-variant delta) is valid. The
    ``ui`` subdirectory is a separate tree and is not globbed here.

    Returns:
        Mapping of locale tag to ``{"terms": {...}, "messages": {...}}`` (each
        section possibly empty).

    Raises:
        TypeError: When a present section is not a JSON object.
    """
    overlays: dict[str, dict[str, dict[str, str]]] = {}
    for path in sorted((ROOT / "i18n" / "locales").glob("*.json")):
        if path.stem == BACKEND_BASE_LOCALE:
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        sections: dict[str, dict[str, str]] = {}
        for section in ("terms", "messages"):
            value = data.get(section, {})
            if not isinstance(value, dict):
                raise TypeError(f"{path} section {section!r} must be an object")
            sections[section] = {k: str(v) for k, v in value.items()}
        overlays[path.stem] = sections
    return overlays


def _validate_backend_overlays(
    catalog: dict[str, Any], overlays: dict[str, dict[str, dict[str, str]]]
) -> None:
    """Reject overlay keys absent from the Hebrew base, and require English to
    translate every term.

    Every overlay's ``terms`` / ``messages`` consts are typed against the
    Hebrew-derived key unions (``TermKey`` / ``I18nMessageKey``), so an unknown
    key would emit TypeScript that fails to compile. Fail fast here.

    English additionally must translate every term: ``en`` falls back to ``he``,
    so a term missing from ``en.json`` leaks Hebrew into the English UI. Other
    locales fall back through English first (e.g. ``fr -> en -> he``), so a
    partial overlay degrades to English, never Hebrew — partial is fine for them.

    Raises:
        ValueError: When an overlay references unknown keys, or when a Hebrew
            term has no English translation.
    """
    he_sections = {"terms": set(catalog["terms"]), "messages": set(catalog["messages"])}
    for locale, overlay in overlays.items():
        for section in ("terms", "messages"):
            unknown = sorted(set(overlay[section]) - he_sections[section])
            if unknown:
                raise ValueError(
                    f"i18n/locales/{locale}.json {section} has keys not present in "
                    f"{CATALOG_PATH.name}: {unknown}"
                )

    en_terms = set(overlays.get("en", {}).get("terms", {}))
    untranslated_terms = sorted(he_sections["terms"] - en_terms)
    if untranslated_terms:
        raise ValueError(
            f"{EN_CATALOG_PATH} is missing English translations for these terms: "
            f"{untranslated_terms}. Every term must be translated — an untranslated "
            f"term falls back to Hebrew and leaks into the English UI. Add the English "
            f'value(s) under "terms" in {EN_CATALOG_PATH.name}.'
        )


def _be_ident(prefix: str, locale: str) -> str:
    """Map a locale tag to a backend overlay const identifier (``pt-BR`` ->
    ``terms_pt_BR``)."""
    return f"{prefix}_" + re.sub(r"[^A-Za-z0-9]", "_", locale)


def _enum_name(key: str) -> str:
    """Convert a catalog key to a SCREAMING_SNAKE_CASE Python enum identifier.

    Args:
        key: Catalog key (camelCase or dotted, e.g. ``"jobs.notFound"``).

    Returns:
        Identifier suitable for a ``StrEnum`` member (always at least ``KEY``).
    """
    key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
    name = re.sub(r"[^0-9A-Za-z]+", "_", key).strip("_").upper()
    return name or "KEY"


def _enum_map(keys: list[str], section: str) -> dict[str, str]:
    """Build a deterministic ``{ENUM_NAME: catalog_key}`` mapping.

    Two distinct catalog keys can normalise to the same enum identifier
    (e.g. ``foo.bar`` and ``foo_bar``). That would silently overwrite an
    entry in the generated output, so the collision is rejected here.

    Args:
        keys: Catalog keys (already sorted by caller).
        section: ``"messages"`` or ``"terms"`` — used in error messages.

    Returns:
        Dict mapping each enum identifier to its source catalog key.

    Raises:
        ValueError: When two keys collapse to the same enum identifier.
    """
    mapping: dict[str, str] = {}
    collisions: dict[str, list[str]] = {}
    for key in keys:
        name = _enum_name(key)
        if name in mapping:
            collisions.setdefault(name, [mapping[name]]).append(key)
        else:
            mapping[name] = key
    if collisions:
        details = "; ".join(f"{name} <- {sorted(srcs)}" for name, srcs in sorted(collisions.items()))
        raise ValueError(f"{section} keys collapse to identical enum names: {details}")
    return mapping


def _ts_object(values: dict[str, str]) -> str:
    """Render a flat string mapping as a TypeScript object literal.

    Args:
        values: Mapping rendered as ``{ key: "value", ... }``.

    Returns:
        Multi-line TS source for an object literal.
    """
    lines = ["{"]
    for key, value in values.items():
        prop = key if re.fullmatch(r"[A-Za-z_$][0-9A-Za-z_$]*", key) else json.dumps(key)
        lines.append(f"  {prop}: {json.dumps(value, ensure_ascii=False)},")
    lines.append("}")
    return "\n".join(lines)


def _render_ts(
    catalog: dict[str, Any], overlays: dict[str, dict[str, dict[str, str]]], brand: dict[str, str]
) -> tuple[str, str]:
    """Build the frontend TS catalog source strings.

    Sorts every section deterministically by key so a re-ordered source catalog
    produces an identical artefact. Each file holds the Hebrew base, each
    per-locale overlay as a ``Partial`` const, and a registry keyed by locale
    tag. The backend message texts get their own file, because only the server
    may import every language of them. English keeps its historical
    ``TERMS_EN`` / ``I18N_MESSAGES_EN`` exports for backward compatibility.

    Args:
        catalog: Parsed Hebrew catalog.
        overlays: Per-locale overlays from ``_load_backend_overlays``.
        brand: Brand values from ``_load_brand``.

    Returns:
        The terms and keys module, then the message texts module.
    """
    terms_sorted = {k: catalog["terms"][k] for k in sorted(catalog["terms"])}
    messages_sorted = {k: catalog["messages"][k] for k in sorted(catalog["messages"])}
    terms_ts = _ts_object(terms_sorted)
    messages_ts = _ts_object(messages_sorted)
    message_key_ts = _ts_object(_enum_map(sorted(catalog["messages"]), "messages"))
    term_key_ts = _ts_object(_enum_map(sorted(catalog["terms"]), "terms"))
    overlay_locales = sorted(overlays)

    lines = [
        "// Generated by scripts/generate_i18n.py. Do not edit by hand.",
        "",
        f"export const APP_NAME = {json.dumps(brand['appName'], ensure_ascii=False)};",
        "",
        f"export const TERMS = {terms_ts} as const;",
        "",
        "export type TermKey = keyof typeof TERMS;",
        "",
        "// Per-locale overlays — partial; runtime walks the fallback chain over",
        "// the registry below, so an absent key degrades to the next locale.",
    ]
    code_lines = [
        "// Generated by scripts/generate_i18n.py. Do not edit by hand.",
        "",
        "// Every language of the backend message texts. Only server code may import a value from here.",
        f"export const I18N_MESSAGES = {messages_ts} as const;",
        "",
        "export type I18nMessageKey = keyof typeof I18N_MESSAGES;",
        "export type ErrorCode = I18nMessageKey;",
        "",
    ]
    term_idents: dict[str, str] = {}
    msg_idents: dict[str, str] = {}
    for locale in overlay_locales:
        overlay = overlays[locale]
        terms_obj = _ts_object({k: overlay["terms"][k] for k in sorted(overlay["terms"])})
        msgs_obj = _ts_object({k: overlay["messages"][k] for k in sorted(overlay["messages"])})
        if locale == "en":
            t_ident, m_ident, keyword = "TERMS_EN", "I18N_MESSAGES_EN", "export const"
        else:
            t_ident, m_ident, keyword = _be_ident("terms", locale), _be_ident("i18n", locale), "const"
        term_idents[locale] = t_ident
        msg_idents[locale] = m_ident
        lines.append(f"{keyword} {t_ident}: Partial<Record<TermKey, string>> = {terms_obj};")
        lines.append("")
        code_lines.append(f"{keyword} {m_ident}: Partial<Record<I18nMessageKey, string>> = {msgs_obj};")
        code_lines.append("")

    def _registry(name: str, base_ident: str, idents: dict[str, str]) -> str:
        rows = [f"export const {name}: Record<string, Record<string, string>> = {{"]
        rows.append(f"  he: {base_ident} as Record<string, string>,")
        for locale in overlay_locales:
            prop = locale if re.fullmatch(r"[A-Za-z_$][0-9A-Za-z_$]*", locale) else json.dumps(locale)
            rows.append(f"  {prop}: {idents[locale]} as Record<string, string>,")
        rows.append("};")
        return "\n".join(rows)

    lines.append(_registry("TERMS_BY_LOCALE", "TERMS", term_idents))
    lines.append("")
    code_lines.append(_registry("I18N_MESSAGES_BY_LOCALE", "I18N_MESSAGES", msg_idents))
    code_lines.append("")
    lines.append(f"export const I18N_KEY = {message_key_ts} as const;")
    lines.append("")
    lines.append(f"export const TERM_KEY = {term_key_ts} as const;")
    lines.append("")
    return "\n".join(lines), "\n".join(code_lines)


def _render_py(catalog: dict[str, Any]) -> str:
    """Build the backend Python keys module source string.

    Args:
        catalog: Parsed catalog with ``messages`` and ``terms`` sections.

    Returns:
        Full Python source for ``backend/core/i18n_keys.py``.
    """
    message_map = _enum_map(sorted(catalog["messages"]), "messages")
    term_map = _enum_map(sorted(catalog["terms"]), "terms")
    message_lines = [f"    {name} = {key!r}" for name, key in message_map.items()] or ["    pass"]
    term_lines = [f"    {name} = {key!r}" for name, key in term_map.items()] or ["    pass"]
    return "\n".join(
        [
            '"""Generated i18n key constants. Do not edit by hand.',
            "",
            "Run ``python scripts/generate_i18n.py`` to regenerate after editing",
            "``i18n/locales/he.json``.",
            '"""',
            "",
            "from __future__ import annotations",
            "",
            "from enum import StrEnum",
            "",
            "",
            "class I18nKey(StrEnum):",
            '    """Stable identifiers for catalog ``messages`` entries (formatted via ``t()``)."""',
            "",
            *message_lines,
            "",
            "",
            "class TermKey(StrEnum):",
            '    """Stable identifiers for catalog ``terms`` entries (resolved via ``term()``)."""',
            "",
            *term_lines,
            "",
        ]
    )


def _render_py_brand(brand: dict[str, str]) -> str:
    """Build the backend brand constants module source string.

    Args:
        brand: Brand values from ``_load_brand``.

    Returns:
        Full Python source for ``backend/core/brand.py``.
    """
    return "\n".join(
        [
            '"""Generated brand constants. Do not edit by hand.',
            "",
            "Run ``python scripts/generate_i18n.py`` to regenerate after editing",
            "``i18n/brand.json``.",
            '"""',
            "",
            "from __future__ import annotations",
            "",
            f"APP_NAME = {json.dumps(brand['appName'], ensure_ascii=False)}",
            "",
        ]
    )


def _load_ui_catalogs() -> dict[str, dict[str, str]]:
    """Load the per-locale UI string catalogs from ``i18n/locales/ui``.

    ``he.json`` is the complete base whose key set defines ``MessageKey``; every
    other ``<locale>.json`` is an overlay that may translate any subset and
    inherits the rest through the registry fallback chain at runtime. Overlay
    keys absent from the base are rejected — they would type-error against the
    generated key union.

    Returns:
        Mapping of locale tag to its flat ``{key: value}`` catalog, always
        including the base locale.

    Raises:
        FileNotFoundError: When the base ``he.json`` is missing.
        TypeError: When a catalog file is not a JSON object.
        ValueError: When a key violates ``UI_KEY_PATTERN`` or an overlay
            references a key absent from the base.
    """
    base_path = UI_CATALOG_DIR / f"{UI_BASE_LOCALE}.json"
    if not base_path.exists():
        raise FileNotFoundError(f"missing UI base catalog {base_path}")
    catalogs: dict[str, dict[str, str]] = {}
    for path in sorted(UI_CATALOG_DIR.glob("*.json")):
        catalog = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(catalog, dict):
            raise TypeError(f"{path} must be a JSON object of key -> string")
        bad = [k for k in catalog if not UI_KEY_PATTERN.fullmatch(k)]
        if bad:
            raise ValueError(f"{path} has malformed keys: {sorted(bad)[:10]}")
        catalogs[path.stem] = {k: str(v) for k, v in catalog.items()}
    base_keys = set(catalogs[UI_BASE_LOCALE])
    for locale, catalog in catalogs.items():
        if locale == UI_BASE_LOCALE:
            continue
        unknown = sorted(set(catalog) - base_keys)
        if unknown:
            raise ValueError(
                f"{UI_CATALOG_DIR / f'{locale}.json'} has keys absent from "
                f"{UI_BASE_LOCALE}.json: {unknown[:10]}"
            )
    # English is the first fallback for every non-Hebrew locale, so a base key
    # missing from en.json leaks Hebrew into all of them. Mirror the backend
    # en-terms rule and fail fast; other overlays may stay partial (they
    # degrade to English, never Hebrew).
    missing_en = sorted(base_keys - set(catalogs.get("en", {})))
    if missing_en:
        raise ValueError(
            f"{UI_CATALOG_DIR / 'en.json'} is missing English translations for "
            f"{len(missing_en)} base key(s), e.g. {missing_en[:5]}. Add the English "
            f"value(s) so no locale falls back to Hebrew."
        )
    return catalogs


def _ts_union(keys: list[str]) -> str:
    """Render a sorted key list as a TS string-literal union type body."""
    return "\n".join(f"  | {json.dumps(k, ensure_ascii=False)}" for k in keys)


def _render_ui_ts(catalogs: dict[str, dict[str, str]]) -> str:
    """Build the ``MessageKey`` union of the base locale's keys.

    Args:
        catalogs: Per-locale catalogs from ``_load_ui_catalogs``.

    Returns:
        Full TS file contents (including trailing newline).
    """
    return "\n".join(
        [
            "// Generated by scripts/generate_i18n.py. Do not edit by hand.",
            "",
            "export type MessageKey =",
            f"{_ts_union(sorted(catalogs[UI_BASE_LOCALE]))};",
            "",
        ]
    )


def _render_ui_json(catalogs: dict[str, dict[str, str]]) -> str:
    """Build the registry of every locale's UI strings, keyed by locale tag.

    The strings are JSON and not TS because the bundler analyzes each expression
    of a TS module: 9 MB of object literals took most of ``next build``. The
    server-only loader merges a request's fallback chain over this registry; the
    client never imports it, so no catalog ships in the browser bundle.

    Args:
        catalogs: Per-locale catalogs from ``_load_ui_catalogs``.

    Returns:
        Full JSON file contents (including trailing newline).
    """
    return json.dumps(catalogs, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _web_catalogs(catalogs: dict[str, dict[str, str]]) -> dict[str, dict[str, str]]:
    """Drop the keys that only the iOS app or the desktop app's main process reads.

    Args:
        catalogs: Per-locale catalogs from ``_load_ui_catalogs``.

    Returns:
        The same catalogs without ``desktop.`` and ``mobile.`` keys, except the web's own ``mobile.nav.``.
    """
    return {
        locale: {
            key: value
            for key, value in catalog.items()
            if key.startswith(WEB_MOBILE_KEY_PREFIX) or not key.startswith((MOBILE_KEY_PREFIX, DESKTOP_KEY_PREFIX))
        }
        for locale, catalog in catalogs.items()
    }


def _load_fallbacks() -> dict[str, str | None]:
    """Read each locale's fallback from ``LOCALE_REGISTRY`` in the frontend's ``locale.ts``.

    Returns:
        Mapping of locale tag to the locale it falls back to (``None`` for the base).

    Raises:
        ValueError: When no registry row matches the expected shape.
    """
    source = LOCALE_TS_PATH.read_text(encoding="utf-8")
    registry = source.partition("LOCALE_REGISTRY = {")[2].partition("} as const satisfies")[0]
    rows = re.findall(r'"?([\w-]+)"?: \{\s*dir:[^}]*?fallback: (?:"([\w-]+)"|null),?\s*\}', registry)
    if not rows:
        raise ValueError(f"{LOCALE_TS_PATH} has no readable LOCALE_REGISTRY")
    return {locale: fallback or None for locale, fallback in rows}


def _resolve_down_chain(
    locale: str, fallbacks: dict[str, str | None], catalogs: dict[str, dict[str, str]]
) -> dict[str, str]:
    """Merge a locale's fallback chain into one flat map.

    Args:
        locale: Locale tag to resolve.
        fallbacks: Locale to fallback mapping from ``_load_fallbacks``.
        catalogs: Flat string maps keyed by locale tag.

    Returns:
        Every string of the chain, with the most specific locale's value.
    """
    chain: list[str] = []
    current: str | None = locale
    while current and current not in chain:
        chain.append(current)
        current = fallbacks[current]
    merged: dict[str, str] = {}
    for tag in reversed(chain):
        merged.update(catalogs.get(tag, {}))
    return merged


def _render_desktop_json(catalogs: dict[str, dict[str, str]], fallbacks: dict[str, str | None]) -> str:
    """Build the texts of the desktop app's main process.

    Args:
        catalogs: Per-locale catalogs from ``_load_ui_catalogs``.
        fallbacks: Locale to fallback mapping from ``_load_fallbacks``.

    Returns:
        A JSON object with every ``desktop.`` text of each locale, with the fallbacks filled in.
    """
    texts = {
        locale: {
            key: value
            for key, value in _resolve_down_chain(locale, fallbacks, catalogs).items()
            if key.startswith(DESKTOP_KEY_PREFIX)
        }
        for locale in fallbacks
    }
    return json.dumps(texts, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _closing_brace(text: str, opening: int) -> int:
    """Return the index of the brace that closes the one at ``opening``.

    Args:
        text: Message template.
        opening: Index of a ``{``.

    Returns:
        Index of the matching ``}``.

    Raises:
        ValueError: When the brace never closes.
    """
    depth = 0
    for index in range(opening, len(text)):
        depth += {"{": 1, "}": -1}.get(text[index], 0)
        if depth == 0:
            return index
    raise ValueError("a brace never closes")


def _parse_plural(body: str) -> dict[str, str]:
    """Split the branches of an ICU plural.

    Args:
        body: Text after ``{name, plural,``.

    Returns:
        Mapping of plural category to branch text.

    Raises:
        ValueError: When a branch has no Apple plural category, or ``other`` is missing.
    """
    branches: dict[str, str] = {}
    rest = body.strip()
    while rest:
        selector, brace, _ = rest.partition("{")
        selector = selector.strip()
        if not brace or selector not in PLURAL_CATEGORIES:
            raise ValueError(f"plural branch {selector!r} is not one of {sorted(PLURAL_CATEGORIES)}")
        opening = rest.index("{")
        closing = _closing_brace(rest, opening)
        branches[selector] = rest[opening + 1 : closing]
        rest = rest[closing + 1 :].strip()
    if "other" not in branches:
        raise ValueError("a plural needs an 'other' branch")
    return branches


def _parse_template(template: str) -> list[str | tuple[str, dict[str, str] | None]]:
    """Split a message into literal text and placeholders.

    Args:
        template: Message with its ``{term.x}`` parts already resolved.

    Returns:
        Literal strings, and ``(name, plural branches or None)`` for each placeholder.

    Raises:
        ValueError: When a brace expression is neither ``{name}`` nor a plural.
    """
    parts: list[str | tuple[str, dict[str, str] | None]] = []
    cursor = 0
    while (opening := template.find("{", cursor)) >= 0:
        closing = _closing_brace(template, opening)
        inner = template[opening + 1 : closing]
        parts.append(template[cursor:opening])
        plural = re.fullmatch(r"(\w+)\s*,\s*plural\s*,([\s\S]*)", inner)
        if plural:
            parts.append((plural[1], _parse_plural(plural[2])))
        elif re.fullmatch(r"\w+", inner):
            parts.append((inner, None))
        else:
            raise ValueError(f"{{{inner}}} has no Apple format")
        cursor = closing + 1
    parts.append(template[cursor:])
    return parts


def _string_unit(value: str) -> dict[str, dict[str, str]]:
    """Wrap a finished translation the way a String Catalog stores it.

    Args:
        value: Translated text in the Apple format.

    Returns:
        The ``stringUnit`` object.
    """
    return {"stringUnit": {"state": "translated", "value": value}}


def _xcstrings_localization(template: str, args: list[str], numbers: set[str]) -> dict[str, Any]:
    """Convert one translation to the Apple format.

    Args:
        template: Message with its ``{term.x}`` parts already resolved.
        args: Argument names in call order. Empty when the message takes none.
        numbers: Arguments that are a plural in some locale, so the app passes an integer.

    Returns:
        The localization object of the String Catalog.

    Raises:
        ValueError: When a plural branch holds another placeholder.
    """
    value = ""
    substitutions: dict[str, Any] = {}
    for part in _parse_template(template):
        if isinstance(part, str):
            # A message without arguments never goes through String(format:).
            value += part.replace("%", "%%") if args else part
            continue
        name, branches = part
        position = args.index(name) + 1
        if branches is None:
            value += f"%{position}${'lld' if name in numbers else '@'}"
            continue
        plural: dict[str, Any] = {}
        for category, text in branches.items():
            branch = text.replace("%", "%%").replace("#", "%arg").replace(f"{{{name}}}", "%arg")
            if "{" in branch:
                raise ValueError(f"move the other placeholders out of the {name!r} plural: {text!r}")
            plural[category] = _string_unit(branch)
        label = name if name not in substitutions else f"{name}_{len(substitutions) + 1}"
        substitutions[label] = {
            "argNum": position,
            "formatSpecifier": "lld",
            "variations": {"plural": plural},
        }
        value += f"%#@{label}@"
    localization: dict[str, Any] = _string_unit(value)
    if substitutions:
        localization["substitutions"] = substitutions
    return localization


def _render_xcstrings(
    ui_catalogs: dict[str, dict[str, str]],
    terms: dict[str, dict[str, str]],
    fallbacks: dict[str, str | None],
) -> str:
    """Build the String Catalog of the iOS app.

    Every locale of the web gets every key with its fallback chain resolved,
    because iOS looks for a missing key in the source language and not in the
    parent language. A key's comment names its arguments in call order.

    Args:
        ui_catalogs: Per-locale catalogs from ``_load_ui_catalogs``.
        terms: Term maps keyed by locale tag.
        fallbacks: Locale to fallback mapping from ``_load_fallbacks``.

    Returns:
        Full ``.xcstrings`` contents (including trailing newline).

    Raises:
        ValueError: When a message has no Apple format, or a translation has
            other placeholders than the English text. The text names every one.
    """
    problems: list[str] = []
    messages = {tag: _resolve_down_chain(tag, fallbacks, ui_catalogs) for tag in fallbacks}
    vocabulary = {tag: _resolve_down_chain(tag, fallbacks, terms) for tag in fallbacks}
    strings: dict[str, Any] = {}
    for key in sorted(ui_catalogs[UI_BASE_LOCALE]):
        if not key.startswith(IOS_KEY_PREFIXES):
            continue
        templates: dict[str, str] = {}
        names: dict[str, list[str]] = {}
        numbers: set[str] = set()
        for tag in sorted(fallbacks):
            try:
                template = re.sub(
                    r"\{term\.(\w+)\}",
                    lambda match, words=vocabulary[tag]: words.get(match[1], match[0]),
                    messages[tag][key],
                )
                placeholders = [part for part in _parse_template(template) if not isinstance(part, str)]
            except ValueError as error:
                problems.append(f"{tag}/{key}: {error}")
                continue
            templates[tag] = template
            names[tag] = list(dict.fromkeys(name for name, _ in placeholders))
            numbers.update(name for name, branches in placeholders if branches is not None)
        args = names.get(XCSTRINGS_SOURCE_LOCALE, [])
        localizations: dict[str, Any] = {}
        for tag, template in templates.items():
            if set(names[tag]) != set(args):
                problems.append(f"{tag}/{key}: placeholders {names[tag]} differ from the English {args}")
                continue
            try:
                localizations[tag] = _xcstrings_localization(template, args, numbers)
            except ValueError as error:
                problems.append(f"{tag}/{key}: {error}")
        strings[key] = {"extractionState": "manual", "localizations": localizations}
        if args:
            strings[key]["comment"] = "Arguments: " + ", ".join(
                f"{name} ({'integer' if name in numbers else 'text'})" for name in args
            )
    if problems:
        raise ValueError("cannot write the iOS String Catalog:\n  - " + "\n  - ".join(problems))
    catalog = {"sourceLanguage": XCSTRINGS_SOURCE_LOCALE, "strings": strings, "version": "1.0"}
    return json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _render_effort_words(catalogs: dict[str, dict[str, str]]) -> str:
    """Render each effort level's name in every UI language.

    Args:
        catalogs: UI strings per locale.

    Returns:
        The TypeScript module source.

    Raises:
        ValueError: If one word names two levels, because a tag could then
            not be read back.
    """
    owners: dict[str, str] = {}
    lines = [
        "/* Generated by scripts/generate_i18n.py. Do not edit by hand. */",
        "",
        "/** Each effort level's name in every language of the app: a page loads one language only. */",
        "export const EFFORT_WORDS: Readonly<Record<string, readonly string[]>> = {",
    ]
    for level in EFFORT_LEVELS:
        key = EFFORT_KEY_PREFIX + level
        words = sorted({catalog[key] for catalog in catalogs.values() if key in catalog})
        for word in words:
            other = owners.setdefault(word.lower(), level)
            if other != level:
                raise ValueError(f"{word!r} names two effort levels: {other} and {level}")
        lines.append(f"  {level}: {json.dumps(words, ensure_ascii=False)},")
    lines.extend(["};", ""])
    return "\n".join(lines)


def _write(path: Path, content: str) -> None:
    """Write ``content`` to ``path`` when it differs, creating parent directories as needed.

    Args:
        path: Destination file.
        content: UTF-8 text to write.
    """
    # An unchanged rewrite still bumps the mtime, and the dev backend's
    # auto-reload then restarts and kills every chat turn in flight.
    if path.is_file() and path.read_text(encoding="utf-8") == content:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _check_drift(targets: list[tuple[Path, str]]) -> int:
    """Compare each rendered artefact against the file on disk.

    Args:
        targets: Pairs of (output path, expected content).

    Returns:
        ``0`` when every artefact matches disk, ``1`` otherwise. Drifting
        files are listed on stderr.
    """
    drifted: list[Path] = []
    for path, expected in targets:
        actual = path.read_text(encoding="utf-8") if path.exists() else ""
        if actual != expected:
            drifted.append(path)
    if not drifted:
        return 0
    print("i18n drift detected:", file=sys.stderr)
    for path in drifted:
        print(f"  - {path.relative_to(ROOT)}", file=sys.stderr)
    print("Run 'python scripts/generate_i18n.py' to regenerate.", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None) -> int:
    """Regenerate (or audit) the TS, Python, and JSON artefacts.

    Args:
        argv: Optional CLI argument list; defaults to ``sys.argv[1:]``.

    Returns:
        Process exit status: ``0`` on success, ``1`` when ``--check`` finds
        drift between the catalog and the generated artefacts.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Dry-run: exit non-zero if any artefact differs from disk; do not write.",
    )
    args = parser.parse_args(argv)

    catalog = _load_catalog()
    overlays = _load_backend_overlays()
    _validate_backend_overlays(catalog, overlays)
    brand = _load_brand()
    if APP_NAME_TERM in catalog["terms"]:
        raise ValueError(
            f"{CATALOG_PATH} must not define the {APP_NAME_TERM!r} term; set it in {BRAND_PATH}"
        )
    catalog["terms"][APP_NAME_TERM] = brand["appName"]
    ts_content, code_ts_content = _render_ts(catalog, overlays, brand)
    py_content = _render_py(catalog)
    py_brand_content = _render_py_brand(brand)
    py_catalog_content = CATALOG_PATH.read_text(encoding="utf-8")
    ui_catalogs = _load_ui_catalogs()
    web_catalogs = _web_catalogs(ui_catalogs)
    ui_ts_content = _render_ui_ts(web_catalogs)
    ui_json_content = _render_ui_json(web_catalogs)
    terms = {BACKEND_BASE_LOCALE: catalog["terms"]} | {tag: o["terms"] for tag, o in overlays.items()}
    fallbacks = _load_fallbacks()
    xcstrings_content = _render_xcstrings(ui_catalogs, terms, fallbacks)
    desktop_json_content = _render_desktop_json(ui_catalogs, fallbacks)
    effort_words_content = _render_effort_words(ui_catalogs)
    # Overlays ride along in the package so localized emails render from a
    # wheel or the backend-only Docker context, where the repo root is absent.
    overlay_copies = [
        (PY_CATALOG_OUT.parent / f"{locale}.json", (ROOT / "i18n" / "locales" / f"{locale}.json"))
        for locale in sorted(overlays)
    ]

    if args.check:
        return _check_drift(
            [
                (TS_OUT, ts_content),
                (CODE_TS_OUT, code_ts_content),
                (PY_OUT, py_content),
                (PY_BRAND_OUT, py_brand_content),
                (PY_CATALOG_OUT, py_catalog_content),
                (UI_TS_OUT, ui_ts_content),
                (UI_JSON_OUT, ui_json_content),
                (EFFORT_WORDS_TS_OUT, effort_words_content),
                (DESKTOP_JSON_OUT, desktop_json_content),
                *((out, src.read_text(encoding="utf-8")) for out, src in overlay_copies),
            ]
        )

    _write(TS_OUT, ts_content)
    _write(CODE_TS_OUT, code_ts_content)
    _write(PY_OUT, py_content)
    _write(PY_BRAND_OUT, py_brand_content)
    _write(UI_TS_OUT, ui_ts_content)
    _write(UI_JSON_OUT, ui_json_content)
    _write(EFFORT_WORDS_TS_OUT, effort_words_content)
    _write(DESKTOP_JSON_OUT, desktop_json_content)
    _write(XCSTRINGS_OUT, xcstrings_content)
    PY_CATALOG_OUT.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(CATALOG_PATH, PY_CATALOG_OUT)
    for out, src in overlay_copies:
        shutil.copyfile(src, out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
