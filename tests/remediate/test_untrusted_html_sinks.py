# Copyright 2025 Amazon.com, Inc. or its affiliates.
# SPDX-License-Identifier: Apache-2.0

"""
Untrusted HTML sinks: the PDF page builder (live), and the HTMLUpdater helper
(table fragments, attribute updates).
"""

import pytest
from bs4 import BeautifulSoup

from content_accessibility_utility_on_aws.pdf2html.services.page_builder import (
    build_html_data,
)
from content_accessibility_utility_on_aws.remediate.helpers.html_sanitizer import (
    safe_attribute_value,
    sanitize_model_html,
)
from content_accessibility_utility_on_aws.remediate.helpers.html_updater import (
    HTMLUpdater,
)

# Representative of the structure the PDF conversion emits.
BDA_PAGE = (
    '<div class="page" id="p1" lang="en" dir="ltr">'
    '<h1 id="h1">Annual report</h1><p>Intro <strong>text</strong> &amp; more.</p>'
    "<ul><li>One</li><li>Two</li></ul><ol><li>A</li></ol>"
    '<figure><img src="./image-1.png" alt="Revenue chart">'
    "<figcaption>Revenue</figcaption></figure>"
    '<table role="table"><caption>Totals</caption><thead><tr>'
    '<th scope="col" id="c1">Name</th><th scope="col" id="c2" colspan="1">Amount</th>'
    '</tr></thead><tbody><tr><td headers="c1">A</td><td headers="c2" rowspan="1">1</td>'
    "</tr></tbody></table>"
    '<p><a href="https://example.com/x?y=1">link</a> <a href="#sec">jump</a> '
    '<a href="other.html">rel</a> <span aria-hidden="true">x</span></p></div>'
)

ATTACK = (
    '<script>alert(1)</script><img src="x" onerror="alert(1)">'
    '<a href="javascript:alert(1)">x</a><iframe srcdoc="<script>1</script>"></iframe>'
    '<svg onload="alert(1)"></svg><p style="background:url(javascript:1)">t</p>'
)


def _norm(html):
    return BeautifulSoup(html, "html.parser").prettify()


def _result(page_html):
    return {
        "metadata": {"asset_id": "a<b>&c"},
        "pages": [
            {"representation": {"html": page_html}},
            {"representation": {"html": "<p>second</p>"}},
        ],
    }


@pytest.mark.parametrize("single", [True, False])
def test_page_builder_output_is_sanitized(tmp_path, single):
    result = build_html_data(_result(BDA_PAGE + ATTACK), str(tmp_path), single)
    text = "\n".join(
        open(f, encoding="utf-8").read() for f in result["html_files"]
    ).lower()
    assert "<script" not in text
    assert "javascript:" not in text
    assert "onerror" not in text and "onload" not in text
    assert "<iframe" not in text and "srcdoc" not in text and "<svg" not in text
    assert "alert(1)" not in text
    assert "background:url" not in text


@pytest.mark.parametrize("single", [True, False])
def test_page_builder_keeps_legitimate_pdf_structure(tmp_path, single):
    result = build_html_data(_result(BDA_PAGE), str(tmp_path), single)
    text = "\n".join(open(f, encoding="utf-8").read() for f in result["html_files"])
    body = BeautifulSoup(text, "html.parser")
    assert body.find("h1").text == "Annual report"
    assert "One" in [li.text for li in body.find_all("li")]
    assert body.find("img")["alt"] == "Revenue chart"
    assert body.find("img")["src"] == "./image-1.png"
    assert body.find("figcaption").text == "Revenue"
    assert body.find("caption").text == "Totals"
    assert body.find("th")["scope"] == "col"
    assert body.find("td")["headers"] == ["c1"]
    assert body.find("td", headers="c2")["rowspan"] == "1"
    assert [a["href"] for a in body.find(id="p1").find_all("a")] == [
        "https://example.com/x?y=1",
        "#sec",
        "other.html",
    ]
    assert body.find(id="p1")["lang"] == "en"


