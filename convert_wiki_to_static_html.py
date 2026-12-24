import argparse
import glob
import json
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape as xml_escape

# wiki page names may contain characters outside the console codepage (e.g. u+2010
# in RSopen); never let a diagnostic print kill the build over that
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(errors="replace")

SITE_URL = "https://www.geodms.nl"

# The sites that together form geodms.nl. The first entry is deployed at the
# domain root, the others in the subdirectory named by their baseurl.
# To add a wiki: add an entry here, create template/_config_<name>.yml with its
# title and baseurl, extend keep_files in template/_config.yml and (optionally)
# add a nav_external_links entry there so the main site links to it.
SITES = {
    "geodms": {
        "title": "GeoDMS",
        "wiki_git_url": "https://github.com/ObjectVision/GeoDMS.wiki.git",
        "baseurl": "",
    },
    "rsopen": {
        "title": "RSopen",
        "wiki_git_url": "https://github.com/ObjectVision/RSopen.wiki.git",
        "baseurl": "/rsopen",
    },
    "crisp": {
        "title": "CRISP",
        "wiki_git_url": "https://github.com/ObjectVision/CRISP.wiki.git",
        "baseurl": "/crisp",
    },
    "academy": {
        "title": "GeoDMS Academy",
        "wiki_git_url": "https://github.com/ObjectVision/GeoDMS_Academy.wiki.git",
        "baseurl": "/academy",
    },
}

# llms.txt groups the pages of these sites by their page tree, in sections named
# "<site title>: <name>": first the top-level pages without children and Home, then one section
# per top-level entry with children, then one per child of the category_parent entry (the
# categories of operators), and last every page that is in none of them. Every other site is
# one section in llms.txt.
LLMS_GROUPING = {
    "geodms": {
        "intro": "Introduction",
        "category_parent": "operator",  # the key of the tree entry whose children are the categories
        "category_prefix": "Operators",  # "GeoDMS: Operators: Aggregation functions"
        "rest": "Glossary and other pages",
    },
}

# Pages that no wiki holds: made elsewhere, published there as a file of a release, and served
# in a folder of a site. Key: the site and the folder; value: where the build takes the page.
EXTRA_PAGES = {
    ("rsopen", "stroomschema"): "https://github.com/ObjectVision/GeoDmsFlowChart/releases/download/pages/rsopen.html",
}

OUT_ROOT = "_out"
TEMPLATE_DIR = "template"
NAV_DIR = "nav"  # optional per-site page tree, overriding the wiki's own _Sidebar.md

# files that live in a wiki repository but are not pages of it, so they are not published
NOT_A_PAGE = {"claude.md", "agents.md", "readme.md"}

# Set by --preview: every site moves into that subdirectory of the domain, so a redesign can
# be looked at on the real server without touching the live site. Empty for a real build.
PREVIEW_PREFIX = ""

# IndexNow (https://www.indexnow.org/) lets us tell Bing, Yandex, Seznam and Naver which
# pages changed, without an account anywhere. The key is public by design: it is served at
# SITE_URL/<key>.txt to prove we control the site. Google does not use IndexNow.
INDEXNOW_KEY = "25c546cdc37b205474a8170f224fca70"
INDEXNOW_PAYLOAD_FILE = "indexnow-payload.json"  # outside _out, so it is not deployed

# where security researchers should report an issue, most preferred first (RFC 9116).
# Deliberately a url and not a mailto: the github security policy already routes to the
# right mailbox, and publishing an address here mostly attracts bounty-beggar spam.
SECURITY_CONTACTS = [
    "https://github.com/ObjectVision/GeoDMS/security/policy",
]

# github repo name -> site name, e.g. "RSopen" -> "rsopen", derived from the wiki urls
REPO_TO_SITE = {}
for _site_name, _site in SITES.items():
    _repo = _site["wiki_git_url"].rsplit("/", 1)[-1]
    if _repo.endswith(".wiki.git"):
        _repo = _repo[:-len(".wiki.git")]
    REPO_TO_SITE[_repo] = _site_name

CROSS_WIKI_LINK_RE = re.compile(
    r"https://github\.com/ObjectVision/("
    + "|".join(re.escape(r) for r in REPO_TO_SITE)
    + r")/wiki(?:/([^)\s\]]*))?"
)

def rewrite_cross_wiki_links(text:str, file_dicts_by_site:dict) -> str:
    # links to the github wiki of any site in SITES become links inside geodms.nl,
    # so the wikis can reference each other (and themselves) by their github url
    def replace(match):
        site_name = REPO_TO_SITE[match.group(1)]
        baseurl = SITES[site_name]["baseurl"]
        page = urllib.parse.unquote(match.group(2) or "").strip("/")
        if not page:
            return f"{SITE_URL}{baseurl}/"
        page_part, _, anchor_part = page.partition("#")
        anchor = f"#{anchor_part}" if anchor_part else ""
        key = page_part.replace(" ", "-").lower().replace("...", "-")
        if key == "home":
            return f"{SITE_URL}{baseurl}/{anchor}"
        if key not in file_dicts_by_site[site_name]:
            return match.group(0)  # page unknown in that wiki: keep the github link
        return f"{SITE_URL}{baseurl}/docs/{key}.html{anchor}"
    return CROSS_WIKI_LINK_RE.sub(replace, text)

# Images pasted straight into the github wiki editor end up on github's attachment CDN
# instead of in the wiki's images/ folder. Serving those from geodms.nl instead keeps the
# site self-contained: no dependency on github staying reachable and on its (signed,
# short-lived) urls, no visitor data leaking to github, and a strict img-src CSP can hold.
EXTERNAL_IMAGE_RE = re.compile(r"https://github\.com/user-attachments/assets/[0-9a-fA-F-]+")
EXTERNAL_IMAGE_DIR = "_external_images"   # download cache, outside template/
EXTERNAL_IMAGE_SUBDIR = "external"        # lands in assets/img/external/
CONTENT_TYPE_EXTENSIONS = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif",
    "image/webp": ".webp", "image/svg+xml": ".svg", "image/bmp": ".bmp",
}

def localize_external_images(text:str, baseurl:str) -> str:
    # download each external image once into EXTERNAL_IMAGE_DIR and point the markdown at
    # our own copy; on any failure the original url is kept so the page still renders
    def replace(match):
        url = match.group(0)
        image_id = url.rsplit("/", 1)[-1]
        existing = glob.glob(f"{EXTERNAL_IMAGE_DIR}/{image_id}.*")
        if existing:
            name = os.path.basename(existing[0])
            return f"{baseurl}/assets/img/{EXTERNAL_IMAGE_SUBDIR}/{name}"

        try:
            request = urllib.request.Request(url, headers={"User-Agent": "GeoDmsWikiToStaticHtml"})
            with urllib.request.urlopen(request, timeout=60) as response:
                content_type = (response.headers.get("Content-Type") or "").split(";")[0].strip()
                data = response.read()
        except Exception as e:
            print(f"external image {url} could not be downloaded ({e}), keeping the github url")
            return url

        extension = CONTENT_TYPE_EXTENSIONS.get(content_type)
        if not extension:
            print(f"external image {url} has unexpected type {content_type!r}, keeping the github url")
            return url

        os.makedirs(EXTERNAL_IMAGE_DIR, exist_ok=True)
        name = f"{image_id}{extension}"
        with open(f"{EXTERNAL_IMAGE_DIR}/{name}", "wb") as fn:
            fn.write(data)
        return f"{baseurl}/assets/img/{EXTERNAL_IMAGE_SUBDIR}/{name}"

    return EXTERNAL_IMAGE_RE.sub(replace, text)

