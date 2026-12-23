# Copyright 2025 Amazon.com, Inc. or its affiliates.
# SPDX-License-Identifier: Apache-2.0

"""
Allowlist sanitizer for HTML that comes back from a model.

The documents being remediated are untrusted (PDF or HTML supplied by a user), so
a prompt-injected document can make the model emit script, event handlers or
``javascript:`` URLs. Anything a model returns as markup goes through
``sanitize_model_html`` before it is parsed into the document.

The allowlist keeps the elements and attributes the remediation strategies add
(``alt``, ``aria-*``, ``role``, ``lang``, ``scope``, ``headers``, ...) and drops
everything else: ``script``/``style`` elements (with their contents), ``iframe``,
``object``, ``embed``, ``svg``, ``math``, ``on*`` handlers, ``style`` and
``srcdoc`` attributes, form ``action``, and any URL that is not http(s), mailto, tel, a relative
path, a fragment, or a base64 raster ``data:image`` source on ``<img src>``.
"""

import re

import nh3

ALLOWED_TAGS = {
    # sections and text
    "a", "abbr", "address", "article", "aside", "b", "bdi", "bdo", "blockquote",
    "br", "caption", "cite", "code", "col", "colgroup", "dd", "del", "details",
    "dfn", "div", "dl", "dt", "em", "figcaption", "figure", "footer", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "i", "img", "ins", "kbd",
    "li", "main", "mark", "nav", "ol", "p", "pre", "q", "s", "samp", "section",
    "small", "span", "strong", "sub", "summary", "sup", "table", "tbody", "td",
    "tfoot", "th", "thead", "time", "tr", "u", "ul", "var", "wbr",
    # form controls (form remediation adds labels, fieldsets and legends)
    "button", "datalist", "fieldset", "form", "input", "label", "legend",
    "meter", "optgroup", "option", "output", "progress", "select", "textarea",
}  # fmt: skip

# Attributes allowed on every element. ``aria-*`` and ``data-*`` are matched by
# prefix below. ``data-bda-id``/``bda-data-id`` are the element ids used by the
# BDA integration to find an element again after it is replaced.
GENERIC_ATTRIBUTES = {
    "id", "class", "lang", "dir", "title", "role", "tabindex", "hidden",
    "bda-data-id",
}  # fmt: skip
GENERIC_ATTRIBUTE_PREFIXES = {"aria-", "data-"}

TAG_ATTRIBUTES = {
    "a": {"href", "hreflang", "target", "download"},
    "img": {"src", "alt", "width", "height", "loading"},
    "th": {"scope", "headers", "colspan", "rowspan", "abbr"},
    "td": {"headers", "colspan", "rowspan"},
    "col": {"span"},
    "colgroup": {"span"},
    "table": {"summary"},
    "ol": {"start", "reversed", "type"},
    "li": {"value"},
    "time": {"datetime"},
    "q": {"cite"},
    "blockquote": {"cite"},
    "del": {"cite", "datetime"},
    "ins": {"cite", "datetime"},
    "details": {"open"},
    "label": {"for"},
    "form": {"autocomplete"},
    "button": {"type", "name", "value", "disabled"},
    "input": {
        "type", "name", "value", "placeholder", "required", "disabled",
        "readonly", "checked", "min", "max", "step", "maxlength", "minlength",
        "pattern", "autocomplete", "size", "multiple",
    },
    "textarea": {
        "name", "rows", "cols", "placeholder", "required", "disabled",
        "readonly", "maxlength", "minlength", "autocomplete",
    },
    "select": {"name", "required", "disabled", "multiple", "size", "autocomplete"},
    "option": {"value", "selected", "disabled", "label"},
    "optgroup": {"label", "disabled"},
    "fieldset": {"disabled", "name"},
    "output": {"for", "name"},
    "progress": {"value", "max"},
    "meter": {"value", "min", "max", "low", "high", "optimum"},
}  # fmt: skip

# Schemes accepted in URL attributes. ``data`` is listed only so that
# ``_attribute_filter`` can see it; the filter then rejects every data: URL
# except a base64 raster image on <img src>.
URL_SCHEMES = {"http", "https", "mailto", "tel", "data"}

_SAFE_IMG_DATA_URL = re.compile(
    r"^data:image/(?:png|jpe?g|gif|webp|bmp);base64,[A-Za-z0-9+/=\s]+$",
    re.IGNORECASE,
)
_DATA_SCHEME = re.compile(r"^[\s\x00-\x20]*data:", re.IGNORECASE)


# Input types kept; anything else (password, file, image, hidden, ...) is dropped.
_SAFE_INPUT_TYPES = {
    "text", "email", "tel", "url", "number", "search", "date", "time",
    "datetime-local", "month", "week", "checkbox", "radio", "range", "color",
}  # fmt: skip
_URL_ATTRIBUTES = {"href", "src", "cite", "action", "formaction", "xlink:href", "data"}
_URL_SAFE_SCHEMES = {"http", "https", "mailto", "tel"}
_SCHEME = re.compile(r"^([a-z][a-z0-9+.\-]*):")
_STRIP_IN_URL = re.compile(r"[\x00-\x20\x7f\u00a0]+")

