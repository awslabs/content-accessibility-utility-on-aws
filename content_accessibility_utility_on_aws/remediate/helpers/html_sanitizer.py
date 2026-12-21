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
``srcdoc`` attributes, and any URL that is not http(s), mailto, tel, a relative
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
    "form": {"action", "method", "autocomplete"},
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


def _attribute_filter(tag: str, attribute: str, value: str):
    """Drop ``data:`` URLs everywhere except base64 raster images in ``<img src>``."""
    if _DATA_SCHEME.match(value) and not (
        tag == "img" and attribute == "src" and _SAFE_IMG_DATA_URL.match(value)
    ):
        return None
    return value


def sanitize_model_html(html: str) -> str:
    """
    Return ``html`` reduced to the allowlist above.

    Args:
        html: Markup produced by a model (a fragment, not a whole document).

    Returns:
        The sanitized fragment. Disallowed elements are removed (``script`` and
        ``style`` together with their contents; other elements keep their text);
        disallowed attributes and URLs are removed. An empty or non-string
        input returns an empty string.
    """
    if not isinstance(html, str) or not html.strip():
        return ""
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