# Images committed to a wiki live in <wiki>/images/ and are copied to assets/img/, with the
# whole tree lowercased. The pages point at them with a path relative to the wiki root,
# ![](images/GUI/treeview.png), which a browser resolves against the page url instead: from
# /docs/treeview.html that asks for /docs/images/GUI/treeview.png, which is not there. So the
# path has to be rewritten to where the image is really served from.
#
# This is not an edge case. It is how every wiki image is written, in markdown and in the few
# raw <img> tags; the [[images/...]] form that the wiki link rewriter below understands does
# not occur in any of the wikis at all.
WIKI_IMAGE_RE = re.compile(r'(!\[[^\]]*\]\(\s*|<img\b[^>]*?\bsrc=")(?:\./)?(images/[^)"\s]+)',
                           re.IGNORECASE)

# An image can also be committed next to the pages instead of in images/: ![](plot.png), which
# github finds in the wiki root just the same. build_site copies those to assets/img/ as well,
# so the path is rewritten to there. Only a path that names such a file is touched.
ROOT_IMAGE_RE = re.compile(r'(!\[[^\]]*\]\(\s*|<img\b[^>]*?\bsrc=")(?:\./)?([^)"\s:/#?][^)"\s:#?]*)(?=[)"\s])',
                           re.IGNORECASE)
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp"}


def rewrite_wiki_image_paths(text: str, baseurl: str, wiki_image_dict: dict) -> str:
    def replace(match):
        path = match.group(2)[len("images/"):].lower()
        return f"{match.group(1)}{baseurl}/assets/img/{path}"

    def replace_root(match):
        key = urllib.parse.unquote(match.group(2)).lower()
        if key not in wiki_image_dict:
            return match.group(0)
        return f"{match.group(1)}{baseurl}/assets/img/{key}"

    text = WIKI_IMAGE_RE.sub(replace, text)
    return ROOT_IMAGE_RE.sub(replace_root, text)

# [label](Page-name) and [label](Page-name#section): the plain markdown way to link to another
# page of the same wiki, next to [[Page name]]. Github resolves the target against the wiki,
# whatever its case and without an extension. On the site that page is docs/page-name.html, so
# a link left alone asks for /docs/Page-name and gets a 404. Only a relative target that names
# a page of this wiki is rewritten; an image, a download or an absolute url keeps its target.
# [[substr]](A, 3) is not such a link but a function call, so a label in double brackets is
# left to the wiki link rewriter.
RELATIVE_PAGE_LINK_RE = re.compile(r"(?<!!)(\[(?!\[)(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]\()"  # [label](
                                   r"(?:\./)?([^()\s#:/]+(?:\([^()\s]*\))?)"              # Page-name
                                   r"(#[^()\s]*)?\)")                                     # #section)


def rewrite_relative_page_links(text:str, wiki_file_dict:dict, link_prefix:str, baseurl:str, source:str) -> str:
    def replace(match):
        opening, target, anchor = match.group(1), match.group(2), match.group(3) or ""
        page = urllib.parse.unquote(target)
        if page.lower().endswith(".md"):
            page = page[:-len(".md")]
        key = page.replace(" ", "-").lower().replace("...", "-")  # same munging as the file names
        if key == "home":
            return f"{opening}{baseurl}/{anchor})"
        if key in wiki_file_dict:
            return f"{opening}{link_prefix}{key}.html{anchor})"
        if not os.path.splitext(page)[1]:
            print(f"[...]({target}) in {source} is not a page of this wiki")
        return match.group(0)

    lines = text.split("\n")
    in_code_fence = False
    for i, line in enumerate(lines):
        if line.lstrip().startswith(("```", "~~~")):
            in_code_fence = not in_code_fence
        elif not in_code_fence:
            lines[i] = RELATIVE_PAGE_LINK_RE.sub(replace, line)
    return "\n".join(lines)

# The link target may hold parentheses one level deep, as in wikipedia's Sampling_(statistics)
INLINE_MD_LINK_RE = re.compile(r"!?\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)")
WIKI_MD_LINK_RE = re.compile(r"\[\[(?:([^\]|]*)\|)?([^\]]*)\]\]")
HTML_TAG_RE = re.compile(r"<[^>]+>")
CODE_SPAN_RE = re.compile(r"(`+)(.+?)\1")
ESCAPED_CHAR_RE = re.compile(r"\\([\\`*_{}\[\]()#+\-.!|<>~])")
KEPT_RE = re.compile("\x01(\\d+)\x02")
EMPHASIS_STAR_RE = re.compile(r"\*(?=[^\s*])(.+?)(?<=[^\s*])\*")
EMPHASIS_UNDERSCORE_RE = re.compile(r"(?<!\w)_(?=[^\s_])(.+?)(?<=[^\s_])_(?!\w)")
NUMBERED_ITEM_RE = re.compile(r"^\d+[.)]\s")
LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+(.*)$")
CALL_RE = re.compile(r"^[\w.]+\s*\(.*\)$")
CODE_COMMENT_RE = re.compile(r"(?:^|\s)//.*$")
# a full stop ends a sentence when a space or the end follows; two or three dots do not. A
# question or exclamation mark ends one only before a capital or at the end, since in the
# syntax of iif, "condition ? then : else", the question mark is an operator.
SENTENCE_END_RE = re.compile(r"(?<!\.)\.(?!\.)(?=\s|$)|[?!](?=\s+[A-Z]|\s*$)")
# a superscript after a value is a power, e<sup>x</sup>; one in front of a word, as in
# <sup>e</sup>log, is not
SUPERSCRIPT_RE = re.compile(r"(?<=\S)<sup>(.*?)</sup>", re.IGNORECASE)
FIRST_HEADING_RE = re.compile(r"^#{1,6}\s", re.MULTILINE)
ABBREVIATION_RE = re.compile(r"\b(?:e\.g|i\.e|etc|cf|vs|resp|incl|approx|viz)$", re.IGNORECASE)
BREADCRUMB_LINK_RE = re.compile(r"\[\[[^\]]*\]\]|\[[^\]]*\]\([^)]*\)")
BREADCRUMB_TARGET_RE = re.compile(r"\[\[([^\]]*)\]\]|\[[^\]]*\]\(([^)\s]*)\)")

# What search engines and language models are told about a page. The meta description is the
# snippet that a search engine shows under the title, so it is kept to the length they show.
# llms.txt (https://llmstxt.org/) is read by language models and the agents built on them, for
# which the syntax of an operator matters more than a short line.
DESCRIPTION_MAX_LENGTH = 160
LLMS_MAX_SYNTAX_FORMS = 6  # syntax forms in the llms.txt entry of an operator; the page has the rest

def strip_markdown(text:str) -> str:
    # the text a reader sees: link labels instead of links, no emphasis and no tags. Code
    # spans and escaped characters are kept as they are written, and so is an asterisk that is
    # not emphasis, since in "a * b" or "a \* b" it is the multiplication.
    kept = []
    def keep(value):
        kept.append(value)
        return f"\x01{len(kept) - 1}\x02"
    text = CODE_SPAN_RE.sub(lambda m: keep(m.group(2)), text)
    text = ESCAPED_CHAR_RE.sub(lambda m: keep(m.group(1)), text)
    text = INLINE_MD_LINK_RE.sub(lambda m: m.group(1), text)
    text = WIKI_MD_LINK_RE.sub(lambda m: m.group(1) or m.group(2), text)
    text = SUPERSCRIPT_RE.sub(lambda m: "^" + m.group(1), text)
    text = HTML_TAG_RE.sub("", text)
    text = text.replace("**", "")
    text = EMPHASIS_STAR_RE.sub(lambda m: m.group(1), text)
    text = EMPHASIS_UNDERSCORE_RE.sub(lambda m: m.group(1), text)
    text = KEPT_RE.sub(lambda m: kept[int(m.group(1))], text)
    return " ".join(text.split())

def shorten(text:str, max_length:int) -> str:
    if len(text) > max_length:
        text = text[:max_length].rsplit(" ", 1)[0] + "…"
    return text

