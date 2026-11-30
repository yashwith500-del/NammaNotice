from __future__ import annotations

import ipaddress
import re
import socket
from collections import deque
from io import BytesIO
from urllib.parse import parse_qs, urldefrag, urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from pypdf import PdfReader

USER_AGENT = "NammaNotice/1.0 (+public college notice reader)"
MAX_HTML_BYTES = 2 * 1024 * 1024
MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PAGES = 5
MAX_PDFS = 6


def _validate_public_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"http", "https"}:
        raise ValueError("Use a public HTTP or HTTPS college website URL.")
    if not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("The website URL is invalid.")
    host = parsed.hostname.lower().rstrip(".")
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        raise ValueError("Local and private network addresses are not allowed.")
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)
    except socket.gaierror:
        raise ValueError("The website hostname could not be resolved.")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not address.is_global:
            raise ValueError("The website resolves to a private or reserved network address and cannot be scanned.")
    return url


def _safe_get(url: str, accept: str = "text/html,application/pdf;q=0.9,*/*;q=0.5") -> requests.Response:
    current = url
    for _ in range(5):
        _validate_public_url(current)
        response = requests.get(
            current,
            headers={"User-Agent": USER_AGENT, "Accept": accept},
            timeout=(6, 18),
            stream=True,
            allow_redirects=False,
        )
        if response.is_redirect or response.is_permanent_redirect:
            location = response.headers.get("Location")
            response.close()
            if not location:
                raise ValueError("The website returned an invalid redirect.")
            current = urljoin(current, location)
            continue
        response.raise_for_status()
        return response
    raise ValueError("The website redirected too many times.")


def _read_limited(response: requests.Response, limit: int) -> bytes:
    data = bytearray()
    for chunk in response.iter_content(chunk_size=65536):
        if not chunk:
            continue
        data.extend(chunk)
        if len(data) > limit:
            raise ValueError("The downloaded file exceeds the scanner size limit.")
    return bytes(data)


def extract_pdf_text(data: bytes, max_pages: int = 30, max_chars: int = 30000) -> str:
    if not data.startswith(b"%PDF"):
        raise ValueError("The downloaded file is not a valid PDF.")
    if len(data) > MAX_PDF_BYTES:
        raise ValueError("The PDF is larger than the 10 MB processing limit.")
    try:
        reader = PdfReader(BytesIO(data), strict=False)
        if reader.is_encrypted:
            try:
                if not reader.decrypt(""):
                    raise ValueError("Encrypted PDFs cannot be read. Upload an unlocked copy.")
            except Exception as exc:
                raise ValueError("Encrypted PDFs cannot be read. Upload an unlocked copy.") from exc
        chunks = []
        total = 0
        for page_number, page in enumerate(reader.pages[:max_pages], start=1):
            page_text = (page.extract_text() or "").strip()
            if page_text:
                piece = f"[Page {page_number}]\n{page_text}"
                chunks.append(piece)
                total += len(piece)
                if total >= max_chars:
                    break
        return "\n\n".join(chunks)[:max_chars]
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("Could not read this PDF. Try downloading it again or uploading a different copy.") from exc


def _same_host(candidate: str, root_host: str) -> bool:
    try:
        host = (urlparse(candidate).hostname or "").lower().rstrip(".")
    except Exception:
        return False
    root = root_host.lower().rstrip(".")
    return host == root or host == f"www.{root}" or root == f"www.{host}"


def _clean_text(soup: BeautifulSoup) -> str:
    for element in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
        element.decompose()
    text = soup.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text[:14000]


