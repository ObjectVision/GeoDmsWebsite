# GeoDmsWikiToStaticHtml — instructions for Claude

## What this repository is, and what it is not

This is the machinery that turns four GitHub wikis into www.geodms.nl. **It holds almost no
content of its own.** If a request is "change this sentence on geodms.nl", the change belongs
in the wiki that sentence came from, not here.

| repository | produces | what belongs there |
|---|---|---|
| the **GitHub wikis** | the text of geodms.nl | the software: how GeoDMS works, how to configure it, model documentation |
| **GeoDmsWikiToStaticHtml** (this one) | www.geodms.nl | the converter, the Jekyll template, the theme, the page tree, the deploy |
| **ObjectVisionWebsite** | www.objectvision.nl | the company: projects, clients, publications, team |

The four wikis, cloned into `wikis/` on every run:

| site | wiki | url |
|---|---|---|
| geodms | ObjectVision/GeoDMS.wiki | www.geodms.nl |
| academy | ObjectVision/GeoDMS_Academy.wiki | /academy/ |
| rsopen | ObjectVision/RSopen.wiki | /rsopen/ |
| crisp | ObjectVision/CRISP.wiki | /crisp/ |

**geodms.nl documents the software; objectvision.nl carries the track record.** A list of
clients or projects belongs on objectvision.nl, and geodms.nl links to it. Do not reintroduce
one here.

## Generated, do not edit

`template/docs/`, `template/index.md`, `template/assets/img/` and `_out/` are all written by
the converter on every run. Editing them looks like it works and is thrown away on the next
build. The sources are the wikis in `wikis/` (themselves clones, so also not the place to
edit) and the template files that are not generated: `_config*.yml`, `_includes/`,
`_layouts/`, `_sass/`.

## Running it

```
python convert_wiki_to_static_html.py                       # everything
python convert_wiki_to_static_html.py --skip-clone --skip-jekyll --sites geodms
python convert_wiki_to_static_html.py --preview new         # builds under /new/
```

`--skip-jekyll` does the markdown pass only and needs no Ruby, which is the fastest way to
check what the page tree and the front matter come out as. A full run needs Ruby and
`bundle install` in `template/`.

## The page tree in the left column

By default it follows each wiki's own `_Sidebar.md`. A site can override that with
`nav/<site>.md` in this repo, same syntax; `nav/geodms.md` does. That is how geodms.nl groups
the pages the way a website reader needs them while the wiki keeps the sidebar its authors
wrote.

Two things that bite:

- The sidebar parser reads **lines, not markdown**. A wiki link written inside an HTML comment
  is still picked up and still appears in the menu.
- just-the-docs matches a child to its parent on the parent's **title**, which comes from the
  file name. A sidebar that writes `[[Data Source]]` for a page called `Data-source.md` used to
  drop that whole branch out of the menu without a word. `nav_parent_title()` handles this; if
  you touch it, check that every site still reports no orphans.
- The tree may be as deep as it needs to be, because the converter writes only `parent:` and
  just-the-docs 0.10 and later nest any number of levels on that alone, as long as titles are
  unique within a site (they are: they come from file names). Up to 0.7.0 the theme showed at
  most three levels, and the third only for pages that also carried `grand_parent:`. That hid
  every third-level entry of `nav/geodms.md` on geodms.nl and left an empty "Table of
  contents" at the foot of each page with such children; it is why the theme was upgraded.

A list item that is plain text becomes a section, with a stub page generated for it, which is
how `Getting started`, `Reference` and `Development` exist without a wiki page behind them.

## Descriptions and llms.txt

Every page gets a meta description, the snippet a search engine shows, from
`describe_page()`: the first paragraph of the page, cut at 160 characters, with a leading
breadcrumb line and lists skipped. A page with a `## syntax` section documents an operator; when
it has no paragraph above its first heading, its meta description is the first sentence of
`## definition` (or `## description`). A page with nothing but a breadcrumb gets no
description, so that the search engine shows the one of the site rather than the breadcrumb.

`_out/llms.txt` (https://llmstxt.org/) lists every page with that description, except that the
entry of an operator starts with its syntax, at most six forms, followed by the whole sentence:
the first one of the paragraph above the first heading, or else that of the definition.
The GeoDMS pages are grouped by `LLMS_GROUPING`: the sections of `nav/geodms.md`, a section per
operator category holding the pages whose breadcrumb names it, and the rest. A build of all
sites writes it, also with `--skip-jekyll`; a build of some of them and a preview do not.

## The theme

just-the-docs 0.12.0, pinned in `template/Gemfile` and `template/Gemfile.lock`. The look
matches objectvision.nl. To move the pin, change only the theme's line in both files: the
lockfile is resolved for the Windows platform of the workflow, and `bundle lock --update` on
another machine also bumps jekyll-seo-tag, whose header comment `clean_html_file()` looks for
by its version number.

- `template/_sass/custom/setup.scss` — the palette. It lives here because **all three
  stylesheet variants** (`just-the-docs-default/-dark/-light.scss`) import `custom/custom.scss`
  but each imports its own colour scheme. A variable defined only in `color_schemes/wider.scss`
  is undefined while the dark and light variants compile, and the build fails on a file the
  site does not even use. If you change the SCSS, compile all three, not just the one in use.
- `template/_sass/color_schemes/wider.scss` — the theme's own variables.
- `template/_sass/custom/custom.scss` — rules that have no variable.
- `template/_layouts/default.html` — a copy of the theme's, with the masthead added, because
  the theme has no include hook above the sidebar. Pinned to 0.12.0 along with the Gemfile;
  when the pin moves, copy the new version's layout and add the one masthead line again.
- `template/assets/js/nav-scroll.js` — keeps the page tree at the top on load, where the theme
  would scroll it to the current page even when that page was already in sight.

## Deploying

Github Actions, `.github/workflows/build-and-deploy.yml`: nightly, on a wiki-updated
dispatch, or manually. Manual runs take *preview* (deploys to geodms.nl/new/, marked noindex,
no sitemap and no IndexNow) and *dry_run* (build only).

The build job keeps the site as an artifact of the run for a week, and the deploy job takes it
from there. `deploy_sftp.py` uploads it over sftp to our own webserver, a VPS at TransIP, as the
user `gh-geodms`. That user can do nothing but sftp and sees the web root as `/site`; its
private key is the repository secret `SFTP_KEY`.

Only what changed since the previous deploy is uploaded, according to `.deploy-manifest.json` on
the server. Delete that file to force a full upload. The deploy deletes only files on that list,
so a file placed by hand stays. `/tests/` and `/downloads/` are not in the web root: the
webserver serves them from another disk, and no deploy touches them.

The same script uploads from an office machine that has access to the server, see the README.

## Git

Commit freely, in separate commits per subject. **Never push**; the owner pushes.

Commit messages state what changed and why. They do not name colleagues and do not review
anyone's input.