def is_breadcrumb_line(line:str) -> bool:
    # The line above the text of an operator page that says where the page belongs, such as
    # "*[[Relational functions]] union_data*": it starts in italics, holds a link and is not a
    # sentence. Its length says nothing: the one of join_equal_values_uint8_16_32_64 names
    # four operators. A dot inside a name (gdal.vect) or an ellipsis (combine_rel, ...) is no
    # full stop. The overview pages of the geometric operators open with "Back to [[Geometric
    # functions]]" instead, which is the same thing, and pages of the Dutch RSopen wiki with
    # "Terug naar [[Effectmodules en indicatoren]]".
    s = line.strip()
    italic = s.startswith(("*", "_")) and not s.startswith(("* ", "**", "_ ", "__"))
    if not italic and not s.lower().startswith(("back to ", "terug naar ")):
        return False
    if not BREADCRUMB_LINK_RE.search(s):
        return False
    return not SENTENCE_END_RE.search(strip_markdown(s))

def extract_description(md_text:str, max_length:int=DESCRIPTION_MAX_LENGTH) -> str:
    # first real paragraph of the page, markdown stripped: becomes the meta description (the
    # snippet text search engines show). Lists are skipped, numbered or not, and so is a
    # leading breadcrumb, in favour of the paragraph after it: a first line of the form of
    # is_breadcrumb_line, or any paragraph without a full stop that is shorter than 30
    # characters or has " > " in it ("Network functions > Impedance functions > ..."). A page
    # that has nothing else gets no description, so that a search engine shows the one of the
    # site instead of the breadcrumb.
    paragraphs = []
    current = []
    in_code_fence = False
    for line in md_text.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            in_code_fence = not in_code_fence
        skip = (not stripped or in_code_fence
                or stripped.startswith(("#", "|", "!", "```", "~~~", "---", "<", ">", "- ", "* "))
                or NUMBERED_ITEM_RE.match(stripped))
        if skip:
            if current:
                paragraphs.append(current)
                current = []
                if len(paragraphs) >= 3:
                    break
            continue
        current.append(stripped)
    if current:
        paragraphs.append(current)

    text = ""
    for index, lines in enumerate(paragraphs):
        candidate = strip_markdown(" ".join(lines))
        if not candidate:
            continue
        is_breadcrumb = "." not in candidate and (" > " in candidate or len(candidate) < 30)
        if index == 0 and len(lines) == 1 and is_breadcrumb_line(lines[0]):
            is_breadcrumb = True
        if not is_breadcrumb:
            text = candidate
            break
    return shorten(text, max_length) if max_length else text

def page_section(md_text:str, name:str):
    # the text under the heading "## <name>", up to the next heading of level one or two;
    # None when the page has no such section
    match = re.search(rf"^##\s*{re.escape(name)}\s*$(.*?)(?=^#{{1,2}}\s|\Z)", md_text,
                      re.MULTILINE | re.IGNORECASE | re.DOTALL)
    return match.group(1) if match else None

def join_form(kind:str, parts:list) -> str:
    # one syntax form from the lines it was written on: a call in a code block over several
    # lines, or a list item "discrete_alloc(" followed by an item per argument
    if kind == "code":
        text = re.sub(r"\(\s+", "(", " ".join(parts))
        text = re.sub(r"\s+\)", ")", text)
    else:
        text = parts[0]
        for part in parts[1:]:
            text += part if text.endswith("(") or part.startswith(")") else ", " + part
    # the "; " between the forms ends a statement or an item; an ellipsis stays
    return re.sub(r"(?<!\.)\.$", "", text.rstrip(" ;,"))

def syntax_forms(section:str) -> list:
    # what a reader writes: each top-level item of the list, numbered or not, and each
    # statement of a code block. A sentence between them explains a form and a nested item
    # qualifies one, so neither is a form itself, except for an item that continues the
    # argument list of an item whose parenthesis is still open. A section without a list or a
    # code block, such as the one of round, which reads "round(*a*)", has its forms as lines
    # of their own that are a call.
    forms, calls = [], []
    pending = None  # (kind, lines) of a form whose parentheses are still open
    in_code_fence = False

    def finish(force=False):
        nonlocal pending
        if pending:
            text = " ".join(pending[1])
            if force or text.count("(") <= text.count(")"):
                form = join_form(*pending)
                if form:
                    forms.append(form)
                pending = None

    for line in section.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            finish(force=True)
            in_code_fence = not in_code_fence
            continue
        if in_code_fence:
            code = CODE_COMMENT_RE.sub("", stripped).strip()
            if code:
                pending = (pending or ("code", []))
                pending[1].append(code)
                finish()
            continue
        if len(line) - len(line.lstrip()) > 1:
            if pending and stripped:
                item = LIST_ITEM_RE.match(stripped)
                pending[1].append(strip_markdown(item.group(1) if item else stripped).rstrip(" ,"))
                finish()
            continue
        finish(force=True)
        item = LIST_ITEM_RE.match(stripped)
        if item:
            form = strip_markdown(item.group(1))
            if form:
                pending = ("list", [form])
                finish()
        elif stripped:
            line_text = strip_markdown(stripped)
            if CALL_RE.match(line_text):
                calls.append(line_text)
    finish(force=True)
    return forms or calls

def first_sentence(section:str) -> str:
    # the sentence a section opens with, whether it opens with a paragraph or with a list
    block = []
    in_code_fence = False
    for line in section.split("\n"):
        stripped = line.strip()
        if stripped.startswith(("```", "~~~")):
            if block:
                break
            in_code_fence = not in_code_fence
            continue
        if in_code_fence:
            continue
        if not stripped or stripped.startswith(("|", "!", "<", ">", "#")):
            if block:
                break
            continue
        item = LIST_ITEM_RE.match(stripped)
        if item:
            if block:
                break
            block = [item.group(1)]
            continue
        block.append(stripped)
    return cut_first_sentence(strip_markdown(" ".join(block)))

def cut_first_sentence(text:str) -> str:
    for end in SENTENCE_END_RE.finditer(text):
        if not ABBREVIATION_RE.search(text[:end.start()]):
            return text[:end.end()]
    return text

def describe_page(md_text:str):
    # Returns the meta description of a page and its description in llms.txt. A page with a
    # "## syntax" section documents an operator or a function. Its meta description is then
    # the first sentence of "## definition", or of "## description" when that is missing, and
    # its llms.txt entry starts with the syntax, which is what a language model needs to write
    # an expression, followed by that sentence in full. A page that has a paragraph of its own
    # above its first heading, besides the breadcrumb, opens with what its author wants said
    # first, such as "The unprefixed name overlay_polygon is not an operator: ...". That
    # paragraph stays its meta description, and its first sentence follows the syntax.
    description = extract_description(md_text)
    syntax = page_section(md_text, "syntax")
    if syntax is None:
        return description, description
    intro = extract_description(FIRST_HEADING_RE.split(md_text, 1)[0], max_length=None)
    sentence = cut_first_sentence(intro) if intro else ""
    if not intro:
        for name in ("definition", "description"):
            section = page_section(md_text, name)
            if section:
                sentence = first_sentence(section)
                if sentence:
                    break
        if sentence:
            description = shorten(sentence, DESCRIPTION_MAX_LENGTH)
        else:
            sentence = description

    forms = syntax_forms(syntax)
    shown = forms[:LLMS_MAX_SYNTAX_FORMS]
    llms_description = "; ".join(shown)
    if len(forms) > len(shown):
        llms_description += f"; {len(forms) - len(shown)} more forms on the page"
    if llms_description and sentence:
        separator = " " if llms_description.endswith(".") else ". "
        llms_description += separator + sentence
    elif sentence:
        llms_description = sentence
    return description, llms_description