def scan_public_website(start_url: str) -> dict:
    start_url = _validate_public_url(start_url)
    root_host = (urlparse(start_url).hostname or "").lower()
    queue = deque([start_url])
    seen_pages: set[str] = set()
    seen_pdfs: set[str] = set()
    documents: list[dict] = []
    warnings: list[str] = []

    keywords = re.compile(r"notice|circular|academic|calendar|exam|timetable|time.?table|event|announcement|holiday|student|download|naac|ugc", re.I)

    while queue and len(seen_pages) < MAX_PAGES:
        page_url = urldefrag(queue.popleft())[0]
        if page_url in seen_pages:
            continue
        seen_pages.add(page_url)
        try:
            response = _safe_get(page_url)
            content_type = response.headers.get("Content-Type", "").lower()
            if "pdf" in content_type or page_url.lower().endswith(".pdf"):
                data = _read_limited(response, MAX_PDF_BYTES)
                response.close()
                text = extract_pdf_text(data)
                if text:
                    documents.append({"title": page_url.rsplit("/", 1)[-1] or "College PDF", "source": page_url, "kind": "pdf", "content": text})
                continue
            raw = _read_limited(response, MAX_HTML_BYTES)
            final_url = response.url
            response.close()
            soup = BeautifulSoup(raw, "html.parser")
            title = soup.title.get_text(" ", strip=True) if soup.title else final_url

            # Some college sites use a generic document viewer whose query string
            # contains the real PDF path (for example, ?file=upload/notices.pdf).
            viewer_query = parse_qs(urlparse(final_url).query)
            for query_value in viewer_query.get("file", []) + viewer_query.get("url", []):
                if ".pdf" in query_value.lower():
                    pdf_url = urljoin(final_url, query_value)
                    if _same_host(pdf_url, root_host) and pdf_url not in seen_pdfs and len(seen_pdfs) < MAX_PDFS:
                        seen_pdfs.add(pdf_url)
                        try:
                            pdf_response = _safe_get(pdf_url, accept="application/pdf,*/*;q=0.8")
                            pdf_data = _read_limited(pdf_response, MAX_PDF_BYTES)
                            pdf_response.close()
                            pdf_text = extract_pdf_text(pdf_data)
                            if pdf_text:
                                documents.append({"title": pdf_url.rsplit("/", 1)[-1], "source": pdf_url, "kind": "pdf", "content": pdf_text})
                        except Exception as exc:
                            warnings.append(f"Could not read viewer PDF {pdf_url}: {exc}")

            # Collect links before removing navigation/footer content from page text.
            link_candidates = []
            for tag in soup.find_all(["a", "iframe", "embed", "object", "source"]):
                href = tag.get("href") or tag.get("src") or tag.get("data")
                if href:
                    link_candidates.append((tag.name, tag.get_text(" ", strip=True), tag.get("type", ""), href.strip()))
            content = _clean_text(soup)
            if content:
                documents.append({"title": title or "College webpage", "source": final_url, "kind": "webpage", "content": content})

            for tag_name, link_text, mime_type, href in link_candidates:
                absolute = urldefrag(urljoin(final_url, href))[0]
                parsed = urlparse(absolute)
                if parsed.scheme not in {"http", "https"} or not _same_host(absolute, root_host):
                    continue
                nested_query = parse_qs(parsed.query)
                viewer_pdf_url = None
                if tag_name == "a":
                    for query_value in nested_query.get("file", []) + nested_query.get("url", []):
                        if ".pdf" in query_value.lower():
                            viewer_pdf_url = urljoin(absolute, query_value)
                            break
                if viewer_pdf_url:
                    absolute = viewer_pdf_url
                    parsed = urlparse(absolute)
                is_pdf = bool(viewer_pdf_url) or ".pdf" in parsed.path.lower() or mime_type.lower() == "application/pdf"
                if is_pdf:
                    if absolute not in seen_pdfs and len(seen_pdfs) < MAX_PDFS:
                        seen_pdfs.add(absolute)
                        try:
                            pdf_response = _safe_get(absolute, accept="application/pdf,*/*;q=0.8")
                            pdf_data = _read_limited(pdf_response, MAX_PDF_BYTES)
                            pdf_response.close()
                            pdf_text = extract_pdf_text(pdf_data)
                            if pdf_text:
                                documents.append({"title": link_text or absolute.rsplit("/", 1)[-1], "source": absolute, "kind": "pdf", "content": pdf_text})
                        except Exception as exc:
                            warnings.append(f"Could not read linked PDF {absolute}: {exc}")
                elif tag_name == "a" and len(seen_pages) + len(queue) < MAX_PAGES and keywords.search(link_text + " " + parsed.path):
                    if absolute not in seen_pages and absolute not in queue:
                        queue.append(absolute)
        except Exception as exc:
            warnings.append(f"Skipped {page_url}: {exc}")

    if not documents:
        warnings.append("No readable notice text or PDF was found in the limited public scan. Try a more specific notices/circulars page or upload the official document.")
    return {"pages_scanned": len(seen_pages), "documents": documents, "warnings": warnings}
