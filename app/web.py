"""Reads public web pages. Private, local and cloud-metadata addresses are always refused."""
import http.client, ipaddress, re, socket, ssl
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit

MAX_BYTES, MAX_TEXT = 3_000_000, 400_000

class PageError(Exception): pass

def public_ip(host, port):
    try: found = {i[4][0] for i in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError): raise PageError("That address could not be found")
    for a in found:
        ip = ipaddress.ip_address(a.split("%")[0])
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if not ip.is_global or ip.is_multicast: raise PageError("That address is not a public website")
    return sorted(found, key=lambda a: ":" in a)[0]

def fetch(url):
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.username: raise PageError("Only public web links work")
    port = p.port or (443 if p.scheme == "https" else 80)
    if port not in (80, 443): raise PageError("Only normal web ports are allowed")
    # Connect to the exact address that was checked, so it cannot change in between.
    sock = socket.create_connection((public_ip(p.hostname, port), port), timeout=20)
    try:
        if p.scheme == "https": sock = ssl.create_default_context().wrap_socket(sock, server_hostname=p.hostname)
        h = http.client.HTTPConnection(p.hostname, port, timeout=20)
        h.sock = sock
        h.request("GET", urlunsplit(("", "", p.path or "/", p.query, "")), headers={
            "Host": p.hostname, "User-Agent": "Mozilla/5.0 (compatible; research-reader/1.0)",
            "Accept": "text/html,text/plain", "Accept-Encoding": "identity"})
        r = h.getresponse()
        if r.status in (301, 302, 303, 307, 308): return None, urljoin(url, r.getheader("Location") or ""), ""
        if r.status != 200: raise PageError(f"The site answered with error {r.status}")
        kind = (r.getheader("Content-Type") or "").lower()
        if not re.match(r"text/(html|plain)|application/xhtml", kind): raise PageError("Not a readable web page")
        m = re.search(r"charset=[\"']?([\w-]+)", kind)
        return r.read(MAX_BYTES), url, m.group(1) if m else "utf-8"
    finally:
        sock.close()

class Text(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "template"}
    BREAK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "section", "article", "td", "th"}
    def __init__(self):
        super().__init__(); self.out, self.skip = [], 0
    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP: self.skip += 1
        elif tag in self.BREAK: self.out.append("\n")
    def handle_endtag(self, tag):
        if tag in self.SKIP: self.skip = max(0, self.skip - 1)
        elif tag in self.BREAK: self.out.append("\n")
    def handle_data(self, d):
        if not self.skip: self.out.append(d)

def to_text(raw):
    if re.search(r"<(html|body|p|div)\b", raw[:20000], re.I):
        t = Text(); t.feed(raw); t.close(); raw = "".join(t.out)
    return re.sub(r"\s*\n\s*", "\n", re.sub(r"[^\S\n]+", " ", raw)).strip()[:MAX_TEXT]

def read(url):
    try:
        for _ in range(6):
            data, url, charset = fetch(url)
            if data is not None:
                try: raw = data.decode(charset, "replace")
                except LookupError: raw = data.decode("utf-8", "replace")
                text = to_text(raw)
                if len(text) < 200: raise PageError("The page has almost no readable text")
                return text
        raise PageError("Too many redirects")
    except (OSError, http.client.HTTPException, ValueError) as e:
        raise PageError(f"Could not read the page: {type(e).__name__}")