def breadcrumb_targets(md_text:str) -> list:
    # the keys of the pages that the breadcrumb of a page names, in the order of the line, from
    # "*[[Relational functions]] union_data*", from a breadcrumb written with markdown links,
    # "*[Geometric functions](Geometric-functions) bp_union*", and from "Back to [[...]]"
    first = next((line.strip() for line in md_text.split("\n") if line.strip()), "")
    if not is_breadcrumb_line(first):
        return []
    keys = []
    for match in BREADCRUMB_TARGET_RE.finditer(first):
        if match.group(1) is not None:
            _, _, key = get_filename_key_from_md_link(match.group(0))
        else:
            target = urllib.parse.unquote(match.group(2))
            if ":" in target:
                continue  # an url, not a page of this wiki
            key = target.replace(" ", "-").lower().replace("...", "-")
        key = key.partition("#")[0] or key
        if key:
            keys.append(key)
    return keys

def is_table_delimiter_row(line:str) -> bool:
    stripped = line.strip()
    return bool(stripped) and set(stripped) <= set("|-: ") and "-" in stripped and "|" in stripped

def insert_blank_line_before_tables(text:str) -> str:
    # github renders a table that directly follows a paragraph, kramdown needs a
    # blank line in between (otherwise the table collapses into the paragraph)
    lines = text.split("\n")
    out = []
    in_code_fence = False
    for i, line in enumerate(lines):
        stripped = line.lstrip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code_fence = not in_code_fence
        if (not in_code_fence and i + 1 < len(lines)
                and "|" in line and not is_table_delimiter_row(line)
                and is_table_delimiter_row(lines[i + 1])
                and out and out[-1].strip() and "|" not in out[-1]):
            out.append("")
        out.append(line)
    return "\n".join(out)

# <details> or <details class="x">, unless it already says markdown=, optionally followed by
# its <summary> on the same line
DETAILS_RE = re.compile(r"<details(?![^>]*\bmarkdown=)([^>]*)>[ \t]*(<summary\b[^>]*>.*?</summary>)?",
                        re.IGNORECASE | re.DOTALL)


def enable_markdown_in_details(text:str) -> str:
    # Same problem as the tables above: github renders the markdown inside a <details> block,
    # kramdown treats a block-level html element as raw html and passes its content straight
    # through, so bullets, bold and links come out as literal asterisks and brackets on one
    # long line. markdown="1" tells kramdown to parse the contents after all. The <summary>
    # moves to its own line, because what kramdown parses is what follows the opening tag.
    def replace(match):
        opening = f'<details markdown="1"{match.group(1)}>'
        return f"{opening}\n{match.group(2)}" if match.group(2) else opening
    return DETAILS_RE.sub(replace, text)


def rmtree_force(path):
    # git clones contain read-only files that a plain rmtree cannot delete on Windows
    def make_writable(func, p, exc_info):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    if not os.path.isdir(path):
        return
    try:
        shutil.rmtree(path, onexc=lambda func, p, exc: make_writable(func, p, exc))
    except TypeError:  # Python < 3.12 has onerror instead of onexc
        shutil.rmtree(path, onerror=make_writable)

def lowercase_tree(root):
    # rename all files and directories below root to lowercase, deepest first
    for dir_path, dir_names, file_names in os.walk(root, topdown=False):
        for name in file_names + dir_names:
            lower_name = name.lower()
            if name != lower_name:
                os.rename(os.path.join(dir_path, name), os.path.join(dir_path, lower_name))

def make_key_from_md_filename(filename):
    base_filename =os.path.splitext(os.path.basename(filename))[0]
    key_filename = os.path.splitext(os.path.basename(filename).replace(" ", "-"))[0].lower()
    key_filename = key_filename.replace("...", "-")
    dir_name = os.path.dirname(filename)
    dir_name = dir_name.replace("\\", "/")
    dir_name = dir_name.replace("_site", "")
    return (base_filename, key_filename, dir_name)

def get_filename_key_from_md_link(md_link:str, link_open:str="[[", link_close:str="]]") -> str:
    new_md_link = md_link.replace(link_open, "")
    new_md_link = new_md_link.replace(link_close, "")
    new_md_link = new_md_link.replace("++", "--")
    new_md_link = new_md_link.replace(" + ", "---")

    split_md_link = new_md_link.split("|")
    link_alias = ""
    if len(split_md_link) > 1:
        link_alias = split_md_link[0]

    final_link = split_md_link[-1]

    key_raw = final_link
    key = final_link.replace(" ", "-")
    key = key.lower().replace("...", "-")  # same munging as make_key_from_md_filename

    if link_alias and link_alias[-1] == "\\":
        link_alias = link_alias[0:-1]

    return link_alias, key_raw, key

def find_all_internal_markdown_links(text:str):
    return re.findall(r"\[\[[^\[\]\v]+\]\]",text)

def find_all_external_markdown_links(text:str):
    return re.findall(r"\[[^\[\]\v]+\]",text)

def nav_parent_title(parent, wiki_file_dict):
    # just-the-docs matches a child to its parent on the parent's title, so this has to be the
    # title the parent page actually gets: the one from its file name. Taking it from the
    # sidebar text instead loses to any difference in case, which is how the four pages under
    # [[Data Source]] fell out of a tree whose page is called Data-source.md.
    if not parent:
        return ""
    parent_file = wiki_file_dict.get(parent[0]) if wiki_file_dict else None
    if parent_file:
        return os.path.splitext(os.path.basename(parent_file))[0].replace("-", " ")
    return parent[1].replace("-", " ")  # a generated section heading has no file


def generate_md_header(base_name:str, name:str, parent_title:str, level:int, has_children:bool, is_in_navigation:bool, description:str=""):
    display_name = base_name.replace("-", " ")

    # The title and the parent are quoted like the description. Unquoted, YAML reads the title
    # of the page "#" as a comment and that of "null" as no value, and a parent that ends in a
    # colon, such as the RSopen section "Allocatieprocedure per sector:", fails the whole
    # front matter, so that Jekyll renders the page without its layout.
    header  = "---\n"
    header += f"title: {json.dumps(display_name, ensure_ascii=False)}\n"
    header += f"layout: default\n"
    if description:
        header += f"description: {json.dumps(description, ensure_ascii=False)}\n"

    if has_children:
        header += "has_children: true\n"
        header += "nav_fold : true\n"

    if parent_title:
        header += f"parent: {json.dumps(parent_title, ensure_ascii=False)}\n"

    # the landing page is reached from the site name above the tree, so it does not need a
    # line of its own in it as well
    if name == "home" or not is_in_navigation:
        header += "nav_exclude: true\n"
    else:
        header += f"nav_order: {level}\n"


    header += "---\n"

    return header

def read_site_title(site_name:str) -> str:
    # the per-site overlay wins, e.g. "RSopen (RuimteScanner)" over the plain "GeoDMS"
    for config in (f"{TEMPLATE_DIR}/_config_{site_name}.yml", f"{TEMPLATE_DIR}/_config.yml"):
        if not os.path.isfile(config):
            continue
        with open(config, encoding="utf-8") as fn:
            match = re.search(r"^title:\s*(.+?)\s*$", fn.read(), re.M)
        if match:
            return match.group(1).strip('"\'')
    return ""


