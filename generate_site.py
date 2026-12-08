#!/usr/bin/env python3
"""A Külföldremennék helyi mentéséből elkészíti és ellenőrzi a statikus oldalt."""

import argparse
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from hashlib import sha256
from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import shutil
import tempfile
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

ROOT = Path(__file__).resolve().parent
SECTIONS = {
    "utazas": "Utazás", "munka": "Külföldi munka", "tanulas": "Tanulás",
    "videok": "Videók", "itthon": "Itthon", "kulfoldrementem": "Külföldre mentem",
}
HOSTS = {"kulfoldremennek.hu", "www.kulfoldremennek.hu"}
ARTICLE_PATH = re.compile(r"/(" + "|".join(SECTIONS) + r")/(\d+)(?:-([^/]+))?/?$")
PRESERVED = {
    ("editorial", 331): "tenerife", ("editorial", 286): "london",
    ("editorial", 132): "oktoberfest", ("editorial", 60): "oxford",
    ("editorial", 51): "munka-angliaban", ("visitor", 13): "elet-angliaban",
}
VOID = set("area base br col embed hr img input link meta param source track wbr".split())
ALLOWED = set(
    "p div span section figure figcaption blockquote pre code strong b em i u s small sub sup "
    "h2 h3 h4 h5 h6 ul ol li dl dt dd table caption thead tbody tfoot tr td th br hr".split()
)
DROP_TAGS = set("script style noscript form button input select textarea svg nav footer aside".split())
DROP_CLASSES = set(
    "ajanlott article-author article-topics fb-like fb-share-button clearfix comments "
    "tag-label tagek social-share related share-buttons".split()
)
MISSING_IMAGE = '<span class="missing">[Az archív kép hiányzik.]</span>'
MONTHS = "január február március április május június július augusztus szeptember október november december".split()


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)

    @property
    def classes(self):
        return set((self.attrs.get("class") or "").split())

    def walk(self):
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def text(self):
        return "".join(child if isinstance(child, str) else child.text() for child in self.children)


