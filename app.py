
from __future__ import annotations

import random
import time
import os
import re
import secrets
import sqlite3
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from flask import Flask, jsonify, render_template, request, session
from werkzeug.utils import secure_filename

from website_reader import scan_public_website, extract_pdf_text

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
INSTANCE_DIR = BASE_DIR / "instance"
UPLOAD_DIR = BASE_DIR / "uploads"

INSTANCE_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(exist_ok=True)

DB_PATH = Path(
    os.getenv("DATABASE_PATH", str(INSTANCE_DIR / "nammanotice.sqlite3"))
)

ALLOWED_EXTENSIONS = {"pdf", "png", "jpg", "jpeg", "webp"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_CHAT_CONTEXT_CHARS = 45000

app = Flask(__name__)

app.config.update(
    SECRET_KEY=os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32),
    MAX_CONTENT_LENGTH=MAX_UPLOAD_BYTES,
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
)


def db_connect() -> sqlite3.Connection:
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with db_connect() as db:
        db.execute(
            """CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                kind TEXT NOT NULL,
                content TEXT NOT NULL,
                file_path TEXT,
                created_at TEXT NOT NULL
            )"""
        )
        db.execute(
            "CREATE INDEX IF NOT EXISTS idx_documents_session ON documents(session_id)"
        )


init_db()


def get_session_id() -> str:
    if "sid" not in session:
        session["sid"] = secrets.token_urlsafe(24)
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return str(session["sid"])


def csrf_valid() -> bool:
    supplied = request.headers.get("X-CSRF-Token", "")
    expected = session.get("csrf", "")
    return bool(expected) and secrets.compare_digest(supplied, str(expected))


def json_error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def save_document(
    title: str,
    source: str,
    kind: str,
    content: str,
    file_path: str | None = None,
) -> str:
    document_id = uuid.uuid4().hex

    with db_connect() as db:
        db.execute(
            "INSERT INTO documents(id,session_id,title,source,kind,content,file_path,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (
                document_id,
                get_session_id(),
                title[:240],
                source[:2000],
                kind,
                content[:80000],
                file_path,
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    return document_id


def list_documents() -> list[dict[str, Any]]:
    with db_connect() as db:
        rows = db.execute(
            "SELECT id,title,source,kind,created_at FROM documents WHERE session_id=? ORDER BY created_at DESC",
            (get_session_id(),),
        ).fetchall()

    return [dict(row) for row in rows]


def get_document_context() -> tuple[str, list[Path]]:
    with db_connect() as db:
        rows = db.execute(
            "SELECT title,source,kind,content,file_path FROM documents WHERE session_id=? ORDER BY created_at DESC",
            (get_session_id(),),
        ).fetchall()

    blocks: list[str] = []
    image_paths: list[Path] = []
    remaining = MAX_CHAT_CONTEXT_CHARS

    for row in rows:
        title = str(row["title"])
        source = str(row["source"])
        kind = str(row["kind"])
        content = str(row["content"])

        if kind == "image" and row["file_path"]:
            candidate = (BASE_DIR / str(row["file_path"])).resolve()

            if candidate.is_file() and UPLOAD_DIR.resolve() in candidate.parents:
                image_paths.append(candidate)

        block = (
            f"\n\n--- DOCUMENT: {title} ---\n"
            f"Source: {source}\n"
            f"Type: {kind}\n"
            f"{content}"
        )

        if remaining <= 0:
            break

        blocks.append(block[:remaining])
        remaining -= len(block)

    return "".join(blocks), image_paths


def get_gemini_response(
    question: str,
    language: str,
    context: str,
    image_paths: list[Path],
) -> str:

    api_key = os.getenv("GEMINI_API_KEY", "").strip()

    if not api_key:
        raise RuntimeError(
            "Gemini is not configured. Add GEMINI_API_KEY to your .env file or deployment environment variables."
        )

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise RuntimeError(
            "The Google Gen AI package is missing. Run: pip install -r requirements.txt"
        ) from exc

    model = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

    india_timezone = timezone(timedelta(hours=5, minutes=30))
    current_date = datetime.now(india_timezone).date().isoformat()

    client = genai.Client(api_key=api_key)

    system_instruction = (
        "You are NammaNotice, a multilingual college notice and document assistant. "
        "Answer questions about college notices, circulars, academic calendars, exams, "
        "timetables, holidays, events and uploaded documents. "
        f"TODAY'S DATE IN INDIA IS {current_date}. "
        "For event-related questions, compare every event date against today's date. "
        "An event before today is PAST. An event on today's date is TODAY. "
        "An event after today is UPCOMING. Never describe a past event as upcoming. "
        "Respect the campus requested by the student. Include an event only when "
        "the available document or event listing supports that campus. "
        "Do not include events from another campus. Do not assume that an event "
        "belongs to a campus merely because it is organized by the same university. "
        "If the campus cannot be confirmed, clearly mark it as unconfirmed and "
        "do not include it in a confirmed campus-specific list. "
        "Use the supplied document context as the source of truth. "
        "Do not invent dates, deadlines, rules, venues, fees or announcements. "
        "If the documents do not contain the answer, say clearly that the "
        "available sources do not confirm it and suggest checking the official college source. "
        "Cite document titles, source links and page numbers when visible in the context. "
        "Separate confirmed information from interpretation. "
        "Never claim to access private student portals. "
        f"Write the answer in {language}. Use clear headings when useful."
    )

    prompt = (
        "DOCUMENT CONTEXT (may be empty):\n"
        + (context.strip() or "No college documents have been added for this chat.")
        + "\n\nSTUDENT QUESTION:\n"
        + question.strip()
        + "\n\nAnswer only with information supported by the context. "
        "If context is absent or insufficient, state that plainly."
    )

    contents: list[Any] = [prompt]

    for image_path in image_paths[:4]:
        mime = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }.get(image_path.suffix.lower())

        if not mime:
            continue

        image_bytes = image_path.read_bytes()

        if len(image_bytes) <= 7 * 1024 * 1024:
            contents.append(
                types.Part.from_bytes(
                    data=image_bytes,
                    mime_type=mime,
                )
            )

    response = client.models.generate_content(
        model=model,
        contents=contents,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=0.2,
            max_output_tokens=1400,
        ),
    )

    answer = getattr(response, "text", None)

    if not answer:
        raise RuntimeError("Gemini returned an empty response. Please try again.")

    return answer.strip()