# Every attribute name the allowlist can produce, for ``is_allowed_attribute``.
_ALL_ATTRIBUTE_NAMES = set(GENERIC_ATTRIBUTES).union(*TAG_ATTRIBUTES.values())


def _attribute_filter(tag: str, attribute: str, value: str):
    """Drop ``data:`` URLs except base64 raster images in ``<img src>``, and
    ``<input>`` types that are not plain data-entry controls."""
    if _DATA_SCHEME.match(value) and not (
        tag == "img" and attribute == "src" and _SAFE_IMG_DATA_URL.match(value)
    ):
        return None
    if (
        tag == "input"
        and attribute == "type"
        and value.strip().lower() not in _SAFE_INPUT_TYPES
    ):
        return None
    return value


_PREFIXED_ATTRIBUTE = re.compile(r"(?:aria|data)-[a-z0-9_.\-]+")
# Elements whose URL attributes are never set, whatever the value.
_NO_URL_ATTRIBUTE_TAGS = {
    "script", "iframe", "embed", "object", "link", "base", "form", "meta",
}  # fmt: skip


def is_allowed_attribute(name: str) -> bool:
    """
    True if ``name`` may be set on an element: an allowlisted name, or ``aria-*`` /
    ``data-*`` made only of ``[a-z0-9_.-]``. The whole name is matched (no
    stripping), so a name carrying spaces, quotes, ``>`` or ``=`` is refused.
    """
    if not isinstance(name, str):
        return False
    name = name.lower()
    return (
        name in _ALL_ATTRIBUTE_NAMES or _PREFIXED_ATTRIBUTE.fullmatch(name) is not None
    )


def safe_attribute_value(tag: str, name: str, value: str):
    """
    Return ``value`` if it may be set as attribute ``name`` on ``<tag>``, else None.

    URL-valued attributes must be relative, a ``#fragment``, http(s), mailto or
    tel; ``data:`` is accepted only as a base64 raster image in ``<img src>``.
    URL attributes are never set on script, iframe, embed, object, link, base,
    form or meta elements.
    """
    value = "" if value is None else str(value)
    tag = tag.lower()
    if not is_allowed_attribute(name):
        return None
    name = name.lower()
    if name in _URL_ATTRIBUTES:
        if tag in _NO_URL_ATTRIBUTE_TAGS:
            return None
        scheme = _SCHEME.match(_STRIP_IN_URL.sub("", value).lower())
        if scheme and scheme.group(1) not in _URL_SAFE_SCHEMES | {"data"}:
            return None
    return _attribute_filter(tag, name, value)


# Fragments that start with a table part are parsed in a table context, otherwise
# the HTML parser drops the cell/row elements and keeps only their text.
_TABLE_WRAPPERS = {
    "td": ("<table><tbody><tr>", "</tr></tbody></table>"),
    "th": ("<table><tbody><tr>", "</tr></tbody></table>"),
    "tr": ("<table><tbody>", "</tbody></table>"),
    "col": ("<table><colgroup>", "</colgroup></table>"),
    **{
        t: ("<table>", "</table>")
        for t in ("thead", "tbody", "tfoot", "caption", "colgroup")
    },
}
_LEADING_TAG = re.compile(r"^\s*<\s*([a-zA-Z0-9]+)")


def _clean(html: str) -> str:
    return nh3.clean(
        html,
        tags=ALLOWED_TAGS,
        clean_content_tags={"script", "style"},
        attributes={**TAG_ATTRIBUTES, "*": GENERIC_ATTRIBUTES},
        attribute_filter=_attribute_filter,
        strip_comments=True,
        link_rel="noopener noreferrer",
        generic_attribute_prefixes=GENERIC_ATTRIBUTE_PREFIXES,
        url_schemes=URL_SCHEMES,
    )


def sanitize_model_html(html: str) -> str:
    """
    Return ``html`` reduced to the allowlist above.

    Args:
        html: Markup produced by a model or taken from an untrusted document
            (a fragment, not a whole document). A fragment that starts with a
            table part (``th``, ``td``, ``tr``, ``thead``, ``tbody``, ``tfoot``,
            ``caption``, ``col``, ``colgroup``) keeps it.

    Returns:
        The sanitized fragment. Disallowed elements are removed (``script`` and
        ``style`` together with their contents; other elements keep their text);
        disallowed attributes and URLs are removed. An empty or non-string
        input returns an empty string.
    """
    if not isinstance(html, str) or not html.strip():
        return ""
    lead = _LEADING_TAG.match(html)
    wrap = _TABLE_WRAPPERS.get(lead.group(1).lower()) if lead else None
    if not wrap:
        return _clean(html)
    cleaned = _clean(wrap[0] + html + wrap[1])
    if cleaned.startswith(wrap[0]) and cleaned.endswith(wrap[1]):
        return cleaned[len(wrap[0]) : len(cleaned) - len(wrap[1])]
    # The fragment closed the wrapper itself (for example ``</table><p>...``).
    return ""