def test_sanitizing_clean_pdf_markup_changes_nothing_but_link_rel():
    out = sanitize_model_html(BDA_PAGE)
    soup = BeautifulSoup(out, "html.parser")
    for a in soup.find_all("a"):
        del a["rel"]
    assert _norm(str(soup)) == _norm(BDA_PAGE)


def test_page_builder_title_is_escaped(tmp_path):
    result = build_html_data(_result("<p>x</p>"), str(tmp_path), True)
    text = open(result["html_files"][0], encoding="utf-8").read()
    assert "<title>a&lt;b&gt;&amp;c</title>" in text


TABLE = (
    '<html><body><table><tr><th id="h" scope="col">Name</th><td>v</td></tr>'
    "</table></body></html>"
)


@pytest.mark.parametrize("method", ["replace_element", "update_element_content"])
def test_table_cell_replacement_keeps_cell_and_attributes(tmp_path, method):
    path = tmp_path / "t.html"
    path.write_text(TABLE, encoding="utf-8")
    updater = HTMLUpdater(str(path))
    new = '<th scope="row" headers="x y" colspan="2" rowspan="3" id="h">Name</th>'
    assert getattr(updater, method)("#h", new) is True
    th = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser").find("th")
    assert th is not None and th.text == "Name"
    assert th["scope"] == "row" and th["colspan"] == "2" and th["rowspan"] == "3"
    assert th["headers"] == ["x", "y"]
    assert BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser").find("td")


@pytest.mark.parametrize(
    "fragment, tag",
    [
        ('<td headers="a">x</td><td>y</td>', "td"),
        ("<tr><td>x</td></tr>", "tr"),
        ("<thead><tr><th>x</th></tr></thead>", "thead"),
        ("<caption>Totals</caption>", "caption"),
        ("<tbody><tr><td>x</td></tr></tbody>", "tbody"),
    ],
)
def test_table_part_fragments_are_kept(fragment, tag):
    out = BeautifulSoup(sanitize_model_html(fragment), "html.parser")
    assert out.find(tag) is not None
    assert out.find("table") is None  # the wrapper is removed again


def test_table_fragment_cannot_break_out_of_the_wrapper():
    out = sanitize_model_html(
        "<td>x</td></tr></tbody></table><p>out</p><script>1</script>"
    )
    assert "<script" not in out
    assert out == "" or "<p>" not in out.split("</table>")[0]


def test_table_fragment_attacks_are_stripped():
    out = sanitize_model_html(
        '<th scope="col" onclick="x()" style="a:b">h<script>1</script></th>'
    )
    assert "onclick" not in out and "style" not in out and "<script" not in out
    assert 'scope="col"' in out


@pytest.mark.parametrize(
    "attr, value",
    [
        ("onclick", "alert(1)"),
        ("onerror", "alert(1)"),
        ("style", "background:url(//evil)"),
        ("srcdoc", "<script>1</script>"),
        ("formaction", "https://evil.example"),
        ("action", "https://evil.example"),
        ("xlink:href", "javascript:alert(1)"),
        ("href", "javascript:alert(1)"),
        ("href", " JaVa\tScRiPt:alert(1)"),
        ("href", "data:text/html;base64,PHNjcmlwdD4="),
        ("href", "vbscript:x"),
    ],
)
def test_update_element_attribute_refuses_unsafe(tmp_path, attr, value):
    path = tmp_path / "a.html"
    path.write_text(
        '<html><body><a id="x" href="/ok">t</a></body></html>', encoding="utf-8"
    )
    updater = HTMLUpdater(str(path))
    assert updater.update_element_attribute("#x", attr, value) is False
    saved = path.read_text(encoding="utf-8").lower()
    assert "alert" not in saved and "evil" not in saved and "srcdoc" not in saved


def test_update_element_attribute_allows_accessibility_attributes(tmp_path):
    path = tmp_path / "a.html"
    path.write_text(
        '<html><body><a id="x" href="/ok">t</a><img id="i" src="a.png"></body></html>',
        encoding="utf-8",
    )
    updater = HTMLUpdater(str(path))
    assert updater.update_element_attribute("#x", "aria-label", "Open report")
    assert updater.update_element_attribute("#x", "href", "https://example.com/a")
    assert updater.update_element_attribute("#x", "href", "#top")
    assert updater.update_element_attribute("#x", "href", "page2.html")
    assert updater.update_element_attribute("#i", "alt", "A chart")
    assert updater.update_element_attribute(
        "#i", "src", "data:image/png;base64,iVBORw0KGgo="
    )
    assert updater.update_element_attribute("#x", "role", "button")
    saved = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
    assert saved.find(id="x")["aria-label"] == "Open report"
    assert saved.find(id="i")["alt"] == "A chart"


