"""Non-executing structure checks for the browser-app profile."""

from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import urlsplit


class Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = []
        self.inline_script = False

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "script" and not values.get("src"):
            self.inline_script = True
        for attribute in ["src", "href"]:
            value = values.get(attribute)
            if value and (tag in {"script", "link", "img", "source"}):
                self.references.append(value)


def validate_web(files):
    if "web/index.html" not in files:
        return
    parser = Assets()
    parser.feed(files["web/index.html"])
    if parser.inline_script:
        raise ValueError(
            "Keep browser scripts in connected web/assets/*.js files so syntax validation can inspect them"
        )
    for reference in parser.references:
        parsed = urlsplit(reference)
        if parsed.scheme or parsed.netloc or not parsed.path.startswith("/assets/"):
            raise ValueError(
                "Browser assets must be local /assets/ files; external dependency approval is not supported in this profile"
            )
        path = PurePosixPath("web" + parsed.path)
        if ".." in path.parts or path.as_posix() not in files:
            raise ValueError("Browser references a missing or escaped asset: " + reference)
    if not any(
        reference.startswith("/assets/") and reference.split("?", 1)[0].endswith(".js")
        for reference in parser.references
    ):
        raise ValueError("Connect the browser's JavaScript from web/index.html")