def clean_md_file(md_fn_raw, md_fldr_out, wiki_file_dict, wiki_image_dict, navigation_structure, baseurl="", all_file_dicts=None, site_title=""):
    base_name, name, dir_name = make_key_from_md_filename(md_fn_raw)
    display_name = base_name.replace("-", " ")

    # A github wiki has to call its landing page Home, which is a name for the file and not
    # for the page. On the site it is the site itself: that is the better <title> in a search
    # result, and it keeps "Home" out of the left column, where the heading above the tree
    # already links there.
    if name == "home" and site_title:
        display_name = site_title

    is_in_navigation = name in navigation_structure
    parent, level, has_children = ["", 0, False]
    if (is_in_navigation):
        parent, level, has_children = navigation_structure[name]

    with open(md_fn_raw, "r", encoding="utf-8") as fn:
        names_with_big_tables_and_sup = {"value-type":True, "null":True}

        text = fn.read()

        cleaned_text = insert_blank_line_before_tables(text)
        cleaned_text = enable_markdown_in_details(cleaned_text)
        cleaned_text = localize_external_images(cleaned_text, baseurl)
        cleaned_text = rewrite_wiki_image_paths(cleaned_text, baseurl, wiki_image_dict)
        if all_file_dicts:
            cleaned_text = rewrite_cross_wiki_links(cleaned_text, all_file_dicts)

        # the landing page is built at the site root, one level above the pages it links to
        link_prefix = "docs/" if name == "home" else ""
        cleaned_text = rewrite_relative_page_links(cleaned_text, wiki_file_dict, link_prefix, baseurl, md_fn_raw)

        links = find_all_internal_markdown_links(cleaned_text)

        if (name in names_with_big_tables_and_sup):
            cleaned_text = cleaned_text.replace("<sup>", "")
            cleaned_text = cleaned_text.replace("</sup>", "")

        for link in links:
            link_alias, key_raw, key = get_filename_key_from_md_link(link)
            # [[alias|page#section]] links to a heading; keys STARTING with '#'
            # (the geodms '#' operator page) are kept whole
            page_key, _, anchor_part = key.partition("#")
            anchor = ""
            if page_key:
                key = page_key
                if anchor_part:
                    anchor = f"#{anchor_part}"
            key_is_in_files = key in wiki_file_dict
            key_is_in_images = key in wiki_image_dict

            if key_is_in_files:
                # [[attribute]] -> [attribute](docs/attribute)
                if not link_alias:
                    # Without an explicit alias the label is the target page's own title, not
                    # its slug: [[modelstructuur-op-hoofdlijnen]] has to read "Modelstructuur
                    # op hoofdlijnen". Taking it from the target file keeps the author's
                    # capitalisation and leaves a real hyphen (u+2010) in the name alone.
                    target = os.path.splitext(os.path.basename(wiki_file_dict[key]))[0]
                    link_alias = target.replace("-", " ")
                if key == "home":
                    # Home is built as the site root, so there is no docs/home.html to link to
                    cleaned_text = cleaned_text.replace(link, f"[{link_alias}]({baseurl}/{anchor})")
                else:
                    cleaned_text = cleaned_text.replace(link, f"[{link_alias}]({link_prefix}{key}.html{anchor})")
            elif key_is_in_images:
                # [[images/GUI/qt.png]] -> ![qt](<baseurl>/assets/img/GUI/qt.png)
                filename, ext = os.path.splitext(key)
                image_name = pathlib.Path(filename).stem + ext

                mid_path = key.replace("images/", "")
                mid_path = mid_path.replace(image_name, "")

                cleaned_text = cleaned_text.replace(link, f"![{link_alias}]({baseurl}/assets/img/{mid_path}{image_name})")
            else:
                print(f"{link} {key} {md_fn_raw} is not in dict")
    description, llms_description = describe_page(cleaned_text)
    header = generate_md_header(display_name, name, nav_parent_title(parent, wiki_file_dict),
                                level, has_children, is_in_navigation, description)
    # The page title is added as the h1, except when the wiki page already opens with one:
    # the RSopen home page did, and ended up with "Home" above "RSopen (RuimteScanner 2.0)".
    if cleaned_text.lstrip().startswith("# "):
        cleaned_text = f"{header}{cleaned_text}"
    else:
        cleaned_text = f"{header}# **{display_name}**\n{cleaned_text}"
    output_filename = f"{md_fldr_out}/{name}.md"
    with open(output_filename, "w", encoding="utf8") as f:
        f.write(cleaned_text)


    return {"output_filename": output_filename, "key": name, "title": display_name, "description": description,
            "llms_description": llms_description, "breadcrumb": breadcrumb_targets(text)}

def clean_html_files(html_folder:str, baseurl:str=""):
    html_files = glob.glob(f"{html_folder}/**/*.html", recursive=True)
    for html_file in html_files:
        clean_html_file(html_file, baseurl=baseurl)

def clean_html_file(html_fn_raw:str, convert_paths_for_local_use:bool=False, remove_jekyll_header_part=False, baseurl:str=""):
    text = ""
    with open(html_fn_raw, "r", encoding="utf-8") as fn:
        text = fn.read()

    prefix = "../"
    is_index_page = os.path.basename(html_fn_raw) == "index.html"
    if is_index_page:
        prefix = ""

    if (convert_paths_for_local_use):
        text = text.replace('<a href="/"', f'<a href="{prefix}index.html"')
        text = text.replace("/assets", f"{prefix}assets")
        text = text.replace("..../assets", f"../assets")
        text = text.replace("/docs", f"docs")
        if not is_index_page:
            text = text.replace("docs/", f"")

    # The page tree used to be forced open by marking every item active, which put some two
    # hundred links on screen at once and left no shape to see. It is collapsed now: the
    # theme opens the branch the current page is in, which is what a reader needs.
    text = text.replace(f'{baseurl}/favicon.ico', f'{prefix}favicon.ico')

    if remove_jekyll_header_part:
        # note: this drops the canonical url and meta description, which search
        # engines use; the deployed site keeps them (remove_jekyll_header_part=False)
        jekyll_header_start = text.find("<!-- Begin Jekyll SEO tag v2.8.0 -->")
        jekyll_header_end = text.find("<!-- End Jekyll SEO tag -->")

        if not jekyll_header_start == -1 and not jekyll_header_end == -1:
            text = text[0:jekyll_header_start] + text[jekyll_header_end+28:]

    with open(html_fn_raw, "w", encoding="utf-8") as fn:
        fn.write(text)

def get_number_of_leading_spaces(line:str) -> int:
    number_of_spaces = 0
    for c in line:
        if c != " ":
            break
        number_of_spaces+=1
    return number_of_spaces

SECTION_LINE_RE = re.compile(r"^\s*[-*]\s+(\S.*?)\s*$")


def find_extra_page(url:str):
    # the (site, folder) of EXTRA_PAGES that this url leads to, or None
    for site_name, folder in EXTRA_PAGES:
        baseurl = SITES[site_name]["baseurl"].removeprefix(PREVIEW_PREFIX)
        if url.rstrip("/") == f"{SITE_URL}{baseurl}/{folder}":
            return (site_name, folder)
    return None

def get_navigation_structure_from_sidebar(sidebar_fn:str):
    # returns (navigation_structure, sections, extra_links). sections maps the key of a heading
    # without a page of its own to its title, and extra_links the key of a link to a page of
    # EXTRA_PAGES to its title and that page; both get a generated stub page, see build_site
    navigation_structure = {}
    sections = {}
    extra_links = {}
    previous_level = -1
    previous_parent = None
    parent_stack = []
    with open(sidebar_fn, encoding="utf-8") as f:
        lines = f.readlines()
        for level, line in enumerate(lines):
            level+=1
            if not line:
                continue
            if not "*" in line and not "-" in line:
                continue

            leading_spaces = get_number_of_leading_spaces(line)
            internal_links = find_all_internal_markdown_links(line)
            external_links = find_all_external_markdown_links(line)

            key = None
            if not internal_links and not external_links:
                # a list item that is plain text is a grouping heading, e.g. "- Annex". It
                # used to be dropped, which left its children at the top level.
                section = SECTION_LINE_RE.match(line)
                if not section:
                    continue
                # A colon that ends the heading, as in "Allocatieprocedure per sector:" of
                # RSopen, is punctuation and not part of its name. In the name of its stub
                # page it made Windows, where the site is built, write an alternate data
                # stream instead of the file, so that the page and the six pages under it
                # were missing from the menu and llms.txt linked a page that does not exist.
                raw_key = section.group(1).strip().rstrip(":").rstrip()
                key = raw_key.replace(" ", "-").lower()
                sections[key] = raw_key
            elif internal_links:
                link_alias, raw_key, key = get_filename_key_from_md_link(internal_links[0])
            else:
                # [text](target): a wiki page link takes its key from the target,
                # so text and page name may differ; http links keep the old
                # text-derived key (they have no page anyway)
                md_page_link = re.match(r".*\[([^\]\v]+)\]\(([^)\s]+)\)", line)
                if md_page_link and not md_page_link.group(2).startswith("http"):
                    target = md_page_link.group(2)
                    raw_key = target
                    key = target.replace(" ", "-").lower().replace("...", "-")
                else:
                    link_alias, raw_key, key = get_filename_key_from_md_link(external_links[0], "[", "]")
                    extra_page = find_extra_page(md_page_link.group(2)) if md_page_link else None
                    if extra_page:
                        extra_links[key] = (raw_key, extra_page)

            # The stack holds [item, indent-of-its-children]. Unwind to this line's own level
            # first: dedenting by two levels at once used to pop only one, which handed the
            # next top-level entry the parent of the branch it had just left.
            while parent_stack and parent_stack[-1][1] > leading_spaces:
                parent_stack.pop()

            if leading_spaces > previous_level and previous_parent:
                parent_stack.append([previous_parent, leading_spaces])

            parent = parent_stack[-1][0] if parent_stack else None

            navigation_structure[key] = [parent, level, False]
            if parent:
                navigation_structure[parent[0]][2] = True

            previous_parent = [key,raw_key]
            previous_level = leading_spaces

    return navigation_structure, sections, extra_links