def test_data_url_only_on_img_src():
    png = "data:image/png;base64,iVBORw0KGgo="
    assert safe_attribute_value("img", "src", png) == png
    assert safe_attribute_value("a", "href", png) is None


def test_form_action_and_password_inputs_are_dropped():
    out = BeautifulSoup(
        sanitize_model_html(
            '<form action="https://evil.example/steal" method="post">'
            '<label for="p">Password</label><input id="p" type="password" name="p">'
            '<input type="text" name="t" aria-label="Name">'
            '<input type="file" name="f"><input type="hidden" name="h" value="1">'
            "</form>"
        ),
        "html.parser",
    )
    form = out.find("form")
    assert form is not None and not form.has_attr("action")
    assert "evil.example" not in str(out)
    inputs = out.find_all("input")
    assert all(i.get("type") not in ("password", "file", "hidden") for i in inputs)
    assert any(i.get("type") == "text" and i["aria-label"] == "Name" for i in inputs)


@pytest.mark.parametrize(
    "name",
    [
        "data-x onmouseover=alert(1) a",
        "data-x><img src=x onerror=alert(1)><p data-y",
        'data-x"onmouseover="alert(1)',
        "aria-label onclick=alert(1)",
        "data-x\nonmouseover",
        "data-x\t",
        " data-x",
        "data-",
        "aria-",
        "DATA-X ONMOUSEOVER=alert(1) A",
        "onclick",
        "ONCLICK",
    ],
)
def test_update_element_attribute_refuses_malformed_names(tmp_path, name):
    path = tmp_path / "a.html"
    path.write_text('<html><body><p id="x">t</p></body></html>', encoding="utf-8")
    updater = HTMLUpdater(str(path))
    assert updater.update_element_attribute("#x", name, "v") is False
    saved = path.read_text(encoding="utf-8").lower()
    assert (
        "alert" not in saved and "onmouseover" not in saved and "onerror" not in saved
    )
    assert "<img" not in saved


@pytest.mark.parametrize(
    "name", ["data-x", "DATA-Foo_1.bar", "aria-describedby", "ARIA-Label"]
)
def test_update_element_attribute_accepts_well_formed_prefixed_names(tmp_path, name):
    path = tmp_path / "a.html"
    path.write_text('<html><body><p id="x">t</p></body></html>', encoding="utf-8")
    updater = HTMLUpdater(str(path))
    assert updater.update_element_attribute("#x", name, "v") is True
    assert (
        BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser").find(id="x")[
            name.lower()
        ]
        == "v"
    )


@pytest.mark.parametrize(
    "tag", ["script", "iframe", "embed", "object", "link", "base", "form", "meta"]
)
@pytest.mark.parametrize("attr", ["src", "href", "action", "data", "xlink:href"])
def test_url_attributes_are_never_set_on_active_elements(tag, attr):
    assert safe_attribute_value(tag, attr, "https://example.com/a") is None
    assert safe_attribute_value(tag.upper(), attr, "/relative") is None


def test_update_element_attribute_refuses_src_on_script_and_iframe(tmp_path):
    path = tmp_path / "a.html"
    path.write_text(
        '<html><body><script id="s"></script><iframe id="f"></iframe><a id="a">t</a></body></html>',
        encoding="utf-8",
    )
    updater = HTMLUpdater(str(path))
    assert (
        updater.update_element_attribute("#s", "src", "https://evil.example/x.js")
        is False
    )
    assert (
        updater.update_element_attribute("#f", "src", "https://evil.example/") is False
    )
    assert "evil.example" not in path.read_text(encoding="utf-8")
    assert (
        updater.update_element_attribute("#a", "href", "https://example.com/") is True
    )