class Document(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Node("")
        self.stack = [self.root]
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        # The archive has nested paragraphs and omitted list/table end tags.
        if tag in {"p", "div", "section", "ul", "ol", "table", "blockquote", "h2", "h3", "h4", "h5", "h6"}:
            if self.stack[-1].tag == "p":
                self.stack.pop()
        if tag in {"li", "tr", "td", "th", "dt", "dd"} and self.stack[-1].tag == tag:
            self.stack.pop()
        node = Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                return

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def identity(url):
    parsed = urlsplit(url)
    if parsed.hostname not in HOSTS or not (match := ARTICLE_PATH.fullmatch(unquote(parsed.path))):
        return None
    section, number, _ = match.groups()
    return ("visitor" if section == "kulfoldrementem" else "editorial", int(number))


def section_of(url):
    return urlsplit(url).path.split("/")[1]


def clean_text(text):
    return " ".join(text.split())


def local_key(url):
    parsed = urlsplit(url)
    return unquote(parsed.path)


def archive_url(url, base):
    absolute = urljoin(base, url.strip())
    parsed = urlsplit(absolute)
    if parsed.hostname == "web.archive.org":
        match = re.match(r"/web/\d+[a-z_]*/(https?://.*)", parsed.path)
        if match:
            return match[1] + ("?" + parsed.query if parsed.query else "") + ("#" + parsed.fragment if parsed.fragment else "")
    return absolute


@dataclass
class Article:
    key: tuple
    url: str
    capture_url: str
    timestamp: str
    section: str
    title: str
    published: str
    lead: str
    content: Node
    cover_url: str
    memberships: set = field(default_factory=set)
    cover: str = ""

    @property
    def path(self):
        if self.key in PRESERVED:
            return f"cikkek/{PRESERVED[self.key]}.html"
        _, number, slug = ARTICLE_PATH.fullmatch(unquote(urlsplit(self.url).path)).groups()
        slug = re.sub(r"[^a-zA-Z0-9-]", "-", slug or "cikk").strip("-")[:140]
        prefix = "olvasoi-" if self.key[0] == "visitor" else ""
        return f"cikkek/{prefix}{number}-{slug}.html"


def parse_article(key, url, stamp, source):
    nodes = Document(source).root
    metadata = {n.attrs.get("property"): n.attrs.get("content") or "" for n in nodes.walk() if n.tag == "meta"}
    if metadata.get("og:type") != "article":
        return None
    capture_url = url
    canonical = metadata.get("og:url", "")
    if identity(canonical) == key:
        url = canonical
    post = next((n for n in nodes.walk() if {"post", "cikk"} <= n.classes), None)
    if not post:
        return None
    title_node = next((n for n in post.walk() if n.tag == "h1"), None)
    title = clean_text(title_node.text() if title_node else metadata.get("og:title", ""))
    lead_node = next((n for n in post.children if isinstance(n, Node) and "article-lead" in n.classes), None)
    if not title or lead_node is None:
        return None
    following = post.children[post.children.index(lead_node) + 1:]
    body = Node("", children=following)
    published = metadata.get("og:article:published_time", "")[:10]
    try:
        date.fromisoformat(published)
    except ValueError:
        published = ""
    return Article(key, url, capture_url, stamp, section_of(url), title, published,
                   clean_text(lead_node.text()), body, metadata.get("og:image", ""))


class Archive:
    def __init__(self, backup):
        restored = backup / "restored-teljes"
        work = backup / "wayback-work"
        self.report = json.loads((restored / "restore-report.json").read_text())
        self.files = self.report["files"]
        state = json.loads((work / "state.json").read_text())
        manifest = json.loads((work / "manifest.json").read_text())
        urls = set(self.files) | set(state) | {entry["url"] for entry in manifest}
        hashes = {sha256(url.encode()).hexdigest(): url for url in urls}
        self.captures = defaultdict(list)
        for path in sorted((work / "raw").glob("*/*")):
            digest, _, stamp = path.name.partition("-")
            if digest in hashes and re.fullmatch(r"\d{14}", stamp) and path.is_file():
                self.captures[hashes[digest]].append((stamp, path, True))
        for url, relative in self.files.items():
            path = restored / relative
            if path.is_file():
                self.captures[url].append((state.get(url, {}).get("timestamp", ""), path, False))
        self.images = defaultdict(list)
        for url, captures in self.captures.items():
            if urlsplit(url).hostname in HOSTS and re.search(r"\.(?:jpe?g|png|gif|webp)$", local_key(url), re.I):
                self.images[local_key(url)].extend(captures)

    def articles(self):
        candidates = defaultdict(list)
        for url, captures in self.captures.items():
            if key := identity(url):
                candidates[key].extend((stamp, raw, url, path) for stamp, path, raw in captures)
        articles = {}
        failed = []
        for key, captures in sorted(candidates.items()):
            newest = None
            memberships = set()
            parsed_captures = set()
            for stamp, raw, url, path in sorted(captures, reverse=True):
                if (url, stamp) in parsed_captures:
                    continue
                # Raw HTML keeps the original href/src values. The restored copy is a fallback.
                source = path.read_text(encoding="utf-8-sig", errors="replace")
                if not raw:
                    source = self.restore_urls(source, url)
                article = parse_article(key, url, stamp, source)
                if article:
                    parsed_captures.add((url, stamp))
                    newest = newest or article
                    memberships.update((article.section, section_of(url)))
            if newest:
                newest.memberships = memberships
                articles[key] = newest
            else:
                failed.append(sorted({url for _, _, url, _ in captures}))
        return articles, failed

    def restore_urls(self, source, url):
        # The restoration rewrites links to its encoded on-disk filenames.
        reverse = getattr(self, "restored_urls", None)
        if reverse is None:
            reverse = self.restored_urls = {value: key for key, value in self.files.items()}
        current = "/" + self.files[url]

        def original(match):
            attr, delimiter, value = match.groups()
            parsed = urlsplit(urljoin(current, unquote(value)))
            target = reverse.get(parsed.path.lstrip("/"))
            if not target:
                return match[0]
            fragment = "#" + parsed.fragment if parsed.fragment else ""
            return f"{attr}={delimiter}{escape(target + fragment, quote=True)}{delimiter}"

        return re.sub(r"""\b(href|src)\s*=\s*(["'])(.*?)\2""", original, source, flags=re.I)


def youtube_id(url):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    if host in {"youtu.be", "www.youtu.be"}:
        value = parsed.path.strip("/").split("/")[0]
    elif host in {"youtube.com", "www.youtube.com", "m.youtube.com",
                  "youtube-nocookie.com", "www.youtube-nocookie.com"}:
        parts = parsed.path.strip("/").split("/")
        value = parts[1] if len(parts) >= 2 and parts[0] in {"embed", "v", "shorts", "live"} else ""
        if parsed.path == "/watch":
            value = parse_qs(parsed.query).get("v", [""])[0]
    else:
        return None
    return value if re.fullmatch(r"[\w-]{11}", value, flags=re.ASCII) else None


def video_embed(video):
    return (f'<iframe class="video" src="https://www.youtube-nocookie.com/embed/{video}" '
            'title="YouTube-videó" loading="lazy" referrerpolicy="strict-origin-when-cross-origin" allowfullscreen></iframe>')


def image_extension(data):
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return ""


class Renderer:
    def __init__(self, archive, articles, output):
        self.archive = archive
        self.articles = articles
        self.output = output
        self.image_cache = {}
        self.missing_links = Counter()
        self.unsupported_media = Counter()

    def image(self, url, base):
        absolute = archive_url(url, base)
        if urlsplit(absolute).hostname not in HOSTS:
            return ""
        key = local_key(absolute)
        if key in self.image_cache:
            return self.image_cache[key]
        options = [key]
        if "/opengraph/" in key:
            options.extend(key.replace("/opengraph/", f"/{size}/") for size in ("lead", "list", "thumb"))
        for option in options:
            for _, path, _ in sorted(self.archive.images.get(option, ()), reverse=True):
                data = path.read_bytes()
                if extension := image_extension(data):
                    relative = "assets/archiv/" + sha256(data).hexdigest()[:24] + extension
                    target = self.output / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    if not target.exists():
                        target.write_bytes(data)
                    self.image_cache[key] = relative
                    return relative
        self.image_cache[key] = ""
        return ""

    def href(self, value, article):
        absolute = archive_url(value, article.url)
        parsed = urlsplit(absolute)
        if parsed.scheme not in {"https", "http", "mailto", "tel"}:
            return ""
        if parsed.hostname not in HOSTS:
            return absolute
        if key := identity(absolute):
            if target := self.articles.get(key):
                return "../" + target.path
        section = parsed.path.strip("/")
        if section in SECTIONS:
            return f"../{section}.html"
        if not section:
            return "../index.html"
        if asset := self.image(absolute, article.url):
            return "../" + asset
        self.missing_links[(article.path, absolute)] += 1
        return ""

    def body(self, node, article):
        if isinstance(node, str):
            return escape(node)
        tag = node.tag
        if tag in DROP_TAGS or node.classes & DROP_CLASSES:
            return ""
        if tag in {"h2", "h3"} and any(child.attrs.get("id") == "facebook-gomb" for child in node.walk()):
            return ""
        if tag == "img":
            source = node.attrs.get("data-src") or node.attrs.get("src") or ""
            alt = escape(node.attrs.get("alt") or "")
            if picture := self.image(source, article.url):
                return f'<img src="../{picture}" alt="{alt}" loading="lazy">'
            return MISSING_IMAGE
        if tag in {"iframe", "embed", "object", "video"}:
            source = node.attrs.get("src") or node.attrs.get("data") or next(
                (n.attrs.get("value") or n.attrs.get("src") or "" for n in node.walk()
                 if (n.tag == "param" and n.attrs.get("name") in {"movie", "src"})
                 or n.tag in {"embed", "source"}), ""
            )
            absolute = archive_url(source, article.url)
            if video := youtube_id(absolute):
                return video_embed(video)
            if source and urlsplit(absolute).scheme in {"http", "https"} and urlsplit(absolute).hostname not in HOSTS:
                self.unsupported_media[(article.path, absolute)] += 1
                return f'<a href="{escape(absolute)}">Az archív média megnyitása</a>'
            return ""
        children = "".join(self.body(child, article) for child in node.children)
        if tag == "a":
            value = node.attrs.get("href") or ""
            if value and not value.startswith("#") and (href := self.href(value, article)):
                return f'<a href="{escape(href)}">{children}</a>'
            return children
        if tag in VOID:
            return f"<{tag}>" if tag in ALLOWED else ""
        if not children.strip():
            return ""
        if tag in ALLOWED:
            attributes = "".join(
                f' {name}="{node.attrs[name]}"' for name in ("colspan", "rowspan", "start")
                if re.fullmatch(r"[0-9]{1,3}", node.attrs.get(name) or "")
            )
            return f"<{tag}{attributes}>{children}</{tag}>"
        return children


def date_label(published):
    if not published:
        return "A megjelenés dátuma ismeretlen"
    value = date.fromisoformat(published)
    return f'<time datetime="{published}">{value.year}. {MONTHS[value.month - 1]} {value.day}.</time>'


def menu(prefix="", current=""):
    items = [("index", "Kezdőlap"), ("egyesult-kiralysag", "Országkalauz"), *SECTIONS.items()]
    links = []
    for key, title in items:
        section_class = f' class="rovat-{key}"' if key in SECTIONS else ""
        active = ' aria-current="page"' if key == current else ""
        links.append(f'<a href="{prefix}{key}.html"{section_class}{active}>{title}</a>')
    return '<nav class="main-nav" aria-label="Főmenü">' + "".join(links) + "</nav>"


def update_menu(source, prefix="", current=""):
    return re.sub(r'<nav class="main-nav"[^>]*>.*?</nav>', menu(prefix, current), source, count=1, flags=re.S)


def mark_existing_sections(source):
    section_keys = {title: key for key, title in SECTIONS.items()}
    section_keys.update({"Videó": "videok", "Magyarok külföldön": "kulfoldrementem"})

    def mark_article(match):
        opening, content = match.groups()
        label = re.search(r'<span class="pill">([^<]+)</span>', content)
        section = section_keys.get(label[1]) if label else None
        if section:
            opening = opening.replace('">', f' rovat-{section}">')
        return opening + content

    return re.sub(r'(<article class="(?:card|article)">)(.*?</article>)', mark_article, source, flags=re.S)


def shell(home, title, main, prefix="", current=""):
    start, rest = home.split('<main id="tartalom">', 1)
    footer = rest.split("</main>", 1)[1]
    start = re.sub(r"<title>.*?</title>", lambda _: f"<title>{escape(title)} · Külföldremennék.hu</title>", start)
    if prefix:
        start = re.sub(r'(href=")(index\.html|style\.css|assets/)', rf"\g<1>{prefix}\2", start)
        footer = footer.replace('href="index.html"', f'href="{prefix}index.html"')
    return update_menu(start, prefix, current) + main + footer


def cover_image(article, prefix="", card=False):
    if not article.cover:
        return f'<div class="{"card-placeholder" if card else "cover-placeholder"}">{MISSING_IMAGE}</div>'
    attrs = 'width="360" height="198" loading="lazy"' if card else 'class="cover" width="850" height="333"'
    return f'<img src="{prefix}{article.cover}" alt="" {attrs}>'


def card(article, section=None):
    section = section or article.section
    return f"""
<article class="card rovat-{section}">
  {cover_image(article, card=True)}
  <div class="card-copy"><span class="pill">{SECTIONS[section]}</span>
    <h3><a href="{article.path}">{escape(article.title)}</a></h3>
    <p class="meta">{date_label(article.published)}</p>
  </div>
</article>"""


def render_article(home, article, body):
    section = article.section
    label = SECTIONS[section]
    lead = f'<p class="lead">{escape(article.lead)}</p>' if article.lead else ""
    main = f"""<main class="wrap inner" id="tartalom">
  <p class="crumb"><a href="../index.html">Kezdőlap</a> / <a href="../{section}.html">{label}</a></p>
  <article class="article rovat-{section}">
    <header>
      <a class="pill" href="../{section}.html">{label}</a>
      <h1>{escape(article.title)}</h1>
      <p class="meta">{date_label(article.published)}</p>
      {lead}
    </header>
    {cover_image(article, "../")}
    <div class="article-body">
      <p class="archive-note">Archív cikk. A korabeli adatok és hivatkozások időközben változhattak.</p>
      {body}
    </div>
  </article>
</main>"""
    return shell(home, article.title, main, "../")


def verify(output, articles):
    pages = {}
    paths = sorted(output.rglob("*.html"))
    for path in paths:
        name = path.relative_to(output).as_posix()
        nodes = list(Document(path.read_text()).root.walk())
        pages[name] = (
            {n.attrs["id"] for n in nodes if n.attrs.get("id")},
            nodes,
        )
    broken = []
    embeds = Counter()
    video_links = set()
    missing = Counter()
    for name, (_, nodes) in pages.items():
        article_page = name.startswith("cikkek/")
        for node in nodes:
            if article_page and node.tag == "span" and (
                "missing" in node.classes or node.text() == "[Az archív kép hiányzik.]"
            ):
                missing[name] += 1
            for attr in ("href", "src"):
                value = node.attrs.get(attr)
                if not value:
                    continue
                resolved = urlsplit(urljoin(f"https://helyi.invalid/{name}", value))
                if resolved.hostname != "helyi.invalid":
                    if article_page and (video := youtube_id(value)):
                        if node.tag == "iframe":
                            embeds[video] += 1
                        elif node.tag == "a":
                            video_links.add(video)
                    continue
                target = unquote(resolved.path).lstrip("/")
                local = output / target
                if local.is_dir():
                    local /= "index.html"
                    target = local.relative_to(output).as_posix()
                fragment = unquote(resolved.fragment)
                if not local.is_file() or (fragment and target in pages and fragment not in pages[target][0]):
                    broken.append({"oldal": name, "hivatkozás": value})
    article_paths = {name for name in pages if name.startswith("cikkek/")}
    if article_paths != {article.path for article in articles.values()}:
        raise RuntimeError("A cikkjegyzék és a létrehozott HTML-fájlok eltérnek.")
    return {
        "hibás_belső_hivatkozások": broken,
        "youtube_beágyazások": sum(embeds.values()),
        "youtube_egyedi_beágyazott_azonosítók": sorted(embeds),
        "youtube_egyedi_azonosítók_linkekkel": sorted(embeds.keys() | video_links),
        "hiányzó_képek_helye": sum(missing.values()),
        "hiányzó_képek_cikkenként": dict(missing),
    }


def generate(archive, output):
    articles, failed = archive.articles()
    if not articles or PRESERVED.keys() - articles.keys():
        raise RuntimeError("A mentésből hiányoznak a próba ismert cikkazonosítói.")
    output.joinpath("cikkek").mkdir()
    shutil.copytree(ROOT / "assets", output / "assets")
    shutil.copyfile(ROOT / "style.css", output / "style.css")
    home = (ROOT / "index.html").read_text()
    renderer = Renderer(archive, articles, output)
    empty = []
    missing_dates = []
    for article in articles.values():
        if article.key in PRESERVED:
            source = (ROOT / article.path).read_text()
            article.cover = re.search(r'<img class="cover" src="../([^"]+)"', source)[1]
            source = mark_existing_sections(update_menu(source, "../"))
        else:
            article.cover = renderer.image(article.cover_url, article.url) if article.cover_url else ""
            body = renderer.body(article.content, article)
            cleaned = Document(body).root
            if not (clean_text(cleaned.text()) or any(n.tag in {"img", "iframe"} for n in cleaned.walk())):
                if not article.lead:
                    empty.append(article.path)
                else:
                    body = ""
            source = render_article(home, article, body)
        if not article.published:
            missing_dates.append(article.path)
        (output / article.path).write_text(source)

    ordered = sorted(articles.values(), key=lambda article: (article.published, article.key), reverse=True)
    latest = "".join(card(article) for article in ordered[:8])
    home_output = re.sub(r'(<div class="cards">).*?(</div>\s*</section>)',
                         lambda match: match[1] + latest + "\n" + match[2], home, count=1, flags=re.S)
    home_output = home_output.replace("Cikkek az archívumból", "Friss cikkek az archívumból")
    home_output = home_output.replace('href="cikkek/munka-angliaban.html">Külföldi munka', 'href="munka.html">Külföldi munka')
    home_output = home_output.replace('href="cikkek/oxford.html">Tanulás', 'href="tanulas.html">Tanulás')
    home_output = home_output.replace('href="cikkek/oktoberfest.html">Utazás', 'href="utazas.html">Utazás')
    (output / "index.html").write_text(mark_existing_sections(update_menu(home_output, current="index")))
    country = (ROOT / "egyesult-kiralysag.html").read_text()
    (output / "egyesult-kiralysag.html").write_text(
        mark_existing_sections(update_menu(country, current="egyesult-kiralysag"))
    )
    counts = {}
    for key, title in SECTIONS.items():
        entries = [article for article in ordered if key in article.memberships]
        counts[key] = len(entries)
        cards = "".join(card(article, key) for article in entries)
        main = f"""<main class="wrap inner rovat-{key}" id="tartalom">
  <p class="crumb"><a href="index.html">Kezdőlap</a> / {title}</p>
  <div class="section-title"><h1 class="under">{title}</h1></div>
  <div class="cards">{cards}</div>
</main>"""
        (output / f"{key}.html").write_text(shell(home, title, main, current=key))

    known = {identity(url) for url in archive.captures}
    unavailable = defaultdict(set)
    for link in archive.report["missing_links"]:
        url = link["target"]
        key = identity(url)
        if key and key not in known:
            unavailable[key].add(url)
    stats = {
        "cikkek": len(articles),
        "megtartott_cikkek": len(PRESERVED),
        "cikkforrások": {
            article.path: {"kanonikus_url": article.url, "mentett_url": article.capture_url,
                           "mentési_idő": article.timestamp, "kézzel_készült": article.key in PRESERVED}
            for article in ordered
        },
        "elsődleges_rovatok": dict(Counter(article.section for article in ordered)),
        "rovatlista_cikkszámok": counts,
        "hibás_források": failed,
        "üres_cikkek": empty,
        "hiányzó_dátumok": missing_dates,
        "mentésből_hiányzó_cikkazonosítók": [sorted(urls) for _, urls in sorted(unavailable.items())],
        "helyben_nem_elérhető_archív_célok": [
            {"oldal": page, "cél": url, "előfordulás": count}
            for (page, url), count in sorted(renderer.missing_links.items())
        ],
        "egyéb_médiák": [
            {"oldal": page, "cél": url, "előfordulás": count}
            for (page, url), count in sorted(renderer.unsupported_media.items())
        ],
        **verify(output, articles),
    }
    (output / "ellenorzes.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n")
    return stats


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mentes", type=Path, default=Path.home() / "hq/agak/kulfoldre-mentes",
                        help="A restored-teljes és wayback-work közös szülőmappája.")
    args = parser.parse_args()
    output = ROOT / "site"
    if output.is_symlink() or (output.exists() and not (output / "ellenorzes.json").is_file()):
        parser.error("A site mappa már létezik, de nem felismerhető generált kimenetként.")
    if args.mentes.resolve().is_relative_to(output):
        parser.error("A mentés nem lehet a kimeneti mappában.")
    with tempfile.TemporaryDirectory(prefix=".km-", dir=ROOT) as scratch:
        staging = Path(scratch) / "new"
        staging.mkdir()
        stats = generate(Archive(args.mentes), staging)
        previous = Path(scratch) / "previous"
        if output.exists():
            output.rename(previous)
        try:
            staging.rename(output)
        except OSError:
            if previous.exists():
                previous.rename(output)
            raise
    print(f'{stats["cikkek"]} cikk | {len(stats["hibás_források"])} hibás | '
          f'{len(stats["üres_cikkek"])} üres | {len(stats["hibás_belső_hivatkozások"])} törött belső hivatkozás | '
          f'{len(stats["youtube_egyedi_beágyazott_azonosítók"])} egyedi beágyazott YouTube-azonosító')
    return bool(stats["hibás_források"] or stats["üres_cikkek"] or stats["hibás_belső_hivatkozások"])


if __name__ == "__main__":
    raise SystemExit(main())