def generate_sitemap(output_fn):
    site_html_files = sorted(glob.glob(f"{OUT_ROOT}/**/*.html", recursive=True))
    with open(output_fn, "w", encoding="utf-8") as fn:
        for f in site_html_files:
            rel_page = os.path.relpath(f, OUT_ROOT).replace("\\", "/")
            fn.write(f"{SITE_URL}/{rel_page}\n")
    return

def generate_sitemap_xml(pages, output_fn):
    # like sitemap.txt but with the last wiki-commit date per page, so crawlers
    # can prioritize what to recrawl
    with open(output_fn, "w", encoding="utf-8") as fn:
        fn.write('<?xml version="1.0" encoding="UTF-8"?>\n')
        fn.write('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n')
        for page in sorted(pages, key=lambda p: p["url"]):
            fn.write(f"  <url>\n    <loc>{xml_escape(page['url'])}</loc>\n")
            if page.get("lastmod"):
                fn.write(f"    <lastmod>{page['lastmod']}</lastmod>\n")
            fn.write("  </url>\n")
        fn.write("</urlset>\n")

def generate_indexnow(pages, out_root:str, changed_within_days:int, submit_all:bool):
    # key file, served from the site root, and the payload the workflow posts after deploy
    with open(f"{out_root}/{INDEXNOW_KEY}.txt", "w", encoding="utf-8") as fn:
        fn.write(INDEXNOW_KEY)

    if submit_all:
        urls = [p["url"] for p in pages]
    else:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=changed_within_days)).strftime("%Y-%m-%d")
        urls = [p["url"] for p in pages if p.get("lastmod") and p["lastmod"] >= cutoff]

    payload = {
        "host": SITE_URL.split("//", 1)[-1],
        "key": INDEXNOW_KEY,
        "keyLocation": f"{SITE_URL}/{INDEXNOW_KEY}.txt",
        "urlList": sorted(urls),
    }
    with open(INDEXNOW_PAYLOAD_FILE, "w", encoding="utf-8") as fn:
        json.dump(payload, fn, indent=1)
    print(f"indexnow: {len(urls)} url(s) queued in {INDEXNOW_PAYLOAD_FILE}")

def generate_security_txt(output_fn):
    # https://www.rfc-editor.org/rfc/rfc9116 — Expires is mandatory and should be under a
    # year away. Pinned to the first of this month next year rather than to now plus 365
    # days: the date then only moves once a month instead of every build, and a day on which
    # no wiki page changed uploads nothing at all. It cannot go stale while the site is still
    # being rebuilt either way.
    now = datetime.now(timezone.utc)
    expires = datetime(now.year + 1, now.month, 1, tzinfo=timezone.utc)
    os.makedirs(os.path.dirname(output_fn), exist_ok=True)
    with open(output_fn, "w", encoding="utf-8") as fn:
        for contact in SECURITY_CONTACTS:
            fn.write(f"Contact: {contact}\n")
        fn.write(f"Expires: {expires.strftime('%Y-%m-%dT%H:%M:%SZ')}\n")
        fn.write("Preferred-Languages: nl, en\n")
        fn.write(f"Canonical: {SITE_URL}/.well-known/security.txt\n")

def llms_sections(site_name:str, site_pages:list, navigation_structure:dict) -> list:
    # The sections of a site in llms.txt, as (heading, pages). A site in LLMS_GROUPING follows
    # its page tree, so that a reader who knows what to calculate but not which operator does
    # it finds the operators of one kind together. An operator page is not in the tree itself;
    # it goes with the category that its breadcrumb names, or with the page that names one, and
    # a page whose breadcrumb leads to a page of the tree goes where that page is. Any other
    # site is one section, in the order of the urls.
    title = SITES[site_name]["title"]
    grouping = LLMS_GROUPING.get(site_name)
    if not grouping:
        return [(title, sorted(site_pages, key=lambda p: p["url"]))]

    nav = navigation_structure
    by_key = {p["key"]: p for p in site_pages}
    categories = [k for k, (parent, _, _) in nav.items() if parent and parent[0] == grouping["category_parent"]]
    tops = [k for k, (parent, _, has_children) in nav.items() if not parent and has_children]
    intro, rest = ("intro", None), ("rest", None)

    def tree_group(key):
        chain = [key]
        while nav[chain[-1]][0] and nav[chain[-1]][0][0] in nav and nav[chain[-1]][0][0] not in chain:
            chain.append(nav[chain[-1]][0][0])
        for k in chain:
            if k in categories:
                return ("category", k)
        return ("top", chain[-1]) if chain[-1] in tops else intro

    def breadcrumb_group(key, seen):
        targets = by_key[key]["breadcrumb"] if key in by_key else []
        for t in targets:
            if t in categories:
                return ("category", t)
        for t in targets:
            if t in nav:
                return tree_group(t)
        for t in targets:
            if t in by_key and t not in seen:
                return breadcrumb_group(t, seen | {t})
        return None

    groups = {}
    for page in site_pages:
        key = page["key"]
        if key == "home":
            group = intro
        elif key in nav:
            group = tree_group(key)
        else:
            group = breadcrumb_group(key, {key}) or rest
        groups.setdefault(group, []).append(page)

    def heading(key):
        return by_key[key]["title"] if key in by_key else key
    def tree_order(page):  # Home, then the order of the tree, then the url
        key = page["key"]
        return (key != "home", nav[key][1] if key in nav else float("inf"), page["url"])

    names = [(intro, grouping["intro"])]
    names += [(("top", k), heading(k)) for k in sorted(tops, key=lambda k: nav[k][1])]
    names += [(("category", k), f"{grouping['category_prefix']}: {heading(k)}")
              for k in sorted(categories, key=lambda k: nav[k][1])]
    names += [(rest, grouping["rest"])]
    return [(f"{title}: {name}", sorted(groups[group], key=tree_order))
            for group, name in names if groups.get(group)]

def generate_llms_txt(pages, output_fn, dicts_by_site):
    # https://llmstxt.org/: a markdown index of the documentation, as a clean
    # entry point for llm crawlers
    with open(output_fn, "w", encoding="utf-8") as fn:
        fn.write("# geodms.nl documentation\n\n")
        fn.write("> GeoDMS is an open-source platform for building large, fast and transparent "
                 "spatial models. This site documents GeoDMS itself and models built with it. "
                 "The content is converted from the project github wikis; every page listed "
                 "below is plain static html.\n\n")
        fn.write("The GeoDMS pages are grouped as in the menu of the site, with a section per "
                 "category of operators. The entry of an operator or function starts with its "
                 "syntax, followed by the first sentence of its definition.\n")
        for site_name in SITES:
            site_pages = [p for p in pages if p["site"] == site_name]
            if not site_pages:
                continue
            navigation_structure = dicts_by_site[site_name][3]
            for heading, section_pages in llms_sections(site_name, site_pages, navigation_structure):
                fn.write(f"\n## {heading}\n\n")
                for page in section_pages:
                    text = page.get("llms_description", page["description"])
                    description = f": {text}" if text else ""
                    fn.write(f"- [{page['title']}]({page['url']}){description}\n")

