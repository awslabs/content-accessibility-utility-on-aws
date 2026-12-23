# Copyright 2025 Amazon.com, Inc. or its affiliates.
# SPDX-License-Identifier: Apache-2.0

"""
Model-generated HTML must be sanitized before it is inserted into a document.
Source documents are untrusted, so a prompt-injected document can make the model
emit script, event handlers or javascript: URLs.
"""

import pytest
from bs4 import BeautifulSoup

from content_accessibility_utility_on_aws.remediate.helpers.html_sanitizer import (
    sanitize_model_html,
)
from content_accessibility_utility_on_aws.remediate.helpers.html_updater import (
    HTMLUpdater,
)

PAGE = '<html><body><div id="target"><p>old</p></div><p>after</p></body></html>'

MALICIOUS = [
    "<p>hi</p><script>alert(1)</script>",
    '<img src="x" alt="a" onerror="alert(1)">',
    '<svg onload="alert(1)"><circle/></svg>',
    '<a href="javascript:alert(1)">click</a>',
    '<a href=" JaVaScRiPt:alert(1)">click</a>',
    '<a href="java&#x09;script:alert(1)">click</a>',
    '<a href="data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==">x</a>',
    '<img src="data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+" alt="x">',
    '<iframe src="https://example.com"></iframe>',
    '<iframe srcdoc="<script>alert(1)</script>"></iframe>',
    '<p style="width:expression(alert(1))">x</p>',
    '<p style="background:url(javascript:alert(1))">x</p>',
    "<style>p{background:url(javascript:alert(1))}</style><p>x</p>",
    '<object data="x.swf"></object><embed src="x.swf">',
    '<form action="javascript:alert(1)"><button>go</button></form>',
    '<math><mi xlink:href="javascript:alert(1)">x</mi></math>',
    '<p onclick="alert(1)" onmouseover="alert(1)">x</p>',
    '<base href="https://evil.example/"><meta http-equiv="refresh" content="0;url=x">',
    "<!--<script>alert(1)</script>--><p>x</p>",
]

FORBIDDEN = (
    "<script", "<style", "<iframe", "<svg", "<math", "<object", "<embed",
    "<base", "<meta", "onerror", "onload", "onclick", "onmouseover",
    "javascript:", "srcdoc", "expression(", "text/html", "image/svg", "<!--",
)  # fmt: skip


@pytest.mark.parametrize("payload", MALICIOUS)
def test_sanitizer_strips_malicious_markup(payload):
    out = sanitize_model_html(payload).lower()
    for bad in FORBIDDEN:
        assert bad not in out, f"{bad!r} survived in {out!r}"
    # No attribute on any element may be an event handler or a script URL.
    for tag in BeautifulSoup(out, "html.parser").find_all(True):
        for name, value in tag.attrs.items():
            assert not name.startswith("on")
            assert "script:" not in str(value).replace("\t", "")


@pytest.mark.parametrize("payload", MALICIOUS)
@pytest.mark.parametrize("method", ["content", "replace"])
def test_updater_never_inserts_malicious_markup(tmp_path, payload, method):
    path = tmp_path / "page.html"
    path.write_text(PAGE, encoding="utf-8")
    updater = HTMLUpdater(str(path))
    if method == "content":
        updater.update_element_content("#target", payload)
    else:
        updater.replace_element("#target", f"<div>{payload}</div>")
    saved = path.read_text(encoding="utf-8").lower()
    for bad in FORBIDDEN:
        assert bad not in saved, f"{bad!r} reached the saved document: {saved!r}"


def test_updater_keeps_element_when_everything_is_stripped(tmp_path):
    path = tmp_path / "page.html"
    path.write_text(PAGE, encoding="utf-8")
    updater = HTMLUpdater(str(path))
    assert (
        updater.update_element_content("#target", "<script>alert(1)</script>") is False
    )
    assert "old" in path.read_text(encoding="utf-8")
    assert updater.replace_element("#target", "<script>alert(1)</script>") is False
    assert "old" in path.read_text(encoding="utf-8")


def test_legitimate_remediation_output_survives():
    html = (
        '<figure role="group" aria-labelledby="c1" lang="en">'
        '<img src="images/chart.png" alt="Sales by quarter" width="300">'
        '<figcaption id="c1">Sales by quarter</figcaption></figure>'
        '<table summary="s"><caption>Totals</caption><thead><tr>'
        '<th scope="col" id="h1">Name</th><th scope="col" id="h2" abbr="Amt">Amount</th>'
        '</tr></thead><tbody><tr><td headers="h1">A</td><td headers="h2" colspan="1">1</td>'
        "</tr></tbody></table>"
        '<form><fieldset><legend>Contact</legend><label for="n">Name</label>'
        '<input id="n" type="text" name="n" required aria-required="true" '
        'aria-describedby="hint" autocomplete="name"></fieldset></form>'
        '<a href="https://example.com/a?b=1" aria-label="Example">Example</a> '
        '<a href="#main">skip</a> <a href="mailto:a@example.com">mail</a>'
        '<span data-bda-id="e1" bda-data-id="e1" aria-hidden="true">x</span>'
    )
    out = BeautifulSoup(sanitize_model_html(html), "html.parser")
    img = out.find("img")
    assert img["alt"] == "Sales by quarter" and img["src"] == "images/chart.png"
    assert out.find("figure")["role"] == "group"
    assert out.find("figure")["aria-labelledby"] == "c1"
    assert out.find("figure")["lang"] == "en"
    assert out.find("th")["scope"] == "col"
    assert out.find("td")["headers"] == ["h1"]
    inp = out.find("input")
    assert inp["aria-required"] == "true" and inp["aria-describedby"] == "hint"
    assert out.find("label")["for"] == "n"
    assert out.find("legend").text == "Contact"
    hrefs = [a["href"] for a in out.find_all("a")]
    assert hrefs == ["https://example.com/a?b=1", "#main", "mailto:a@example.com"]
    span = out.find("span")
    assert span["data-bda-id"] == "e1" and span["bda-data-id"] == "e1"
    assert span["aria-hidden"] == "true"


def test_raster_data_image_is_kept_but_other_data_urls_are_not():
    png = "data:image/png;base64,iVBORw0KGgo="
    kept = BeautifulSoup(
        sanitize_model_html(f'<img src="{png}" alt="x">'), "html.parser"
    )
    assert kept.find("img")["src"] == png
    link = BeautifulSoup(sanitize_model_html(f'<a href="{png}">x</a>'), "html.parser")
    assert not link.find("a").has_attr("href")


def test_text_of_removed_elements_is_kept_but_script_text_is_not():
    out = sanitize_model_html(
        "<custom-tag>keep me</custom-tag><script>drop me</script>"
    )
    assert "keep me" in out and "drop me" not in out


@pytest.mark.parametrize("value", ["", "   ", None])
def test_empty_input_returns_empty_string(value):
    assert sanitize_model_html(value) == ""