@app.before_request
def prepare_session():
    get_session_id()


@app.after_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault(
        "Referrer-Policy", "strict-origin-when-cross-origin"
    )
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Cache-Control", "no-store")
    return response


@app.get("/")
def index():
    return render_template("index.html", csrf_token=session["csrf"])


@app.get("/api/status")
def api_status():
    return jsonify(
        {
            "ok": True,
            "status": "online",
            "project": "NammaNotice",
            "gemini_connected": bool(os.getenv("GEMINI_API_KEY", "").strip()),
            "model_configured": bool(
                os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()
            ),
            "document_count": len(list_documents()),
        }
    )


@app.get("/api/documents")
def api_documents():
    return jsonify({"ok": True, "documents": list_documents()})


@app.post("/api/scan")
def api_scan():
    if not csrf_valid():
        return json_error(
            "Security token expired. Refresh the page and try again.", 403
        )

    data = request.get_json(silent=True) or {}
    url = str(data.get("url", "")).strip()

    if not url:
        return json_error("Enter the official college website URL.")

    try:
        result = scan_public_website(url)
    except ValueError as exc:
        return json_error(str(exc))
    except Exception as exc:
        app.logger.exception("Website scan failed")
        return json_error(f"The website could not be scanned: {exc}", 502)

    saved = []

    for item in result.get("documents", []):
        content = str(item.get("content", "")).strip()

        if content:
            doc_id = save_document(
                title=str(item.get("title") or "College webpage"),
                source=str(item.get("source") or url),
                kind=str(item.get("kind") or "webpage"),
                content=content,
            )

            saved.append(
                {
                    "id": doc_id,
                    "title": item.get("title"),
                    "source": item.get("source"),
                    "kind": item.get("kind"),
                }
            )

    return jsonify(
        {
            "ok": True,
            "message": f"Scanned {result.get('pages_scanned', 0)} page(s); added {len(saved)} readable document(s).",
            "pages_scanned": result.get("pages_scanned", 0),
            "documents": saved,
            "warnings": result.get("warnings", []),
        }
    )