def ensure_wiki(site_name:str, reclone_wiki:bool=True):
    wiki_dir = f"wikis/{site_name}"
    if reclone_wiki:
        rmtree_force(wiki_dir)
    if not os.path.isdir(wiki_dir):
        os.makedirs("wikis", exist_ok=True)
        # blob:none: current files plus the full commit history (for sitemap
        # lastmod dates) without downloading any historic file contents
        subprocess.run(["git", "clone", "--filter=blob:none", SITES[site_name]["wiki_git_url"], wiki_dir], check=True)

def collect_last_modified(wiki_dir:str) -> dict:
    # last commit date (yyyy-mm-dd) per file, repo-relative posix paths; one git
    # log pass, newest first, so the first date seen per file wins. Empty on a
    # shallow clone: every file then just reports the single visible commit.
    result = {}
    log = subprocess.run(["git", "-C", wiki_dir, "-c", "core.quotepath=false", "log", "--format=\x01%cs", "--name-only"],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if log.returncode != 0:
        return result
    current_date = None
    for line in log.stdout.splitlines():
        if line.startswith("\x01"):
            current_date = line[1:]
            continue
        line = line.strip()
        if line and current_date and line not in result:
            result[line] = current_date
    return result

def collect_site_dicts(site_name:str):
    # returns (wiki_md_files, wiki_file_dict, wiki_image_dict, navigation_structure, sections, extra_links)
    wiki_dir = f"wikis/{site_name}"

    wiki_image_dict = {}
    if os.path.isdir(f"{wiki_dir}/images"):
        wiki_image_files = glob.glob(f"{wiki_dir}/images/**", recursive=True)
        for file in wiki_image_files:
            base_name, name, dir_name = make_key_from_md_filename(file)
            if not name:
                continue

            name = file.replace("\\", "/").replace(f"{wiki_dir}/images/", "")
            name = "images/" + name

            wiki_image_dict[name.lower()] = file

    # images kept outside images/, keyed on their path from the wiki root, see ROOT_IMAGE_RE
    for file in glob.glob(f"{wiki_dir}/**/*", recursive=True):
        rel_path = os.path.relpath(file, wiki_dir).replace("\\", "/")
        if (os.path.splitext(file)[1].lower() in IMAGE_EXTENSIONS
                and not rel_path.lower().startswith("images/")):
            wiki_image_dict[rel_path.lower()] = file

    wiki_file_dict = {}
    navigation_structure, sections, extra_links = {}, {}, {}
    wiki_md_files = [f for f in glob.glob(f"{wiki_dir}/**/*.md", recursive=True)
                     if os.path.basename(f).lower() not in NOT_A_PAGE]

    # A site may keep its own page tree here, in the same syntax as a wiki _Sidebar.md. The
    # wiki then stays exactly as its authors left it, while geodms.nl can group the pages the
    # way a reader of the website needs them.
    nav_override = f"{NAV_DIR}/{site_name}.md"
    if os.path.isfile(nav_override):
        navigation_structure, sections, extra_links = get_navigation_structure_from_sidebar(nav_override)
        print(f"{site_name}: page tree from {nav_override}, not from the wiki sidebar")

    for file in wiki_md_files:
        base_name, name, dir_name = make_key_from_md_filename(file)
        wiki_file_dict[name] = file

        if "_Sidebar" in file:
            if not navigation_structure:
                navigation_structure, sections, extra_links = get_navigation_structure_from_sidebar(file)
            continue

        if "_Footer" in file:
            continue

    return (wiki_md_files, wiki_file_dict, wiki_image_dict, navigation_structure, sections, extra_links)

def build_site(site_name:str, dicts_by_site:dict, run_jekyll:bool=True):
    site = SITES[site_name]
    baseurl = site["baseurl"]
    wiki_dir = f"wikis/{site_name}"
    wiki_md_files, wiki_file_dict, wiki_image_dict, navigation_structure, sections, extra_links = dicts_by_site[site_name]
    all_file_dicts = {name: dicts[1] for name, dicts in dicts_by_site.items()}

    # reset the generated template inputs of the previous site
    docs_folder = f"{TEMPLATE_DIR}/docs"
    rmtree_force(docs_folder)
    rmtree_force(f"{TEMPLATE_DIR}/assets/img")
    if os.path.isfile(f"{TEMPLATE_DIR}/index.md"):
        os.remove(f"{TEMPLATE_DIR}/index.md")
    os.mkdir(docs_folder)

    # copy wiki images (if any) to /assets/img folder, all lowercase
    if os.path.isdir(f"{wiki_dir}/images"):
        shutil.copytree(f"{wiki_dir}/images", f"{TEMPLATE_DIR}/assets/img")
        lowercase_tree(f"{TEMPLATE_DIR}/assets/img")

    # and the images kept outside images/, to the same place, where their pages now look
    for key, file in wiki_image_dict.items():
        if key.startswith("images/"):
            continue
        target = f"{TEMPLATE_DIR}/assets/img/{key}"
        if os.path.exists(target):
            print(f"{file} is not published: images/ holds a file of the same name, which its pages will show")
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        shutil.copyfile(file, target)

    # convert links in each file, collecting page records for sitemap.xml/llms.txt.
    # downloaded external images are copied in afterwards, once they are all known.
    last_modified = collect_last_modified(wiki_dir)
    site_title = read_site_title(site_name)
    pages = []
    for file in wiki_md_files:
        record = clean_md_file(file, f"{TEMPLATE_DIR}/docs", wiki_file_dict, wiki_image_dict, navigation_structure, baseurl, all_file_dicts, site_title)
        # only the page Home is the landing page; a test on part of the file name also took
        # the English home page of RSopen, EN-Home, which then replaced the Dutch one in
        # index.md and was itself never built
        is_home = record["key"] == "home"
        if is_home:
            shutil.move(record["output_filename"], f"{TEMPLATE_DIR}/index.md")

        if record["key"].startswith("_"):  # _Sidebar/_Footer, not rendered by jekyll
            continue
        if is_home:
            record["url"] = f"{SITE_URL}{baseurl}/"
        else:
            record["url"] = f"{SITE_URL}{baseurl}/docs/{urllib.parse.quote(record['key'])}.html"
        rel_source = os.path.relpath(file, wiki_dir).replace("\\", "/")
        record["lastmod"] = last_modified.get(rel_source)
        record["site"] = site_name
        pages.append(record)

    # A grouping heading has no wiki page behind it, so write a stub for it. just-the-docs
    # needs a real page to hang children from, and it fills the body with the list of them.
    for key, title in sections.items():
        if key in wiki_file_dict:
            sys.exit(f"{site_name}: the heading '{title}' has the same name as a wiki page; "
                     f"rename the heading, a stub would overwrite {wiki_file_dict[key]}")
        parent, level, has_children = navigation_structure[key]
        header = generate_md_header(title, key, nav_parent_title(parent, wiki_file_dict),
                                    level, has_children, True)
        with open(f"{TEMPLATE_DIR}/docs/{key}.md", "w", encoding="utf-8") as fn:
            fn.write(f"{header}# **{title}**\n")
        pages.append({"key": key, "title": title, "description": "", "llms_description": "", "breadcrumb": [],
                      "url": f"{SITE_URL}{baseurl}/docs/{urllib.parse.quote(key)}.html",
                      "lastmod": None, "site": site_name})

    # A link in the sidebar to a page of EXTRA_PAGES has no wiki page behind it either, and
    # just-the-docs lists only pages, so write a stub at the address of that page. That puts it
    # in the menu, in the place it has in the sidebar; add_extra_pages then writes the page
    # itself over the stub. When it cannot get the page, the stub with its link is what is left.
    for key, (title, (extra_site, folder)) in extra_links.items():
        if extra_site != site_name:
            continue
        if key in wiki_file_dict:
            sys.exit(f"{site_name}: the link '{title}' has the same name as a wiki page; "
                     f"rename the link, a stub would overwrite {wiki_file_dict[key]}")
        parent, level, has_children = navigation_structure[key]
        header = generate_md_header(title, key, nav_parent_title(parent, wiki_file_dict),
                                    level, has_children, True)
        header = header.removesuffix("---\n") + f"permalink: /{folder}/\n---\n"
        with open(f"{TEMPLATE_DIR}/docs/{key}.md", "w", encoding="utf-8") as fn:
            fn.write(f"{header}# **{title}**\n\n[{title}]({EXTRA_PAGES[extra_site, folder]})\n")
        pages.append({"key": key, "title": title, "description": "", "llms_description": "", "breadcrumb": [],
                      "url": f"{SITE_URL}{baseurl}/{folder}/", "lastmod": None, "site": site_name})

    # serve the downloaded github-hosted images from our own assets folder
    if os.path.isdir(EXTERNAL_IMAGE_DIR):
        shutil.copytree(EXTERNAL_IMAGE_DIR, f"{TEMPLATE_DIR}/assets/img/{EXTERNAL_IMAGE_SUBDIR}", dirs_exist_ok=True)

    if not run_jekyll:
        return pages

    # run jekyll: base config plus the per-site overlay (title, baseurl, links)
    configs = "_config.yml"
    if os.path.isfile(f"{TEMPLATE_DIR}/_config_{site_name}.yml"):
        configs += f",_config_{site_name}.yml"

    if PREVIEW_PREFIX:
        # a third overlay, generated: jekyll has to agree with us about where the site lives,
        # and every page marks itself noindex so a preview never enters a search index
        preview_config = f"_config_preview_{site_name}.yml"
        with open(f"{TEMPLATE_DIR}/{preview_config}", "w", encoding="utf-8") as fn:
            fn.write("# generated by convert_wiki_to_static_html.py --preview\n")
            fn.write(f'baseurl: "{baseurl}"\n')
            fn.write(f'site_prefix: "{PREVIEW_PREFIX}"\n')
            fn.write("preview: true\n")
        configs += f",{preview_config}"

    dest = f"../{OUT_ROOT}{baseurl}"
    jekyll_result = subprocess.run(f"bundle exec jekyll build --config {configs} -d {dest}", shell=True, cwd=TEMPLATE_DIR)
    if jekyll_result.returncode != 0:
        sys.exit(f"jekyll build of {site_name} failed with exit code {jekyll_result.returncode}")

    clean_html_files(f"{OUT_ROOT}{baseurl}", baseurl)
    return pages

def download_page(url:str, attempts:int=3):
    # the page, or None when it cannot be had or is not a whole html page
    for attempt in range(attempts):
        if attempt:
            time.sleep(5 * attempt)
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                page = response.read()
        except OSError as error:  # URLError, HTTPError and a timeout are all of this kind
            print(f"{url}: {error}")
            continue
        if page.lstrip()[:15].lower() == b"<!doctype html>" and page.rstrip().endswith(b"</html>"):
            return page
        print(f"{url}: not a whole html page")
    return None

def add_extra_pages(selected:list):
    # A page that cannot be downloaded must not stop the wikis from being published, and the
    # deploy deletes what the build does not produce. So the page that is online now stays.
    for (site_name, folder), url in EXTRA_PAGES.items():
        if site_name not in selected:
            continue
        baseurl = SITES[site_name]["baseurl"]
        page = download_page(url)
        if page is None:
            published = f"{SITE_URL}{baseurl.removeprefix(PREVIEW_PREFIX)}/{folder}/index.html"
            page = download_page(published, attempts=1)
            if page is None:
                print(f"WARNING: {baseurl}/{folder}/ has no page or only its stub: neither {url} nor {published} gave the page")
                continue
            print(f"WARNING: {baseurl}/{folder}/ keeps the page that is online now")
        target = pathlib.Path(f"{OUT_ROOT}{baseurl}/{folder}/index.html")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(page)
        print(f"{baseurl}/{folder}/: {len(page):,} bytes")

if __name__=="__main__":
    parser = argparse.ArgumentParser(description=f"Convert the Github wikis of {', '.join(SITES)} to one static html site in {OUT_ROOT}/.")
    parser.add_argument("--sites", default=",".join(SITES), help="comma-separated subset of sites to (re)build, default all")
    parser.add_argument("--serve", action="store_true", help=f"serve {OUT_ROOT}/ locally on port 8000 afterwards")
    parser.add_argument("--skip-clone", action="store_true", help="reuse existing wiki clones instead of recloning")
    parser.add_argument("--skip-jekyll", action="store_true", help="only preprocess markdown into template/docs, skip jekyll and deployment output")
    parser.add_argument("--indexnow-days", type=int, default=2, help="queue pages whose wiki page changed within this many days for IndexNow (default 2)")
    parser.add_argument("--indexnow-all", action="store_true", help="queue every page for IndexNow instead of only recently changed ones")
    parser.add_argument("--preview", metavar="PATH", default="", help="build every site under this subdirectory of the domain, e.g. --preview new for geodms.nl/new/; the result is marked noindex and no sitemap or IndexNow payload is written")
    args = parser.parse_args()

    selected = [s.strip() for s in args.sites.split(",") if s.strip()]
    unknown = [s for s in selected if s not in SITES]
    if unknown:
        sys.exit(f"unknown site(s) {unknown}, choose from {list(SITES)}")

    if args.preview:
        # move the whole family of sites one level down. Doing it here, on SITES, means every
        # later use follows: the jekyll destinations, the asset paths, the cross-wiki links
        # and the urls in the page records.
        PREVIEW_PREFIX = "/" + args.preview.strip("/")
        for _site in SITES.values():
            _site["baseurl"] = PREVIEW_PREFIX + _site["baseurl"]
        print(f"preview build: every site moves under {SITE_URL}{PREVIEW_PREFIX}/")

    run_jekyll = not args.skip_jekyll
    if run_jekyll and set(selected) == set(SITES):
        rmtree_force(OUT_ROOT)  # full build starts clean; partial builds only touch their own subdir

    # all wikis are cloned and indexed, also outside --sites: rewriting the
    # cross-wiki links of any site needs the page lists of all of them
    for site_name in SITES:
        ensure_wiki(site_name, reclone_wiki=not args.skip_clone)
    dicts_by_site = {site_name: collect_site_dicts(site_name) for site_name in SITES}

    # the root site must build first: jekyll cleans its destination (_out itself),
    # keep_files in _config.yml protects the subsite dirs on partial rebuilds
    all_pages = []
    for site_name in [s for s in SITES if s in selected]:
        all_pages += build_site(site_name, dicts_by_site, run_jekyll=run_jekyll)

    if run_jekyll:  # after jekyll, which cleans the folder of its site
        add_extra_pages(selected)

    # a preview is not the site: it must not claim the sitemap, the security contact or a
    # place in anyone's index
    if run_jekyll and not PREVIEW_PREFIX:
        generate_sitemap(f"{OUT_ROOT}/sitemap.txt")
    if set(selected) == set(SITES) and not PREVIEW_PREFIX:  # partial builds would produce incomplete files
        os.makedirs(OUT_ROOT, exist_ok=True)
        generate_sitemap_xml(all_pages, f"{OUT_ROOT}/sitemap.xml")
        generate_llms_txt(all_pages, f"{OUT_ROOT}/llms.txt", dicts_by_site)
        generate_security_txt(f"{OUT_ROOT}/.well-known/security.txt")
        generate_indexnow(all_pages, OUT_ROOT, args.indexnow_days, args.indexnow_all)

    if args.serve:
        subprocess.run([sys.executable, "-m", "http.server", "8000"], cwd=OUT_ROOT)