@app.post("/api/upload")
def api_upload():
    if not csrf_valid():
        return json_error(
            "Security token expired. Refresh the page and try again.", 403
        )

    uploaded = request.files.get("file")

    if not uploaded or not uploaded.filename:
        return json_error("Choose a PDF or image file first.")

    original_name = secure_filename(uploaded.filename)
    suffix = Path(original_name).suffix.lower().lstrip(".")

    if suffix not in ALLOWED_EXTENSIONS:
        return json_error("Supported files: PDF, PNG, JPG, JPEG and WEBP.")

    raw = uploaded.read(MAX_UPLOAD_BYTES + 1)

    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        return json_error("File is empty or larger than 10 MB.")

    is_pdf = suffix == "pdf"
    is_image = suffix in {"png", "jpg", "jpeg", "webp"}

    if is_pdf and not raw.startswith(b"%PDF"):
        return json_error("The selected file does not appear to be a valid PDF.")

    if is_image:
        try:
            from PIL import Image
            from io import BytesIO

            with Image.open(BytesIO(raw)) as image:
                image.verify()

        except Exception:
            return json_error("The selected image could not be validated.")

    sid_folder = UPLOAD_DIR / re.sub(
        r"[^A-Za-z0-9_-]", "", get_session_id()
    )[:60]

    sid_folder.mkdir(parents=True, exist_ok=True)

    saved_name = f"{uuid.uuid4().hex}.{suffix}"
    destination = sid_folder / saved_name
    destination.write_bytes(raw)

    relative_path = str(destination.relative_to(BASE_DIR))

    if is_pdf:
        try:
            content = extract_pdf_text(raw, max_pages=40, max_chars=50000)
        except ValueError as exc:
            destination.unlink(missing_ok=True)
            return json_error(str(exc))

        if not content.strip():
            destination.unlink(missing_ok=True)
            return json_error(
                "No selectable text was found in this PDF. Try a text-based PDF or upload a clear image."
            )

        kind = "uploaded_pdf"
        stored_content = content

    else:
        kind = "image"
        stored_content = (
            "An image file is attached. Inspect it only when answering "
            "a question about the uploaded document/image."
        )

    doc_id = save_document(
        original_name,
        f"User upload: {original_name}",
        kind,
        stored_content,
        relative_path,
    )

    return jsonify(
        {
            "ok": True,
            "message": f"Added {original_name} to this chat.",
            "document": {
                "id": doc_id,
                "title": original_name,
                "kind": kind,
            },
        }
    )


@app.post("/api/chat")
def api_chat():
    if not csrf_valid():
        return json_error(
            "Security token expired. Refresh the page and try again.", 403
        )

    data = request.get_json(silent=True) or {}
    question = str(data.get("message", "")).strip()
    language = str(data.get("language", "English")).strip()[:40] or "English"

    if not question:
        return json_error("Type or dictate a question first.")

    if len(question) > 5000:
        return json_error("Please keep the question under 5,000 characters.")

    context, image_paths = get_document_context()

    try:
        answer = get_gemini_response(
            question, language, context, image_paths
        )

    except RuntimeError as exc:
        return json_error(str(exc), 503)

    except Exception:
        app.logger.exception("Gemini request failed")
        return json_error(
            "Gemini could not answer right now. Check your API key, model name and network connection, then try again.",
            502,
        )

    return jsonify(
        {
            "ok": True,
            "answer": answer,
            "language": language,
        }
    )


@app.post("/api/clear")
def api_clear():
    if not csrf_valid():
        return json_error(
            "Security token expired. Refresh the page and try again.", 403
        )

    with db_connect() as db:
        rows = db.execute(
            "SELECT file_path FROM documents WHERE session_id=?",
            (get_session_id(),),
        ).fetchall()

        db.execute(
            "DELETE FROM documents WHERE session_id=?",
            (get_session_id(),),
        )

    for row in rows:
        if row["file_path"]:
            path = (BASE_DIR / str(row["file_path"])).resolve()

            if UPLOAD_DIR.resolve() in path.parents:
                path.unlink(missing_ok=True)

    return jsonify(
        {
            "ok": True,
            "message": "Documents cleared from this chat.",
        }
    )


@app.errorhandler(413)
def request_too_large(_error):
    return json_error("Upload is too large. Maximum file size is 10 MB.", 413)


@app.errorhandler(404)
def not_found(_error):
    if request.path.startswith("/api/"):
        return json_error("API endpoint not found.", 404)

    return "Page not found", 404


if __name__ == "__main__":
    # Local development only. Production uses Gunicorn and binds to Render's port.
    app.run(
        host="127.0.0.1",
        port=int(os.getenv("PORT", "5000")),
        debug=False,
    )

