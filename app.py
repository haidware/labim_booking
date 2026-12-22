import base64
import csv
from datetime import date, datetime, timedelta, timezone
from email.message import EmailMessage
from functools import lru_cache
from html import escape
import hmac
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import sqlite3
import smtplib
import ssl
import time
from urllib.parse import quote, urlencode, urljoin, urlparse
from urllib.error import HTTPError, URLError
from urllib.request import Request as UrlRequest, urlopen
from uuid import UUID, uuid4

from dotenv import load_dotenv
import qrcode
from qrcode.image.svg import SvgPathImage
from reportlab.graphics.shapes import Drawing, Rect
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
from flask import (
    Flask,
    Response,
    abort,
    flash,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from werkzeug.utils import secure_filename
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix

try:
    from supabase import create_client
    from supabase_auth.errors import AuthApiError, AuthSessionMissingError
except ImportError:
    create_client = None
    AuthApiError = None
    AuthSessionMissingError = None

try:
    from pywebpush import WebPushException, webpush
except ImportError:
    WebPushException = None
    webpush = None

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "instance" / "booking_os.sqlite3"
ROOM_PHOTO_DIRECTORY = BASE_DIR / "instance" / "room_photos"
FLUTTER_WEB_BUILD_DIRECTORY = Path(os.getenv(
    "FLUTTER_WEB_BUILD_DIRECTORY",
    str(BASE_DIR / "hotel_booking_web_app" / "build" / "web"),
))
RENTAL_SERVICE_URL = os.getenv(
    "RENTAL_SERVICE_URL",
    "https://labimhouserental-production.up.railway.app",
).rstrip("/")
RENTAL_PROXY_PREFIX = "/rentals"
RENTAL_PROXY_RETRYABLE_STATUS_CODES = {502, 503, 504}
RENTAL_PROXY_RETRY_DELAYS = (1, 2, 4, 8, 15, 20)
ROOM_PHOTO_BUCKET = "room-photos"
SHORTLET_VIDEO_BUCKET = "shortlet-videos"
ONLINE_HOLD_MINUTES = 30
DEFAULT_HOTEL_ID = "00000000-0000-0000-0000-000000000001"
TRIAL_DAYS = 30
MONTHLY_PLAN_AMOUNT = 80_000
ANNUAL_PLAN_AMOUNT = 800_000
PAYSTACK_API_BASE = "https://api.paystack.co"
MAX_ROOM_PHOTO_BYTES = 5 * 1024 * 1024
MAX_ROOM_PHOTOS = 5
ALLOWED_ROOM_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
MAX_ROOM_VIDEO_BYTES = 100 * 1024 * 1024
MAX_ROOM_VIDEO_SECONDS = 3 * 60
MAX_HOTEL_PHOTOS = 5
NIGERIAN_STATES = (
    "Abia", "Adamawa", "Akwa Ibom", "Anambra", "Bauchi", "Bayelsa",
    "Benue", "Borno", "Cross River", "Delta", "Ebonyi", "Edo", "Ekiti",
    "Enugu", "Federal Capital Territory", "Gombe", "Imo", "Jigawa",
    "Kaduna", "Kano", "Katsina", "Kebbi", "Kogi", "Kwara", "Lagos",
    "Nasarawa", "Niger", "Ogun", "Ondo", "Osun", "Oyo", "Plateau",
    "Rivers", "Sokoto", "Taraba", "Yobe", "Zamfara",
)
PUBLIC_PRICE_RANGES = (
    ("10000-50000", "₦10,000–₦50,000", 10_000, 50_001),
    ("50000-100000", "Above ₦50,000–₦100,000", 50_001, 100_001),
    ("100000-200000", "Above ₦100,000–₦200,000", 100_001, 200_001),
    ("200000-plus", "Above ₦200,000", 200_001, None),
)
load_dotenv(BASE_DIR / ".env")
SUPABASE_URL = os.getenv("SUPABASE_URL", "https://frmekmypefrwvocepjmg.supabase.co")
SUPABASE_ANON_KEY = os.getenv("SUPABASE_ANON_KEY", "")
SUPABASE_SECRET_KEY = os.getenv("SUPABASE_SECRET_KEY", "") or os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_ENABLED = bool(SUPABASE_URL and SUPABASE_ANON_KEY and SUPABASE_SECRET_KEY and create_client)
VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "").strip()
VAPID_SUBJECT = os.getenv("VAPID_SUBJECT", "mailto:admin@example.com").strip()
if bool(VAPID_PUBLIC_KEY) != bool(VAPID_PRIVATE_KEY):
    raise RuntimeError(
        "Set both VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY to enable push notifications."
    )
HAIDWARE_CONTROLLER_USERNAME = os.getenv("HAIDWARE_CONTROLLER_USERNAME", "").strip()
HAIDWARE_CONTROLLER_PASSWORD = os.getenv("HAIDWARE_CONTROLLER_PASSWORD", "")
FLASK_SECRET_KEY = os.getenv("FLASK_SECRET_KEY")
IS_PRODUCTION = bool(
    os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RENDER")
)
if IS_PRODUCTION and not FLASK_SECRET_KEY:
    raise RuntimeError("Set FLASK_SECRET_KEY in production service variables before deploying.")
if IS_PRODUCTION and SUPABASE_ANON_KEY and not SUPABASE_SECRET_KEY:
    raise RuntimeError("Set SUPABASE_SECRET_KEY in production service variables before enabling Supabase.")

app = Flask(__name__)
if IS_PRODUCTION:
    app.wsgi_app = ProxyFix(app.wsgi_app, x_host=1, x_proto=1)
app.config["SECRET_KEY"] = FLASK_SECRET_KEY or "local-development-key-change-before-deploy"
app.config["DATABASE"] = DATABASE
app.config["SUPABASE_ENABLED"] = SUPABASE_ENABLED
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = IS_PRODUCTION
app.config["MAX_CONTENT_LENGTH"] = (
    MAX_ROOM_PHOTOS * MAX_ROOM_PHOTO_BYTES + MAX_ROOM_VIDEO_BYTES + 1024 * 1024
)


class SupabaseSessionExpired(Exception):
    def __init__(self, role):
        self.role = role


class BookingAvailabilityConflict(ValueError):
    pass


@lru_cache(maxsize=1)
def get_supabase_admin():
    if not SUPABASE_ENABLED:
        return None
    return create_client(SUPABASE_URL, SUPABASE_SECRET_KEY)


def get_supabase_auth():
    if not SUPABASE_ENABLED:
        return None
    return create_client(SUPABASE_URL, SUPABASE_ANON_KEY)


def get_request_supabase():
    if not SUPABASE_ENABLED or not session.get("supabase_access_token"):
        return None
    if g.get("supabase_client") is not None:
        return g.supabase_client
    client = get_supabase_auth()
    try:
        auth_response = client.auth.set_session(
            session["supabase_access_token"],
            session.get("supabase_refresh_token", ""),
        )
    except (AuthApiError, AuthSessionMissingError) as error:
        role = session.get("user_role", "reception")
        session.clear()
        raise SupabaseSessionExpired(role) from error
    if not auth_response.session:
        role = session.get("user_role", "reception")
        session.clear()
        raise SupabaseSessionExpired(role)
    session["supabase_access_token"] = auth_response.session.access_token
    session["supabase_refresh_token"] = auth_response.session.refresh_token
    g.supabase_client = client
    return client


def auth_email(username):
    import hashlib

    username = username.strip().lower()
    return f"{hashlib.sha256(username.encode()).hexdigest()}@login.labim.invalid"

def get_db():
    if "db" not in g:
        DATABASE.parent.mkdir(exist_ok=True)
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db


def current_hotel_id():
    return session.get("hotel_id", DEFAULT_HOTEL_ID)


def form_text(value, default=""):
    if value is None:
        return default
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def hotel_details(hotel_id=None):
    hotel_id = hotel_id or current_hotel_id()
    if SUPABASE_ENABLED:
        result = get_supabase_admin().table("hotels").select(
            "id, hotel_number, name, slug, address, city, state, "
            "description, photo_paths, advert_video_path"
        ).eq("id", hotel_id).limit(1).execute().data
        return result[0] if result else None
    row = get_db().execute(
        """SELECT id, hotel_number, name, slug, address, city, state,
        description, photo_paths, advert_video_path
        FROM hotels WHERE id = ?""",
        (hotel_id,),
    ).fetchone()
    return dict(row) if row else None


def save_hotel_profile(form):
    description = form_text(form.get("description"))
    if len(description) > 1200:
        raise ValueError("Hotel description must be 1,200 characters or fewer.")
    hotel_id = current_hotel_id()
    if SUPABASE_ENABLED:
        result = get_supabase_admin().table("hotels").update({
            "description": description,
        }).eq("id", hotel_id).execute()
        if not result.data:
            raise ValueError("Hotel profile not found.")
        return
    result = get_db().execute(
        "UPDATE hotels SET description = ? WHERE id = ?",
        (description, hotel_id),
    )
    if result.rowcount != 1:
        raise ValueError("Hotel profile not found.")
    get_db().commit()


def save_hotel_photos(uploaded_files):
    uploads = [item for item in uploaded_files if item and item.filename]
    if not uploads:
        raise ValueError("Choose at least one hotel photo to upload.")
    validated_uploads = _validate_photo_uploads(
        uploads, "hotel", MAX_HOTEL_PHOTOS
    )
    hotel_id = current_hotel_id()
    new_paths = []
    if SUPABASE_ENABLED:
        admin = get_supabase_admin()
        existing_rows = admin.table("hotels").select(
            "photo_paths"
        ).eq("id", hotel_id).limit(1).execute().data
        if not existing_rows:
            raise ValueError("Hotel profile not found.")
        old_paths = hotel_photo_paths(existing_rows[0])
        if len(old_paths) + len(validated_uploads) > MAX_HOTEL_PHOTOS:
            remaining = MAX_HOTEL_PHOTOS - len(old_paths)
            raise ValueError(
                f"Your hotel gallery has {len(old_paths)} photos. "
                f"Add no more than {remaining} more."
            )
        try:
            for extension, content, content_type in validated_uploads:
                photo_path = f"{hotel_id}/{uuid4().hex}{extension}"
                admin.storage.from_(ROOM_PHOTO_BUCKET).upload(
                    photo_path,
                    content,
                    {"content-type": content_type, "upsert": "true"},
                )
                new_paths.append(photo_path)
            admin.table("hotels").update({
                "photo_paths": old_paths + new_paths,
            }).eq("id", hotel_id).execute()
        except Exception:
            app.logger.exception(
                "Could not save hotel photos for hotel %s", hotel_id
            )
            if new_paths:
                admin.storage.from_(ROOM_PHOTO_BUCKET).remove(new_paths)
            raise
        return

    existing = get_db().execute(
        "SELECT photo_paths FROM hotels WHERE id = ?", (hotel_id,)
    ).fetchone()
    if not existing:
        raise ValueError("Hotel profile not found.")
    old_paths = hotel_photo_paths(dict(existing))
    if len(old_paths) + len(validated_uploads) > MAX_HOTEL_PHOTOS:
        remaining = MAX_HOTEL_PHOTOS - len(old_paths)
        raise ValueError(
            f"Your hotel gallery has {len(old_paths)} photos. "
            f"Add no more than {remaining} more."
        )
    ROOM_PHOTO_DIRECTORY.mkdir(parents=True, exist_ok=True)
    try:
        for extension, content, _content_type in validated_uploads:
            photo_path = f"{hotel_id}/{uuid4().hex}{extension}"
            destination = ROOM_PHOTO_DIRECTORY / photo_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
            new_paths.append(photo_path)
        result = get_db().execute(
            "UPDATE hotels SET photo_paths = ? WHERE id = ?",
            (json.dumps(old_paths + new_paths), hotel_id),
        )
        if result.rowcount != 1:
            raise ValueError("Hotel profile not found.")
        get_db().commit()
    except Exception:
        get_db().rollback()
        app.logger.exception("Could not save hotel photos for hotel %s", hotel_id)
        for photo_path in new_paths:
            destination = ROOM_PHOTO_DIRECTORY / photo_path
            if destination.is_file():
                destination.unlink()
        raise


def _validate_hotel_advert_video(video):
    extension = Path(secure_filename(video.filename)).suffix.lower()
    video_types = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
    }
    content_type = video_types.get(extension)
    if content_type is None or video.mimetype != content_type:
        raise ValueError("Use an MP4 or MOV hotel advert video.")
    content = video.stream.read(MAX_ROOM_VIDEO_BYTES + 1)
    if not content or len(content) > MAX_ROOM_VIDEO_BYTES:
        raise ValueError("The hotel advert video must be between 1 byte and 100 MB.")
    duration = _video_container_duration_seconds(content)
    if duration is None or duration <= 0:
        raise ValueError("The uploaded file is not a supported MP4 or MOV video.")
    if duration > MAX_ROOM_VIDEO_SECONDS:
        raise ValueError("The hotel advert video must be 3 minutes or shorter.")
    return content, content_type, extension


def _verify_hotel_advert_video_object(admin, video_path):
    video_info = admin.storage.from_(ROOM_PHOTO_BUCKET).info(video_path)
    video_metadata = video_info.get("metadata") or {}
    expected_content_type = (
        "video/quicktime" if video_path.endswith(".mov") else "video/mp4"
    )
    stored_content_types = [
        value for value in (
            video_metadata.get("mimetype"),
            video_metadata.get("contentType"),
            video_metadata.get("content_type"),
            video_info.get("mimetype"),
            video_info.get("contentType"),
            video_info.get("content_type"),
        )
        if isinstance(value, str) and value.strip()
    ]
    video_content_type = next((
        value for value in stored_content_types
        if value.split(";", 1)[0].strip().lower() != "application/octet-stream"
    ), stored_content_types[0] if stored_content_types else "")
    video_content_type = video_content_type.split(";", 1)[0].strip().lower()
    if video_content_type not in ("", "application/octet-stream", expected_content_type):
        raise ValueError("The uploaded hotel advert video has an invalid file type.")
    try:
        video_size = int(video_metadata.get(
            "size",
            video_metadata.get(
                "contentLength",
                video_info.get("size", video_info.get("contentLength", 0)),
            ),
        ))
    except (TypeError, ValueError):
        video_size = 0
    if video_size <= 0 or video_size > MAX_ROOM_VIDEO_BYTES:
        raise ValueError("The hotel advert video size could not be verified or exceeds 100 MB.")


def save_hotel_advert_video(
    uploaded_video, uploaded_video_path="", video_duration="", hotel_id=None
):
    video = uploaded_video if uploaded_video and uploaded_video.filename else None
    uploaded_video_path = form_text(uploaded_video_path)
    if video and uploaded_video_path:
        raise ValueError("Upload the hotel advert video only once.")
    if not video and not uploaded_video_path:
        raise ValueError("Choose an MP4 or MOV hotel advert video to upload.")

    hotel_id = current_hotel_id() if hotel_id is None else str(hotel_id)
    existing = hotel_details(hotel_id)
    if not existing:
        raise ValueError("Hotel profile not found.")
    old_video_path = form_text(existing.get("advert_video_path"))
    validated_video = _validate_hotel_advert_video(video) if video else None
    new_video_path = uploaded_video_path
    if uploaded_video_path:
        if not SUPABASE_ENABLED:
            raise ValueError("Direct video uploads require Supabase storage.")
        expected_path = re.fullmatch(
            rf"{re.escape(hotel_id)}/[a-f0-9]{{32}}\.(mp4|mov)",
            uploaded_video_path,
        )
        try:
            reported_duration = float(video_duration)
        except (TypeError, ValueError) as error:
            raise ValueError("The hotel advert video duration could not be verified.") from error
        if (
            not expected_path
            or not math.isfinite(reported_duration)
            or reported_duration <= 0
            or reported_duration > MAX_ROOM_VIDEO_SECONDS
        ):
            raise ValueError("The hotel advert video must be 3 minutes or shorter.")

    uploaded_new_video = False
    try:
        if validated_video:
            content, content_type, extension = validated_video
            new_video_path = f"{hotel_id}/{uuid4().hex}{extension}"
            if SUPABASE_ENABLED:
                get_supabase_admin().storage.from_(ROOM_PHOTO_BUCKET).upload(
                    new_video_path,
                    content,
                    {"content-type": content_type, "upsert": "true"},
                )
            else:
                destination = ROOM_PHOTO_DIRECTORY / new_video_path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
            uploaded_new_video = True
        if SUPABASE_ENABLED:
            admin = get_supabase_admin()
            if uploaded_video_path:
                _verify_hotel_advert_video_object(admin, new_video_path)
            result = admin.table("hotels").update({
                "advert_video_path": new_video_path,
            }).eq("id", hotel_id).execute()
            if not result.data:
                raise ValueError("Hotel profile not found.")
        else:
            result = get_db().execute(
                "UPDATE hotels SET advert_video_path = ? WHERE id = ?",
                (new_video_path, hotel_id),
            )
            if result.rowcount != 1:
                raise ValueError("Hotel profile not found.")
            get_db().commit()
    except Exception:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        if new_video_path and (uploaded_new_video or uploaded_video_path):
            try:
                if SUPABASE_ENABLED:
                    get_supabase_admin().storage.from_(ROOM_PHOTO_BUCKET).remove(
                        [new_video_path]
                    )
                else:
                    destination = ROOM_PHOTO_DIRECTORY / new_video_path
                    if destination.is_file():
                        destination.unlink()
            except Exception:
                app.logger.exception(
                    "Could not clean up hotel advert video for hotel %s",
                    hotel_id,
                )
        raise

    if old_video_path and old_video_path != new_video_path:
        try:
            if SUPABASE_ENABLED:
                get_supabase_admin().storage.from_(ROOM_PHOTO_BUCKET).remove(
                    [old_video_path]
                )
            else:
                old_file = ROOM_PHOTO_DIRECTORY / old_video_path
                if old_file.is_file():
                    old_file.unlink()
        except Exception:
            app.logger.exception(
                "Could not remove the replaced hotel advert video for hotel %s",
                hotel_id,
            )


def save_hotel_event_image(hotel_id, uploaded_file):
    validated_upload = _validate_photo_uploads(
        [uploaded_file], "event", 1
    )[0]
    extension, content, content_type = validated_upload
    photo_path = f"{hotel_id}/{uuid4().hex}{extension}"
    if SUPABASE_ENABLED:
        admin = get_supabase_admin()
        try:
            admin.storage.from_(ROOM_PHOTO_BUCKET).upload(
                photo_path,
                content,
                {"content-type": content_type, "upsert": "true"},
            )
        except Exception:
            app.logger.exception(
                "Could not upload event image for hotel %s", hotel_id
            )
            raise
        return online_photo_url(photo_path)

    destination = ROOM_PHOTO_DIRECTORY / photo_path
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    except OSError:
        app.logger.exception(
            "Could not save event image for hotel %s", hotel_id
        )
        if destination.is_file():
            destination.unlink()
        raise
    return url_for("online_room_photo", photo_path=photo_path, _external=True)


def hotel_photo_paths(hotel):
    paths = hotel.get("photo_paths") or []
    if isinstance(paths, str):
        try:
            paths = json.loads(paths)
        except json.JSONDecodeError:
            return []
    if not isinstance(paths, list):
        return []
    return [path for path in paths if isinstance(path, str) and path][:MAX_HOTEL_PHOTOS]


def command_center_hotels(include_advert_video=False):
    hotel_columns = [
        "id", "hotel_number", "name", "slug", "city", "state",
        "discount_percent", "discount_start_date", "discount_end_date",
        "discount_cancelled_at", "pricing_mode",
    ]
    if include_advert_video:
        hotel_columns.append("advert_video_path")
    selected_columns = ", ".join(hotel_columns)
    if SUPABASE_ENABLED:
        hotels = get_supabase_admin().table("hotels").select(
            selected_columns
        ).order("hotel_number").execute().data
    else:
        rows = get_db().execute(
        f"SELECT {selected_columns} FROM hotels ORDER BY hotel_number"
        ).fetchall()
        hotels = [dict(row) for row in rows]
    for hotel in hotels:
        hotel["pricing_mode"] = hotel.get("pricing_mode") or "discount"
        hotel["room_categories"] = hotel_room_categories(hotel["id"])
        hotel["flat_rates"] = hotel_flat_rates(hotel["id"])
        first_event_rate = hotel["flat_rates"][0] if hotel["flat_rates"] else {}
        hotel["flat_rate_event_start_date"] = first_event_rate.get(
            "event_start_date", date.today().isoformat()
        )
        hotel["flat_rate_event_end_date"] = first_event_rate.get(
            "event_end_date", date.today().isoformat()
        )
    return hotels


def hotel_room_categories(hotel_id):
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("rooms").select(
            "name"
        ).eq("hotel_id", hotel_id).order("name").execute().data
        categories = {form_text(row.get("name")) for row in rows}
    else:
        rows = get_db().execute(
            "SELECT DISTINCT name FROM rooms WHERE hotel_id = ? ORDER BY name",
            (hotel_id,),
        ).fetchall()
        categories = {form_text(row["name"]) for row in rows}
    return sorted(category for category in categories if category)


def hotel_flat_rates(hotel_id):
    if SUPABASE_ENABLED:
        return get_supabase_admin().table("hotel_flat_rates").select(
            "room_type, nightly_rate, event_start_date, event_end_date"
        ).eq("hotel_id", hotel_id).order("room_type").execute().data
    rows = get_db().execute(
        """SELECT room_type, nightly_rate, event_start_date, event_end_date
        FROM hotel_flat_rates
        WHERE hotel_id = ? ORDER BY room_type""",
        (hotel_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def hotel_events(hotel_id, *, active_only=False, upcoming_only=False):
    if SUPABASE_ENABLED:
        query = get_supabase_admin().table("hotel_events").select(
            "id, hotel_id, title, description, image_url, read_more_url, "
            "start_date, end_date, premium_packages, is_active, created_at, updated_at"
        ).eq("hotel_id", hotel_id)
        if active_only:
            query = query.eq("is_active", True)
        if upcoming_only:
            query = query.gte("end_date", date.today().isoformat())
        rows = query.order("start_date").order("title").execute().data
        return [normalize_hotel_event(row) for row in rows]
    clauses = ["hotel_id = ?"]
    values = [hotel_id]
    if active_only:
        clauses.append("is_active = 1")
    if upcoming_only:
        clauses.append("end_date >= ?")
        values.append(date.today().isoformat())
    rows = get_db().execute(
        """SELECT id, hotel_id, title, description, image_url, read_more_url,
        start_date, end_date, premium_packages_json, is_active, created_at, updated_at
        FROM hotel_events WHERE """ + " AND ".join(clauses) +
        " ORDER BY start_date, title",
        values,
    ).fetchall()
    return [normalize_hotel_event(dict(row)) for row in rows]


def normalize_hotel_event(event):
    event = dict(event)
    if "premium_packages_json" in event:
        event["premium_packages"] = json.loads(
            event.pop("premium_packages_json") or "[]"
        )
    else:
        event["premium_packages"] = event.get("premium_packages") or []
    return event


def upcoming_hotel_events_by_hotel(hotel_ids):
    hotel_ids = list(dict.fromkeys(str(hotel_id) for hotel_id in hotel_ids))
    if not hotel_ids:
        return {}
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("hotel_events").select(
            "id, hotel_id, title, description, image_url, read_more_url, "
            "start_date, end_date, premium_packages, is_active, created_at, updated_at"
        ).in_("hotel_id", hotel_ids).eq(
            "is_active", True
        ).gte(
            "end_date", date.today().isoformat()
        ).order(
            "start_date"
        ).order(
            "title"
        ).execute().data
    else:
        placeholders = ", ".join("?" for _ in hotel_ids)
        rows = get_db().execute(
            """SELECT id, hotel_id, title, description, image_url,
            read_more_url, start_date, end_date, premium_packages_json,
            is_active, created_at, updated_at FROM hotel_events
            WHERE hotel_id IN (""" + placeholders + """)
            AND is_active = 1 AND end_date >= ?
            ORDER BY start_date, title""",
            (*hotel_ids, date.today().isoformat()),
        ).fetchall()

    events_by_hotel = {}
    for row in rows:
        event = normalize_hotel_event(row)
        events_by_hotel.setdefault(str(event["hotel_id"]), []).append(event)
    return events_by_hotel


def public_hotel_event_payload(event):
    return {
        "id": str(event["id"]),
        "title": event["title"],
        "description": event["description"],
        "image_url": event["image_url"],
        "read_more_url": event["read_more_url"],
        "start_date": event["start_date"],
        "end_date": event["end_date"],
        "premium_packages": event["premium_packages"],
    }


def parse_hotel_event_id(value):
    event_id = form_text(value)
    if not event_id:
        return None
    try:
        return str(UUID(event_id))
    except (AttributeError, TypeError, ValueError) as error:
        raise ValueError("Choose a valid event for this hotel.") from error


def hotel_event(hotel_id, event_id, *, active_only=True):
    if not event_id:
        return None
    if SUPABASE_ENABLED:
        query = get_supabase_admin().table("hotel_events").select(
            "id, hotel_id, title, description, image_url, read_more_url, "
            "start_date, end_date, premium_packages, is_active, "
            "created_at, updated_at"
        ).eq("id", event_id).eq("hotel_id", hotel_id)
        if active_only:
            query = query.eq("is_active", True)
        rows = query.limit(1).execute().data
        return normalize_hotel_event(rows[0]) if rows else None
    query = """SELECT id, hotel_id, title, description, image_url, read_more_url,
        start_date, end_date, is_active, premium_packages_json, created_at,
        updated_at FROM hotel_events
        WHERE id = ? AND hotel_id = ?"""
    values = [event_id, hotel_id]
    if active_only:
        query += " AND is_active = 1"
    row = get_db().execute(query, values).fetchone()
    return normalize_hotel_event(dict(row)) if row else None


def parse_event_packages(form):
    try:
        package_count = int(form.get("package_count", "0") or "0")
    except (TypeError, ValueError) as error:
        raise ValueError("Enter valid premium package details.") from error
    if not 0 <= package_count <= 20:
        raise ValueError("An event can have up to 20 premium packages.")

    packages = []
    package_ids = set()
    package_names = set()
    for package_index in range(package_count):
        prefix = f"packages[{package_index}]"
        name = form_text(form.get(f"{prefix}[name]"))
        description = form_text(form.get(f"{prefix}[description]"))
        ticket_fee_text = form_text(form.get(f"{prefix}[ticket_fee]"))
        partner_fee_enabled = form.get(f"{prefix}[partner_fee_enabled]") == "1"
        partner_fee_text = (
            form_text(form.get(f"{prefix}[partner_fee]"))
            if partner_fee_enabled else ""
        )
        package_id = form_text(form.get(f"{prefix}[id]"))
        try:
            charge_count = int(
                form.get(f"{prefix}[charge_count]", "0") or "0"
            )
        except (TypeError, ValueError) as error:
            raise ValueError("Enter valid additional package charges.") from error
        if not any((name, description, ticket_fee_text, partner_fee_text,
                    package_id)) and charge_count == 0:
            continue
        if not name or len(name) > 100:
            raise ValueError("Each premium package needs a name of at most 100 characters.")
        if len(description) > 1000:
            raise ValueError("Package details must be 1,000 characters or fewer.")
        normalized_name = name.casefold()
        if normalized_name in package_names:
            raise ValueError("Premium package names must be unique within an event.")
        package_names.add(normalized_name)
        if not 0 <= charge_count <= 20:
            raise ValueError("A premium package can have up to 20 additional charges.")
        try:
            package_id = str(UUID(package_id)) if package_id else str(uuid4())
            ticket_fee = int(ticket_fee_text or "0")
            partner_fee = int(partner_fee_text or "0")
        except (TypeError, ValueError) as error:
            raise ValueError("Enter valid premium package fees.") from error
        if package_id in package_ids:
            raise ValueError("Premium package IDs must be unique.")
        package_ids.add(package_id)
        if not 0 <= ticket_fee <= 1_000_000_000:
            raise ValueError("Ticket fees must be between ₦0 and ₦1,000,000,000.")
        if not 0 <= partner_fee <= 1_000_000_000:
            raise ValueError("Partner fees must be between ₦0 and ₦1,000,000,000.")

        additional_charges = []
        for charge_index in range(charge_count):
            charge_prefix = f"{prefix}[charges][{charge_index}]"
            charge_name = form_text(form.get(f"{charge_prefix}[name]"))
            charge_amount_text = form_text(form.get(f"{charge_prefix}[amount]"))
            if not charge_name and not charge_amount_text:
                continue
            try:
                charge_amount = int(charge_amount_text)
            except (TypeError, ValueError) as error:
                raise ValueError("Enter a valid amount for each additional charge.") from error
            if not charge_name or len(charge_name) > 100:
                raise ValueError("Each additional charge needs a name of at most 100 characters.")
            if not 1 <= charge_amount <= 1_000_000_000:
                raise ValueError("Additional charges must be between ₦1 and ₦1,000,000,000.")
            additional_charges.append({
                "name": charge_name,
                "amount": charge_amount,
            })
        packages.append({
            "id": package_id,
            "name": name,
            "description": description,
            "ticket_fee": ticket_fee,
            "partner_fee": partner_fee,
            "additional_charges": additional_charges,
        })
    return packages


def hotel_event_room_rates(event_id):
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table(
            "hotel_event_room_rates"
        ).select("room_type, nightly_rate").eq(
            "event_id", event_id
        ).execute().data
        return {
            row["room_type"]: int(row["nightly_rate"])
            for row in rows
        }
    rows = get_db().execute(
        """SELECT room_type, nightly_rate FROM hotel_event_room_rates
        WHERE event_id = ?""",
        (event_id,),
    ).fetchall()
    return {row["room_type"]: int(row["nightly_rate"]) for row in rows}


def hotel_pricing_rules(
    hotel_id, check_in=None, check_out=None, event_id=None
):
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("hotels").select(
            "pricing_mode, discount_percent, discount_start_date, "
            "discount_end_date, discount_cancelled_at"
        ).eq("id", hotel_id).limit(1).execute().data
        hotel = rows[0] if rows else None
    else:
        row = get_db().execute(
            """SELECT pricing_mode, discount_percent, discount_start_date,
            discount_end_date, discount_cancelled_at FROM hotels WHERE id = ?""",
            (hotel_id,),
        ).fetchone()
        hotel = dict(row) if row else None
    if not hotel:
        return {"mode": "discount", "discount_percent": 0, "flat_rates": {}}
    flat_rates = {}
    if event_id:
        selected_event = hotel_event(hotel_id, event_id)
        if not selected_event:
            raise ValueError("Choose an active event for this hotel.")
        if check_in is None or check_out is None:
            raise ValueError("Choose valid stay dates for this event.")
        event_start = date.fromisoformat(str(selected_event["start_date"]))
        event_end = date.fromisoformat(str(selected_event["end_date"]))
        if check_in < event_start or check_out > event_end + timedelta(days=1):
            raise ValueError("The stay must fall within the selected event dates.")
        flat_rates = hotel_event_room_rates(event_id)
    return {
        "mode": "flat_rate" if event_id else (
            hotel.get("pricing_mode") or "discount"
        ),
        "discount_percent": active_hotel_discount_percent(
            hotel_id, hotel=hotel
        ) if not event_id else 0,
        "flat_rates": flat_rates,
    }


def active_hotel_discount_percent(hotel_id, booking_date=None, hotel=None):
    booking_date = booking_date or date.today()
    if hotel is None:
        if SUPABASE_ENABLED:
            rows = get_supabase_admin().table("hotels").select(
                "pricing_mode, discount_percent, discount_start_date, "
                "discount_end_date, discount_cancelled_at"
            ).eq("id", hotel_id).limit(1).execute().data
            hotel = rows[0] if rows else None
        else:
            row = get_db().execute(
                """SELECT pricing_mode, discount_percent, discount_start_date,
                discount_end_date, discount_cancelled_at FROM hotels WHERE id = ?""",
                (hotel_id,),
            ).fetchone()
            hotel = dict(row) if row else None
    if (
        not hotel
        or hotel.get("pricing_mode", "discount") != "discount"
        or hotel.get("discount_cancelled_at")
    ):
        return 0
    try:
        percent = int(hotel.get("discount_percent") or 0)
    except (TypeError, ValueError):
        app.logger.warning(
            "Ignoring invalid discount percentage for hotel %s", hotel_id
        )
        return 0
    if percent == 0:
        return 0
    if not 1 <= percent <= 99:
        app.logger.warning(
            "Ignoring out-of-range discount percentage for hotel %s", hotel_id
        )
        return 0
    try:
        starts_on = date.fromisoformat(str(hotel.get("discount_start_date", "")))
        ends_on = date.fromisoformat(str(hotel.get("discount_end_date", "")))
    except (TypeError, ValueError):
        app.logger.warning(
            "Ignoring discount with invalid dates for hotel %s", hotel_id
        )
        return 0
    return percent if starts_on <= booking_date <= ends_on else 0


def discounted_room_rate(rate, discount_percent):
    rate = int(rate)
    if rate <= 0 or discount_percent <= 0:
        return rate
    return max(1, (rate * (100 - discount_percent) + 50) // 100)


def command_center_discount_status(hotel):
    if not hotel.get("discount_percent") or not hotel.get("discount_start_date"):
        return "Not set"
    if hotel.get("discount_cancelled_at"):
        return "Cancelled"
    try:
        starts_on = date.fromisoformat(str(hotel["discount_start_date"]))
        ends_on = date.fromisoformat(str(hotel["discount_end_date"]))
    except (KeyError, TypeError, ValueError):
        return "Not set"
    if date.today() < starts_on:
        return "Scheduled"
    if date.today() > ends_on:
        return "Expired"
    return "Active"


def command_center_hotel_ids():
    if SUPABASE_ENABLED:
        codes = get_supabase_admin().table(
            "hotel_registration_codes"
        ).select(
            "hotel_number, issued_at, redeemed_at, hotel_id"
        ).order("hotel_number", desc=True).execute().data
        hotel_names = {
            hotel["id"]: hotel["name"]
            for hotel in get_supabase_admin().table("hotels").select(
                "id, name"
            ).execute().data
        }
    else:
        codes = [
            dict(row) for row in get_db().execute(
                """SELECT hotel_number, issued_at, redeemed_at, hotel_id
                FROM hotel_registration_codes ORDER BY hotel_number DESC"""
            ).fetchall()
        ]
        hotel_names = {
            hotel["id"]: hotel["name"]
            for hotel in get_db().execute(
                "SELECT id, name FROM hotels"
            ).fetchall()
        }
    return [
        {
            **code,
            "hotel_code": f"HOTEL-{int(code['hotel_number']):04d}",
            "hotel_name": hotel_names.get(code.get("hotel_id"), ""),
        }
        for code in codes
    ]


def shortlet_listings(*, published_only=False):
    if SUPABASE_ENABLED:
        query = get_supabase_admin().table("shortlet_listings").select("*")
        if published_only:
            query = query.eq("status", "published")
        rows = query.order("updated_at", desc=True).execute().data or []
    else:
        query = "SELECT * FROM shortlet_listings"
        if published_only:
            query += " WHERE status = 'published'"
        query += " ORDER BY updated_at DESC"
        rows = [dict(row) for row in get_db().execute(query).fetchall()]
    for row in rows:
        photos = row.get("photo_urls") or []
        if isinstance(photos, str):
            try:
                photos = json.loads(photos)
            except json.JSONDecodeError:
                photos = []
        row["photo_urls"] = (
            [photo for photo in photos if isinstance(photo, str)][
                :MAX_HOTEL_PHOTOS
            ]
            if isinstance(photos, list)
            else []
        )
        row["video_url"] = shortlet_video_url(row.get("video_path", ""))
    return rows


def zero_listing_traffic():
    return {
        "views_all_time": 0,
        "visitors_all_time": 0,
        "views_today": 0,
        "visitors_today": 0,
        "views_7_days": 0,
        "visitors_7_days": 0,
        "views_30_days": 0,
        "visitors_30_days": 0,
    }


def command_center_listing_traffic():
    now = datetime.now(timezone.utc)
    nigeria_timezone = timezone(timedelta(hours=1))
    today_start = now.astimezone(nigeria_timezone).replace(
        hour=0, minute=0, second=0, microsecond=0
    ).astimezone(timezone.utc)
    seven_day_start = now - timedelta(days=7)
    thirty_day_start = now - timedelta(days=30)
    window_starts = (
        today_start.isoformat(),
        seven_day_start.isoformat(),
        thirty_day_start.isoformat(),
    )
    if SUPABASE_ENABLED:
        result = get_supabase_admin().rpc(
            "get_command_center_listing_traffic",
            {
                "p_today_start": window_starts[0],
                "p_seven_day_start": window_starts[1],
                "p_thirty_day_start": window_starts[2],
            },
        ).execute()
        return result.data or []
    metric_query = """SELECT listing_type, {listing_id},
        COUNT(*) AS views_all_time,
        COUNT(DISTINCT visitor_hash) AS visitors_all_time,
        SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS views_today,
        COUNT(DISTINCT CASE WHEN created_at >= ? THEN visitor_hash END)
            AS visitors_today,
        SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS views_7_days,
        COUNT(DISTINCT CASE WHEN created_at >= ? THEN visitor_hash END)
            AS visitors_7_days,
        SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS views_30_days,
        COUNT(DISTINCT CASE WHEN created_at >= ? THEN visitor_hash END)
            AS visitors_30_days
        FROM listing_view_events GROUP BY listing_type{group_by}"""
    metric_params = (
        window_starts[0], window_starts[0],
        window_starts[1], window_starts[1],
        window_starts[2], window_starts[2],
    )
    rows = get_db().execute(
        metric_query.format(listing_id="listing_id", group_by=", listing_id")
        + " UNION ALL "
        + metric_query.format(listing_id="NULL", group_by=""),
        metric_params + metric_params,
    ).fetchall()
    return [dict(row) for row in rows]


def validate_shortlet_form(form):
    title = form_text(form.get("title"))
    city = form_text(form.get("city"))
    state = form_text(form.get("state"))
    manager_whatsapp = form_text(form.get("manager_whatsapp"))
    if not title or not city or not state:
        raise ValueError("Enter the listing title, city, and state.")
    if not re.fullmatch(r"\+[1-9]\d{7,14}", manager_whatsapp):
        raise ValueError(
            "Enter the manager WhatsApp number in international format, "
            "such as +2348012345678."
        )
    try:
        nightly_rate = int(form.get("nightly_rate", ""))
        bedrooms = int(form.get("bedrooms", "1"))
        bathrooms = int(form.get("bathrooms", "1"))
    except (TypeError, ValueError) as error:
        raise ValueError(
            "Enter valid nightly rate, bedroom, and bathroom values."
        ) from error
    if nightly_rate < 1 or bedrooms < 0 or bathrooms < 0:
        raise ValueError(
            "Nightly rate must be positive; bedroom and bathroom counts "
            "cannot be negative."
        )
    status = form_text(form.get("status"), "draft")
    if status not in {"draft", "published", "archived"}:
        raise ValueError("Choose a valid shortlet publication status.")
    photo_urls = [
        value.strip()
        for value in (form.get("photo_urls") or "").splitlines()
        if value.strip()
    ]
    if len(photo_urls) > MAX_HOTEL_PHOTOS:
        raise ValueError(f"Add no more than {MAX_HOTEL_PHOTOS} photo URLs.")
    if any(
        urlparse(photo_url).scheme != "https"
        or not urlparse(photo_url).netloc
        for photo_url in photo_urls
    ):
        raise ValueError("Each photo URL must be a complete HTTPS URL.")
    return {
        "title": title,
        "description": form_text(form.get("description")),
        "address": form_text(form.get("address")),
        "city": city,
        "state": state,
        "property_type": form_text(form.get("property_type"))
        or "Shortlet apartment",
        "bedrooms": bedrooms,
        "bathrooms": bathrooms,
        "nightly_rate": nightly_rate,
        "manager_whatsapp": manager_whatsapp,
        "photo_urls": photo_urls,
        "status": status,
    }


def _validate_shortlet_video(video):
    extension = Path(secure_filename(video.filename)).suffix.lower()
    video_types = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
    }
    content_type = video_types.get(extension)
    if content_type is None or video.mimetype != content_type:
        raise ValueError("Use an MP4 or MOV apartment video.")
    content = video.stream.read(MAX_ROOM_VIDEO_BYTES + 1)
    if not content or len(content) > MAX_ROOM_VIDEO_BYTES:
        raise ValueError("The apartment video must be between 1 byte and 100 MB.")
    duration = _video_container_duration_seconds(content)
    if duration is None or duration <= 0:
        raise ValueError("The uploaded file is not a supported MP4 or MOV video.")
    if duration > MAX_ROOM_VIDEO_SECONDS:
        raise ValueError("The apartment video must be 3 minutes or shorter.")
    return content, content_type, extension


def _verify_shortlet_video_object(admin, video_path):
    video_info = admin.storage.from_(SHORTLET_VIDEO_BUCKET).info(video_path)
    video_metadata = video_info.get("metadata") or {}
    expected_content_type = (
        "video/quicktime" if video_path.endswith(".mov") else "video/mp4"
    )
    stored_content_types = [
        value for value in (
            video_metadata.get("mimetype"),
            video_metadata.get("contentType"),
            video_metadata.get("content_type"),
            video_info.get("mimetype"),
            video_info.get("contentType"),
            video_info.get("content_type"),
        )
        if isinstance(value, str) and value.strip()
    ]
    video_content_type = next(
        (
            value for value in stored_content_types
            if value.split(";", 1)[0].strip().lower()
            != "application/octet-stream"
        ),
        stored_content_types[0] if stored_content_types else "",
    ).split(";", 1)[0].strip().lower()
    if video_content_type in ("", "application/octet-stream"):
        app.logger.warning(
            "Storage did not retain a specific shortlet video MIME type for "
            "%s; using the validated object extension",
            video_path,
        )
        video_content_type = expected_content_type
    try:
        video_size = int(
            video_metadata.get(
                "size",
                video_metadata.get(
                    "contentLength",
                    video_info.get(
                        "size", video_info.get("contentLength", 0)
                    ),
                ),
            )
        )
    except (TypeError, ValueError):
        video_size = 0
    if video_content_type != expected_content_type:
        raise ValueError("The uploaded apartment video has an invalid file type.")
    if video_size <= 0 or video_size > MAX_ROOM_VIDEO_BYTES:
        raise ValueError("The apartment video must be between 1 byte and 100 MB.")


def _remove_shortlet_video(video_path):
    if not video_path:
        return
    try:
        if SUPABASE_ENABLED:
            get_supabase_admin().storage.from_(
                SHORTLET_VIDEO_BUCKET
            ).remove([video_path])
        else:
            video_file = (
                ROOM_PHOTO_DIRECTORY.parent
                / "shortlet_videos"
                / video_path
            )
            if video_file.is_file():
                video_file.unlink()
    except Exception:
        app.logger.exception(
            "Could not remove video for shortlet listing: %s", video_path
        )


def save_shortlet_listing(form, uploaded_video=None):
    values = validate_shortlet_form(form)
    listing_id = form_text(form.get("listing_id"))
    uploaded_video = (
        uploaded_video
        if uploaded_video and uploaded_video.filename
        else None
    )
    uploaded_video_path = form_text(form.get("video_path"))
    video_duration = form_text(form.get("video_duration"))
    if uploaded_video and uploaded_video_path:
        raise ValueError("Upload the apartment video only once.")
    if uploaded_video_path and not listing_id:
        raise ValueError("Save the apartment listing before adding a video.")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if listing_id:
        if SUPABASE_ENABLED:
            existing = (
                get_supabase_admin()
                .table("shortlet_listings")
                .select("id, slug, created_at, video_path")
                .eq("id", listing_id)
                .limit(1)
                .execute()
                .data
            )
        else:
            existing = [
                dict(row)
                for row in get_db()
                .execute(
                    "SELECT id, slug, created_at, video_path "
                    "FROM shortlet_listings "
                    "WHERE id = ?",
                    (listing_id,),
                )
                .fetchall()
            ]
        if not existing:
            raise ValueError("Shortlet listing not found.")
        existing_listing = existing[0]
        old_video_path = existing_listing.get("video_path", "")
        new_video_path = ""
        validated_video = _validate_shortlet_video(uploaded_video) if uploaded_video else None
        if uploaded_video_path:
            expected_path = re.fullmatch(
                rf"{re.escape(listing_id)}/[a-f0-9]{{32}}\.(mp4|mov)",
                uploaded_video_path,
            )
            try:
                reported_duration = float(video_duration)
            except (TypeError, ValueError) as error:
                raise ValueError(
                    "The apartment video duration could not be verified."
                ) from error
            if (
                not expected_path
                or not math.isfinite(reported_duration)
                or reported_duration <= 0
                or reported_duration > MAX_ROOM_VIDEO_SECONDS
            ):
                raise ValueError(
                    "The apartment video must be 3 minutes or shorter."
                )
            if not SUPABASE_ENABLED:
                raise ValueError(
                    "Direct video uploads require Supabase storage."
                )
            _verify_shortlet_video_object(
                get_supabase_admin(), uploaded_video_path
            )
            new_video_path = uploaded_video_path
        elif validated_video:
            new_video_path = (
                f"{listing_id}/{uuid4().hex}{validated_video[2]}"
            )
        saved_new_video = bool(uploaded_video_path)
        try:
            if validated_video:
                content, content_type, _ = validated_video
                if SUPABASE_ENABLED:
                    get_supabase_admin().storage.from_(
                        SHORTLET_VIDEO_BUCKET
                    ).upload(
                        new_video_path,
                        content,
                        {"content-type": content_type, "upsert": "true"},
                    )
                else:
                    destination = (
                        ROOM_PHOTO_DIRECTORY.parent
                        / "shortlet_videos"
                        / new_video_path
                    )
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    destination.write_bytes(content)
                saved_new_video = True
        except Exception:
            app.logger.exception(
                "Could not upload video for shortlet listing %s",
                listing_id,
            )
            raise
        values["updated_at"] = now
        if new_video_path:
            values["video_path"] = new_video_path
        if SUPABASE_ENABLED:
            try:
                (
                    get_supabase_admin()
                    .table("shortlet_listings")
                    .update(values)
                    .eq("id", listing_id)
                    .execute()
                )
            except Exception:
                if saved_new_video:
                    _remove_shortlet_video(new_video_path)
                raise
        else:
            try:
                columns = ", ".join(f"{key} = ?" for key in values)
                data = [
                    json.dumps(value) if key == "photo_urls" else value
                    for key, value in values.items()
                ]
                get_db().execute(
                    f"UPDATE shortlet_listings SET {columns} WHERE id = ?",
                    (*data, listing_id),
                )
                get_db().commit()
            except Exception:
                get_db().rollback()
                if saved_new_video:
                    _remove_shortlet_video(new_video_path)
                raise
        if new_video_path and old_video_path and old_video_path != new_video_path:
            _remove_shortlet_video(old_video_path)
        return listing_id

    slug_base = re.sub(r"[^a-z0-9]+", "-", values["title"].lower()).strip("-")
    listing_id = str(uuid4())
    values.update({
        "id": listing_id,
        "slug": f"{slug_base or 'shortlet'}-{uuid4().hex[:8]}",
        "created_at": now,
        "updated_at": now,
    })
    validated_video = _validate_shortlet_video(uploaded_video) if uploaded_video else None
    new_video_path = ""
    saved_new_video = False
    if validated_video:
        content, content_type, extension = validated_video
        new_video_path = f"{listing_id}/{uuid4().hex}{extension}"
        values["video_path"] = new_video_path
        try:
            if SUPABASE_ENABLED:
                get_supabase_admin().storage.from_(
                    SHORTLET_VIDEO_BUCKET
                ).upload(
                    new_video_path,
                    content,
                    {"content-type": content_type, "upsert": "true"},
                )
            else:
                destination = (
                    ROOM_PHOTO_DIRECTORY.parent
                    / "shortlet_videos"
                    / new_video_path
                )
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(content)
            saved_new_video = True
        except Exception:
            app.logger.exception(
                "Could not upload video for shortlet listing %s",
                listing_id,
            )
            raise
    try:
        if SUPABASE_ENABLED:
            get_supabase_admin().table("shortlet_listings").insert(values).execute()
        else:
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            data = [
                json.dumps(value) if key == "photo_urls" else value
                for key, value in values.items()
            ]
            get_db().execute(
                f"INSERT INTO shortlet_listings ({columns}) VALUES ({placeholders})",
                data,
            )
            get_db().commit()
    except Exception:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        if saved_new_video:
            _remove_shortlet_video(new_video_path)
        raise
    return listing_id


def parse_hotel_registration_id(value):
    match = re.fullmatch(r"HOTEL-(\d{4,})", form_text(value).upper())
    if not match or len(match.group(1)) > 10:
        return None
    number = int(match.group(1))
    return number if 0 < number <= 2_147_483_647 else None


def public_hotels():
    if SUPABASE_ENABLED:
        hotels = get_supabase_admin().table("hotels").select(
            "id, name, slug, address, city, state, description, "
            "photo_paths, advert_video_path"
        ).eq("is_active", True).order("name").execute().data
    else:
        hotels = [
            dict(row) for row in get_db().execute(
                """SELECT id, name, slug, address, city, state,
                description, photo_paths, advert_video_path FROM hotels
                WHERE is_active = 1 ORDER BY name"""
            ).fetchall()
        ]
    for hotel in hotels:
        photo_paths = hotel_photo_paths(hotel)
        hotel.pop("photo_paths", None)
        hotel["photo_urls"] = [
            online_photo_url(photo_path) for photo_path in photo_paths
        ]
        video_path = form_text(hotel.pop("advert_video_path", ""))
        hotel["video_url"] = online_room_video_url(video_path) if video_path else ""
    state_filter = form_text(request.args.get("state", ""))
    city_filter = form_text(request.args.get("city", "")).casefold()
    if state_filter in NIGERIAN_STATES:
        hotels = [hotel for hotel in hotels if hotel["state"] == state_filter]
    elif state_filter:
        hotels = []
    if city_filter:
        hotels = [
            hotel for hotel in hotels
            if city_filter in (hotel.get("city") or "").casefold()
        ]
    return hotels


def subscription_record(hotel_id):
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("hotel_subscriptions").select(
            "*"
        ).eq("hotel_id", hotel_id).limit(1).execute().data
        return rows[0] if rows else None
    row = get_db().execute(
        "SELECT * FROM hotel_subscriptions WHERE hotel_id = ?",
        (hotel_id,),
    ).fetchone()
    return dict(row) if row else None


def subscription_access_for_record(record):
    if not record or record["status"] == "legacy":
        return {"allowed": True, "status": "legacy", "record": record}
    now = datetime.now(timezone.utc)
    if record["status"] == "trial" and record.get("trial_ends_at"):
        trial_ends = datetime.fromisoformat(record["trial_ends_at"])
        if trial_ends.tzinfo is None:
            trial_ends = trial_ends.replace(tzinfo=timezone.utc)
        return {
            "allowed": now < trial_ends,
            "status": "trial" if now < trial_ends else "expired",
            "expires_at": trial_ends,
            "record": record,
        }
    if record["status"] == "active" and record.get("paid_until"):
        paid_until = datetime.fromisoformat(record["paid_until"])
        if paid_until.tzinfo is None:
            paid_until = paid_until.replace(tzinfo=timezone.utc)
        return {
            "allowed": now < paid_until,
            "status": "active" if now < paid_until else "expired",
            "expires_at": paid_until,
            "record": record,
        }
    return {"allowed": False, "status": "expired", "record": record}


def subscription_access(hotel_id):
    return subscription_access_for_record(subscription_record(hotel_id))


def ensure_legacy_subscription(hotel_id):
    if subscription_record(hotel_id):
        return
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    legacy_subscription = {
        "hotel_id": hotel_id,
        "plan": "legacy",
        "status": "legacy",
        "billing_email": "",
        "updated_at": now,
    }
    if SUPABASE_ENABLED:
        get_supabase_admin().table("hotel_subscriptions").insert(
            legacy_subscription
        ).execute()
        return
    db = get_db()
    db.execute(
        """INSERT OR IGNORE INTO hotel_subscriptions
        (hotel_id, plan, status, billing_email, updated_at)
        VALUES (?, 'legacy', 'legacy', '', ?)""",
        (hotel_id, now),
    )
    db.commit()


def create_hotel_subscription(hotel_id, plan, billing_email):
    now = datetime.now(timezone.utc)
    is_trial = plan == "trial"
    subscription = {
        "hotel_id": hotel_id,
        "plan": "trial" if is_trial else plan,
        "status": "trial" if is_trial else "pending",
        "trial_started_at": now.isoformat(timespec="seconds") if is_trial else None,
        "trial_ends_at": (
            (now + timedelta(days=TRIAL_DAYS)).isoformat(timespec="seconds")
            if is_trial else None
        ),
        "paid_until": None,
        "billing_email": billing_email,
        "pending_reference": None,
        "pending_plan": None if is_trial else plan,
        "updated_at": now.isoformat(timespec="seconds"),
    }
    if SUPABASE_ENABLED:
        get_supabase_admin().table("hotel_subscriptions").upsert(
            subscription
        ).execute()
    else:
        get_db().execute(
            """INSERT INTO hotel_subscriptions
            (hotel_id, plan, status, trial_started_at, trial_ends_at, paid_until,
             billing_email, pending_reference, pending_plan, updated_at)
            VALUES (:hotel_id, :plan, :status, :trial_started_at, :trial_ends_at,
             :paid_until, :billing_email, :pending_reference, :pending_plan, :updated_at)
            ON CONFLICT(hotel_id) DO UPDATE SET plan = excluded.plan,
             status = excluded.status, trial_started_at = excluded.trial_started_at,
             trial_ends_at = excluded.trial_ends_at, paid_until = excluded.paid_until,
             billing_email = excluded.billing_email,
             pending_reference = excluded.pending_reference,
             pending_plan = excluded.pending_plan, updated_at = excluded.updated_at""",
            subscription,
        )
        get_db().commit()


def paystack_secret_key():
    key = os.getenv("PAYSTACK_SECRET_KEY", "").strip()
    if not key:
        raise ValueError("Paystack payments are not configured yet. Please contact the hotel platform administrator.")
    return key


def paystack_request(path, method="GET", payload=None):
    key = paystack_secret_key()
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = UrlRequest(
        f"{PAYSTACK_API_BASE}{path}",
        data=body,
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": (
                "HAIDWARE-LabimBookingOS/1.0 "
                "(Paystack API client; Labim Booking OS)"
            ),
        },
    )
    req.headers["Authorization"] = "Bearer " + key
    try:
        with urlopen(req, timeout=20) as response:
            result = json.loads(response.read().decode("utf-8"))
    except HTTPError as error:
        response_message = ""
        response_code = ""
        try:
            error_payload = json.loads(error.read().decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            error_payload = {}
        if isinstance(error_payload, dict):
            response_message = str(error_payload.get("message") or "").strip()
            response_code = str(
                error_payload.get("code")
                or error_payload.get("error_code")
                or ""
            ).strip()
            if not response_message:
                response_message = str(
                    error_payload.get("error_name")
                    or error_payload.get("detail")
                    or ""
                ).strip()
        response_message = " ".join(response_message.split())[:240]
        response_code = " ".join(response_code.split())[:80]
        app.logger.warning(
            "Paystack API returned HTTP %s for %s (code=%s): %s",
            error.code,
            path,
            response_code or "unavailable",
            response_message or "no response message",
        )
        if response_message:
            code_suffix = f" ({response_code})" if response_code else ""
            raise ValueError(
                "Paystack returned an error"
                f"{code_suffix}: {response_message}"
            ) from error
        raise ValueError(
            "Paystack could not process the request. Please try again."
        ) from error
    except (URLError, TimeoutError, json.JSONDecodeError) as error:
        app.logger.exception("Paystack request failed for %s", path)
        raise ValueError("Could not reach Paystack. Please try again.") from error
    if not result.get("status") or not isinstance(result.get("data"), dict):
        app.logger.error("Paystack returned an unsuccessful response for %s", path)
        raise ValueError("Paystack could not process the request. Please try again.")
    return result["data"]


def hotel_booking_payment(reference):
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("hotel_booking_payments").select(
            "*"
        ).eq("reference", reference).limit(1).execute().data
        return rows[0] if rows else None
    row = get_db().execute(
        "SELECT * FROM hotel_booking_payments WHERE reference = ?",
        (reference,),
    ).fetchone()
    return dict(row) if row else None


def hotel_booking_payment_for_reservation(reservation_id, hotel_id):
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("hotel_booking_payments").select(
            "*"
        ).eq("reservation_id", str(reservation_id)).eq(
            "hotel_id", hotel_id
        ).order("created_at", desc=True).limit(1).execute().data
        return rows[0] if rows else None
    row = get_db().execute(
        """SELECT * FROM hotel_booking_payments
        WHERE reservation_id = ? AND hotel_id = ?
        ORDER BY created_at DESC LIMIT 1""",
        (str(reservation_id), hotel_id),
    ).fetchone()
    return dict(row) if row else None


def controller_payment_whatsapp_url(booking, payment):
    phone = re.sub(
        r"\D", "", os.getenv("HAIDWARE_CONTROLLER_WHATSAPP", "").strip()
    )
    if not re.fullmatch(r"[1-9]\d{7,14}", phone):
        return ""
    message = (
        "Paystack payment confirmed on NaijaRooms.\n"
        f"Hotel: {booking['hotel_name']}\n"
        f"Booking reference: {booking['reference']}\n"
        f"Guest: {booking['guest_name']}\n"
        f"Room: {booking['room_type']} ({booking['room_number']})\n"
        f"Stay: {booking['check_in']} to {booking['check_out']}\n"
        f"Amount: NGN {int(payment['amount']) / 100:,.2f}\n"
        f"Paystack reference: {payment['reference']}\n"
        "Please review this booking in the Haidware Command Center."
    )
    return f"https://wa.me/{phone}?{urlencode({'text': message})}"


def hotel_remittance_details_complete(settings):
    account_number = re.sub(
        r"\s", "", str(settings.get("account_number") or "")
    )
    whatsapp = re.sub(
        r"\D", "", str(settings.get("reception_whatsapp") or "")
    )
    return bool(
        str(settings.get("bank_name") or "").strip()
        and str(settings.get("account_name") or "").strip()
        and re.fullmatch(r"\d{6,20}", account_number)
        and re.fullmatch(r"[1-9]\d{7,14}", whatsapp)
    )


def manager_payment_confirmation_whatsapp_url(booking, payment, settings):
    phone = re.sub(r"\D", "", settings.get("reception_whatsapp", ""))
    if not re.fullmatch(r"[1-9]\d{7,14}", phone):
        return ""
    reception_status = (
        "Approved"
        if booking["status"] in {"booked", "checked_in", "checked_out"}
        else "Pending"
    )
    message = (
        "NaijaRooms guest payment confirmation.\n"
        f"Hotel: {booking['hotel_name']}\n"
        f"Booking reference: {booking['reference']}\n"
        f"Guest: {booking['guest_name']}\n"
        f"Room: {booking['room_type']} ({booking['room_number']})\n"
        f"Stay: {booking['check_in']} to {booking['check_out']}\n"
        f"Amount paid by guest: NGN {int(payment['amount']) / 100:,.2f}\n"
        f"Paystack reference: {payment['reference']}\n"
        f"Reception approval: {reception_status}\n"
        "Payment is verified by Paystack. Please confirm it with Reception "
        "so the booking can be approved. This is not a remittance notice."
    )
    return f"https://wa.me/{phone}?{urlencode({'text': message})}"


def manager_remittance_whatsapp_url(booking, payment, settings):
    phone = re.sub(r"\D", "", settings.get("reception_whatsapp", ""))
    if not re.fullmatch(r"[1-9]\d{7,14}", phone):
        return ""
    message = (
        "NaijaRooms payment remittance confirmation.\n"
        f"Booking reference: {booking['reference']}\n"
        f"Guest: {booking['guest_name']}\n"
        f"Room: {booking['room_type']} ({booking['room_number']})\n"
        f"Stay: {booking['check_in']} to {booking['check_out']}\n"
        f"Amount remitted: NGN {int(payment['amount']) / 100:,.2f}\n"
        f"Paystack reference: {payment['reference']}\n"
        f"Bank: {settings.get('bank_name', '')}\n"
        f"Account name: {settings.get('account_name', '')}\n"
        f"Account number: {settings.get('account_number', '')}\n"
        "Haidware Controller has remitted the guest's payment."
    )
    return f"https://wa.me/{phone}?{urlencode({'text': message})}"


def whatsapp_phone_number(phone):
    number = re.sub(r"\D", "", str(phone or ""))
    if number.startswith("0") and len(number) == 11:
        number = "234" + number[1:]
    return number if re.fullmatch(r"[1-9]\d{7,14}", number) else ""


def controller_guest_receipt_whatsapp_url(booking, receipt_url):
    phone = whatsapp_phone_number(booking.get("phone"))
    if not phone:
        return ""
    message = (
        f"Hello {booking['guest_name']}, your NaijaRooms booking is confirmed.\n"
        f"Hotel: {booking['hotel_name']}\n"
        f"Booking reference: {booking['reference']}\n"
        f"Room: {booking['room_type']} ({booking['room_number']})\n"
        f"Stay: {booking['check_in']} to {booking['check_out']}\n"
        f"Amount paid: NGN {int(booking['amount_paid']):,.0f}\n"
        f"Your QR code receipt PDF: {receipt_url}\n"
        "Open this link to view or download your receipt."
    )
    return f"https://wa.me/{phone}?{urlencode({'text': message})}"


def command_center_booking_payments(hotel_id=None):
    if SUPABASE_ENABLED:
        payments_query = get_supabase_admin().table(
            "hotel_booking_payments"
        ).select("*").in_(
            "status", ["success", "refund_required"]
        )
        if hotel_id:
            payments_query = payments_query.eq("hotel_id", hotel_id)
        payments = payments_query.order(
            "created_at", desc=True
        ).limit(200).execute().data
    else:
        query = """SELECT * FROM hotel_booking_payments
            WHERE status IN ('success', 'refund_required')"""
        params = []
        if hotel_id:
            query += " AND hotel_id = ?"
            params.append(hotel_id)
        query += " ORDER BY created_at DESC LIMIT 200"
        payments = [
            dict(row) for row in get_db().execute(query, params).fetchall()
        ]
    results = []
    for payment in payments:
        try:
            booking = online_booking_handoff_details(
                payment["reservation_id"], payment["hotel_id"]
            )
        except ValueError:
            app.logger.exception(
                "Could not load booking %s for Controller payment dashboard.",
                payment.get("reservation_id"),
            )
            continue
        settings = online_booking_settings(
            public=True, hotel_id=payment["hotel_id"]
        )
        results.append({
            **payment,
            **booking,
            "paystack_status": payment["status"],
            "booking_status": booking["status"],
            "amount_paid": int(payment["amount"]) // 100,
            "approved": booking["status"] in {
                "booked", "checked_in", "checked_out",
            },
            "manager_whatsapp_url": manager_remittance_whatsapp_url(
                booking, payment, settings
            ),
            "manager_payment_confirmation_url": (
                manager_payment_confirmation_whatsapp_url(
                    booking, payment, settings
                )
                if payment["status"] == "success" else ""
            ),
        })
    return results


def command_center_hotel_booking_history(hotel_id, month):
    start, end = reporting_month_bounds(month)
    start_date, end_date = start[:10], end[:10]
    booking_columns = (
        "id,hotel_id,guest_name,room_number,check_in,check_out,amount,"
        "amount_paid,payment_method,payment_status,status,created_at"
    )
    if SUPABASE_ENABLED:
        bookings = get_supabase_admin().table("reservations").select(
            booking_columns
        ).eq(
            "hotel_id", hotel_id
        ).gte(
            "check_in", start_date
        ).lt(
            "check_in", end_date
        ).order(
            "check_in"
        ).execute().data
    else:
        bookings = [
            dict(row) for row in get_db().execute(
                """SELECT id, hotel_id, guest_name, room_number, check_in,
                check_out, amount, amount_paid, payment_method,
                payment_status, status, created_at
                FROM reservations
                WHERE hotel_id = ?
                  AND substr(check_in, 1, 10) >= ?
                  AND substr(check_in, 1, 10) < ?
                ORDER BY check_in""",
                (hotel_id, start_date, end_date),
            ).fetchall()
        ]

    reservation_ids = [str(booking["id"]) for booking in bookings]
    remitted_by_reservation = {}
    if reservation_ids:
        if SUPABASE_ENABLED:
            remitted_payments = get_supabase_admin().table(
                "hotel_booking_payments"
            ).select(
                "reservation_id,amount"
            ).eq(
                "hotel_id", hotel_id
            ).eq(
                "status", "success"
            ).eq(
                "payout_status", "remitted"
            ).in_(
                "reservation_id", reservation_ids
            ).execute().data
        else:
            placeholders = ",".join("?" for _ in reservation_ids)
            remitted_payments = [
                dict(row) for row in get_db().execute(
                    f"""SELECT reservation_id, amount
                    FROM hotel_booking_payments
                    WHERE hotel_id = ?
                      AND status = 'success'
                      AND payout_status = 'remitted'
                      AND reservation_id IN ({placeholders})""",
                    (hotel_id, *reservation_ids),
                ).fetchall()
            ]
        for payment in remitted_payments:
            reservation_id = str(payment["reservation_id"])
            remitted_by_reservation[reservation_id] = (
                remitted_by_reservation.get(reservation_id, 0)
                + int(payment.get("amount") or 0)
            )

    for booking in bookings:
        booking_remitted = remitted_by_reservation.get(
            str(booking["id"]), 0
        )
        booking["remitted_amount"] = booking_remitted // 100

    total_remitted_kobo = sum(remitted_by_reservation.values())
    return {
        "bookings": bookings,
        "booking_count": sum(
            1 for booking in bookings
            if str(booking.get("status") or "").lower() != "cancelled"
        ),
        "total_remitted": total_remitted_kobo // 100,
    }


def controller_booking_history_calendar(bookings, month):
    start, end = reporting_month_bounds(month)
    first_day = date.fromisoformat(start[:10])
    last_day = date.fromisoformat(end[:10]) - timedelta(days=1)
    grid_start = first_day - timedelta(days=first_day.weekday())
    grid_end = last_day + timedelta(days=6 - last_day.weekday())
    bookings_by_date = {}
    for booking in bookings:
        check_in = date.fromisoformat(str(booking["check_in"])[:10])
        bookings_by_date.setdefault(check_in, []).append(booking)

    days = []
    current_day = grid_start
    while current_day <= grid_end:
        days.append({
            "day": current_day.day,
            "in_month": current_day.month == first_day.month,
            "bookings": bookings_by_date.get(current_day, []),
        })
        current_day += timedelta(days=1)
    return [
        days[index:index + 7]
        for index in range(0, len(days), 7)
    ]


def controller_booking_history_whatsapp_url(
    hotel, month, history, settings
):
    phone = re.sub(r"\D", "", settings.get("reception_whatsapp", ""))
    if not re.fullmatch(r"[1-9]\d{7,14}", phone):
        return ""
    month_label = datetime.strptime(month, "%Y-%m").strftime("%B %Y")
    message = (
        "NaijaRooms hotel booking summary.\n"
        f"Hotel: {hotel['name']}\n"
        f"Period: {month_label} (bookings grouped by check-in date)\n"
        f"Bookings (excluding cancelled): {history['booking_count']}\n"
        f"Total remitted: NGN {history['total_remitted']:,.0f}"
    )
    return f"https://wa.me/{phone}?{urlencode({'text': message})}"


def record_hotel_booking_remittance(reference, selected_hotel_id):
    payment = hotel_booking_payment(reference)
    if not payment or payment["status"] != "success":
        raise ValueError("This Paystack payment is not available for remittance.")
    if (
        not selected_hotel_id
        or str(payment.get("hotel_id") or "") != str(selected_hotel_id)
    ):
        raise ValueError("Select the hotel that owns this payment before remitting.")
    if payment.get("payout_status") == "remitted":
        raise ValueError("This hotel payment has already been marked as remitted.")
    try:
        booking = online_booking_handoff_details(
            payment["reservation_id"], payment["hotel_id"]
        )
    except ValueError as error:
        raise ValueError("The booking details could not be loaded.") from error
    if booking["status"] not in {"booked", "checked_in", "checked_out"}:
        raise ValueError(
            "Wait until Reception approves the booking before remitting payment."
        )
    settings = online_booking_settings(
        public=True, hotel_id=payment["hotel_id"]
    )
    if not hotel_remittance_details_complete(settings):
        raise ValueError(
            "The hotel's saved bank account or WhatsApp details are incomplete. "
            "Ask its manager to update Online Booking Setup."
        )
    whatsapp_url = manager_remittance_whatsapp_url(
        booking, payment, settings
    )
    if not whatsapp_url:
        raise ValueError("The hotel WhatsApp number is invalid or unavailable.")
    now = now_iso()
    if SUPABASE_ENABLED:
        result = get_supabase_admin().table(
            "hotel_booking_payments"
        ).update({
            "payout_status": "remitted",
            "remitted_by": session.get("username", "Haidware Controller"),
            "remitted_at": now,
        }).eq("reference", reference).eq("status", "success").neq(
            "payout_status", "remitted"
        ).execute().data
        if not result:
            raise ValueError("This payment was already marked as remitted.")
    else:
        result = get_db().execute(
            """UPDATE hotel_booking_payments SET payout_status = 'remitted',
            remitted_by = ?, remitted_at = ?
            WHERE reference = ? AND status = 'success'
            AND payout_status != 'remitted'""",
            (
                session.get("username", "Haidware Controller"),
                now,
                reference,
            ),
        )
        if result.rowcount != 1:
            raise ValueError("This payment was already marked as remitted.")
        get_db().commit()
    return whatsapp_url


def fail_hotel_booking_payment(reference, hotel_id, reservation_id):
    if SUPABASE_ENABLED:
        get_supabase_admin().table("hotel_booking_payments").update({
            "status": "failed",
        }).eq("reference", reference).eq("hotel_id", hotel_id).eq(
            "status", "pending"
        ).execute()
        get_supabase_admin().table("reservations").update({
            "status": "cancelled",
            "hold_expires_at": None,
        }).eq("id", reservation_id).eq("hotel_id", hotel_id).eq(
            "status", "pending_payment"
        ).eq("payment_status", "pending").execute()
        return
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        """UPDATE hotel_booking_payments SET status = 'failed'
        WHERE reference = ? AND hotel_id = ? AND status = 'pending'""",
        (reference, hotel_id),
    )
    db.execute(
        """UPDATE reservations SET status = 'cancelled', hold_expires_at = NULL
        WHERE id = ? AND hotel_id = ? AND status = 'pending_payment'
        AND payment_status = 'pending'""",
        (reservation_id, hotel_id),
    )
    db.commit()


def initialize_hotel_booking_payment(
    reservation_id, hotel_id, guest_email, amount, booking_context=None
):
    amount = int(amount)
    if amount <= 0:
        raise ValueError("The booking amount must be greater than zero.")
    reference = f"booking-{uuid4().hex}"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payment = {
        "reference": reference,
        "hotel_id": hotel_id,
        "reservation_id": str(reservation_id),
        "amount": amount * 100,
        "status": "pending",
        "payout_status": "awaiting_approval",
        "created_at": now,
    }
    if SUPABASE_ENABLED:
        get_supabase_admin().table("hotel_booking_payments").insert(
            payment
        ).execute()
    else:
        get_db().execute(
            """INSERT INTO hotel_booking_payments
            (reference, hotel_id, reservation_id, amount, status,
             payout_status, created_at)
            VALUES (?, ?, ?, ?, 'pending', 'awaiting_approval', ?)""",
            (
                reference, hotel_id, str(reservation_id), amount * 100, now,
            ),
        )
        get_db().commit()
    try:
        data = paystack_request("/transaction/initialize", "POST", {
            "email": guest_email,
            "amount": amount * 100,
            "currency": "NGN",
            "reference": reference,
            "callback_url": url_for(
                "paystack_hotel_booking_callback", _external=True
            ),
            "metadata": {
                "hotel_id": hotel_id,
                "reservation_id": str(reservation_id),
                "payment_type": "hotel_booking",
                "event_title": (booking_context or {}).get("event_title", ""),
                "package_name": (booking_context or {}).get("package_name", ""),
                "ticket_quantity": (booking_context or {}).get(
                    "ticket_quantity", 0
                ),
            },
        })
    except (RuntimeError, ValueError) as error:
        fail_hotel_booking_payment(reference, hotel_id, reservation_id)
        raise RuntimeError(str(error)) from error
    authorization_url = data.get("authorization_url")
    checkout = urlparse(authorization_url or "")
    if checkout.scheme != "https" or checkout.hostname != "checkout.paystack.com":
        fail_hotel_booking_payment(reference, hotel_id, reservation_id)
        raise RuntimeError("Paystack did not return a secure checkout URL.")
    return reference, authorization_url


def verify_hotel_booking_payment(reference):
    if not reference or len(reference) > 120:
        raise ValueError("The payment reference is invalid.")
    payment = hotel_booking_payment(reference)
    if not payment:
        raise ValueError("This hotel payment reference is not recognized.")
    if payment["status"] in {"success", "refund_required", "refunded"}:
        return payment["status"]
    transaction = paystack_request(
        "/transaction/verify/" + quote(reference, safe="")
    )
    transaction_id = transaction.get("id")
    if (
        transaction.get("status") != "success"
        or transaction.get("reference") != reference
        or transaction.get("amount") != int(payment["amount"])
        or transaction.get("currency") != "NGN"
        or transaction_id is None
    ):
        raise ValueError("Paystack has not confirmed this booking payment.")

    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    payment_successful = False
    if SUPABASE_ENABLED:
        admin = get_supabase_admin()
        outcome = admin.rpc("confirm_paystack_hotel_booking", {
            "p_reference": reference,
            "p_transaction_id": str(transaction_id),
            "p_amount": int(transaction["amount"]),
        }).execute().data
        payment_successful = outcome == "success"
        if outcome not in {"success", "refund_required"}:
            raise RuntimeError(
                "Paystack verified the charge, but the booking payment "
                "could not be recorded."
            )
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        reservation = db.execute(
            """SELECT id, amount, status, payment_status, hold_expires_at
            FROM reservations WHERE id = ? AND hotel_id = ?
            AND booking_source = 'online'""",
            (payment["reservation_id"], payment["hotel_id"]),
        ).fetchone()
        active_hold = bool(
            reservation
            and reservation["status"] == "pending_payment"
            and reservation["payment_status"] == "pending"
            and timestamp_is_future(reservation["hold_expires_at"])
            and int(reservation["amount"]) * 100 == int(payment["amount"])
        )
        if active_hold:
            result = db.execute(
                """UPDATE hotel_booking_payments SET status = 'success',
                paystack_transaction_id = ?, paid_at = ?
                WHERE reference = ? AND status = 'pending'""",
                (str(transaction_id), now, reference),
            )
            updated = db.execute(
                """UPDATE reservations SET payment_method = 'Paystack',
                    payment_status = 'paid', amount_paid = amount
                    WHERE id = ? AND hotel_id = ?
                AND status = 'pending_payment' AND payment_status = 'pending'""",
                (payment["reservation_id"], payment["hotel_id"]),
            )
            payment_successful = result.rowcount == 1 and updated.rowcount == 1
        if not payment_successful:
            db.execute(
                """UPDATE hotel_booking_payments SET status = 'refund_required',
                payout_status = 'refund_required', paystack_transaction_id = ?,
                paid_at = ? WHERE reference = ? AND status = 'pending'""",
                (str(transaction_id), now, reference),
            )
        db.commit()
    return "success" if payment_successful else "refund_required"


def initialize_subscription_payment(hotel_id, plan):
    if plan not in {"monthly", "annual"}:
        raise ValueError("Choose a valid subscription plan.")
    subscription = subscription_record(hotel_id)
    if not subscription or not subscription.get("billing_email"):
        raise ValueError("Add a valid billing email before subscribing.")
    amount = MONTHLY_PLAN_AMOUNT if plan == "monthly" else ANNUAL_PLAN_AMOUNT
    reference = f"hotel-{uuid4().hex}"
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if SUPABASE_ENABLED:
        admin = get_supabase_admin()
        admin.table("hotel_subscription_payments").insert({
            "reference": reference,
            "hotel_id": hotel_id,
            "plan": plan,
            "amount": amount * 100,
            "status": "pending",
            "created_at": now,
        }).execute()
        admin.table("hotel_subscriptions").update({
            "pending_reference": reference,
            "pending_plan": plan,
            "updated_at": now,
        }).eq("hotel_id", hotel_id).execute()
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO hotel_subscription_payments
            (reference, hotel_id, plan, amount, status, created_at)
            VALUES (?, ?, ?, ?, 'pending', ?)""",
            (reference, hotel_id, plan, amount * 100, now),
        )
        db.execute(
            """UPDATE hotel_subscriptions SET pending_reference = ?,
            pending_plan = ?, updated_at = ? WHERE hotel_id = ?""",
            (reference, plan, now, hotel_id),
        )
        db.commit()
    try:
        data = paystack_request("/transaction/initialize", "POST", {
            "email": subscription["billing_email"],
            "amount": amount * 100,
            "currency": "NGN",
            "reference": reference,
            "callback_url": url_for("paystack_callback", _external=True),
            "metadata": {
                "hotel_id": hotel_id,
                "plan": plan,
                "custom_fields": [{
                    "display_name": "Hotel",
                    "variable_name": "hotel_id",
                    "value": hotel_id,
                }],
            },
        })
    except ValueError:
        fail_subscription_payment(reference, hotel_id)
        raise
    authorization_url = data.get("authorization_url")
    checkout = urlparse(authorization_url or "")
    if checkout.scheme != "https" or checkout.hostname != "checkout.paystack.com":
        fail_subscription_payment(reference, hotel_id)
        raise RuntimeError("Paystack did not return a secure checkout URL.")
    return authorization_url


def fail_subscription_payment(reference, hotel_id):
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if SUPABASE_ENABLED:
        admin = get_supabase_admin()
        admin.table("hotel_subscription_payments").update({
            "status": "failed",
        }).eq("reference", reference).eq("hotel_id", hotel_id).eq(
            "status", "pending"
        ).execute()
        admin.table("hotel_subscriptions").update({
            "pending_reference": None,
            "pending_plan": None,
            "updated_at": now,
        }).eq("hotel_id", hotel_id).eq(
            "pending_reference", reference
        ).execute()
        return
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    db.execute(
        """UPDATE hotel_subscription_payments SET status = 'failed'
        WHERE reference = ? AND hotel_id = ? AND status = 'pending'""",
        (reference, hotel_id),
    )
    db.execute(
        """UPDATE hotel_subscriptions SET pending_reference = NULL,
        pending_plan = NULL, updated_at = ?
        WHERE hotel_id = ? AND pending_reference = ?""",
        (now, hotel_id, reference),
    )
    db.commit()


def activate_subscription_payment(reference, transaction_id, amount, currency):
    if SUPABASE_ENABLED:
        result = get_supabase_admin().rpc(
            "activate_hotel_subscription_payment",
            {
                "p_reference": reference,
                "p_transaction_id": str(transaction_id),
                "p_amount": amount,
                "p_currency": currency,
            },
        ).execute().data
        if not result:
            raise ValueError("The Paystack payment does not match a pending hotel subscription.")
        return result
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    payment = db.execute(
        "SELECT * FROM hotel_subscription_payments WHERE reference = ?",
        (reference,),
    ).fetchone()
    if not payment:
        db.rollback()
        raise ValueError("No subscription payment exists for this reference.")
    if payment["status"] == "paid":
        db.commit()
        return True
    expected_amount = (
        MONTHLY_PLAN_AMOUNT * 100
        if payment["plan"] == "monthly"
        else ANNUAL_PLAN_AMOUNT * 100
    )
    if (
        payment["status"] != "pending"
        or payment["amount"] != amount
        or payment["amount"] != expected_amount
        or currency != "NGN"
    ):
        db.rollback()
        raise ValueError("The Paystack payment does not match the pending subscription.")
    now = datetime.now(timezone.utc)
    subscription = db.execute(
        """SELECT paid_until, pending_reference, pending_plan
        FROM hotel_subscriptions WHERE hotel_id = ?""",
        (payment["hotel_id"],),
    ).fetchone()
    if not subscription:
        db.rollback()
        raise ValueError("The hotel subscription record could not be found.")
    current_expiry = subscription["paid_until"]
    start = now
    if current_expiry:
        parsed_expiry = datetime.fromisoformat(current_expiry)
        if parsed_expiry.tzinfo is None:
            parsed_expiry = parsed_expiry.replace(tzinfo=timezone.utc)
        if parsed_expiry > start:
            start = parsed_expiry
    paid_until = start + timedelta(days=30 if payment["plan"] == "monthly" else 365)
    db.execute(
        """UPDATE hotel_subscription_payments SET status = 'paid',
        paystack_transaction_id = ?, paid_at = ? WHERE reference = ?""",
        (str(transaction_id), now.isoformat(timespec="seconds"), reference),
    )
    db.execute(
        """UPDATE hotel_subscriptions SET plan = ?, status = 'active',
        paid_until = ?,
        pending_reference = CASE WHEN pending_reference = ? THEN NULL
            ELSE pending_reference END,
        pending_plan = CASE WHEN pending_reference = ? THEN NULL
            ELSE pending_plan END,
        updated_at = ? WHERE hotel_id = ?""",
        (
            payment["plan"], paid_until.isoformat(timespec="seconds"),
            reference, reference,
            now.isoformat(timespec="seconds"), payment["hotel_id"],
        ),
    )
    db.commit()
    return True


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def password_is_valid(stored_password, submitted_password):
    if stored_password.startswith(("scrypt:", "pbkdf2:", "argon2:")):
        return check_password_hash(stored_password, submitted_password)
    return stored_password == submitted_password


def init_db():
    db = get_db()
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS hotels (
            id TEXT PRIMARY KEY,
            hotel_number INTEGER,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            address TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL DEFAULT '',
            state TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            photo_paths TEXT NOT NULL DEFAULT '[]',
            advert_video_path TEXT NOT NULL DEFAULT '',
            discount_percent INTEGER NOT NULL DEFAULT 0,
            discount_start_date TEXT,
            discount_end_date TEXT,
            discount_cancelled_at TEXT,
            pricing_mode TEXT NOT NULL DEFAULT 'discount',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hotel_flat_rates (
            hotel_id TEXT NOT NULL,
            room_type TEXT NOT NULL,
            nightly_rate INTEGER NOT NULL CHECK (nightly_rate > 0),
            event_start_date TEXT NOT NULL,
            event_end_date TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (hotel_id, room_type),
            CHECK (event_start_date <= event_end_date)
        );
        CREATE TABLE IF NOT EXISTS hotel_events (
            id TEXT PRIMARY KEY,
            hotel_id TEXT NOT NULL REFERENCES hotels(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            image_url TEXT NOT NULL,
            read_more_url TEXT NOT NULL DEFAULT '',
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            premium_packages_json TEXT NOT NULL DEFAULT '[]',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            CHECK (start_date <= end_date)
        );
        CREATE INDEX IF NOT EXISTS hotel_events_hotel_dates_idx
            ON hotel_events (hotel_id, is_active, start_date, end_date);
        CREATE TABLE IF NOT EXISTS hotel_event_room_rates (
            event_id TEXT NOT NULL REFERENCES hotel_events(id) ON DELETE CASCADE,
            room_type TEXT NOT NULL,
            nightly_rate INTEGER NOT NULL CHECK (nightly_rate > 0),
            PRIMARY KEY (event_id, room_type)
        );
        CREATE TABLE IF NOT EXISTS hotel_registration_codes (
            hotel_number INTEGER PRIMARY KEY,
            issued_at TEXT NOT NULL,
            redeemed_at TEXT,
            hotel_id TEXT UNIQUE REFERENCES hotels(id)
        );
        CREATE TABLE IF NOT EXISTS rooms (
            number TEXT NOT NULL,
            hotel_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
            name TEXT NOT NULL,
            beds INTEGER NOT NULL,
            rate INTEGER NOT NULL,
            status TEXT NOT NULL,
            PRIMARY KEY (hotel_id, number)
        );
        CREATE TABLE IF NOT EXISTS reservations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hotel_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
            guest_name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT NOT NULL,
            room_number TEXT NOT NULL,
            check_in TEXT NOT NULL,
            check_out TEXT NOT NULL,
            amount INTEGER NOT NULL,
            amount_paid INTEGER NOT NULL DEFAULT 0,
            payment_method TEXT NOT NULL,
            payment_status TEXT NOT NULL DEFAULT 'pending',
            status TEXT NOT NULL DEFAULT 'checked_in',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hotel_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
            role TEXT NOT NULL,
            username TEXT NOT NULL UNIQUE,
            password TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(hotel_id, role)
        );
        CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hotel_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
            reservation_id INTEGER NOT NULL,
            room_number TEXT NOT NULL,
            amount INTEGER NOT NULL,
            balance INTEGER NOT NULL,
            method TEXT NOT NULL,
            received_by TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS app_migrations (
            name TEXT PRIMARY KEY
        );
        CREATE TABLE IF NOT EXISTS online_room_listings (
            hotel_id TEXT NOT NULL DEFAULT '00000000-0000-0000-0000-000000000001',
            room_number TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            photo_path TEXT NOT NULL DEFAULT '',
            photo_paths TEXT NOT NULL DEFAULT '[]',
            video_path TEXT NOT NULL DEFAULT '',
            enabled INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (hotel_id, room_number)
        );
        CREATE TABLE IF NOT EXISTS online_booking_settings (
            hotel_id TEXT PRIMARY KEY,
            bank_name TEXT NOT NULL DEFAULT '',
            account_name TEXT NOT NULL DEFAULT '',
            account_number TEXT NOT NULL DEFAULT '',
            reception_whatsapp TEXT NOT NULL DEFAULT '',
            reception_email TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS whatsapp_handoff_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            hotel_id TEXT NOT NULL,
            reservation_id TEXT NOT NULL,
            hotel_name TEXT NOT NULL,
            guest_name TEXT NOT NULL,
            payer_account_name TEXT NOT NULL DEFAULT '',
            payer_account_number TEXT NOT NULL DEFAULT '',
            amount INTEGER NOT NULL DEFAULT 0,
            message_text TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'payment_reported',
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS web_push_subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reservation_id TEXT NOT NULL,
            hotel_id TEXT NOT NULL,
            endpoint TEXT NOT NULL,
            subscription_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            notified_at TEXT,
            UNIQUE(endpoint, reservation_id)
        );
        CREATE TABLE IF NOT EXISTS shortlet_listings (
            id TEXT PRIMARY KEY,
            slug TEXT NOT NULL UNIQUE,
            title TEXT NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            city TEXT NOT NULL,
            state TEXT NOT NULL,
            property_type TEXT NOT NULL DEFAULT 'Shortlet apartment',
            bedrooms INTEGER NOT NULL DEFAULT 1,
            bathrooms INTEGER NOT NULL DEFAULT 1,
            nightly_rate INTEGER NOT NULL,
            manager_whatsapp TEXT NOT NULL,
            photo_urls TEXT NOT NULL DEFAULT '[]',
            video_path TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'draft',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS listing_view_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_type TEXT NOT NULL CHECK (listing_type IN ('hotel', 'apartment')),
            listing_id TEXT NOT NULL,
            visitor_hash TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS listing_view_events_listing_created_idx
            ON listing_view_events (listing_type, listing_id, created_at);
        CREATE INDEX IF NOT EXISTS listing_view_events_listing_visitor_created_idx
            ON listing_view_events (
                listing_type, listing_id, visitor_hash, created_at
            );
        CREATE TABLE IF NOT EXISTS hotel_subscriptions (
            hotel_id TEXT PRIMARY KEY,
            plan TEXT NOT NULL,
            status TEXT NOT NULL,
            trial_started_at TEXT,
            trial_ends_at TEXT,
            paid_until TEXT,
            billing_email TEXT NOT NULL DEFAULT '',
            pending_reference TEXT,
            pending_plan TEXT,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS hotel_subscription_payments (
            reference TEXT PRIMARY KEY,
            hotel_id TEXT NOT NULL,
            plan TEXT NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL,
            paystack_transaction_id TEXT,
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS hotel_booking_payments (
            reference TEXT PRIMARY KEY,
            hotel_id TEXT NOT NULL,
            reservation_id TEXT NOT NULL,
            amount INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            paystack_transaction_id TEXT,
            payout_status TEXT NOT NULL DEFAULT 'awaiting_approval',
            remitted_by TEXT,
            remitted_at TEXT,
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS google_hotel_mappings (
            hotel_id TEXT PRIMARY KEY REFERENCES hotels(id) ON DELETE CASCADE,
            property_id TEXT NOT NULL UNIQUE CHECK (length(trim(property_id)) > 0),
            google_hotel_id TEXT,
            eligibility_status TEXT NOT NULL DEFAULT 'pending_review'
                CHECK (eligibility_status IN (
                    'pending_review', 'approved', 'rejected', 'suspended'
                )),
            match_status TEXT NOT NULL DEFAULT 'unmatched'
                CHECK (match_status IN ('unmatched', 'matched', 'needs_review')),
            validation_json TEXT NOT NULL DEFAULT '{}',
            reviewed_by TEXT,
            reviewed_at TEXT,
            last_synced_at TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CHECK (google_hotel_id IS NULL OR length(trim(google_hotel_id)) > 0)
        );
        CREATE UNIQUE INDEX IF NOT EXISTS google_hotel_mappings_google_id_idx
            ON google_hotel_mappings (google_hotel_id)
            WHERE google_hotel_id IS NOT NULL;
        CREATE TABLE IF NOT EXISTS google_room_mappings (
            hotel_id TEXT NOT NULL REFERENCES hotels(id) ON DELETE CASCADE,
            room_type TEXT NOT NULL CHECK (length(trim(room_type)) > 0),
            google_room_id TEXT NOT NULL CHECK (length(trim(google_room_id)) > 0),
            is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (hotel_id, room_type),
            UNIQUE (hotel_id, google_room_id)
        );
        CREATE TABLE IF NOT EXISTS google_rate_plan_mappings (
            hotel_id TEXT NOT NULL REFERENCES hotels(id) ON DELETE CASCADE,
            source_key TEXT NOT NULL CHECK (length(trim(source_key)) > 0),
            google_package_id TEXT NOT NULL
                CHECK (length(trim(google_package_id)) > 0),
            name TEXT NOT NULL CHECK (length(trim(name)) > 0),
            description TEXT NOT NULL DEFAULT '',
            refundable INTEGER CHECK (refundable IN (0, 1) OR refundable IS NULL),
            breakfast_included INTEGER
                CHECK (breakfast_included IN (0, 1) OR breakfast_included IS NULL),
            is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0, 1)),
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY (hotel_id, source_key),
            UNIQUE (hotel_id, google_package_id)
        );
        CREATE TABLE IF NOT EXISTS google_sync_outbox (
            id TEXT PRIMARY KEY,
            hotel_id TEXT REFERENCES hotels(id) ON DELETE SET NULL,
            event_type TEXT NOT NULL CHECK (event_type IN (
                'property', 'room_data', 'rate', 'availability', 'inventory',
                'full_sync', 'remove_property'
            )),
            dedupe_key TEXT NOT NULL UNIQUE
                CHECK (length(trim(dedupe_key)) > 0),
            payload_json TEXT NOT NULL DEFAULT '{}',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN (
                    'pending', 'processing', 'succeeded', 'failed'
                )),
            attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
                next_attempt_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            locked_at TEXT,
            locked_by TEXT,
            last_error TEXT,
            last_response TEXT,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS google_sync_outbox_ready_idx
            ON google_sync_outbox (status, next_attempt_at, created_at);
        CREATE INDEX IF NOT EXISTS google_sync_outbox_hotel_created_idx
            ON google_sync_outbox (hotel_id, created_at DESC);
        CREATE TABLE IF NOT EXISTS google_sync_attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            outbox_id TEXT NOT NULL
                REFERENCES google_sync_outbox(id) ON DELETE CASCADE,
            attempt_number INTEGER NOT NULL CHECK (attempt_number > 0),
            http_status INTEGER,
            response_body TEXT,
            error_message TEXT,
            attempted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE (outbox_id, attempt_number)
        );
        """
    )
    shortlet_columns = {
        column["name"]
        for column in db.execute("PRAGMA table_info(shortlet_listings)")
    }
    if "video_path" not in shortlet_columns:
        db.execute(
            "ALTER TABLE shortlet_listings "
            "ADD COLUMN video_path TEXT NOT NULL DEFAULT ''"
        )
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS hotel_subscription_transaction_idx
        ON hotel_subscription_payments(paystack_transaction_id)
        WHERE paystack_transaction_id IS NOT NULL"""
    )
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS hotel_booking_transaction_idx
        ON hotel_booking_payments(paystack_transaction_id)
        WHERE paystack_transaction_id IS NOT NULL"""
    )
    db.execute(
        """CREATE INDEX IF NOT EXISTS hotel_booking_payment_status_idx
        ON hotel_booking_payments(hotel_id, status, payout_status, created_at)"""
    )
    hotel_columns = {
        column["name"] for column in db.execute("PRAGMA table_info(hotels)")
    }
    if "hotel_number" not in hotel_columns:
        db.execute("ALTER TABLE hotels ADD COLUMN hotel_number INTEGER")
    if "description" not in hotel_columns:
        db.execute(
            "ALTER TABLE hotels ADD COLUMN description TEXT NOT NULL DEFAULT ''"
        )
    if "photo_paths" not in hotel_columns:
        db.execute(
            "ALTER TABLE hotels ADD COLUMN photo_paths TEXT NOT NULL DEFAULT '[]'"
        )
    if "advert_video_path" not in hotel_columns:
        db.execute(
            "ALTER TABLE hotels ADD COLUMN advert_video_path TEXT NOT NULL DEFAULT ''"
        )
    if "discount_percent" not in hotel_columns:
        db.execute(
            "ALTER TABLE hotels ADD COLUMN discount_percent INTEGER NOT NULL DEFAULT 0"
        )
    if "discount_start_date" not in hotel_columns:
        db.execute("ALTER TABLE hotels ADD COLUMN discount_start_date TEXT")
    if "discount_end_date" not in hotel_columns:
        db.execute("ALTER TABLE hotels ADD COLUMN discount_end_date TEXT")
    if "discount_cancelled_at" not in hotel_columns:
        db.execute("ALTER TABLE hotels ADD COLUMN discount_cancelled_at TEXT")
    if "pricing_mode" not in hotel_columns:
        db.execute(
            "ALTER TABLE hotels ADD COLUMN pricing_mode TEXT NOT NULL DEFAULT 'discount'"
        )
    flat_rate_columns = {
        column["name"]
        for column in db.execute("PRAGMA table_info(hotel_flat_rates)")
    }
    if "event_start_date" not in flat_rate_columns:
        db.execute("ALTER TABLE hotel_flat_rates ADD COLUMN event_start_date TEXT")
        db.execute(
            "UPDATE hotel_flat_rates SET event_start_date = ?",
            (date.today().isoformat(),),
        )
    if "event_end_date" not in flat_rate_columns:
        db.execute("ALTER TABLE hotel_flat_rates ADD COLUMN event_end_date TEXT")
        db.execute(
            "UPDATE hotel_flat_rates SET event_end_date = ?",
            (date.today().isoformat(),),
        )
    next_hotel_number = db.execute(
        "SELECT COALESCE(MAX(hotel_number), 0) + 1 FROM hotels"
    ).fetchone()[0]
    unnumbered_hotels = db.execute(
        """SELECT id FROM hotels WHERE hotel_number IS NULL
        ORDER BY created_at, id"""
    ).fetchall()
    for offset, hotel in enumerate(unnumbered_hotels):
        db.execute(
            "UPDATE hotels SET hotel_number = ? WHERE id = ?",
            (next_hotel_number + offset, hotel["id"]),
        )
    db.execute(
        """CREATE UNIQUE INDEX IF NOT EXISTS hotels_hotel_number_idx
        ON hotels(hotel_number)"""
    )
    for column in ("address", "city", "state"):
        if column not in hotel_columns:
            db.execute(
                f"ALTER TABLE hotels ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
            )
    db.execute(
        """INSERT OR IGNORE INTO hotels
        (id, hotel_number, name, slug, is_active, created_at)
        VALUES (?, COALESCE((SELECT MAX(hotel_number) + 1 FROM hotels), 1),
        'Labim Hotel and Suite', 'labim-hotel-and-suite', 1, CURRENT_TIMESTAMP)""",
        (DEFAULT_HOTEL_ID,),
    )
    for table in ("rooms", "reservations", "payments", "online_room_listings"):
        columns = {column[1] for column in db.execute(f"PRAGMA table_info({table})")}
        if "hotel_id" not in columns:
            db.execute(
                f"ALTER TABLE {table} ADD COLUMN hotel_id TEXT NOT NULL DEFAULT '{DEFAULT_HOTEL_ID}'"
            )
    users_info = list(db.execute("PRAGMA table_info(users)"))
    users_indexes = db.execute("PRAGMA index_list(users)").fetchall()
    if "hotel_id" not in {column[1] for column in users_info} or any(
        index["unique"] and index["origin"] == "u"
        and [
            column["name"] for column in db.execute(
                f"PRAGMA index_info({index['name']})"
            )
        ] == ["role"]
        for index in users_indexes
    ):
        db.execute("ALTER TABLE users RENAME TO users_legacy")
        db.execute(
            """CREATE TABLE users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                hotel_id TEXT NOT NULL,
                role TEXT NOT NULL,
                username TEXT NOT NULL UNIQUE,
                password TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(hotel_id, role)
            )"""
        )
        legacy_columns = {column[1] for column in db.execute("PRAGMA table_info(users_legacy)")}
        legacy_hotel_expr = "hotel_id" if "hotel_id" in legacy_columns else "?"
        copy_values = (
            "SELECT id, hotel_id, role, username, password, created_at FROM users_legacy"
            if legacy_hotel_expr == "hotel_id"
            else "SELECT id, ?, role, username, password, created_at FROM users_legacy"
        )
        db.execute(
            "INSERT INTO users (id, hotel_id, role, username, password, created_at) "
            + copy_values,
            () if legacy_hotel_expr == "hotel_id" else (DEFAULT_HOTEL_ID,),
        )
        db.execute("DROP TABLE users_legacy")
    room_info = list(db.execute("PRAGMA table_info(rooms)"))
    if not any(column["name"] == "hotel_id" and column["pk"] for column in room_info):
        db.execute("ALTER TABLE rooms RENAME TO rooms_legacy")
        db.execute(
            """CREATE TABLE rooms (
                number TEXT NOT NULL, hotel_id TEXT NOT NULL, name TEXT NOT NULL,
                beds INTEGER NOT NULL, rate INTEGER NOT NULL, status TEXT NOT NULL,
                PRIMARY KEY (hotel_id, number)
            )"""
        )
        db.execute(
            """INSERT INTO rooms (number, hotel_id, name, beds, rate, status)
            SELECT number, hotel_id, name, beds, rate, status FROM rooms_legacy"""
        )
        db.execute("DROP TABLE rooms_legacy")
    listing_info = list(db.execute("PRAGMA table_info(online_room_listings)"))
    if not any(
        column["name"] == "hotel_id" and column["pk"] for column in listing_info
    ):
        db.execute("ALTER TABLE online_room_listings RENAME TO online_room_listings_legacy")
        db.execute(
            """CREATE TABLE online_room_listings (
                hotel_id TEXT NOT NULL, room_number TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '', photo_path TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL,
                PRIMARY KEY (hotel_id, room_number)
            )"""
        )
        db.execute(
            """INSERT INTO online_room_listings
            (hotel_id, room_number, description, photo_path, enabled, updated_at)
            SELECT hotel_id, room_number, description, photo_path, enabled, updated_at
            FROM online_room_listings_legacy"""
        )
        db.execute("DROP TABLE online_room_listings_legacy")
    if "photo_paths" not in {
        column[1] for column in db.execute("PRAGMA table_info(online_room_listings)")
    }:
        db.execute(
            "ALTER TABLE online_room_listings ADD COLUMN photo_paths TEXT NOT NULL DEFAULT '[]'"
        )
    if "video_path" not in {
        column[1] for column in db.execute("PRAGMA table_info(online_room_listings)")
    }:
        db.execute(
            "ALTER TABLE online_room_listings ADD COLUMN video_path TEXT NOT NULL DEFAULT ''"
        )
    settings_info = list(db.execute("PRAGMA table_info(online_booking_settings)"))
    if "hotel_id" not in {column[1] for column in settings_info}:
        db.execute("ALTER TABLE online_booking_settings RENAME TO online_booking_settings_legacy")
        db.execute(
            """CREATE TABLE online_booking_settings (
                hotel_id TEXT PRIMARY KEY, bank_name TEXT NOT NULL DEFAULT '',
                account_name TEXT NOT NULL DEFAULT '', account_number TEXT NOT NULL DEFAULT '',
                reception_whatsapp TEXT NOT NULL DEFAULT '',
                reception_email TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
            )"""
        )
        db.execute(
            """INSERT INTO online_booking_settings
            (hotel_id, bank_name, account_name, account_number, reception_whatsapp, updated_at)
            SELECT ?, bank_name, account_name, account_number, reception_whatsapp, updated_at
            FROM online_booking_settings_legacy WHERE id = 1""",
            (DEFAULT_HOTEL_ID,),
        )
        db.execute("DROP TABLE online_booking_settings_legacy")
    if "reception_email" not in {column[1] for column in db.execute(
        "PRAGMA table_info(online_booking_settings)"
    )}:
        db.execute(
            "ALTER TABLE online_booking_settings ADD COLUMN reception_email TEXT NOT NULL DEFAULT ''"
        )
    handoff_columns = {
        column[1] for column in db.execute(
            "PRAGMA table_info(whatsapp_handoff_events)"
        )
    }
    for column, definition in (
        ("payer_account_name", "TEXT NOT NULL DEFAULT ''"),
        ("payer_account_number", "TEXT NOT NULL DEFAULT ''"),
        ("amount", "INTEGER NOT NULL DEFAULT 0"),
    ):
        if column not in handoff_columns:
            db.execute(
                f"ALTER TABLE whatsapp_handoff_events ADD COLUMN {column} {definition}"
            )
    db.execute(
        """INSERT OR IGNORE INTO online_booking_settings (hotel_id, updated_at)
        VALUES (?, CURRENT_TIMESTAMP)""",
        (DEFAULT_HOTEL_ID,),
    )
    reservation_columns = {column[1] for column in db.execute("PRAGMA table_info(reservations)")}
    if "amount_paid" not in reservation_columns:
        db.execute("ALTER TABLE reservations ADD COLUMN amount_paid INTEGER NOT NULL DEFAULT 0")
    if "booking_source" not in reservation_columns:
        db.execute(
            "ALTER TABLE reservations ADD COLUMN booking_source TEXT NOT NULL DEFAULT 'reception'"
        )
    if "hold_expires_at" not in reservation_columns:
        db.execute("ALTER TABLE reservations ADD COLUMN hold_expires_at TEXT")
    if "event_id" not in reservation_columns:
        db.execute("ALTER TABLE reservations ADD COLUMN event_id TEXT")
    if "event_package_json" not in reservation_columns:
        db.execute(
            "ALTER TABLE reservations ADD COLUMN event_package_json TEXT NOT NULL DEFAULT '{}'"
        )
    event_columns = {
        column[1] for column in db.execute("PRAGMA table_info(hotel_events)")
    }
    if "premium_packages_json" not in event_columns:
        db.execute(
            "ALTER TABLE hotel_events ADD COLUMN premium_packages_json TEXT NOT NULL DEFAULT '[]'"
        )
    db.execute(
        """CREATE INDEX IF NOT EXISTS reservations_room_stay_idx
        ON reservations (room_number, status, check_in, check_out)"""
    )
    db.execute("UPDATE reservations SET amount_paid = amount WHERE payment_status = 'paid' AND amount_paid = 0")
    if not db.execute("SELECT 1 FROM app_migrations WHERE name = 'remove_seeded_demo_data'").fetchone():
        demo_reservations = db.execute(
            """SELECT id FROM reservations
            WHERE hotel_id = ? AND guest_name = 'Amara Okafor' AND email = 'amara@example.com'
              AND phone = '+234 803 555 0121' AND room_number = '301'
              AND check_in = '2026-10-02' AND check_out = '2026-10-05'
              AND amount = 555 AND payment_method = 'Card'""",
            (DEFAULT_HOTEL_ID,),
        ).fetchall()
        if demo_reservations:
            reservation_ids = [reservation["id"] for reservation in demo_reservations]
            placeholders = ",".join("?" for _ in reservation_ids)
            db.execute(
                f"DELETE FROM payments WHERE reservation_id IN ({placeholders})",
                reservation_ids,
            )
            db.execute(
                f"DELETE FROM reservations WHERE id IN ({placeholders})",
                reservation_ids,
            )
        for number, name, beds, rate in [
            ("101", "Standard", 1, 45000),
            ("102", "Standard", 1, 45000),
            ("103", "Deluxe", 2, 60000),
            ("104", "Deluxe", 2, 60000),
            ("105", "Suite", 3, 85000),
            ("106", "Standard", 1, 45000),
            ("201", "Standard", 1, 45000),
            ("202", "Deluxe", 2, 60000),
            ("203", "Suite", 3, 85000),
            ("204", "Standard", 1, 45000),
            ("205", "Standard", 1, 45000),
            ("206", "Deluxe", 2, 60000),
        ]:
            db.execute(
                """DELETE FROM rooms WHERE number = ? AND name = ? AND beds = ? AND rate = ?
                AND hotel_id = ?
                AND NOT EXISTS (SELECT 1 FROM reservations WHERE hotel_id = ? AND room_number = ?)
                AND NOT EXISTS (SELECT 1 FROM payments WHERE hotel_id = ? AND room_number = ?)""",
                (number, name, beds, rate, DEFAULT_HOTEL_ID,
                 DEFAULT_HOTEL_ID, number, DEFAULT_HOTEL_ID, number),
            )
        db.execute("INSERT INTO app_migrations (name) VALUES ('remove_seeded_demo_data')")
    db.commit()


def reference_rooms(hotel_id=None, as_of_date=None):
    hotel_id = hotel_id or current_hotel_id()
    as_of_date = as_of_date or date.today()
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        rows = client.table("rooms").select("*").eq(
            "hotel_id", hotel_id
        ).order("number").execute().data
        bookings = client.table("reservations").select(
            "room_number, guest_name, status, check_in, check_out"
        ).eq("hotel_id", hotel_id).in_(
            "status", ["booked", "checked_in"]
        ).execute().data
        room_rows = rows
        booking_rows = bookings
    else:
        booking_rows = get_db().execute(
            """SELECT room_number, guest_name, status, check_in, check_out
            FROM reservations
            WHERE hotel_id = ? AND status IN ('booked', 'checked_in')
            ORDER BY created_at""",
            (hotel_id,),
        ).fetchall()
        room_rows = get_db().execute(
            "SELECT number, name, beds, rate, status FROM rooms WHERE hotel_id = ? ORDER BY number",
            (hotel_id,),
        ).fetchall()

    bookings_by_room = {}
    for booking in booking_rows:
        check_in = date.fromisoformat(str(booking["check_in"])[:10])
        check_out = date.fromisoformat(str(booking["check_out"])[:10])
        if check_in <= as_of_date < check_out:
            bookings_by_room.setdefault(booking["room_number"], []).append(
                (dict(booking), check_in)
            )

    rooms = []
    for row in room_rows:
        matching_bookings = bookings_by_room.get(row["number"], [])
        manual_status = str(row["status"]).lower()
        if manual_status in {"cleaning", "unavailable"} or not matching_bookings:
            status = manual_status
        elif manual_status == "occupied" or any(
            booking["status"] == "checked_in"
            and check_in <= date.today() < date.fromisoformat(
                str(booking["check_out"])[:10]
            )
            for booking, check_in in matching_bookings
        ):
            status = "occupied"
        else:
            status = "booked"
        rooms.append({
            "number": row["number"],
            "type": row["name"],
            "beds": row["beds"],
            "rate": row["rate"],
            "status": status.capitalize(),
            "guest": " / ".join(dict.fromkeys(
                booking["guest_name"]
                for booking, _ in matching_bookings
                if booking.get("guest_name")
            )),
            "active_booking": bool(matching_bookings),
        })
    return rooms


def reference_room_metrics():
    rooms = reference_rooms()
    values = {}
    for room in rooms:
        status = room["status"].lower()
        values[status] = values.get(status, 0) + 1
    return [
        ("Total Rooms", len(rooms)),
        ("Available", values.get("available", 0)),
        ("Booked", values.get("booked", 0)),
        ("Occupied", values.get("occupied", 0)),
        ("Cleaning", values.get("cleaning", 0)),
    ]


def reference_reservations():
    if SUPABASE_ENABLED:
        return get_request_supabase().table("reservations").select("*").eq(
            "hotel_id", current_hotel_id()
        ).order("check_in").execute().data
    rows = get_db().execute(
        "SELECT * FROM reservations WHERE hotel_id = ? ORDER BY check_in, id DESC",
        (current_hotel_id(),),
    ).fetchall()
    return [dict(row) for row in rows]


def reference_payments():
    if SUPABASE_ENABLED:
        rows = get_request_supabase().table("payments").select("*").eq(
            "hotel_id", current_hotel_id()
        ).order("created_at", desc=True).execute().data
        return [
            (row["room_number"], row["method"], row["amount"], row["balance"], row["received_by"], row["created_at"][:10])
            for row in rows
        ]
    rows = get_db().execute(
        """SELECT room_number, method, amount, balance, received_by, created_at
        FROM payments WHERE hotel_id = ? ORDER BY id DESC""",
        (current_hotel_id(),),
    ).fetchall()
    if rows:
        return [
            (row["room_number"], row["method"], row["amount"], row["balance"], row["received_by"], row["created_at"][:10])
            for row in rows
        ]
    return [
        (row["room_number"], row["method"], row["amount"], row["balance"], row["received_by"], row["created_at"][:10])
        for row in rows
    ]


def reference_bookings(reservations, rooms):
    room_types = {room["number"]: room["type"] for room in rooms}
    status_labels = {
        "booked": "Active",
        "checked_in": "Occupied",
        "checked_out": "Checked out",
        "cancelled": "Cancelled",
        "pending_payment": "Awaiting transfer",
    }
    return [
        {
            **row,
            "room_type": room_types.get(row["room_number"], "Unknown"),
            "status_label": status_labels.get(
                row["status"], row["status"].replace("_", " ").capitalize()
            ),
            "balance": row["amount"] - row.get("amount_paid", 0),
        }
        for row in reservations
    ]


def reference_finance(reservations, payments):
    active = [
        row for row in reservations
        if row["status"] not in {"checked_out", "cancelled", "pending_payment"}
    ]
    total = sum(row["amount"] for row in active)
    paid = sum(row.get("amount_paid", 0) for row in reservations)
    active_paid = sum(row.get("amount_paid", 0) for row in active)
    return {
        "booking_value": total,
        "collected": paid,
        "outstanding": total - active_paid,
        "stay_records": len(reservations),
    }


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def timestamp_is_future(value):
    if not value:
        return False
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed > datetime.now().astimezone()


def expire_online_booking_holds():
    now = now_iso()
    if SUPABASE_ENABLED:
        get_supabase_admin().table("reservations").update({
            "status": "cancelled",
            "hold_expires_at": None,
        }).eq("status", "pending_payment").eq(
            "payment_status", "pending"
        ).lte("hold_expires_at", now).execute()
        return
    get_db().execute(
        """UPDATE reservations SET status = 'cancelled', hold_expires_at = NULL
        WHERE status = 'pending_payment' AND payment_status = 'pending'
        AND hold_expires_at <= ?""",
        (now,),
    )
    get_db().commit()


def online_booking_settings(public=False, hotel_id=None):
    hotel_id = hotel_id or current_hotel_id()
    if SUPABASE_ENABLED:
        client = get_supabase_admin() if public else get_request_supabase()
        rows = client.table("online_booking_settings").select("*").eq(
            "hotel_id", hotel_id
        ).limit(1).execute().data
        return rows[0] if rows else {}
    row = get_db().execute(
        "SELECT * FROM online_booking_settings WHERE hotel_id = ?", (hotel_id,)
    ).fetchone()
    return dict(row) if row else {}


def online_room_listings(manager=False, hotel_id=None):
    hotel_id = hotel_id or current_hotel_id()
    if SUPABASE_ENABLED:
        client = get_request_supabase() if manager else get_supabase_admin()
        room_rows = client.table("rooms").select("*").eq(
            "hotel_id", hotel_id
        ).order("number").execute().data
        query = client.table("online_room_listings").select("*").eq(
            "hotel_id", hotel_id
        )
        if not manager:
            query = query.eq("enabled", True)
        listings = query.execute().data
        rooms = [
            {
                "number": row["number"],
                "type": row["name"],
                "beds": row["beds"],
                "rate": row["rate"],
                "status": row["status"].capitalize(),
                "guest": "",
                "active_booking": False,
            }
            for row in room_rows
        ]
    else:
        rooms = reference_rooms(hotel_id=hotel_id)
        query = "SELECT * FROM online_room_listings WHERE hotel_id = ?"
        params = [hotel_id]
        if not manager:
            query += " AND enabled = 1"
        listings = [
            dict(row) for row in get_db().execute(query, params).fetchall()
        ]
    listing_by_room = {item["room_number"]: item for item in listings}
    result = []
    for room in rooms:
        listing = listing_by_room.get(room["number"])
        photo_paths = room_photo_paths(listing)
        if manager:
            result.append({
                **room,
                "description": listing["description"] if listing else "",
                "photo_paths": photo_paths,
                "photo_urls": [online_photo_url(path) for path in photo_paths],
                "photo_url": online_photo_url(photo_paths[0]) if photo_paths else "",
                "video_path": (listing or {}).get("video_path", ""),
                "video_url": online_room_video_url(
                    (listing or {}).get("video_path", "")
                ),
                "enabled": bool(
                    listing and listing["enabled"]
                    and (photo_paths or (listing or {}).get("video_path"))
                ),
            })
        elif listing:
            result.append({
                **room,
                **listing,
                "photo_paths": photo_paths,
                "photo_urls": [online_photo_url(path) for path in photo_paths],
                "video_url": online_room_video_url(listing.get("video_path", "")),
            })
    return result


def room_photo_paths(listing):
    if not listing:
        return []
    photo_paths = listing.get("photo_paths") or []
    if isinstance(photo_paths, str):
        try:
            photo_paths = json.loads(photo_paths)
        except json.JSONDecodeError:
            photo_paths = []
    if not isinstance(photo_paths, list):
        photo_paths = []
    paths = []
    for path in [listing.get("photo_path", ""), *photo_paths]:
        if path and path not in paths:
            paths.append(path)
    return paths[:MAX_ROOM_PHOTOS]


def online_photo_url(photo_path):
    if not photo_path:
        return ""
    if SUPABASE_ENABLED:
        return get_supabase_admin().storage.from_(ROOM_PHOTO_BUCKET).get_public_url(
            photo_path
        )
    return url_for("online_room_photo", photo_path=photo_path)


def online_room_video_url(video_path):
    if not video_path:
        return ""
    if SUPABASE_ENABLED:
        return get_supabase_admin().storage.from_(ROOM_PHOTO_BUCKET).get_public_url(
            video_path
        )
    return url_for("online_room_video", video_path=video_path)


def shortlet_video_url(video_path):
    if not video_path:
        return ""
    if SUPABASE_ENABLED:
        return get_supabase_admin().storage.from_(
            SHORTLET_VIDEO_BUCKET
        ).get_public_url(video_path)
    return url_for("shortlet_video", video_path=video_path)


def available_online_rooms(check_in, check_out, hotel_id=None, event_id=None):
    hotel_id = hotel_id or current_hotel_id()
    expire_online_booking_holds()
    listings = online_room_listings(hotel_id=hotel_id)
    available = []
    for room in listings:
        if str(room["status"]).strip().lower() != "available":
            continue
        if not room.get("photo_urls") and not room.get("video_url"):
            continue
        if SUPABASE_ENABLED:
            stays = get_supabase_admin().table("reservations").select(
                "id, check_in, check_out, status, payment_status, hold_expires_at"
            ).eq("hotel_id", hotel_id).eq("room_number", room["number"]).in_(
                "status", ["booked", "checked_in", "pending_payment"]
            ).execute().data
        else:
            stays = [
                dict(row) for row in get_db().execute(
                    """SELECT id, check_in, check_out, status, payment_status,
                    hold_expires_at
                    FROM reservations WHERE hotel_id = ? AND room_number = ?
                    AND status IN ('booked', 'checked_in', 'pending_payment')""",
                    (hotel_id, room["number"]),
                ).fetchall()
            ]
        collision = False
        for stay in stays:
            if stay["status"] == "pending_payment" and (
                stay.get("payment_status") != "paid"
                and
                not timestamp_is_future(stay.get("hold_expires_at"))
            ):
                continue
            if check_in < date.fromisoformat(stay["check_out"]) and (
                check_out > date.fromisoformat(stay["check_in"])
            ):
                collision = True
                break
        if not collision:
            available.append(room)
    pricing = hotel_pricing_rules(
        hotel_id, check_in, check_out, event_id=event_id
    )
    for room in available:
        original_rate = int(room["rate"])
        room["original_rate"] = original_rate
        flat_rate = pricing["flat_rates"].get(room["type"])
        room["pricing_mode"] = pricing["mode"]
        room["flat_rate"] = flat_rate
        room["discount_percent"] = pricing["discount_percent"]
        room["rate"] = (
            flat_rate if flat_rate is not None
            else discounted_room_rate(
                original_rate, pricing["discount_percent"]
            )
        )
    return available


def available_online_rooms_for_public_hotels(check_in, check_out, hotels):
    hotel_ids = [str(hotel["id"]) for hotel in hotels]
    if not hotel_ids:
        return {}
    expire_online_booking_holds()

    active_statuses = ("booked", "checked_in", "pending_payment")
    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        room_rows = client.table("rooms").select(
            "hotel_id, number, name, beds, rate, status"
        ).in_("hotel_id", hotel_ids).order("number").execute().data
        listing_rows = client.table("online_room_listings").select(
            "hotel_id, room_number, description, photo_path, photo_paths, "
            "video_path, enabled"
        ).in_("hotel_id", hotel_ids).eq("enabled", True).execute().data
        reservation_rows = client.table("reservations").select(
            "hotel_id, room_number, check_in, check_out, status, "
            "payment_status, hold_expires_at"
        ).in_("hotel_id", hotel_ids).in_(
            "status", list(active_statuses)
        ).lt("check_in", check_out.isoformat()).gt(
            "check_out", check_in.isoformat()
        ).execute().data
        pricing_rows = client.table("hotels").select(
            "id, pricing_mode, discount_percent, discount_start_date, "
            "discount_end_date, discount_cancelled_at"
        ).in_("id", hotel_ids).execute().data
    else:
        hotel_placeholders = ", ".join("?" for _ in hotel_ids)
        status_placeholders = ", ".join("?" for _ in active_statuses)
        room_rows = [
            dict(row) for row in get_db().execute(
                f"""SELECT hotel_id, number, name, beds, rate, status
                FROM rooms WHERE hotel_id IN ({hotel_placeholders})
                ORDER BY number""",
                hotel_ids,
            ).fetchall()
        ]
        listing_rows = [
            dict(row) for row in get_db().execute(
                f"""SELECT hotel_id, room_number, description, photo_path,
                photo_paths, video_path, enabled FROM online_room_listings
                WHERE hotel_id IN ({hotel_placeholders}) AND enabled = 1""",
                hotel_ids,
            ).fetchall()
        ]
        reservation_rows = [
            dict(row) for row in get_db().execute(
                f"""SELECT hotel_id, room_number, check_in, check_out, status,
                payment_status, hold_expires_at FROM reservations
                WHERE hotel_id IN ({hotel_placeholders})
                AND status IN ({status_placeholders})
                AND check_in < ? AND check_out > ?""",
                (
                    *hotel_ids, *active_statuses,
                    check_out.isoformat(), check_in.isoformat(),
                ),
            ).fetchall()
        ]
        pricing_rows = [
            dict(row) for row in get_db().execute(
                f"""SELECT id, pricing_mode, discount_percent,
                discount_start_date, discount_end_date, discount_cancelled_at
                FROM hotels WHERE id IN ({hotel_placeholders})""",
                hotel_ids,
            ).fetchall()
        ]

    listing_by_room = {
        (str(listing["hotel_id"]), str(listing["room_number"])): listing
        for listing in listing_rows
    }
    reservations_by_room = {}
    for stay in reservation_rows:
        key = (str(stay["hotel_id"]), str(stay["room_number"]))
        reservations_by_room.setdefault(key, []).append(stay)
    pricing_by_hotel = {
        str(pricing["id"]): pricing for pricing in pricing_rows
    }
    rooms_by_hotel = {hotel_id: [] for hotel_id in hotel_ids}

    for row in room_rows:
        hotel_id = str(row["hotel_id"])
        room_number = str(row["number"])
        listing = listing_by_room.get((hotel_id, room_number))
        if not listing:
            continue
        photo_paths = room_photo_paths(listing)
        room = {
            "hotel_id": hotel_id,
            "number": room_number,
            "type": row["name"],
            "beds": row["beds"],
            "rate": row["rate"],
            "status": str(row["status"]).capitalize(),
            "guest": "",
            "active_booking": False,
            **listing,
            "photo_paths": photo_paths,
            "photo_urls": [online_photo_url(path) for path in photo_paths],
            "video_url": online_room_video_url(listing.get("video_path", "")),
        }
        if room["status"].strip().lower() != "available":
            continue
        if not room["photo_urls"] and not room["video_url"]:
            continue
        collision = False
        for stay in reservations_by_room.get((hotel_id, room_number), []):
            if stay["status"] == "pending_payment" and (
                stay.get("payment_status") != "paid"
                and not timestamp_is_future(stay.get("hold_expires_at"))
            ):
                continue
            if check_in < date.fromisoformat(str(stay["check_out"])) and (
                check_out > date.fromisoformat(str(stay["check_in"]))
            ):
                collision = True
                break
        if collision:
            continue

        pricing = pricing_by_hotel.get(hotel_id)
        discount_percent = active_hotel_discount_percent(
            hotel_id, hotel=pricing or {}
        )
        original_rate = int(room["rate"])
        room["original_rate"] = original_rate
        room["pricing_mode"] = (
            (pricing or {}).get("pricing_mode") or "discount"
        )
        room["flat_rate"] = None
        room["discount_percent"] = discount_percent
        room["rate"] = discounted_room_rate(original_rate, discount_percent)
        rooms_by_hotel[hotel_id].append(room)
    return rooms_by_hotel


def price_range_bounds(price_range):
    for key, _label, minimum, maximum_exclusive in PUBLIC_PRICE_RANGES:
        if price_range == key:
            return minimum, maximum_exclusive
    return None


def filter_rooms_by_price_range(rooms, price_range):
    bounds = price_range_bounds(price_range)
    if bounds is None:
        return rooms
    minimum, maximum_exclusive = bounds
    return [
        room for room in rooms
        if room["rate"] >= minimum
        and (maximum_exclusive is None or room["rate"] < maximum_exclusive)
    ]


def save_online_booking_settings(form, hotel_id=None):
    hotel_id = hotel_id or current_hotel_id()
    bank_name = form_text(form.get("bank_name"))
    account_name = form_text(form.get("account_name"))
    account_number = re.sub(r"\s", "", form_text(form.get("account_number")))
    whatsapp = form_text(form.get("reception_whatsapp"))
    reception_email = form_text(form.get("reception_email")).lower()
    whatsapp_digits = re.sub(r"\D", "", whatsapp)
    if not bank_name or not account_name:
        raise ValueError("Enter the bank and account holder name.")
    if not re.fullmatch(r"\d{6,20}", account_number):
        raise ValueError("Enter a valid bank account number.")
    if not 8 <= len(whatsapp_digits) <= 15 or whatsapp_digits.startswith("0"):
        raise ValueError("Enter the Reception WhatsApp number with its country code.")
    if len(reception_email) > 254 or not re.fullmatch(
        r"[^\s@]+@[^\s@]+\.[^\s@]+", reception_email
    ):
        raise ValueError("Enter a valid Reception notification email address.")
    settings = {
        "bank_name": bank_name[:100],
        "account_name": account_name[:120],
        "account_number": account_number,
        "reception_whatsapp": "+" + whatsapp_digits,
        "reception_email": reception_email,
        "updated_at": now_iso(),
    }
    if SUPABASE_ENABLED:
        get_request_supabase().table("online_booking_settings").upsert({
            "hotel_id": hotel_id,
            **settings,
        }).execute()
    else:
        get_db().execute(
            """INSERT INTO online_booking_settings
            (hotel_id, bank_name, account_name, account_number, reception_whatsapp, reception_email, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(hotel_id) DO UPDATE SET
            bank_name = excluded.bank_name, account_name = excluded.account_name,
            account_number = excluded.account_number,
            reception_whatsapp = excluded.reception_whatsapp,
            reception_email = excluded.reception_email,
            updated_at = excluded.updated_at""",
            (
                hotel_id, settings["bank_name"], settings["account_name"],
                settings["account_number"], settings["reception_whatsapp"],
                settings["reception_email"], settings["updated_at"],
            ),
        )
        get_db().commit()


def send_reception_booking_email(recipient, hotel_name, reference, guest_name,
                                 guest_email, guest_phone, room_number,
                                 check_in, check_out, amount,
                                 booking_context=None):
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM_EMAIL", "").strip()
    if not host or not sender:
        raise ValueError("SMTP_HOST and SMTP_FROM_EMAIL must be configured.")
    try:
        port = int(os.getenv("SMTP_PORT", "587"))
    except ValueError as error:
        raise ValueError("SMTP_PORT must be a valid port number.") from error
    if not 1 <= port <= 65535:
        raise ValueError("SMTP_PORT must be between 1 and 65535.")

    username = os.getenv("SMTP_USERNAME", "")
    password = os.getenv("SMTP_PASSWORD", "")
    if bool(username) != bool(password):
        raise ValueError("Configure both SMTP_USERNAME and SMTP_PASSWORD.")

    reception_url = url_for(
        "reference_workspace", role="reception", page="online", _external=True
    )
    booking_context = booking_context or {}
    event_details = ""
    if booking_context.get("event_title"):
        event_details = (
            f"\nEvent: {booking_context['event_title']}"
            f"\nEvent details: {booking_context.get('event_description', '')}"
        )
        if booking_context.get("package_name"):
            event_details += (
                f"\nPremium package: {booking_context['package_name']}"
                f"\nTicket quantity: {booking_context.get('ticket_quantity', 1)}"
            )
            if booking_context.get("package_description"):
                event_details += (
                    f"\nPackage details: {booking_context['package_description']}"
                )
            event_details += (
                f"\nRoom subtotal: NGN {booking_context.get('room_subtotal', 0):,.0f}"
                f"\nTicket fee: NGN {booking_context.get('ticket_fee', 0):,.0f}"
            )
            partner_fee = int(booking_context.get("partner_fee", 0) or 0)
            if partner_fee > 0:
                event_details += f"\nPartner fee: NGN {partner_fee:,.0f}"
            for charge in booking_context.get("additional_charges", []):
                event_details += (
                    f"\n{charge['name']}: NGN {int(charge['amount']):,.0f}"
                )
    message = EmailMessage()
    message["Subject"] = f"Online booking request {reference} - {hotel_name}"
    message["From"] = sender
    message["To"] = recipient
    message.set_content(
        f"""A guest submitted an online room booking request for {hotel_name}.

Booking reference: {reference}
Guest: {guest_name}
Guest email: {guest_email}
Guest phone: {guest_phone}
Room: {room_number}
Stay: {check_in} to {check_out}
Amount due: NGN {amount:,.0f}
{event_details}

The room is held for {ONLINE_HOLD_MINUTES} minutes pending transfer verification.
Sign in as Reception and open Online Requests to review the request. Verify
payment before confirming the reservation:
{reception_url}
"""
    )

    timeout = 15
    context = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) as smtp:
            if username:
                smtp.login(username, password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as smtp:
            smtp.ehlo()
            smtp.starttls(context=context)
            smtp.ehlo()
            if username:
                smtp.login(username, password)
            smtp.send_message(message)


def save_online_room_listing(room_number, form):
    hotel_id = current_hotel_id()
    if SUPABASE_ENABLED:
        room = get_request_supabase().table("rooms").select("number").eq(
            "hotel_id", hotel_id
        ).eq("number", room_number
        ).limit(1).execute().data
    else:
        room = get_db().execute(
            "SELECT number FROM rooms WHERE hotel_id = ? AND number = ?",
            (hotel_id, room_number),
        ).fetchone()
    if not room:
        raise ValueError("Room not found.")
    description = form_text(form.get("description"))
    if len(description) > 1200:
        raise ValueError("Room description must be 1,200 characters or fewer.")
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        old = client.table("online_room_listings").select(
            "photo_path, photo_paths, video_path"
        ).eq(
            "hotel_id", hotel_id
        ).eq("room_number", room_number
        ).limit(1).execute().data
        photo_paths = room_photo_paths(old[0] if old else None)
        client.table("online_room_listings").upsert({
            "hotel_id": hotel_id,
            "room_number": room_number,
            "description": description,
            "photo_path": photo_paths[0] if photo_paths else "",
            "photo_paths": photo_paths,
            "video_path": old[0].get("video_path", "") if old else "",
            "enabled": bool(photo_paths or (old and old[0].get("video_path"))),
            "updated_at": now_iso(),
        }).execute()
    else:
        db = get_db()
        old = db.execute(
            "SELECT photo_path, photo_paths, video_path FROM online_room_listings WHERE hotel_id = ? AND room_number = ?",
            (hotel_id, room_number),
        ).fetchone()
        photo_paths = room_photo_paths(dict(old) if old else None)
        db.execute(
            """INSERT INTO online_room_listings
            (hotel_id, room_number, description, photo_path, photo_paths, video_path, enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(hotel_id, room_number) DO UPDATE SET description = excluded.description,
            photo_path = excluded.photo_path, photo_paths = excluded.photo_paths,
            video_path = excluded.video_path,
            enabled = excluded.enabled, updated_at = excluded.updated_at""",
            (
                hotel_id, room_number, description,
                photo_paths[0] if photo_paths else "",
                json.dumps(photo_paths),
                old["video_path"] if old else "",
                int(bool(photo_paths) or bool(old and old["video_path"])),
                now_iso(),
            ),
        )
        db.commit()


def _video_container_duration_seconds(content):
    def boxes(start, end):
        while start + 8 <= end:
            size = int.from_bytes(content[start:start + 4], "big")
            box_type = content[start + 4:start + 8]
            header_size = 8
            if size == 1:
                if start + 16 > end:
                    return
                size = int.from_bytes(content[start + 8:start + 16], "big")
                header_size = 16
            elif size == 0:
                size = end - start
            if size < header_size or start + size > end:
                return
            yield box_type, start + header_size, start + size
            start += size

    top_level = list(boxes(0, len(content)))
    if not any(
        box_type == b"ftyp" and payload + 8 <= box_end
        for box_type, payload, box_end in top_level
    ):
        return None
    moov = next(
        (box for box in top_level if box[0] == b"moov"),
        None,
    )
    if moov is None:
        return None
    moov_boxes = list(boxes(moov[1], moov[2]))
    has_video_track = any(
        track_type == b"trak"
        and any(
            media_type == b"mdia"
            and any(
                handler_type == b"hdlr"
                and handler_payload + 12 <= handler_end
                and content[handler_payload + 8:handler_payload + 12] == b"vide"
                for handler_type, handler_payload, handler_end
                in boxes(media_payload, media_end)
            )
            for media_type, media_payload, media_end
            in boxes(track_payload, track_end)
        )
        for track_type, track_payload, track_end in moov_boxes
    )
    if not has_video_track:
        return None
    for box_type, payload, box_end in moov_boxes:
        if box_type != b"mvhd" or payload + 4 > box_end:
            continue
        version = content[payload]
        if version == 0 and payload + 20 <= box_end:
            timescale = int.from_bytes(content[payload + 12:payload + 16], "big")
            duration = int.from_bytes(content[payload + 16:payload + 20], "big")
        elif version == 1 and payload + 32 <= box_end:
            timescale = int.from_bytes(content[payload + 20:payload + 24], "big")
            duration = int.from_bytes(content[payload + 24:payload + 32], "big")
        else:
            return None
        return duration / timescale if timescale else None
    return None


def _validate_photo_uploads(uploads, label, maximum):
    if len(uploads) > maximum:
        raise ValueError(f"Upload no more than {maximum} {label} photos.")
    expected_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }
    validated_uploads = []
    for uploaded_file in uploads:
        extension = Path(secure_filename(uploaded_file.filename)).suffix.lower()
        if extension not in ALLOWED_ROOM_PHOTO_EXTENSIONS:
            raise ValueError(f"Use JPG, PNG, or WebP {label} photos.")
        content = uploaded_file.stream.read(MAX_ROOM_PHOTO_BYTES + 1)
        if not content or len(content) > MAX_ROOM_PHOTO_BYTES:
            raise ValueError(
                f"Each {label} photo must be between 1 byte and 5 MB."
            )
        if uploaded_file.mimetype != expected_types[extension]:
            raise ValueError("A selected photo's file type does not match its extension.")
        valid_signature = (
            extension in {".jpg", ".jpeg"} and content.startswith(b"\xff\xd8\xff")
            or extension == ".png" and content.startswith(b"\x89PNG\r\n\x1a\n")
            or extension == ".webp" and content.startswith(b"RIFF")
            and content[8:12] == b"WEBP"
        )
        if not valid_signature:
            raise ValueError(
                f"A selected file is not a valid JPG, PNG, or WebP {label} image."
            )
        validated_uploads.append((extension, content, expected_types[extension]))
    return validated_uploads


def save_room_photos(
    room_number, uploaded_files, uploaded_video=None,
    uploaded_video_path="", video_duration="",
):
    uploads = [uploaded for uploaded in uploaded_files if uploaded and uploaded.filename]
    video = uploaded_video if uploaded_video and uploaded_video.filename else None
    uploaded_video_path = form_text(uploaded_video_path)
    if not uploads and video is None and not uploaded_video_path:
        raise ValueError("Choose room photos or a room video to upload.")
    if video is not None and uploaded_video_path:
        raise ValueError("Upload the room video only once.")
    validated_uploads = _validate_photo_uploads(
        uploads, "room", MAX_ROOM_PHOTOS
    )
    validated_video = None
    if video is not None:
        extension = Path(secure_filename(video.filename)).suffix.lower()
        video_types = {
            ".mp4": "video/mp4",
            ".mov": "video/quicktime",
        }
        content_type = video_types.get(extension)
        if content_type is None or video.mimetype != content_type:
            raise ValueError("Use an MP4 or MOV room video.")
        content = video.stream.read(MAX_ROOM_VIDEO_BYTES + 1)
        if not content or len(content) > MAX_ROOM_VIDEO_BYTES:
            raise ValueError("The room video must be between 1 byte and 100 MB.")
        duration = _video_container_duration_seconds(content)
        if duration is None or duration <= 0:
            raise ValueError("The uploaded file is not a supported MP4 or MOV video.")
        if duration > MAX_ROOM_VIDEO_SECONDS:
            raise ValueError("The room video must be 3 minutes or shorter.")
        validated_video = (content, content_type, extension)
    elif uploaded_video_path:
        if not SUPABASE_ENABLED:
            raise ValueError("Direct video uploads require Supabase storage.")
        expected_path = re.fullmatch(
            rf"{re.escape(current_hotel_id())}/[a-f0-9]{{32}}\.(mp4|mov)",
            uploaded_video_path,
        )
        try:
            reported_duration = float(video_duration)
        except (TypeError, ValueError) as error:
            raise ValueError("The room video duration could not be verified.") from error
        if (
            not expected_path
            or reported_duration <= 0
            or reported_duration > MAX_ROOM_VIDEO_SECONDS
        ):
            raise ValueError("The room video must be 3 minutes or shorter.")

    hotel_id = current_hotel_id()
    if SUPABASE_ENABLED:
        admin = get_supabase_admin()
        room = admin.table("rooms").select("number").eq(
            "hotel_id", hotel_id
        ).eq("number", room_number
        ).limit(1).execute().data
        if not room:
            raise ValueError("Room not found.")
        if uploaded_video_path:
            video_info = admin.storage.from_(ROOM_PHOTO_BUCKET).info(
                uploaded_video_path
            )
            video_metadata = video_info.get("metadata") or {}
            expected_content_type = (
                "video/quicktime"
                if uploaded_video_path.endswith(".mov")
                else "video/mp4"
            )
            stored_content_types = [
                value for value in (
                    video_metadata.get("mimetype"),
                    video_metadata.get("contentType"),
                    video_metadata.get("content_type"),
                    video_info.get("mimetype"),
                    video_info.get("contentType"),
                    video_info.get("content_type"),
                )
                if isinstance(value, str) and value.strip()
            ]
            video_content_type = next((
                value for value in stored_content_types
                if value.split(";", 1)[0].strip().lower()
                != "application/octet-stream"
            ), stored_content_types[0] if stored_content_types else "")
            video_content_type = (
                video_content_type.split(";", 1)[0].strip().lower()
            )
            if video_content_type in ("", "application/octet-stream"):
                app.logger.warning(
                    "Storage did not retain a specific video MIME type for "
                    "hotel %s room %s; using the validated object extension",
                    hotel_id, room_number,
                )
                video_content_type = expected_content_type
            try:
                video_size = int(
                    video_metadata.get(
                        "size",
                        video_metadata.get(
                            "contentLength",
                            video_info.get(
                                "size", video_info.get("contentLength", 0)
                            ),
                        ),
                    )
                )
            except (TypeError, ValueError):
                video_size = 0
            if video_content_type != expected_content_type:
                app.logger.warning(
                    "Uploaded room video MIME type mismatch for hotel %s "
                    "room %s: expected %s, received %s",
                    hotel_id, room_number, expected_content_type,
                    video_content_type,
                )
                raise ValueError("The uploaded room video has an invalid file type.")
            if video_size <= 0 or video_size > MAX_ROOM_VIDEO_BYTES:
                raise ValueError("The room video must be between 1 byte and 100 MB.")
        existing = admin.table("online_room_listings").select(
            "photo_path, photo_paths, video_path, description"
        ).eq("hotel_id", hotel_id).eq(
            "room_number", room_number
        ).limit(1).execute().data
        photo_paths = []
        video_path = ""
        try:
            for extension, content, content_type in validated_uploads:
                photo_path = f"{hotel_id}/{uuid4().hex}{extension}"
                admin.storage.from_(ROOM_PHOTO_BUCKET).upload(
                    photo_path,
                    content,
                    {"content-type": content_type, "upsert": "true"},
                )
                photo_paths.append(photo_path)
            if validated_video:
                video_path = f"{hotel_id}/{uuid4().hex}{validated_video[2]}"
                admin.storage.from_(ROOM_PHOTO_BUCKET).upload(
                    video_path,
                    validated_video[0],
                    {"content-type": validated_video[1], "upsert": "true"},
                )
        except Exception:
            app.logger.exception(
                "Could not upload room photos for hotel %s room %s",
                hotel_id, room_number,
            )
            uploaded_paths = photo_paths + ([video_path] if video_path else [])
            if uploaded_paths:
                admin.storage.from_(ROOM_PHOTO_BUCKET).remove(uploaded_paths)
            raise
        existing_listing = existing[0] if existing else {}
        saved_photo_paths = (
            photo_paths if uploads else room_photo_paths(existing_listing)
        )
        saved_video_path = (
            uploaded_video_path
            if uploaded_video_path else
            video_path
            if validated_video else existing_listing.get("video_path", "")
        )
        admin.table("online_room_listings").upsert({
            "hotel_id": hotel_id,
            "room_number": room_number,
            "photo_path": saved_photo_paths[0] if saved_photo_paths else "",
            "photo_paths": saved_photo_paths,
            "video_path": saved_video_path,
            "description": existing_listing.get("description", ""),
            "enabled": bool(saved_photo_paths or saved_video_path),
            "updated_at": now_iso(),
        }).execute()
        old_assets = []
        if uploads:
            old_assets.extend(room_photo_paths(existing_listing))
        if (validated_video or uploaded_video_path) and existing_listing.get("video_path"):
            old_assets.append(existing_listing["video_path"])
        if old_assets:
            admin.storage.from_(ROOM_PHOTO_BUCKET).remove(old_assets)
        return

    db = get_db()
    room = db.execute(
        "SELECT number FROM rooms WHERE hotel_id = ? AND number = ?",
        (hotel_id, room_number),
    ).fetchone()
    if not room:
        raise ValueError("Room not found.")
    ROOM_PHOTO_DIRECTORY.mkdir(parents=True, exist_ok=True)
    existing = db.execute(
        """SELECT description, photo_path, photo_paths, video_path FROM online_room_listings
        WHERE hotel_id = ? AND room_number = ?""",
        (hotel_id, room_number),
    ).fetchone()
    photo_paths = []
    video_path = ""
    try:
        for extension, content, _ in validated_uploads:
            photo_path = f"{hotel_id}/{uuid4().hex}{extension}"
            destination = ROOM_PHOTO_DIRECTORY / photo_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(content)
            photo_paths.append(photo_path)
        if validated_video:
            video_path = f"{hotel_id}/{uuid4().hex}{validated_video[2]}"
            destination = ROOM_PHOTO_DIRECTORY / video_path
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(validated_video[0])
    except OSError:
        app.logger.exception(
            "Could not save room photos for hotel %s room %s",
            hotel_id, room_number,
        )
        uploaded_paths = photo_paths + ([video_path] if video_path else [])
        for uploaded_path in uploaded_paths:
            destination = ROOM_PHOTO_DIRECTORY / uploaded_path
            if destination.is_file():
                destination.unlink()
        raise
    existing_listing = dict(existing) if existing else {}
    saved_photo_paths = photo_paths if uploads else room_photo_paths(existing_listing)
    saved_video_path = (
        video_path if validated_video else existing_listing.get("video_path", "")
    )
    db.execute(
        """INSERT INTO online_room_listings
        (hotel_id, room_number, description, photo_path, photo_paths, video_path, enabled, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(hotel_id, room_number) DO UPDATE SET
        photo_path = excluded.photo_path, photo_paths = excluded.photo_paths,
        video_path = excluded.video_path,
        enabled = excluded.enabled, updated_at = excluded.updated_at""",
        (
            hotel_id, room_number,
            existing["description"] if existing else "",
            saved_photo_paths[0] if saved_photo_paths else "",
            json.dumps(saved_photo_paths),
            saved_video_path,
            int(bool(saved_photo_paths or saved_video_path)),
            now_iso(),
        ),
    )
    db.commit()
    old_assets = []
    if uploads:
        old_assets.extend(room_photo_paths(existing_listing))
    if validated_video and existing_listing.get("video_path"):
        old_assets.append(existing_listing["video_path"])
    for previous_path in old_assets:
        previous = ROOM_PHOTO_DIRECTORY / previous_path
        if previous.is_file():
            previous.unlink()


def create_online_booking(form):
    try:
        check_in = date.fromisoformat(form_text(form.get("check_in")))
        check_out = date.fromisoformat(form_text(form.get("check_out")))
    except ValueError as error:
        raise ValueError("Choose valid arrival and departure dates.") from error
    today = date.today()
    if check_in < today:
        raise ValueError("Arrival date cannot be in the past.")
    if check_out <= check_in:
        raise ValueError("Departure must be after arrival.")
    guest_name = form_text(form.get("guest_name"))
    phone = form_text(form.get("phone"))
    email = form_text(form.get("email")).lower()
    room_number = form_text(form.get("room_number"))
    hotel_id = form_text(form.get("hotel_id"))
    event_id = parse_hotel_event_id(form.get("event_id"))
    package_id = form_text(form.get("event_package_id"))
    if package_id:
        try:
            package_id = str(UUID(package_id))
        except (AttributeError, TypeError, ValueError) as error:
            raise ValueError("Choose a valid premium package for this event.") from error
    if package_id and not event_id:
        raise ValueError("Choose an event before selecting a premium package.")
    price_range = form_text(form.get("price_range"))
    if price_range and price_range_bounds(price_range) is None:
        raise ValueError("Choose a valid room price range.")
    if not guest_name or len(guest_name) > 160 or not phone or len(phone) > 40:
        raise ValueError("Enter a guest name and valid phone number.")
    if len(email) > 254 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise ValueError("Enter a valid email address.")
    if form_text(form.get("website")):
        raise ValueError("Booking could not be submitted.")

    hotel = None
    if SUPABASE_ENABLED:
        hotel_rows = get_supabase_admin().table("hotels").select(
            "id, name, slug"
        ).eq("id", hotel_id).eq("is_active", True).limit(1).execute().data
        hotel = hotel_rows[0] if hotel_rows else None
    else:
        row = get_db().execute(
            "SELECT id, name, slug FROM hotels WHERE id = ? AND is_active = 1",
            (hotel_id,),
        ).fetchone()
        hotel = dict(row) if row else None
    if not hotel:
        raise ValueError("Choose a hotel that is currently accepting bookings.")
    selected_event = (
        hotel_event(hotel_id, event_id) if event_id else None
    )
    if event_id and not selected_event:
        raise ValueError("Choose an active event for this hotel.")
    event_package = None
    if package_id:
        event_package = next(
            (
                package for package in selected_event["premium_packages"]
                if package.get("id") == package_id
            ),
            None,
        )
        if not event_package:
            raise ValueError(
                "That premium package is no longer available. Refresh event details."
            )
    settings = online_booking_settings(public=True, hotel_id=hotel_id)
    if not all(settings.get(key) for key in (
        "bank_name", "account_name", "account_number", "reception_whatsapp",
        "reception_email",
    )):
        raise ValueError(
            "Online booking setup is incomplete. Please contact the hotel."
        )
    available = filter_rooms_by_price_range(
        available_online_rooms(
            check_in, check_out, hotel_id=hotel_id, event_id=event_id
        ),
        price_range,
    )
    room = next((item for item in available if item["number"] == room_number), None)
    if not room:
        raise BookingAvailabilityConflict(
            "That room is no longer available for the selected dates."
        )
    nights = (check_out - check_in).days
    room_subtotal = nights * int(room["rate"])
    ticket_fee = int(event_package["ticket_fee"]) if event_package else 0
    partner_fee = int(event_package["partner_fee"]) if event_package else 0
    additional_charges = (
        event_package["additional_charges"] if event_package else []
    )
    additional_fee = sum(int(charge["amount"]) for charge in additional_charges)
    amount = room_subtotal + ticket_fee + partner_fee + additional_fee
    if amount <= 0 or amount > 1_000_000_000_000:
        raise ValueError("The total booking amount is outside the supported range.")
    payment_context = {
        "event_title": selected_event["title"] if selected_event else "",
        "event_description": (
            selected_event["description"] if selected_event else ""
        ),
        "package_name": event_package["name"] if event_package else "",
        "package_description": (
            event_package["description"] if event_package else ""
        ),
        "ticket_quantity": 1 if event_package else 0,
        "room_subtotal": room_subtotal,
        "ticket_fee": ticket_fee,
        "partner_fee": partner_fee,
        "additional_charges": additional_charges,
    }

    hold_expires_at = (
        datetime.now().astimezone() + timedelta(minutes=ONLINE_HOLD_MINUTES)
    ).isoformat(timespec="seconds")
    if SUPABASE_ENABLED:
        from postgrest.exceptions import APIError

        try:
            result = get_supabase_admin().rpc("create_online_booking", {
                "p_hotel_id": hotel_id,
                "p_guest_name": guest_name,
                "p_email": email,
                "p_phone": phone,
                "p_room_number": room_number,
                "p_check_in": check_in.isoformat(),
                "p_check_out": check_out.isoformat(),
                "p_nightly_rate": room["rate"],
                "p_event_id": event_id,
                "p_event_package_id": package_id or None,
                "p_expected_amount": amount,
            }).execute().data
        except APIError as error:
            if error.code == "P0001" and error.message:
                if "already has a booking" in error.message:
                    raise BookingAvailabilityConflict(
                        "Another booking or payment hold overlaps those dates."
                    ) from error
                if "hotel is no longer accepting bookings" in error.message:
                    raise BookingAvailabilityConflict(
                        "This hotel is no longer accepting bookings."
                    ) from error
                if "no longer listed or available" in error.message:
                    raise BookingAvailabilityConflict(
                        "This room is no longer available for online booking."
                    ) from error
                if "event is not available" in error.message:
                    raise BookingAvailabilityConflict(
                        "The selected event changed or is no longer available. "
                        "Refresh event details and try again."
                    ) from error
                if "package is not available" in error.message:
                    raise BookingAvailabilityConflict(
                        "The selected premium package changed. Refresh event details and try again."
                    ) from error
                if "booking total changed" in error.message:
                    raise BookingAvailabilityConflict(
                        "The booking total changed. Refresh availability and try again."
                    ) from error
                if "price changed" in error.message:
                    raise BookingAvailabilityConflict(
                        "The room price changed. Refresh availability and try again."
                    ) from error
            raise
        reservation_id = result[0] if isinstance(result, list) else result
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        if event_package:
            current_event = hotel_event(hotel_id, event_id)
            current_package = next(
                (
                    package for package in current_event["premium_packages"]
                    if package.get("id") == package_id
                ),
                None,
            ) if current_event else None
            if current_package != event_package:
                db.rollback()
                raise BookingAvailabilityConflict(
                    "The selected premium package changed. Refresh event details and try again."
                )
        room_status = db.execute(
            "SELECT status, rate FROM rooms WHERE hotel_id = ? AND number = ?",
            (hotel_id, room_number),
        ).fetchone()
        if (
            not room_status
            or str(room_status["status"]).strip().lower() != "available"
        ):
            db.rollback()
            raise BookingAvailabilityConflict(
                "This room is no longer available for online booking."
            )
        pricing = hotel_pricing_rules(
            hotel_id, check_in, check_out, event_id=event_id
        )
        room["original_rate"] = int(room_status["rate"])
        flat_rate = pricing["flat_rates"].get(room["type"])
        room["discount_percent"] = pricing["discount_percent"]
        room["flat_rate"] = flat_rate
        room["rate"] = (
            flat_rate if flat_rate is not None
            else discounted_room_rate(
                room["original_rate"], pricing["discount_percent"]
            )
        )
        room_subtotal = nights * int(room["rate"])
        amount = room_subtotal + ticket_fee + partner_fee + additional_fee
        if amount <= 0 or amount > 1_000_000_000_000:
            db.rollback()
            raise ValueError(
                "The total booking amount is outside the supported range."
            )
        payment_context["room_subtotal"] = room_subtotal
        if price_range and room not in filter_rooms_by_price_range(
            [room], price_range
        ):
            db.rollback()
            raise BookingAvailabilityConflict(
                "The room price changed. Refresh availability and try again."
            )
        overlap = db.execute(
            """SELECT 1 FROM reservations WHERE hotel_id = ? AND room_number = ?
            AND status IN ('booked', 'checked_in', 'pending_payment')
            AND check_in < ? AND check_out > ?
            AND (status != 'pending_payment' OR payment_status = 'paid'
                 OR hold_expires_at > ?)
            LIMIT 1""",
            (hotel_id, room_number, check_out.isoformat(), check_in.isoformat(), now_iso()),
        ).fetchone()
        if overlap:
            db.rollback()
            raise BookingAvailabilityConflict(
                "Another booking or payment hold overlaps those dates."
            )
        cursor = db.execute(
            """INSERT INTO reservations
            (hotel_id, guest_name, email, phone, room_number, check_in, check_out, amount,
             amount_paid, payment_method, payment_status, status, created_at,
             booking_source, hold_expires_at, event_id, event_package_json)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 'Paystack', 'pending',
                    'pending_payment', ?, 'online', ?, ?, ?)""",
            (
                hotel_id, guest_name, email, phone, room_number, check_in.isoformat(),
                check_out.isoformat(), amount, now_iso(), hold_expires_at, event_id,
                json.dumps(
                    {
                        **event_package,
                        "ticket_quantity": 1,
                    } if event_package else {}
                ),
            ),
        )
        reservation_id = cursor.lastrowid
        db.commit()
    try:
        payment_reference, checkout_url = initialize_hotel_booking_payment(
            reservation_id, hotel_id, email, amount, payment_context
        )
    except RuntimeError as error:
        raise RuntimeError(
            "The booking hold was released because Paystack checkout could not be started. "
            f"{error}"
        ) from error
    try:
        send_reception_booking_email(
            settings["reception_email"],
            hotel["name"],
            str(reservation_id),
            guest_name,
            email,
            phone,
            room_number,
            check_in.isoformat(),
            check_out.isoformat(),
            amount,
            booking_context=payment_context if selected_event else None,
        )
        email_notification_sent = True
    except (OSError, smtplib.SMTPException, ValueError):
        app.logger.exception(
            "Could not email Reception about online booking %s for hotel %s",
            reservation_id, hotel_id,
        )
        email_notification_sent = False
    push_token = booking_push_token(reservation_id, hotel_id)
    session["online_booking_confirmation"] = {
        "reference": str(reservation_id),
        "hotel_id": hotel_id,
        "hotel_name": hotel["name"],
        "guest_name": guest_name,
        "hotel_slug": hotel["slug"],
        "room_number": room_number,
        "room_type": room["type"],
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "amount": amount,
        "event_title": payment_context["event_title"],
        "event_description": payment_context["event_description"],
        "package_name": payment_context["package_name"],
        "package_description": payment_context["package_description"],
        "event_start_date": (
            selected_event["start_date"] if selected_event else ""
        ),
        "event_end_date": selected_event["end_date"] if selected_event else "",
        "ticket_quantity": payment_context["ticket_quantity"],
        "room_subtotal": room_subtotal,
        "ticket_fee": ticket_fee,
        "partner_fee": partner_fee,
        "additional_charges": additional_charges,
        "checkout_url": checkout_url,
        "hold_expires_at": hold_expires_at,
        "email_notification_sent": email_notification_sent,
        "push_token": push_token,
        "push_public_key": VAPID_PUBLIC_KEY,
    }
    return reservation_id


def online_booking_handoff_details(reservation_id, hotel_id):
    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        reservations = client.table("reservations").select(
            "id, hotel_id, guest_name, phone, room_number, check_in, check_out, amount, status"
        ).eq("id", reservation_id).eq(
            "hotel_id", hotel_id
        ).eq("booking_source", "online").limit(1).execute().data
        reservation = reservations[0] if reservations else None
        hotel_rows = client.table("hotels").select("name").eq(
            "id", hotel_id
        ).limit(1).execute().data
        room_rows = client.table("rooms").select("name").eq(
            "hotel_id", hotel_id
        ).eq("number", reservation["room_number"] if reservation else "").limit(
            1
        ).execute().data
        hotel = hotel_rows[0] if hotel_rows else None
        room = room_rows[0] if room_rows else None
    else:
        row = get_db().execute(
            """SELECT r.id, r.hotel_id, r.guest_name, r.phone, r.room_number,
            r.check_in, r.check_out, r.amount, r.status, h.name AS hotel_name,
            rm.name AS room_type
            FROM reservations r
            JOIN hotels h ON h.id = r.hotel_id
            JOIN rooms rm ON rm.hotel_id = r.hotel_id
                AND rm.number = r.room_number
            WHERE r.id = ? AND r.hotel_id = ? AND r.booking_source = 'online'""",
            (reservation_id, hotel_id),
        ).fetchone()
        reservation = dict(row) if row else None
        hotel = {"name": reservation["hotel_name"]} if reservation else None
        room = {"name": reservation["room_type"]} if reservation else None
    if not reservation or not hotel or not room:
        raise ValueError("The booking confirmation link is invalid or expired.")
    settings = online_booking_settings(public=True, hotel_id=hotel_id)
    if not settings.get("reception_whatsapp"):
        raise ValueError("The hotel WhatsApp contact is unavailable.")
    return {
        "reference": str(reservation["id"]),
        "push_token": booking_push_token(
            reservation["id"], reservation["hotel_id"]
        ),
        "hotel_id": str(reservation["hotel_id"]),
        "hotel_name": hotel["name"],
        "guest_name": reservation["guest_name"],
        "phone": reservation["phone"],
        "room_number": reservation["room_number"],
        "room_type": room["name"],
        "check_in": str(reservation["check_in"]),
        "check_out": str(reservation["check_out"]),
        "amount": int(reservation["amount"]),
        "status": reservation["status"],
        "reception_whatsapp": settings["reception_whatsapp"],
    }


def booking_push_token(reservation_id, hotel_id):
    return URLSafeTimedSerializer(
        app.config["SECRET_KEY"], salt="public-booking-push-subscription"
    ).dumps({
        "reservation_id": str(reservation_id),
        "hotel_id": str(hotel_id),
    })


def public_booking_receipt_token(reservation_id, hotel_id):
    return URLSafeTimedSerializer(
        app.config["SECRET_KEY"], salt="public-booking-receipt"
    ).dumps({
        "reservation_id": str(reservation_id),
        "hotel_id": str(hotel_id),
    })


def public_booking_receipt_url(reservation_id, hotel_id):
    receipt_token = public_booking_receipt_token(reservation_id, hotel_id)
    return url_for(
        "public_booking_receipt",
        token=receipt_token,
        _external=True,
    )


def public_booking_receipt_pdf_url(reservation_id, hotel_id):
    receipt_token = public_booking_receipt_token(reservation_id, hotel_id)
    return url_for(
        "public_booking_receipt_pdf",
        token=receipt_token,
        _external=True,
    )


def booking_receipt_qr_data_uri(receipt_url):
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    qr.add_data(receipt_url)
    qr.make(fit=True)
    svg = qr.make_image(image_factory=SvgPathImage).to_string()
    encoded_svg = base64.b64encode(svg).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded_svg}"


def booking_receipt_qr_drawing(receipt_url):
    qr = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        border=2,
    )
    qr.add_data(receipt_url)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    size = 42 * mm
    module_size = size / len(matrix)
    drawing = Drawing(size, size)
    for row_index, row in enumerate(matrix):
        y = size - (row_index + 1) * module_size
        for column_index, is_dark in enumerate(row):
            if is_dark:
                drawing.add(Rect(
                    column_index * module_size,
                    y,
                    module_size,
                    module_size,
                    fillColor=colors.black,
                    strokeColor=colors.black,
                    strokeWidth=0,
                ))
    return drawing


def booking_receipt_pdf(receipt, receipt_url):
    buffer = io.BytesIO()
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "BookingReceiptTitle",
        parent=styles["Title"],
        textColor=colors.HexColor("#17607a"),
    )
    label_style = ParagraphStyle(
        "BookingReceiptLabel",
        parent=styles["BodyText"],
        fontName="Helvetica-Bold",
    )
    value_style = styles["BodyText"]
    data = [
        [
            Paragraph(escape(label), label_style),
            Paragraph(escape(str(value)), value_style),
        ]
        for label, value in (
            ("Receipt reference", receipt["reference"]),
            ("Guest", receipt["guest_name"]),
            ("Hotel", receipt["hotel_name"]),
            ("Room", f"{receipt['room_type']} · {receipt['room_number']}"),
            ("Stay", f"{receipt['check_in']} to {receipt['check_out']}"),
            ("Payment method", receipt["payment_method"]),
            ("Amount paid", f"NGN {int(receipt['amount_paid']):,}"),
        )
    ]
    details = Table(data, colWidths=(42 * mm, 118 * mm), hAlign="LEFT")
    details.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#dce5eb")),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    story = [
        Paragraph("Booking receipt", title_style),
        Paragraph(escape(receipt["hotel_name"]), styles["Heading2"]),
        Paragraph("Booking confirmed · Payment verified", styles["BodyText"]),
        Spacer(1, 16),
        details,
        Spacer(1, 20),
        Paragraph("Scan to reopen this verified receipt.", styles["BodyText"]),
        Spacer(1, 8),
        booking_receipt_qr_drawing(receipt_url),
    ]
    document = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=25 * mm,
        leftMargin=25 * mm,
        topMargin=22 * mm,
        bottomMargin=22 * mm,
        title=f"Booking receipt - {receipt['reference']}",
    )
    document.build(story)
    return buffer.getvalue()


def verified_booking_receipt(reservation_id, hotel_id):
    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        reservations = client.table("reservations").select(
            "id, hotel_id, guest_name, room_number, check_in, check_out, amount, "
            "amount_paid, payment_method, payment_status, status"
        ).eq("id", reservation_id).eq(
            "hotel_id", hotel_id
        ).eq("booking_source", "online").eq(
            "payment_status", "paid"
        ).limit(1).execute().data
        reservation = reservations[0] if reservations else None
        hotels = client.table("hotels").select("name").eq(
            "id", hotel_id
        ).limit(1).execute().data
        rooms = client.table("rooms").select("name").eq(
            "hotel_id", hotel_id
        ).eq(
            "number", reservation["room_number"] if reservation else ""
        ).limit(1).execute().data
        hotel = hotels[0] if hotels else None
        room = rooms[0] if rooms else None
    else:
        row = get_db().execute(
            """SELECT r.id, r.hotel_id, r.guest_name, r.room_number,
            r.check_in, r.check_out, r.amount, r.amount_paid, r.payment_method,
            r.payment_status, r.status, h.name AS hotel_name,
            rm.name AS room_type
            FROM reservations r
            JOIN hotels h ON h.id = r.hotel_id
            JOIN rooms rm ON rm.hotel_id = r.hotel_id
                AND rm.number = r.room_number
            WHERE r.id = ? AND r.hotel_id = ?
              AND r.booking_source = 'online' AND r.payment_status = 'paid'""",
            (reservation_id, hotel_id),
        ).fetchone()
        reservation = dict(row) if row else None
        hotel = {"name": reservation["hotel_name"]} if reservation else None
        room = {"name": reservation["room_type"]} if reservation else None
    if (
        not reservation
        or not hotel
        or not room
        or reservation["status"] not in {"booked", "checked_in", "checked_out"}
    ):
        return None
    return {
        "reference": str(reservation["id"]),
        "hotel_id": str(reservation["hotel_id"]),
        "hotel_name": hotel["name"],
        "guest_name": reservation["guest_name"],
        "room_number": str(reservation["room_number"]),
        "room_type": room["name"],
        "check_in": str(reservation["check_in"]),
        "check_out": str(reservation["check_out"]),
        "amount": int(reservation["amount"]),
        "amount_paid": int(reservation["amount_paid"]),
        "payment_method": reservation["payment_method"],
    }


def store_booking_push_subscription(reservation_id, hotel_id, subscription):
    subscription_json = json.dumps(subscription, separators=(",", ":"))
    endpoint = subscription["endpoint"]
    if SUPABASE_ENABLED:
        get_supabase_admin().table("web_push_subscriptions").upsert(
            {
                "reservation_id": str(reservation_id),
                "hotel_id": hotel_id,
                "endpoint": endpoint,
                "subscription": subscription,
                "created_at": now_iso(),
                "notified_at": None,
            },
            on_conflict="endpoint,reservation_id",
        ).execute()
        return
    db = get_db()
    db.execute(
        """INSERT INTO web_push_subscriptions
        (reservation_id, hotel_id, endpoint, subscription_json, created_at, notified_at)
        VALUES (?, ?, ?, ?, ?, NULL)
        ON CONFLICT(endpoint, reservation_id) DO UPDATE SET
            hotel_id = excluded.hotel_id,
            subscription_json = excluded.subscription_json,
            created_at = excluded.created_at,
            notified_at = NULL""",
        (
            str(reservation_id),
            hotel_id,
            endpoint,
            subscription_json,
            now_iso(),
        ),
    )
    db.commit()


def booking_push_subscriptions(reservation_id, hotel_id):
    if SUPABASE_ENABLED:
        return get_supabase_admin().table("web_push_subscriptions").select(
            "id, endpoint, subscription, notified_at"
        ).eq(
            "reservation_id", str(reservation_id)
        ).eq("hotel_id", hotel_id).execute().data or []
    rows = get_db().execute(
        """SELECT id, endpoint, subscription_json, notified_at
        FROM web_push_subscriptions
        WHERE reservation_id = ? AND hotel_id = ?""",
        (str(reservation_id), hotel_id),
    ).fetchall()
    return [
        {
            "id": row["id"],
            "endpoint": row["endpoint"],
            "subscription": json.loads(row["subscription_json"]),
            "notified_at": row["notified_at"],
        }
        for row in rows
    ]


def delete_booking_push_subscription(subscription_id):
    if SUPABASE_ENABLED:
        get_supabase_admin().table("web_push_subscriptions").delete().eq(
            "id", subscription_id
        ).execute()
        return
    db = get_db()
    db.execute("DELETE FROM web_push_subscriptions WHERE id = ?", (subscription_id,))
    db.commit()


def mark_booking_push_subscription_notified(subscription_id):
    if SUPABASE_ENABLED:
        get_supabase_admin().table("web_push_subscriptions").update(
            {"notified_at": now_iso()}
        ).eq("id", subscription_id).execute()
        return
    db = get_db()
    db.execute(
        "UPDATE web_push_subscriptions SET notified_at = ? WHERE id = ?",
        (now_iso(), subscription_id),
    )
    db.commit()


def send_booking_receipt_notifications(
    reservation_id, hotel_id, subscription_endpoint=None,
):
    if not VAPID_PUBLIC_KEY or not VAPID_PRIVATE_KEY or webpush is None:
        app.logger.warning(
            "Booking %s was approved but web push is not configured.",
            reservation_id,
        )
        return 0
    receipt = verified_booking_receipt(reservation_id, hotel_id)
    if not receipt:
        app.logger.warning(
            "Booking %s was approved but its receipt details could not be loaded.",
            reservation_id,
        )
        return 0
    receipt_url = public_booking_receipt_url(reservation_id, hotel_id)
    subscriptions = booking_push_subscriptions(reservation_id, hotel_id)
    if subscription_endpoint:
        subscriptions = [
            subscription for subscription in subscriptions
            if subscription["endpoint"] == subscription_endpoint
        ]
    if not subscriptions:
        app.logger.warning(
            "Booking %s was approved but has no registered device push subscription.",
            reservation_id,
        )
        return 0
    payload = json.dumps({
        "title": "Booking approved",
        "body": (
            f"{receipt['hotel_name']} approved booking {receipt['reference']}. "
            "Tap to view your receipt."
        ),
        "url": receipt_url,
    })
    sent_count = 0
    for subscription in subscriptions:
        try:
            webpush(
                subscription_info=subscription["subscription"],
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": VAPID_SUBJECT},
            )
        except WebPushException as error:
            app.logger.exception(
                "Could not send booking receipt push for reservation %s.",
                reservation_id,
            )
            response = getattr(error, "response", None)
            if response is not None and response.status_code in {404, 410}:
                delete_booking_push_subscription(subscription["id"])
        else:
            mark_booking_push_subscription_notified(subscription["id"])
            sent_count += 1
    return sent_count


def build_payment_confirmation_message(booking, payer_account_name, payer_account_number):
    return (
        "Hello, I have made the bank transfer for my online booking.\n"
        f"Booking reference: {booking['reference']}\n"
        f"Hotel: {booking['hotel_name']}\n"
        f"Guest: {booking['guest_name']}\n"
        f"Room: {booking['room_type']} ({booking['room_number']})\n"
        f"Stay: {booking['check_in']} to {booking['check_out']}\n"
        f"Sender account name: {payer_account_name}\n"
        f"Sender account number: {payer_account_number}\n"
        f"Amount reported paid: NGN {booking['amount']:,.0f}\n"
        "Please verify the payment against the bank statement and confirm my booking."
    )


def record_whatsapp_handoff(booking, payer_account_name, payer_account_number, message_text):
    event = {
        "hotel_id": booking["hotel_id"],
        "reservation_id": booking["reference"],
        "hotel_name": booking["hotel_name"],
        "guest_name": booking["guest_name"],
        "payer_account_name": payer_account_name,
        "payer_account_number": payer_account_number,
        "amount": booking["amount"],
        "message_text": message_text,
        "status": "payment_reported",
        "created_at": now_iso(),
    }
    if SUPABASE_ENABLED:
        get_supabase_admin().table("whatsapp_handoff_events").insert(
            event
        ).execute()
        return
    get_db().execute(
        """INSERT INTO whatsapp_handoff_events
        (hotel_id, reservation_id, hotel_name, guest_name, payer_account_name,
         payer_account_number, amount, message_text, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            event["hotel_id"], event["reservation_id"], event["hotel_name"],
            event["guest_name"], event["payer_account_name"],
            event["payer_account_number"], event["amount"],
            event["message_text"], event["status"], event["created_at"],
        ),
    )
    get_db().commit()


def reporting_month_bounds(month):
    if not re.fullmatch(r"\d{4}-\d{2}", month or ""):
        raise ValueError("Choose a valid reporting month.")
    year, month_number = map(int, month.split("-"))
    try:
        start = datetime(year, month_number, 1, tzinfo=timezone.utc)
    except ValueError as error:
        raise ValueError("Choose a valid reporting month.") from error
    if month_number == 12:
        end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
    else:
        end = datetime(year, month_number + 1, 1, tzinfo=timezone.utc)
    return start.isoformat(), end.isoformat()


def spreadsheet_safe_text(value):
    text = str(value or "")
    if text.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def recent_whatsapp_handoffs(hotel_id=None, month=None):
    columns = (
        "hotel_id, reservation_id, hotel_name, guest_name, payer_account_name, "
        "payer_account_number, amount, message_text, status, created_at"
    )
    if SUPABASE_ENABLED:
        client = (
            get_supabase_admin()
            if hotel_id is None or session.get("user_role") == "controller"
            else get_request_supabase()
        )
        start, end = reporting_month_bounds(month) if month else (None, None)

        def event_query():
            query = client.table("whatsapp_handoff_events").select(columns)
            if hotel_id is not None:
                query = query.eq("hotel_id", hotel_id)
            if start and end:
                query = query.gte("created_at", start).lt("created_at", end)
            return query

        if month:
            events = []
            offset = 0
            while True:
                page = event_query().order("created_at", desc=True).range(
                    offset, offset + 999
                ).execute().data
                events.extend(page)
                if len(page) < 1000:
                    return events
                offset += 1000
        return event_query().order("created_at", desc=True).limit(
            100
        ).execute().data
    query = (
        "SELECT hotel_id, reservation_id, hotel_name, guest_name, payer_account_name, "
        "payer_account_number, amount, message_text, status, created_at "
        "FROM whatsapp_handoff_events"
    )
    values = []
    where = []
    if hotel_id is not None:
        where.append("hotel_id = ?")
        values.append(hotel_id)
    if month:
        reporting_month_bounds(month)
        where.append("substr(created_at, 1, 7) = ?")
        values.append(month)
    if where:
        query += " WHERE " + " AND ".join(where)
    query += " ORDER BY created_at DESC"
    if not month:
        query += " LIMIT 100"
    rows = get_db().execute(query, values).fetchall()
    return [dict(row) for row in rows]


def confirm_online_booking(reservation_id, received_by):
    if SUPABASE_ENABLED:
        from postgrest.exceptions import APIError

        try:
            confirmed = get_request_supabase().rpc("confirm_online_booking", {
                "p_reservation_id": reservation_id,
                "p_received_by": received_by[:120],
            }).execute().data
        except APIError as error:
            raise_supabase_reservation_conflict(error)
        if not confirmed:
            raise ValueError("This online request expired or is no longer awaiting confirmation.")
        return
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    reservation = db.execute(
        """SELECT * FROM reservations WHERE id = ? AND hotel_id = ?
        AND status = 'pending_payment' AND payment_status = 'paid'""",
        (reservation_id, current_hotel_id()),
    ).fetchone()
    if not reservation:
        db.rollback()
        raise ValueError("This online request is no longer awaiting confirmation.")
    conflict = db.execute(
        """SELECT 1 FROM reservations
        WHERE hotel_id = ? AND room_number = ? AND id != ?
          AND status IN ('booked', 'checked_in', 'pending_payment')
          AND (status != 'pending_payment' OR payment_status = 'paid'
               OR hold_expires_at > ?)
          AND check_in < ? AND check_out > ? LIMIT 1""",
        (
            reservation["hotel_id"], reservation["room_number"], reservation_id,
            now_iso(), reservation["check_out"], reservation["check_in"],
        ),
    ).fetchone()
    if conflict:
        db.execute(
            """UPDATE reservations SET status = 'cancelled', hold_expires_at = NULL
            WHERE id = ? AND hotel_id = ?""",
            (reservation_id, reservation["hotel_id"]),
        )
        db.commit()
        raise ValueError("That room already has a booking during the selected dates.")
    db.execute(
        """UPDATE reservations SET status = 'booked', amount_paid = amount,
        payment_status = 'paid', hold_expires_at = NULL WHERE id = ? AND hotel_id = ?""",
        (reservation_id, current_hotel_id()),
    )
    if reservation["amount"] > 0:
        db.execute(
            """INSERT INTO payments
            (hotel_id, reservation_id, room_number, amount, balance, method, received_by, created_at)
            VALUES (?, ?, ?, ?, 0, 'Paystack', ?, ?)""",
            (
                reservation["hotel_id"], reservation_id, reservation["room_number"], reservation["amount"],
                received_by[:120], now_iso(),
            ),
        )
    db.execute(
        """UPDATE hotel_booking_payments SET payout_status = 'awaiting_remittance'
        WHERE reservation_id = ? AND hotel_id = ? AND status = 'success'
        AND payout_status = 'awaiting_approval'""",
        (reservation_id, current_hotel_id()),
    )
    db.commit()


def pending_online_bookings():
    now = now_iso()
    if SUPABASE_ENABLED:
        rows = get_request_supabase().table("reservations").select("*").eq(
            "hotel_id", current_hotel_id()
        ).eq("booking_source", "online"
        ).eq("status", "pending_payment").order(
            "created_at"
        ).execute().data
        return [
            row for row in rows
            if row.get("payment_status") == "paid"
            or timestamp_is_future(row.get("hold_expires_at"))
        ]
    return [
        dict(row) for row in get_db().execute(
            """SELECT * FROM reservations WHERE booking_source = 'online'
            AND hotel_id = ? AND status = 'pending_payment'
            ORDER BY created_at""",
            (current_hotel_id(),),
        ).fetchall()
        if row["payment_status"] == "paid"
        or timestamp_is_future(row["hold_expires_at"])
    ]


def reference_calendar(rooms, reservations, reference_date=None):
    reference_date = reference_date or date.today()
    start = reference_date - timedelta(days=reference_date.weekday())
    days = [start + timedelta(days=offset) for offset in range(7)]
    active_reservations = []
    for reservation in reservations:
        status = str(reservation.get("status", "")).lower()
        if status not in {"booked", "checked_in", "pending_payment"}:
            continue
        if status == "pending_payment" and (
            reservation.get("payment_status") != "paid"
            and not timestamp_is_future(reservation.get("hold_expires_at"))
        ):
            continue
        try:
            check_in = date.fromisoformat(str(reservation["check_in"])[:10])
            check_out = date.fromisoformat(str(reservation["check_out"])[:10])
        except (KeyError, TypeError, ValueError):
            app.logger.warning(
                "Skipping reservation %s with invalid calendar dates",
                reservation.get("id", "unknown"),
            )
            continue
        active_reservations.append({
            **reservation,
            "status": (
                "booked" if status == "checked_in" and check_in > date.today()
                else status
            ),
            "_room_number": str(reservation.get("room_number", "")).strip(),
            "_check_in": check_in,
            "_check_out": check_out,
        })

    rows = []
    for room in rooms:
        cells = []
        for current_day in days:
            matching_reservations = [
                reservation for reservation in active_reservations
                if reservation["_room_number"] == str(room["number"]).strip()
                and reservation["_check_in"] <= current_day < reservation["_check_out"]
            ]
            booking = matching_reservations[0] if matching_reservations else None
            conflict = len(matching_reservations) > 1
            status = booking["status"] if booking else ""
            guest_names = list(dict.fromkeys(
                reservation.get("guest_name", "")
                for reservation in matching_reservations
                if reservation.get("guest_name")
            ))
            sources = {
                reservation.get("booking_source")
                for reservation in matching_reservations
            }
            cells.append({
                "status": "conflict" if conflict
                else "pending-payment" if status == "pending_payment"
                else "occupied" if status == "checked_in" else "booked" if booking else "",
                "guest": " / ".join(guest_names),
                "source": (
                    "Conflict" if conflict
                    else "Online" if sources == {"online"} else ""
                ),
                "reservation_id": booking.get("id") if booking else None,
                "selected": current_day == reference_date,
            })
        rows.append({"room": room["number"], "cells": cells})
    return [
        {"label": f"{day.strftime('%a %b')} {day.day}", "selected": day == reference_date}
        for day in days
    ], rows


def create_reference_room(form):
    number = form.get("number", "").strip()
    name = form.get("name", "").strip()
    try:
        beds = int(form.get("beds", ""))
        rate = int(form.get("rate", ""))
    except ValueError as error:
        raise ValueError("Enter a valid number of beds and nightly rate.") from error
    if not number or not name:
        raise ValueError("Room number and room type are required.")
    if beds < 1 or rate < 0:
        raise ValueError("Beds must be at least one and the nightly rate cannot be negative.")

    if SUPABASE_ENABLED:
        client = get_request_supabase()
        existing = client.table("rooms").select("number").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", number).limit(1).execute().data
        if existing:
            raise ValueError("A room with that number is already registered.")
        client.table("rooms").insert({
            "hotel_id": current_hotel_id(),
            "number": number,
            "name": name,
            "beds": beds,
            "rate": rate,
            "status": "unavailable",
        }).execute()
        return

    db = get_db()
    existing = db.execute(
        "SELECT 1 FROM rooms WHERE hotel_id = ? AND number = ?",
        (current_hotel_id(), number),
    ).fetchone()
    if existing:
        raise ValueError("A room with that number is already registered.")
    db.execute(
        """INSERT INTO rooms (number, hotel_id, name, beds, rate, status)
        VALUES (?, ?, ?, ?, ?, 'unavailable')""",
        (number, current_hotel_id(), name, beds, rate),
    )
    db.commit()


def update_reference_room(room_number, form):
    name = form.get("name", "").strip()
    try:
        beds = int(form.get("beds", ""))
        rate = int(form.get("rate", ""))
    except ValueError as error:
        raise ValueError("Enter a valid number of beds and nightly rate.") from error
    if not name:
        raise ValueError("Room category is required.")
    if beds < 1 or rate < 0:
        raise ValueError("Beds must be at least one and the nightly rate cannot be negative.")

    if SUPABASE_ENABLED:
        client = get_request_supabase()
        existing = client.table("rooms").select("number").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number
        ).limit(1).execute().data
        if not existing:
            raise ValueError("Room not found.")
        client.table("rooms").update({
            "name": name,
            "beds": beds,
            "rate": rate,
            "updated_at": datetime.now().isoformat(),
        }).eq("hotel_id", current_hotel_id()).eq("number", room_number).execute()
        return

    db = get_db()
    existing = db.execute(
        "SELECT 1 FROM rooms WHERE hotel_id = ? AND number = ?",
        (current_hotel_id(), room_number),
    ).fetchone()
    if not existing:
        raise ValueError("Room not found.")
    db.execute(
        "UPDATE rooms SET name = ?, beds = ?, rate = ? WHERE hotel_id = ? AND number = ?",
        (name, beds, rate, current_hotel_id(), room_number),
    )
    db.commit()


def room_has_history(room_number):
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        reservations = client.table("reservations").select("id").eq(
            "hotel_id", current_hotel_id()
        ).eq("room_number", room_number
        ).limit(1).execute().data
        payments = client.table("payments").select("id").eq(
            "hotel_id", current_hotel_id()
        ).eq("room_number", room_number
        ).limit(1).execute().data
        return bool(reservations or payments)
    db = get_db()
    reservation = db.execute(
        "SELECT 1 FROM reservations WHERE hotel_id = ? AND room_number = ? LIMIT 1",
        (current_hotel_id(), room_number),
    ).fetchone()
    payment = db.execute(
        "SELECT 1 FROM payments WHERE hotel_id = ? AND room_number = ? LIMIT 1",
        (current_hotel_id(), room_number),
    ).fetchone()
    return bool(reservation or payment)


def room_has_active_booking(room_number):
    if SUPABASE_ENABLED:
        bookings = get_request_supabase().table("reservations").select(
            "status, hold_expires_at"
        ).eq(
            "hotel_id", current_hotel_id()
        ).eq("room_number", room_number
        ).in_("status", ["booked", "checked_in", "pending_payment"]).execute().data
    else:
        bookings = [
            dict(row) for row in get_db().execute(
                "SELECT status, hold_expires_at FROM reservations WHERE hotel_id = ? AND room_number = ? "
                "AND status IN ('booked', 'checked_in', 'pending_payment')",
                (current_hotel_id(), room_number),
            ).fetchall()
        ]
    return any(
        booking.get("status") in {"booked", "checked_in"}
        or booking.get("status") == "pending_payment"
        and timestamp_is_future(booking.get("hold_expires_at"))
        for booking in bookings
    )


def remove_reference_room(room_number):
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        existing = client.table("rooms").select("number").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number
        ).limit(1).execute().data
        if not existing:
            raise ValueError("Room not found.")
    else:
        db = get_db()
        existing = db.execute(
            "SELECT 1 FROM rooms WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), room_number),
        ).fetchone()
        if not existing:
            raise ValueError("Room not found.")

    if room_has_active_booking(room_number):
        raise ValueError("A room with a current booking cannot be removed or marked unavailable.")

    if room_has_history(room_number):
        if SUPABASE_ENABLED:
            get_request_supabase().table("rooms").update({
                "status": "unavailable",
                "updated_at": datetime.now().isoformat(),
            }).eq("hotel_id", current_hotel_id()).eq(
                "number", room_number
            ).execute()
        else:
            db.execute(
                "UPDATE rooms SET status = 'unavailable' WHERE hotel_id = ? AND number = ?",
                (current_hotel_id(), room_number),
            )
            db.commit()
        return False

    if SUPABASE_ENABLED:
        listings = get_request_supabase().table("online_room_listings").select(
            "photo_path"
        ).eq("hotel_id", current_hotel_id()).eq(
            "room_number", room_number
        ).limit(1).execute().data
        if listings:
            photo_path = listings[0].get("photo_path")
            if photo_path:
                get_supabase_admin().storage.from_(ROOM_PHOTO_BUCKET).remove(
                    [photo_path]
                )
            get_request_supabase().table("online_room_listings").delete().eq(
                "hotel_id", current_hotel_id()
            ).eq("room_number", room_number
            ).execute()
        get_request_supabase().table("rooms").delete().eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number
        ).execute()
    else:
        listing = db.execute(
            """SELECT photo_path FROM online_room_listings
            WHERE hotel_id = ? AND room_number = ?""",
            (current_hotel_id(), room_number),
        ).fetchone()
        if listing:
            photo_path = listing["photo_path"]
            if photo_path and re.fullmatch(
                rf"(?:{re.escape(current_hotel_id())}/)?[a-f0-9]{{32}}\.(?:jpg|jpeg|png|webp)",
                photo_path,
            ):
                photo = ROOM_PHOTO_DIRECTORY / photo_path
                if photo.is_file():
                    photo.unlink()
            db.execute(
                "DELETE FROM online_room_listings WHERE hotel_id = ? AND room_number = ?",
                (current_hotel_id(), room_number),
            )
        db.execute(
            "DELETE FROM rooms WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), room_number),
        )
        db.commit()
    return True


def rooms_with_history(rooms):
    return {
        room["number"]
        for room in rooms
        if room_has_history(room["number"])
    }


def dashboard_stats():
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        rooms = client.table("rooms").select("*").eq(
            "hotel_id", current_hotel_id()
        ).order("number").execute().data
        reservations = client.table("reservations").select(
            "amount_paid, payment_status, status, check_in, check_out"
        ).eq("hotel_id", current_hotel_id()).execute().data
        today = date.today().isoformat()
        reservation_count = sum(
            row["status"] not in {"checked_out", "cancelled"} for row in reservations
        )
        revenue = sum(row["amount_paid"] for row in reservations)
        pending = sum(
            row["payment_status"] == "pending" and row["status"] != "cancelled"
            for row in reservations
        )
        occupied = sum(room["status"] == "occupied" for room in rooms)
        occupancy = round(occupied * 100 / len(rooms)) if rooms else 0
        arrivals_today = sum(
            row["check_in"] == today and row["status"] != "cancelled"
            for row in reservations
        )
        check_outs = sum(
            row["status"] in {"booked", "checked_in"} and row["check_out"] == today
            for row in reservations
        )
        return rooms, {
            "reservations": reservation_count,
            "revenue": revenue,
            "pending": pending,
            "occupancy": occupancy,
            "arrivals_today": arrivals_today,
            "check_outs": check_outs,
        }
    db = get_db()
    hotel_id = current_hotel_id()
    rooms = db.execute(
        "SELECT * FROM rooms WHERE hotel_id = ? ORDER BY number", (hotel_id,)
    ).fetchall()
    reservation_count = db.execute(
        """SELECT COUNT(*) FROM reservations WHERE hotel_id = ?
        AND status NOT IN ('checked_out', 'cancelled')""",
        (hotel_id,),
    ).fetchone()[0]
    revenue = db.execute(
        "SELECT COALESCE(SUM(amount_paid), 0) FROM reservations WHERE hotel_id = ?",
        (hotel_id,),
    ).fetchone()[0]
    pending = db.execute(
        """SELECT COUNT(*) FROM reservations WHERE hotel_id = ?
        AND payment_status = 'pending' AND status != 'cancelled'""",
        (hotel_id,),
    ).fetchone()[0]
    occupied = sum(room["status"] == "occupied" for room in rooms)
    occupancy = round(occupied * 100 / len(rooms)) if rooms else 0
    today = date.today().isoformat()
    arrivals_today = db.execute(
        """SELECT COUNT(*) FROM reservations
        WHERE hotel_id = ? AND check_in = ? AND status != 'cancelled'""",
        (hotel_id, today),
    ).fetchone()[0]
    check_outs = db.execute(
        """SELECT COUNT(*) FROM reservations WHERE hotel_id = ?
        AND status IN ('booked', 'checked_in') AND check_out = ?""",
        (hotel_id, today),
    ).fetchone()[0]
    return rooms, {
        "reservations": reservation_count,
        "revenue": revenue,
        "pending": pending,
        "occupancy": occupancy,
        "arrivals_today": arrivals_today,
        "check_outs": check_outs,
    }


@app.context_processor
def inject_globals():
    hotel = hotel_details(session.get("hotel_id")) if session.get("hotel_id") else None
    return {
        "today": date.today().isoformat(),
        "active_role": request.args.get("role", "reception"),
        "hotel_name": hotel["name"] if hotel else "Hotel Booking Platform",
        "hotel_slug": hotel["slug"] if hotel else "",
    }


@app.errorhandler(SupabaseSessionExpired)
def handle_supabase_session_expired(error):
    flash("Your session has expired. Please sign in again.", "error")
    return redirect(url_for("login", role=error.role))


@app.after_request
def add_public_api_cors_headers(response):
    if request.path.startswith("/api/public/"):
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
        response.headers["Access-Control-Max-Age"] = "600"
        response.headers["Cache-Control"] = "no-store"
    return response


@app.before_request
def require_workspace_login():
    endpoint = request.endpoint
    if endpoint in {
        "home", "health", "login", "manager_signup", "logout", "static",
        "billing",
    }:
        return None
    if endpoint in {
        "command_center", "command_center_registrations",
        "command_center_traffic", "command_center_pricing",
        "command_center_events", "command_center_google_hotel_center",
        "command_center_payments", "command_center_payment_reports", "issue_hotel_id",
        "save_google_hotel_mapping", "save_google_room_mapping",
        "save_google_rate_plan_mapping",
        "command_center_apartments", "save_command_center_apartment",
        "create_shortlet_video_upload", "save_command_center_hotel_discount",
        "create_command_center_hotel_advert_video_upload",
        "save_command_center_hotel_advert_video",
        "save_command_center_hotel_flat_rates", "save_command_center_hotel_event",
        "cancel_command_center_hotel_discount",
        "mark_hotel_booking_remitted_route",
    }:
        if session.get("user_role") != "controller":
            return redirect(url_for("login", role="controller"))
        required_role = None
    elif request.path.startswith("/workspace/"):
        required_role = (request.view_args or {}).get("role")
        if required_role is None:
            required_role = request.path.split("/", 3)[2]
    elif endpoint == "reference_workspace":
        required_role = (request.view_args or {}).get("role")
    elif endpoint == "update_room":
        required_role = "reception"
    elif endpoint in {
        "manage_room", "manage_online_room", "create_room_video_upload",
        "manage_hotel_photos", "manage_hotel_advert_video",
        "create_hotel_advert_video_upload",
    }:
        required_role = "manager"
    elif endpoint in {
        "confirm_online_booking_route", "cancel_online_booking_route"
    }:
        required_role = "reception"
    elif endpoint in {"dashboard", "reservations", "new_reservation"}:
        required_role = request.args.get("role", "reception")
    elif endpoint == "update_reservation":
        required_role = request.form.get("role", "reception")
    else:
        required_role = None
    if required_role and (
        session.get("user_role") != required_role or not session.get("hotel_id")
    ):
        return redirect(url_for("login", role=required_role))
    return None


def parse_public_stay_dates(args):
    today = date.today()
    default_check_in = today + timedelta(days=1)
    default_check_out = default_check_in + timedelta(days=1)
    try:
        check_in = date.fromisoformat(
            args.get("check_in", default_check_in.isoformat())
        )
        check_out = date.fromisoformat(
            args.get("check_out", default_check_out.isoformat())
        )
    except ValueError as error:
        raise ValueError("Choose valid arrival and departure dates.") from error
    if check_in < today:
        raise ValueError("Arrival date cannot be in the past.")
    if check_out <= check_in:
        raise ValueError("Departure must be after arrival.")
    return check_in, check_out


def public_api_photo_url(photo_url):
    if not photo_url or photo_url.startswith(("https://", "http://")):
        return photo_url
    return request.url_root.rstrip("/") + "/" + photo_url.lstrip("/")


@app.get("/api/public/config")
def public_booking_api_config():
    return jsonify({
        "states": NIGERIAN_STATES,
        "push_public_key": VAPID_PUBLIC_KEY,
        "price_ranges": [
            {"key": key, "label": label}
            for key, label, _minimum, _maximum in PUBLIC_PRICE_RANGES
        ],
    })


@app.post("/api/public/listing-views")
def record_public_listing_view():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "A listing type and slug are required."}), 400
    listing_type = form_text(payload.get("listing_type"))
    listing_slug = form_text(payload.get("slug"))
    if listing_type not in {"hotel", "apartment"} or not listing_slug:
        return jsonify({"error": "A valid listing type and slug are required."}), 400

    try:
        if listing_type == "hotel":
            listing = next(
                (item for item in public_hotels() if item["slug"] == listing_slug),
                None,
            )
        else:
            listing = next(
                (
                    item for item in shortlet_listings(published_only=True)
                    if item["slug"] == listing_slug
                ),
                None,
            )
    except Exception:
        app.logger.exception("Could not validate a public listing view.")
        return jsonify({"error": "Listing traffic could not be recorded."}), 503
    if listing is None:
        return jsonify({"error": "This listing is not currently available."}), 404

    if session.get("user_role"):
        return jsonify({"recorded": False, "reason": "staff_session"})

    visitor_token = request.cookies.get("naijarooms_visitor", "")
    if not re.fullmatch(r"[a-f0-9]{64}", visitor_token):
        visitor_token = secrets.token_hex(32)
    visitor_hash = hashlib.sha256(visitor_token.encode("ascii")).hexdigest()
    event = {
        "listing_type": listing_type,
        "listing_id": str(listing["id"]),
        "visitor_hash": visitor_hash,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        if SUPABASE_ENABLED:
            get_supabase_admin().table("listing_view_events").insert(
                event
            ).execute()
        else:
            get_db().execute(
                """INSERT INTO listing_view_events
                (listing_type, listing_id, visitor_hash, created_at)
                VALUES (?, ?, ?, ?)""",
                (
                    event["listing_type"], event["listing_id"],
                    event["visitor_hash"], event["created_at"],
                ),
            )
            get_db().commit()
    except Exception:
        app.logger.exception("Could not record a public listing view.")
        return jsonify({"error": "Listing traffic could not be recorded."}), 503

    response = jsonify({"recorded": True})
    response.set_cookie(
        "naijarooms_visitor",
        visitor_token,
        max_age=365 * 24 * 60 * 60,
        httponly=True,
        secure=IS_PRODUCTION,
        samesite="Lax",
        path="/",
    )
    return response


@app.get("/api/public/hotels")
def public_booking_api_hotels():
    try:
        check_in, check_out = parse_public_stay_dates(request.args)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    price_range = request.args.get("price_range", "").strip()
    if price_range and price_range_bounds(price_range) is None:
        return jsonify({"error": "Choose a valid room price range."}), 400
    requested_slug = form_text(request.args.get("hotel", ""))
    requested_event_name = form_text(request.args.get("event_name", ""))
    hotels = public_hotels()
    if requested_slug:
        hotels = [hotel for hotel in hotels if hotel["slug"] == requested_slug]
    upcoming_events = upcoming_hotel_events_by_hotel(
        [hotel["id"] for hotel in hotels]
    )
    if requested_event_name:
        normalized_event_name = requested_event_name.casefold()
        hotels = [
            hotel for hotel in hotels
            if any(
                event["title"].casefold() == normalized_event_name
                for event in upcoming_events.get(str(hotel["id"]), [])
            )
        ]
    rooms_by_hotel = available_online_rooms_for_public_hotels(
        check_in, check_out, hotels
    )
    hotel_results = []
    for hotel in hotels:
        hotel_upcoming_events = upcoming_events.get(str(hotel["id"]), [])
        upcoming_event = (
            public_hotel_event_payload(hotel_upcoming_events[0])
            if hotel_upcoming_events
            else None
        )
        rooms = rooms_by_hotel.get(str(hotel["id"]), [])
        matching_rooms = filter_rooms_by_price_range(rooms, price_range)
        if not matching_rooms:
            if not requested_slug:
                continue
            hotel_results.append({
                **hotel,
                "available_room_count": 0,
                "lowest_rate": None,
                "lowest_original_rate": None,
                "discount_percent": 0,
                "cover_photo_url": public_api_photo_url(
                    hotel["photo_urls"][0] if hotel["photo_urls"] else None
                ),
                "photo_urls": [
                    public_api_photo_url(photo_url)
                    for photo_url in hotel["photo_urls"]
                ],
                "video_url": public_api_photo_url(hotel.get("video_url", "")),
                "upcoming_event": upcoming_event,
            })
            continue
        lowest_room = min(matching_rooms, key=lambda room: room["rate"])
        hotel_results.append({
            **hotel,
            "available_room_count": len(matching_rooms),
            "lowest_rate": lowest_room["rate"],
            "lowest_original_rate": lowest_room["original_rate"],
            "discount_percent": lowest_room["discount_percent"],
            "cover_photo_url": public_api_photo_url(
                hotel["photo_urls"][0] if hotel["photo_urls"] else None
            ),
            "photo_urls": [
                public_api_photo_url(photo_url)
                for photo_url in hotel["photo_urls"]
            ],
            "video_url": public_api_photo_url(hotel.get("video_url", "")),
            "upcoming_event": upcoming_event,
        })
    return jsonify({"hotels": hotel_results})


@app.get("/api/public/hotel-event-names")
def public_booking_api_hotel_event_names():
    hotels = public_hotels()
    events_by_hotel = upcoming_hotel_events_by_hotel(
        [hotel["id"] for hotel in hotels]
    )
    event_names = dict.fromkeys(
        event["title"]
        for hotel in hotels
        for event in events_by_hotel.get(str(hotel["id"]), [])
        if event["title"]
    )
    return jsonify({"event_names": list(event_names)})


@app.get("/api/public/apartments")
def public_apartment_api_listings():
    try:
        check_in, check_out = parse_public_stay_dates(request.args)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    price_range = request.args.get("price_range", "").strip()
    if price_range and price_range_bounds(price_range) is None:
        return jsonify({"error": "Choose a valid apartment price range."}), 400
    state = request.args.get("state", "").strip().casefold()
    city = request.args.get("city", "").strip().casefold()
    bounds = price_range_bounds(price_range) if price_range else None
    try:
        listings = shortlet_listings(published_only=True)
    except Exception:
        app.logger.exception("Could not load public shortlet listings.")
        return jsonify({"error": "Shortlet listings are temporarily unavailable."}), 503
    requested_slug = form_text(request.args.get("hotel", ""))
    apartments = []
    for listing in listings:
        if requested_slug and listing["slug"] != requested_slug:
            continue
        if state and listing["state"].casefold() != state:
            continue
        if city and city not in listing["city"].casefold():
            continue
        rate = int(listing["nightly_rate"])
        if bounds and (rate < bounds[0] or bounds[1] and rate >= bounds[1]):
            continue
        apartments.append({
            "id": listing["id"],
            "slug": listing["slug"],
            "name": listing["title"],
            "address": listing["address"],
            "city": listing["city"],
            "state": listing["state"],
            "available_room_count": 1,
            "lowest_rate": rate,
            "cover_photo_url": listing["photo_urls"][0] if listing["photo_urls"] else None,
            "photo_urls": listing["photo_urls"],
            "description": listing["description"],
            "manager_whatsapp": listing["manager_whatsapp"],
            "video_url": listing["video_url"],
        })
    return jsonify({
        "apartments": apartments,
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
    })


@app.get("/api/public/apartments/<apartment_slug>/rooms")
def public_apartment_api_details(apartment_slug):
    try:
        check_in, check_out = parse_public_stay_dates(request.args)
        listings = shortlet_listings(published_only=True)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except Exception:
        app.logger.exception("Could not load public shortlet listing details.")
        return jsonify({"error": "Shortlet listings are temporarily unavailable."}), 503
    listing = next(
        (item for item in listings if item["slug"] == apartment_slug),
        None,
    )
    if listing is None:
        return jsonify({"error": "This apartment is not currently listed."}), 404
    price_range = request.args.get("price_range", "").strip()
    if price_range and price_range_bounds(price_range) is None:
        return jsonify({"error": "Choose a valid apartment price range."}), 400
    bounds = price_range_bounds(price_range) if price_range else None
    rate = int(listing["nightly_rate"])
    if bounds and (rate < bounds[0] or bounds[1] and rate >= bounds[1]):
        return jsonify({"error": "This apartment is outside the selected price range."}), 404
    return jsonify({
        "apartment": {
            "id": listing["id"],
            "slug": listing["slug"],
            "name": listing["title"],
            "address": listing["address"],
            "city": listing["city"],
            "state": listing["state"],
            "available_room_count": 1,
            "lowest_rate": rate,
            "cover_photo_url": listing["photo_urls"][0] if listing["photo_urls"] else None,
            "photo_urls": listing["photo_urls"],
            "description": listing["description"],
            "manager_whatsapp": listing["manager_whatsapp"],
            "video_url": listing["video_url"],
        },
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "rooms": [{
            "number": listing["slug"],
            "type": listing["property_type"],
            "beds": listing["bedrooms"],
            "rate": rate,
            "description": listing["description"],
            "photo_urls": listing["photo_urls"],
            "video_url": listing["video_url"],
            "manager_whatsapp": listing["manager_whatsapp"],
        }],
    })


@app.get("/api/public/hotels/<hotel_slug>/events")
def public_booking_api_hotel_events(hotel_slug):
    hotel = next(
        (item for item in public_hotels() if item["slug"] == hotel_slug),
        None,
    )
    if not hotel:
        return jsonify({"error": "This hotel is not currently listed."}), 404
    events = hotel_events(
        hotel["id"], active_only=True, upcoming_only=True
    )
    return jsonify({
        "events": [public_hotel_event_payload(event) for event in events],
    })


@app.get("/events/<hotel_slug>/<event_id>")
def public_hotel_event_page(hotel_slug, event_id):
    hotel = next(
        (item for item in public_hotels() if item["slug"] == hotel_slug),
        None,
    )
    if not hotel:
        abort(404)
    event = next(
        (
            item for item in hotel_events(
                hotel["id"], active_only=True, upcoming_only=True
            )
            if str(item["id"]) == event_id
        ),
        None,
    )
    if not event:
        abort(404)

    canonical_url = url_for(
        "public_hotel_event_page",
        hotel_slug=hotel_slug,
        event_id=event_id,
        _external=True,
    )
    page_title = f"{event['title']} at {hotel['name']} | NaijaRooms"
    description = form_text(event.get("description", "")) or (
        f"View {event['title']} at {hotel['name']} and explore hotel rooms."
    )
    description = description[:300]
    event_image = event.get("image_url", "")
    if event_image:
        event_image = urljoin(request.url_root, event_image)
    structured_event = {
        "@context": "https://schema.org",
        "@type": "Event",
        "name": event["title"],
        "description": description,
        "startDate": event["start_date"],
        "endDate": event["end_date"],
        "eventStatus": "https://schema.org/EventScheduled",
        "url": canonical_url,
        "location": {
            "@type": "Place",
            "name": hotel["name"],
            "address": {
                "@type": "PostalAddress",
                "streetAddress": hotel.get("address", ""),
                "addressLocality": hotel.get("city", ""),
                "addressRegion": hotel.get("state", ""),
                "addressCountry": "NG",
            },
        },
    }
    if event_image:
        structured_event["image"] = [event_image]
    return render_public_flutter_seo_page(
        page_title=page_title,
        description=description,
        canonical_url=canonical_url,
        structured_data=structured_event,
        image_url=event_image,
    )


def render_public_flutter_seo_page(
    *, page_title, description, canonical_url, structured_data, image_url=""
):
    index_path = FLUTTER_WEB_BUILD_DIRECTORY / "index.html"
    if not index_path.is_file():
        return "The NaijaRooms app has not been built.", 503
    json_ld = json.dumps(
        structured_data, ensure_ascii=False
    ).replace("<", "\\u003c")
    document = index_path.read_text(encoding="utf-8")
    document, title_count = re.subn(
        r"<title>.*?</title>",
        lambda _: f"<title>{escape(page_title)}</title>",
        document,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )
    document, description_count = re.subn(
        r'<meta\s+name="description"\s+content="[^"]*"\s*/?>',
        lambda _: (
            '<meta name="description" '
            f'content="{escape(description, quote=True)}">'
        ),
        document,
        count=1,
        flags=re.IGNORECASE,
    )
    if title_count != 1 or description_count != 1:
        app.logger.error("Flutter index is missing public-page SEO markers.")
        return "Page metadata is unavailable.", 500
    head_metadata = (
        f'<link rel="canonical" href="{escape(canonical_url, quote=True)}">'
        f'<meta property="og:type" content="website">'
        f'<meta property="og:title" content="{escape(page_title, quote=True)}">'
        f'<meta property="og:description" content="{escape(description, quote=True)}">'
        f'<meta property="og:url" content="{escape(canonical_url, quote=True)}">'
        + (
            f'<meta property="og:image" content="{escape(image_url, quote=True)}">'
            if image_url else ""
        )
        + '<script type="application/ld+json">'
        + json_ld
        + "</script>"
    )
    document = re.sub(
        r"</head>",
        f"{head_metadata}</head>",
        document,
        count=1,
        flags=re.IGNORECASE,
    )
    return Response(document, mimetype="text/html")


@app.get("/hotels/<hotel_slug>")
def public_hotel_page(hotel_slug):
    hotel = next(
        (item for item in public_hotels() if item["slug"] == hotel_slug),
        None,
    )
    if not hotel:
        abort(404)
    upcoming_events = hotel_events(
        hotel["id"], active_only=True, upcoming_only=True
    )
    event_names = [event["title"] for event in upcoming_events if event["title"]]
    canonical_url = url_for(
        "public_hotel_page", hotel_slug=hotel_slug, _external=True
    )
    description_parts = [
        form_text(hotel.get("description", ""))
        or f"Explore available rooms and book a stay at {hotel['name']}.",
    ]
    if event_names:
        description_parts.append(
            "Upcoming event" + ("s" if len(event_names) > 1 else "")
            + ": " + ", ".join(event_names[:3]) + "."
        )
    description = " ".join(description_parts)[:300]
    page_title = hotel["name"]
    if event_names:
        page_title += f" | Upcoming event: {event_names[0]}"
    page_title += " | NaijaRooms"
    image_urls = [
        urljoin(request.url_root, image_url)
        for image_url in hotel.get("photo_urls", [])
        if image_url
    ]
    structured_hotel = {
        "@context": "https://schema.org",
        "@type": "Hotel",
        "name": hotel["name"],
        "description": description,
        "url": canonical_url,
        "address": {
            "@type": "PostalAddress",
            "streetAddress": hotel.get("address", ""),
            "addressLocality": hotel.get("city", ""),
            "addressRegion": hotel.get("state", ""),
            "addressCountry": "NG",
        },
    }
    if image_urls:
        structured_hotel["image"] = image_urls
    return render_public_flutter_seo_page(
        page_title=page_title,
        description=description,
        canonical_url=canonical_url,
        structured_data=structured_hotel,
        image_url=image_urls[0] if image_urls else "",
    )


@app.get("/sitemap.xml")
def public_sitemap():
    hotels = public_hotels()
    events_by_hotel = upcoming_hotel_events_by_hotel(
        [hotel["id"] for hotel in hotels]
    )
    sitemap_urls = [
        f"<url><loc>{escape(url_for('home', _external=True))}</loc></url>"
    ]
    for hotel in hotels:
        sitemap_urls.append(
            "<url><loc>"
            + escape(url_for(
                "public_hotel_page",
                hotel_slug=hotel["slug"],
                _external=True,
            ))
            + "</loc></url>"
        )
        for event in events_by_hotel.get(str(hotel["id"]), []):
            event_url = url_for(
                "public_hotel_event_page",
                hotel_slug=hotel["slug"],
                event_id=event["id"],
                _external=True,
            )
            last_modified = str(event.get("updated_at", ""))[:10]
            lastmod_xml = (
                f"<lastmod>{escape(last_modified)}</lastmod>"
                if re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_modified)
                else ""
            )
            sitemap_urls.append(
                f"<url><loc>{escape(event_url)}</loc>{lastmod_xml}</url>"
            )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + "".join(sitemap_urls)
        + "</urlset>"
    )
    return Response(xml, mimetype="application/xml")


@app.get("/robots.txt")
def public_robots_txt():
    return Response(
        f"User-agent: *\nAllow: /\nSitemap: {url_for('public_sitemap', _external=True)}\n",
        mimetype="text/plain",
    )


@app.get("/api/public/hotels/<hotel_slug>/rooms")
def public_booking_api_rooms(hotel_slug):
    hotels = public_hotels()
    hotel = next(
        (item for item in hotels if item["slug"] == hotel_slug),
        None,
    )
    if not hotel:
        return jsonify({
            "error": "This hotel is not currently accepting online bookings."
        }), 404
    try:
        check_in, check_out = parse_public_stay_dates(request.args)
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    price_range = request.args.get("price_range", "").strip()
    if price_range and price_range_bounds(price_range) is None:
        return jsonify({"error": "Choose a valid room price range."}), 400
    try:
        event_id = parse_hotel_event_id(request.args.get("event_id"))
        rooms = filter_rooms_by_price_range(
            available_online_rooms(
                check_in, check_out, hotel_id=hotel["id"], event_id=event_id
            ),
            price_range,
        )
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    return jsonify({
        "hotel": hotel,
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "event_id": event_id,
        "rooms": [{
            "number": str(room["number"]),
            "type": room["type"],
            "beds": room["beds"],
            "rate": room["rate"],
            "original_rate": room["original_rate"],
            "discount_percent": room["discount_percent"],
            "description": room.get("description", ""),
            "photo_urls": [
                public_api_photo_url(photo_url)
                for photo_url in room.get("photo_urls", [])
            ],
            "video_url": public_api_photo_url(room.get("video_url", "")),
        } for room in rooms],
    })


@app.post("/api/public/bookings")
def public_booking_api_create():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Send booking details as a JSON object."}), 400
    try:
        create_online_booking(payload)
    except BookingAvailabilityConflict as error:
        return jsonify({"error": str(error)}), 409
    except ValueError as error:
        return jsonify({"error": str(error)}), 400
    except RuntimeError as error:
        app.logger.warning("Could not start hotel Paystack checkout: %s", error)
        return jsonify({"error": str(error)}), 503
    return jsonify({
        "booking": dict(session["online_booking_confirmation"]),
    }), 201


@app.get("/api/public/booking-status")
def public_booking_api_status():
    token = request.args.get("token", "")
    try:
        token_data = URLSafeTimedSerializer(
            app.config["SECRET_KEY"], salt="public-booking-push-subscription"
        ).loads(token, max_age=30 * 24 * 60 * 60)
    except (BadSignature, SignatureExpired):
        return jsonify({"error": "This booking status link is invalid or expired."}), 403
    if not isinstance(token_data, dict):
        return jsonify({"error": "This booking status link is invalid or expired."}), 403

    reservation_id = str(token_data.get("reservation_id", ""))
    hotel_id = str(token_data.get("hotel_id", ""))
    try:
        if SUPABASE_ENABLED:
            rows = get_supabase_admin().table("reservations").select(
                "id, status, payment_status"
            ).eq("id", reservation_id).eq(
                "hotel_id", hotel_id
            ).eq("booking_source", "online").limit(1).execute().data
            reservation = rows[0] if rows else None
        else:
            row = get_db().execute(
                """SELECT id, status, payment_status FROM reservations
                WHERE id = ? AND hotel_id = ? AND booking_source = 'online'""",
                (reservation_id, hotel_id),
            ).fetchone()
            reservation = dict(row) if row else None
    except Exception:
        app.logger.exception(
            "Could not check approval status for booking %s.",
            reservation_id,
        )
        return jsonify({"error": "Booking status is temporarily unavailable."}), 503

    if not reservation or reservation["status"] not in {
        "pending_payment", "booked", "checked_in", "checked_out",
    }:
        return jsonify({"error": "This booking is no longer available."}), 404

    booking_approved = reservation["status"] in {
        "booked", "checked_in", "checked_out",
    }
    payment = hotel_booking_payment_for_reservation(
        reservation_id, hotel_id
    )
    payment_received = bool(
        reservation.get("payment_status") == "paid"
        and payment
        and payment.get("status") == "success"
    )
    controller_whatsapp_url = ""
    if payment_received:
        try:
            booking_details = online_booking_handoff_details(
                reservation_id, hotel_id
            )
            controller_whatsapp_url = controller_payment_whatsapp_url(
                booking_details, payment
            )
        except ValueError:
            app.logger.exception(
                "Could not build Controller payment message for booking %s.",
                reservation_id,
            )
    receipt_url = ""
    notification_sent = False
    if booking_approved:
        receipt_url = public_booking_receipt_url(
            reservation_id, hotel_id
        )
        try:
            subscriptions = booking_push_subscriptions(reservation_id, hotel_id)
        except Exception:
            app.logger.exception(
                "Could not check notification delivery for booking %s.",
                reservation_id,
            )
        else:
            notification_sent = any(
                subscription.get("notified_at") for subscription in subscriptions
            )

    return jsonify({
        "status": "approved" if booking_approved else "pending",
        "booking_approved": booking_approved,
        "payment_received": payment_received,
        "payment_status": payment.get("status") if payment else "pending",
        "controller_whatsapp_url": controller_whatsapp_url,
        "notification_sent": notification_sent,
        "receipt_url": receipt_url,
    }), 200


@app.post("/api/public/push-subscriptions")
def public_booking_push_subscription():
    if not VAPID_PUBLIC_KEY or not VAPID_PRIVATE_KEY or webpush is None:
        return jsonify({"error": "Booking notifications are not configured."}), 503
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Send the push subscription as a JSON object."}), 400
    token = form_text(payload.get("token"))
    subscription = payload.get("subscription")
    try:
        token_data = URLSafeTimedSerializer(
            app.config["SECRET_KEY"], salt="public-booking-push-subscription"
        ).loads(token, max_age=7 * 24 * 60 * 60)
    except (BadSignature, SignatureExpired):
        return jsonify({"error": "The booking notification link is invalid or expired."}), 403
    if not isinstance(token_data, dict) or not isinstance(subscription, dict):
        return jsonify({"error": "The booking notification details are invalid."}), 400
    endpoint = form_text(subscription.get("endpoint"))
    endpoint_url = urlparse(endpoint)
    keys = subscription.get("keys")
    if (
        endpoint_url.scheme != "https"
        or not endpoint_url.netloc
        or len(endpoint) > 2048
        or not isinstance(keys, dict)
        or not form_text(keys.get("p256dh"))
        or not form_text(keys.get("auth"))
    ):
        return jsonify({"error": "The push subscription is invalid."}), 400

    reservation_id = str(token_data.get("reservation_id", ""))
    hotel_id = str(token_data.get("hotel_id", ""))
    if SUPABASE_ENABLED:
        rows = get_supabase_admin().table("reservations").select(
            "id, status"
        ).eq("id", reservation_id).eq(
            "hotel_id", hotel_id
        ).eq("booking_source", "online").limit(1).execute().data
        reservation = rows[0] if rows else None
    else:
        reservation = get_db().execute(
            """SELECT id, status FROM reservations
            WHERE id = ? AND hotel_id = ? AND booking_source = 'online'""",
            (reservation_id, hotel_id),
        ).fetchone()
    if not reservation or reservation["status"] not in {
        "pending_payment", "booked", "checked_in", "checked_out",
    }:
        return jsonify({
            "error": "This booking is not eligible for notification enrollment."
        }), 409
    try:
        store_booking_push_subscription(
            reservation_id,
            hotel_id,
            {
                "endpoint": endpoint,
                "keys": {
                    "p256dh": form_text(keys["p256dh"]),
                    "auth": form_text(keys["auth"]),
                },
            },
        )
    except Exception:
        app.logger.exception(
            "Could not save push subscription for booking %s.",
            reservation_id,
        )
        return jsonify({
            "error": "Booking notifications could not be enabled. Please try again."
        }), 503
    booking_approved = reservation["status"] in {
        "booked", "checked_in", "checked_out",
    }
    notification_sent = False
    if booking_approved:
        try:
            notification_sent = bool(
                send_booking_receipt_notifications(
                    reservation_id,
                    hotel_id,
                    subscription_endpoint=endpoint,
                )
            )
        except Exception:
            app.logger.exception(
                "Could not send an approval push after notification enrollment for booking %s.",
                reservation_id,
            )
    return jsonify({
        "enabled": True,
        "booking_approved": booking_approved,
        "notification_sent": notification_sent,
    }), 201


@app.post("/api/public/whatsapp-handoff")
def public_whatsapp_handoff():
    return jsonify({
        "error": "Hotel bookings now use Paystack. Bank-transfer reports are no longer accepted."
    }), 410


@app.route("/book-legacy", methods=["GET", "POST"])
@app.post("/book")
def public_booking():
    today = date.today()
    default_check_in = today + timedelta(days=1)
    default_check_out = default_check_in + timedelta(days=1)
    hotels = public_hotels()
    requested_hotel_slug = (
        request.form.get("hotel_slug", "") if request.method == "POST"
        else request.args.get("hotel", "")
    )
    selected_hotel = next(
        (hotel for hotel in hotels if hotel["slug"] == requested_hotel_slug),
        None,
    )
    submitted_filters = request.form if request.method == "POST" else request.args
    selected_price_range = submitted_filters.get("price_range", "").strip()
    if selected_price_range and price_range_bounds(selected_price_range) is None:
        selected_price_range = ""
    try:
        check_in = date.fromisoformat(submitted_filters.get(
            "check_in", default_check_in.isoformat()
        ))
        check_out = date.fromisoformat(submitted_filters.get(
            "check_out", default_check_out.isoformat()
        ))
    except ValueError:
        flash("Choose valid arrival and departure dates.", "error")
        check_in, check_out = default_check_in, default_check_out

    if request.method == "POST":
        csrf_token = session.get("public_booking_csrf", "")
        if not csrf_token or not hmac.compare_digest(
            csrf_token, request.form.get("csrf_token", "")
        ):
            flash("This booking form expired. Refresh the page and try again.", "error")
        else:
            session["public_booking_csrf"] = secrets.token_urlsafe(32)
            try:
                if not selected_hotel or request.form.get(
                    "hotel_id"
                ) != selected_hotel["id"]:
                    raise ValueError("Choose the hotel you want to book.")
                create_online_booking(request.form)
                return redirect(url_for("online_booking_confirmation"))
            except ValueError as error:
                flash(str(error), "error")
            except RuntimeError as error:
                app.logger.warning("Could not start hotel Paystack checkout: %s", error)
                flash(str(error), "error")
    session.setdefault("public_booking_csrf", secrets.token_urlsafe(32))

    rooms = []
    if selected_hotel and check_in >= today and check_out > check_in:
        rooms = filter_rooms_by_price_range(
            available_online_rooms(
                check_in, check_out, hotel_id=selected_hotel["id"]
            ),
            selected_price_range,
        )
    hotel_cards = []
    if not selected_hotel:
        matching_hotels = []
        if check_in >= today and check_out > check_in:
            for hotel in hotels:
                matching_rooms = filter_rooms_by_price_range(
                    available_online_rooms(
                        check_in, check_out, hotel_id=hotel["id"]
                    ),
                    selected_price_range,
                )
                if matching_rooms:
                    matching_hotels.append({
                        **hotel,
                        "matching_room_count": len(matching_rooms),
                        "lowest_matching_rate": min(
                            room["rate"] for room in matching_rooms
                        ),
                    })
        hotel_cards = matching_hotels
    state_filter = request.args.get("state", "").strip()
    if state_filter not in NIGERIAN_STATES:
        state_filter = ""
    return render_template(
        "public_booking.html",
        hotels=hotel_cards,
        selected_hotel=selected_hotel,
        rooms=rooms,
        check_in=check_in.isoformat(),
        check_out=check_out.isoformat(),
        today=today.isoformat(),
        csrf_token=session["public_booking_csrf"],
        nigerian_states=NIGERIAN_STATES,
        selected_state=state_filter,
        city_query=request.args.get("city", "").strip(),
        price_ranges=PUBLIC_PRICE_RANGES,
        selected_price_range=selected_price_range,
    )


@app.get("/book")
@app.get("/book/")
def public_booking_home_redirect():
    return redirect(
        url_for("home", **request.args.to_dict(flat=False)),
        code=308,
    )


@app.get("/book-app/")
def flutter_booking_app_trailing_slash():
    return redirect(
        url_for("flutter_booking_app", **request.args.to_dict(flat=False)),
        code=308,
    )


@app.get("/rental/")
def flutter_rental_preview_trailing_slash():
    return redirect(
        url_for("flutter_rental_preview", **request.args.to_dict(flat=False)),
        code=308,
    )


@app.get("/apartment/")
def flutter_apartment_preview_trailing_slash():
    return redirect(
        url_for("flutter_apartment_preview", **request.args.to_dict(flat=False)),
        code=308,
    )


@app.get("/land-properties/")
def flutter_land_properties_preview_trailing_slash():
    return redirect(
        url_for(
            "flutter_land_properties_preview",
            **request.args.to_dict(flat=False),
        ),
        code=308,
    )


@app.get("/book-app")
def flutter_booking_app():
    if not (FLUTTER_WEB_BUILD_DIRECTORY / "index.html").is_file():
        return "The Flutter booking app has not been built.", 503
    return send_from_directory(FLUTTER_WEB_BUILD_DIRECTORY, "index.html")


@app.get("/rental")
def flutter_rental_preview():
    if not (FLUTTER_WEB_BUILD_DIRECTORY / "index.html").is_file():
        return "The Flutter rental preview has not been built.", 503
    return send_from_directory(FLUTTER_WEB_BUILD_DIRECTORY, "index.html")


@app.get("/apartment")
def flutter_apartment_preview():
    if not (FLUTTER_WEB_BUILD_DIRECTORY / "index.html").is_file():
        return "The Flutter apartment preview has not been built.", 503
    return send_from_directory(FLUTTER_WEB_BUILD_DIRECTORY, "index.html")


@app.get("/land-properties")
def flutter_land_properties_preview():
    if not (FLUTTER_WEB_BUILD_DIRECTORY / "index.html").is_file():
        return "The Flutter land and properties preview has not been built.", 503
    return send_from_directory(FLUTTER_WEB_BUILD_DIRECTORY, "index.html")


def _rewrite_rental_html(body):
    def rewrite_attribute(match):
        value = match.group("url")
        if (
            value.startswith("//")
            or value == RENTAL_PROXY_PREFIX
            or value.startswith(f"{RENTAL_PROXY_PREFIX}/")
        ):
            return match.group(0)
        return f'{match.group("attribute")}{match.group("quote")}{RENTAL_PROXY_PREFIX}{value}{match.group("quote")}'

    text = body.decode("utf-8")
    base_tag = re.search(r"<base\b[^>]*>", text, flags=re.IGNORECASE)
    if base_tag:
        base = re.sub(
            r'(?i)(\bhref\s*=\s*)(["\'])[^"\']*\2',
            rf'\1"/rentals/"',
            base_tag.group(0),
            count=1,
        )
        text = f"{text[:base_tag.start()]}{base}{text[base_tag.end():]}"
    else:
        text = re.sub(
            r"(?i)(<head\b[^>]*>)",
            r'\1<base href="/rentals/">',
            text,
            count=1,
        )
    text = re.sub(
        r'(?P<attribute>\b(?:href|src|action|formaction)\s*=\s*)(?P<quote>["\'])(?P<url>/(?!/)[^"\']*)(?P=quote)',
        rewrite_attribute,
        text,
        flags=re.IGNORECASE,
    )
    return text.encode("utf-8")


def _open_rental_upstream(upstream_request):
    retry_safe = request.method in {"GET", "HEAD"}
    attempts = len(RENTAL_PROXY_RETRY_DELAYS) + 1 if retry_safe else 1
    for attempt in range(attempts):
        try:
            return urlopen(upstream_request, timeout=90)
        except HTTPError as error:
            if (
                not retry_safe
                or error.code not in RENTAL_PROXY_RETRYABLE_STATUS_CODES
                or attempt == attempts - 1
            ):
                return error
            error.close()
        except URLError:
            if attempt == attempts - 1:
                raise
        time.sleep(RENTAL_PROXY_RETRY_DELAYS[attempt])


def _rental_proxy_response(rental_path):
    upstream_path = f"/{rental_path}" if rental_path else "/"
    upstream_url = f"{RENTAL_SERVICE_URL}{upstream_path}"
    if request.query_string:
        upstream_url = f"{upstream_url}?{request.query_string.decode('latin-1')}"

    forwarded_headers = {
        name: request.headers[name]
        for name in ("Accept", "Accept-Language", "Content-Type", "X-CSRFToken")
        if name in request.headers
    }
    rental_cookies = [
        f"{name}={request.cookies[name]}"
        for name in ("csrftoken", "sessionid", "messages")
        if name in request.cookies
    ]
    if rental_cookies:
        forwarded_headers["Cookie"] = "; ".join(rental_cookies)
    request_origin = f"{request.scheme}://{request.host}"
    incoming_origin = request.headers.get("Origin")
    if incoming_origin:
        forwarded_headers["Origin"] = (
            RENTAL_SERVICE_URL
            if incoming_origin == request_origin
            else incoming_origin
        )
    incoming_referer = request.headers.get("Referer")
    if incoming_referer:
        referer = urlparse(incoming_referer)
        referer_path = referer.path
        if (
            f"{referer.scheme}://{referer.netloc}" == request_origin
            and (
                referer_path == RENTAL_PROXY_PREFIX
                or referer_path.startswith(f"{RENTAL_PROXY_PREFIX}/")
            )
        ):
            referer_path = referer_path[len(RENTAL_PROXY_PREFIX):] or "/"
            forwarded_headers["Referer"] = (
                f"{RENTAL_SERVICE_URL}{referer_path}"
                f"{f'?{referer.query}' if referer.query else ''}"
            )
        else:
            forwarded_headers["Referer"] = incoming_referer

    upstream_request = UrlRequest(
        upstream_url,
        data=request.get_data() or None,
        headers=forwarded_headers,
        method=request.method,
    )
    try:
        upstream = _open_rental_upstream(upstream_request)
    except URLError:
        app.logger.exception("Could not proxy request to the rental service.")
        return "The rental service is temporarily unavailable.", 502

    with upstream:
        body = upstream.read()
        content_type = upstream.headers.get("Content-Type", "")
        if "text/html" in content_type.lower():
            body = _rewrite_rental_html(body)
        status = getattr(upstream, "status", None) or getattr(
            upstream, "code", 200
        )
        response = Response(body, status=status)
        for header_name in (
            "Content-Type",
            "Cache-Control",
            "ETag",
            "Last-Modified",
            "Expires",
            "Vary",
            "Content-Disposition",
            "Content-Security-Policy",
            "Service-Worker-Allowed",
            "X-Content-Type-Options",
            "X-Frame-Options",
        ):
            header_value = upstream.headers.get(header_name)
            if header_value:
                response.headers[header_name] = header_value
        for cookie in upstream.headers.get_all("Set-Cookie", []):
            cookie = re.sub(
                r"(?i)(;\s*path=)/?(?=;|$)",
                rf"\1{RENTAL_PROXY_PREFIX}",
                cookie,
            )
            response.headers.add("Set-Cookie", cookie)
        location = upstream.headers.get("Location")
        if location:
            parsed_location = urlparse(location)
            upstream_origin = urlparse(RENTAL_SERVICE_URL)
            if (
                not parsed_location.scheme
                and location.startswith("/")
                and not location.startswith(f"{RENTAL_PROXY_PREFIX}/")
            ):
                location = f"{RENTAL_PROXY_PREFIX}{location}"
            elif (
                parsed_location.scheme in {"http", "https"}
                and parsed_location.netloc == upstream_origin.netloc
            ):
                parsed_location = parsed_location._replace(
                    path=f"{RENTAL_PROXY_PREFIX}{parsed_location.path}"
                )
                location = parsed_location.geturl()
            response.headers["Location"] = location
        return response


@app.route(
    "/rentals",
    defaults={"rental_path": ""},
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    strict_slashes=False,
)
@app.route(
    "/rentals/<path:rental_path>",
    methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
)
def rental_marketplace_proxy(rental_path):
    return _rental_proxy_response(rental_path)


@app.get("/booking/confirmation")
def online_booking_confirmation():
    confirmation = session.get("online_booking_confirmation")
    if not confirmation:
        return redirect(url_for("home"))
    return render_template("online_booking_confirmation.html", confirmation=confirmation)


@app.get("/booking/payment-return")
def online_booking_payment_return():
    token = request.args.get("token", "")
    try:
        token_data = URLSafeTimedSerializer(
            app.config["SECRET_KEY"], salt="public-booking-push-subscription"
        ).loads(token, max_age=30 * 24 * 60 * 60)
    except (BadSignature, SignatureExpired):
        abort(404)
    if not isinstance(token_data, dict):
        abort(404)
    reservation_id = str(token_data.get("reservation_id", ""))
    hotel_id = str(token_data.get("hotel_id", ""))
    try:
        booking = online_booking_handoff_details(reservation_id, hotel_id)
        payment = hotel_booking_payment_for_reservation(
            reservation_id, hotel_id
        )
    except Exception:
        app.logger.exception(
            "Could not load booking payment return for reservation %s.",
            reservation_id,
        )
        return "Booking payment status is temporarily unavailable.", 503
    payment_received = bool(
        booking["status"] in {"pending_payment", "booked", "checked_in", "checked_out"}
        and payment
        and payment.get("status") == "success"
    )
    return render_template(
        "booking_payment_return.html",
        booking=booking,
        payment=payment,
        payment_received=payment_received,
        controller_whatsapp_url=(
            controller_payment_whatsapp_url(booking, payment)
            if payment_received else ""
        ),
        booking_approved=booking["status"] in {
            "booked", "checked_in", "checked_out",
        },
        receipt_url=(
            public_booking_receipt_url(reservation_id, hotel_id)
            if booking["status"] in {"booked", "checked_in", "checked_out"}
            else ""
        ),
    )


def verified_public_booking_receipt(token):
    try:
        token_data = URLSafeTimedSerializer(
            app.config["SECRET_KEY"], salt="public-booking-receipt"
        ).loads(token, max_age=30 * 24 * 60 * 60)
    except (BadSignature, SignatureExpired):
        abort(404)
    if not isinstance(token_data, dict):
        abort(404)
    receipt = verified_booking_receipt(
        str(token_data.get("reservation_id", "")),
        str(token_data.get("hotel_id", "")),
    )
    if not receipt:
        abort(404)
    return receipt


@app.get("/booking/receipt")
def public_booking_receipt():
    token = request.args.get("token", "")
    receipt = verified_public_booking_receipt(token)
    receipt_url = url_for(
        "public_booking_receipt", token=token, _external=True
    )
    return render_template(
        "booking_receipt.html",
        receipt=receipt,
        receipt_pdf_url=url_for(
            "public_booking_receipt_pdf", token=token, _external=True
        ),
        receipt_qr_data_uri=booking_receipt_qr_data_uri(receipt_url),
    )


@app.get("/booking/receipt.pdf")
def public_booking_receipt_pdf():
    token = request.args.get("token", "")
    receipt = verified_public_booking_receipt(token)
    receipt_url = url_for(
        "public_booking_receipt", token=token, _external=True
    )
    return Response(
        booking_receipt_pdf(receipt, receipt_url),
        mimetype="application/pdf",
        headers={
            "Content-Disposition": (
                "inline; filename=\"booking-receipt-"
                f"{secure_filename(receipt['reference'])}.pdf\""
            ),
        },
    )


def command_center_hotels_for_display(include_advert_video=False):
    hotels = []
    for hotel in command_center_hotels(
        include_advert_video=include_advert_video
    ):
        hotel["flat_rate_by_type"] = {
            rate["room_type"]: int(rate["nightly_rate"])
            for rate in hotel["flat_rates"]
        }
        displayed_hotel = {
            **hotel,
            "hotel_code": f"HOTEL-{int(hotel['hotel_number']):04d}",
            "discount_status": command_center_discount_status(hotel),
        }
        if include_advert_video:
            displayed_hotel["advert_video_url"] = online_room_video_url(
                hotel.get("advert_video_path", "")
            )
        hotels.append(displayed_hotel)
    return hotels


def command_center_events_for_display():
    hotels = command_center_hotels_for_display()
    for hotel in hotels:
        hotel["events"] = []
        for event in hotel_events(hotel["id"]):
            event["room_rates"] = hotel_event_room_rates(event["id"])
            if (
                event["is_active"]
                and event["end_date"] >= date.today().isoformat()
            ):
                event["public_url"] = url_for(
                    "public_hotel_event_page",
                    hotel_slug=hotel["slug"],
                    event_id=event["id"],
                    _external=True,
                )
            else:
                event["public_url"] = ""
            for package in event["premium_packages"]:
                package["booking_url"] = url_for(
                    "home",
                    hotel=hotel["slug"],
                    event=event["id"],
                    package=package["id"],
                    _external=True,
                )
            hotel["events"].append(event)
    return hotels


def google_hotel_center_dashboard():
    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        hotels = client.table("hotels").select(
            "id, hotel_number, name, address, city, state"
        ).order("hotel_number").execute().data
        mappings = client.table("google_hotel_mappings").select(
            "hotel_id, property_id, google_hotel_id, eligibility_status, "
            "match_status, reviewed_by, reviewed_at, last_synced_at"
        ).execute().data
        rooms = client.table("rooms").select(
            "hotel_id, name"
        ).execute().data
        room_mappings = client.table("google_room_mappings").select(
            "hotel_id, room_type, google_room_id, is_active"
        ).execute().data
        rate_plans = client.table("google_rate_plan_mappings").select(
            "hotel_id, source_key, google_package_id, name, description, "
            "refundable, breakfast_included, is_active"
        ).execute().data
    else:
        db = get_db()
        hotels = [dict(row) for row in db.execute(
            """SELECT id, hotel_number, name, address, city, state
            FROM hotels ORDER BY hotel_number"""
        ).fetchall()]
        mappings = [dict(row) for row in db.execute(
            """SELECT hotel_id, property_id, google_hotel_id,
            eligibility_status, match_status, reviewed_by, reviewed_at,
            last_synced_at FROM google_hotel_mappings"""
        ).fetchall()]
        rooms = [dict(row) for row in db.execute(
            "SELECT hotel_id, name FROM rooms"
        ).fetchall()]
        room_mappings = [dict(row) for row in db.execute(
            """SELECT hotel_id, room_type, google_room_id, is_active
            FROM google_room_mappings"""
        ).fetchall()]
        rate_plans = [dict(row) for row in db.execute(
            """SELECT hotel_id, source_key, google_package_id, name,
            description, refundable, breakfast_included, is_active
            FROM google_rate_plan_mappings"""
        ).fetchall()]

    mappings_by_hotel = {str(row["hotel_id"]): row for row in mappings}
    room_names_by_hotel = {}
    for row in rooms:
        room_names_by_hotel.setdefault(str(row["hotel_id"]), set()).add(
            form_text(row.get("name"))
        )
    room_mappings_by_hotel = {}
    for row in room_mappings:
        room_mappings_by_hotel.setdefault(str(row["hotel_id"]), {})[
            row["room_type"]
        ] = row
    rate_plans_by_hotel = {}
    for row in rate_plans:
        rate_plans_by_hotel.setdefault(str(row["hotel_id"]), []).append(row)

    for hotel in hotels:
        hotel_id = str(hotel["id"])
        hotel["mapping"] = mappings_by_hotel.get(hotel_id, {})
        existing_room_mappings = room_mappings_by_hotel.get(hotel_id, {})
        hotel["room_mappings"] = existing_room_mappings
        hotel["current_room_categories"] = sorted(
            category for category in room_names_by_hotel.get(hotel_id, set())
            if category
        )
        hotel["room_categories"] = sorted(
            category
            for category in (
                set(hotel["current_room_categories"])
                | set(existing_room_mappings)
            )
            if category
        )
        hotel["rate_plans"] = sorted(
            rate_plans_by_hotel.get(hotel_id, []),
            key=lambda row: row["source_key"],
        )
    return hotels


def render_command_center_page(page):
    page_details = {
        "overview": (
            "Command Center",
            "Platform overview",
            "Choose a Controller workspace to manage one part of the platform at a time.",
        ),
        "registrations": (
            "Hotel registrations",
            "Hotel registrations",
            "Issue one-time registration IDs and review registered hotels.",
        ),
        "traffic": (
            "Listing traffic",
            "Listing traffic",
            "Compare hotel and apartment listing views and unique visitors.",
        ),
        "pricing": (
            "Hotel pricing",
            "Hotel booking pricing",
            "Manage hotel discounts. Event dates and rates are configured per event.",
        ),
        "events": (
            "Hotel events",
            "Hotel events",
            "Publish hotel events and configure event-specific room rates.",
        ),
        "google_hotel_center": (
            "Google Hotel Center",
            "Google Hotel Center mappings",
            "Review property IDs and map room categories and rate plans. These settings do not send data to Google.",
        ),
        "payments": (
            "Hotel payments",
            "Hotel payments and booking history",
            "Review verified Paystack payments, monthly hotel booking history, and remittances.",
        ),
    }
    if page not in page_details:
        abort(404)
    document_title, heading, description = page_details[page]
    page_context = {}
    if page in {"registrations", "pricing"}:
        page_context["hotels"] = command_center_hotels_for_display(
            include_advert_video=page == "registrations"
        )
    elif page == "events":
        page_context["hotels"] = command_center_events_for_display()
        page_context["today"] = date.today().isoformat()
    elif page == "google_hotel_center":
        page_context["hotels"] = google_hotel_center_dashboard()
    if page == "registrations":
        page_context["issued_hotel_ids"] = command_center_hotel_ids()
    elif page == "traffic":
        hotels = command_center_hotels_for_display()
        apartments = []
        traffic_error = None
        traffic_totals = {
            "hotel": zero_listing_traffic(),
            "apartment": zero_listing_traffic(),
        }
        try:
            apartments = shortlet_listings()
            traffic_by_listing = {}
            for row in command_center_listing_traffic():
                listing_type = row["listing_type"]
                if row["listing_id"] is None:
                    traffic_totals[listing_type] = {
                        key: int(row.get(key) or 0)
                        for key in traffic_totals[listing_type]
                    }
                else:
                    traffic_by_listing[
                        (listing_type, str(row["listing_id"]))
                    ] = row
            for listing_type, listings in (
                ("hotel", hotels),
                ("apartment", apartments),
            ):
                for listing in listings:
                    listing["traffic"] = {
                        **zero_listing_traffic(),
                        **traffic_by_listing.get(
                            (listing_type, str(listing["id"])), {}
                        ),
                    }
        except Exception:
            app.logger.exception(
                "Could not load listing traffic for Controller page."
            )
            traffic_error = (
                "Traffic analytics are unavailable. Verify that "
                "supabase_hotel_traffic_migration.sql has been applied to the "
                "Rooms Supabase project."
            )
        page_context.update({
            "hotels": hotels,
            "apartments": apartments,
            "traffic_error": traffic_error,
            "traffic_totals": traffic_totals,
            "traffic_periods": [
                {
                    "label": "All time",
                    "views": "views_all_time",
                    "visitors": "visitors_all_time",
                },
                {
                    "label": "Today",
                    "views": "views_today",
                    "visitors": "visitors_today",
                },
                {
                    "label": "7 days",
                    "views": "views_7_days",
                    "visitors": "visitors_7_days",
                },
                {
                    "label": "30 days",
                    "views": "views_30_days",
                    "visitors": "visitors_30_days",
                },
            ],
        })
    elif page == "payments":
        reporting_month = request.args.get(
            "month", date.today().strftime("%Y-%m")
        )
        try:
            reporting_month_bounds(reporting_month)
        except ValueError as error:
            return str(error), 400
        hotels = command_center_hotels_for_display()
        selected_payout_hotel_id = request.args.get(
            "payout_hotel_id", ""
        ).strip()
        selected_payout_hotel = next(
            (
                hotel for hotel in hotels
                if hotel["id"] == selected_payout_hotel_id
            ),
            None,
        )
        if selected_payout_hotel_id and selected_payout_hotel is None:
            abort(404)
        payout_settings = (
            online_booking_settings(
                public=True, hotel_id=selected_payout_hotel_id
            )
            if selected_payout_hotel_id else {}
        )
        booking_history = (
            command_center_hotel_booking_history(
                selected_payout_hotel_id, reporting_month
            )
            if selected_payout_hotel_id
            else {"bookings": [], "booking_count": 0, "total_remitted": 0}
        )
        booking_payments = command_center_booking_payments(
            hotel_id=selected_payout_hotel_id or None
        )
        for payment in booking_payments:
            if (
                selected_payout_hotel_id
                and payment["paystack_status"] == "success"
                and payment["approved"]
            ):
                receipt_url = public_booking_receipt_pdf_url(
                    payment["reservation_id"], payment["hotel_id"]
                )
                payment["guest_receipt_whatsapp_url"] = (
                    controller_guest_receipt_whatsapp_url(
                        payment, receipt_url
                    )
                )
        page_context.update({
            "hotels": hotels,
            "selected_payout_hotel": selected_payout_hotel,
            "selected_payout_hotel_id": selected_payout_hotel_id,
            "payout_settings": payout_settings,
            "payout_details_complete": hotel_remittance_details_complete(
                payout_settings
            ),
            "reporting_month": reporting_month,
            "reporting_month_label": datetime.strptime(
                reporting_month, "%Y-%m"
            ).strftime("%B %Y"),
            "booking_history": booking_history,
            "booking_history_calendar": controller_booking_history_calendar(
                booking_history["bookings"], reporting_month
            ) if selected_payout_hotel_id else [],
            "booking_history_whatsapp_url": (
                controller_booking_history_whatsapp_url(
                    selected_payout_hotel,
                    reporting_month,
                    booking_history,
                    payout_settings,
                )
                if selected_payout_hotel else ""
            ),
            "booking_payments": booking_payments,
        })
    return render_template(
        "command_center.html",
        document_title=document_title,
        controller_page=page,
        controller_heading=heading,
        controller_description=description,
        controller_page_template=f"command_center_pages/{page}.html",
        controller_csrf_token=session.setdefault(
            "controller_csrf_token", secrets.token_urlsafe(32)
        ),
        supabase_enabled=SUPABASE_ENABLED,
        **page_context,
    )


@app.get("/commandcenter")
def command_center():
    if "month" in request.args or "hotel_id" in request.args:
        return command_center_payments()
    return render_command_center_page("overview")


@app.get("/commandcenter/registrations")
def command_center_registrations():
    return render_command_center_page("registrations")


@app.get("/commandcenter/traffic")
def command_center_traffic():
    return render_command_center_page("traffic")


@app.get("/commandcenter/pricing")
def command_center_pricing():
    return render_command_center_page("pricing")


@app.get("/commandcenter/events")
def command_center_events():
    return render_command_center_page("events")


@app.get("/commandcenter/google-hotel-center")
def command_center_google_hotel_center():
    return render_command_center_page("google_hotel_center")


def controller_form_is_valid():
    expected = session.get("controller_csrf_token", "")
    submitted = request.form.get("csrf_token", "")
    return bool(expected) and hmac.compare_digest(expected, submitted)


def google_hotel_exists(hotel_id):
    if SUPABASE_ENABLED:
        return bool(get_supabase_admin().table("hotels").select(
            "id"
        ).eq("id", hotel_id).limit(1).execute().data)
    return bool(get_db().execute(
        "SELECT 1 FROM hotels WHERE id = ?", (hotel_id,)
    ).fetchone())


def google_mapping_conflict(column, value, hotel_id):
    if not value:
        return False
    if SUPABASE_ENABLED:
        query = get_supabase_admin().table("google_hotel_mappings").select(
            "hotel_id"
        ).eq(column, value).neq("hotel_id", hotel_id).limit(1)
        return bool(query.execute().data)
    return bool(get_db().execute(
        f"SELECT 1 FROM google_hotel_mappings WHERE {column} = ? "
        "AND hotel_id != ?",
        (value, hotel_id),
    ).fetchone())


def nullable_google_boolean(value):
    if value == "":
        return None
    if value == "true":
        return True
    if value == "false":
        return False
    raise ValueError("Choose yes, no, or not specified.")


def google_hotel_center_redirect():
    return redirect(url_for("command_center_google_hotel_center"))


@app.post("/commandcenter/hotels/<hotel_id>/google-mapping")
def save_google_hotel_mapping(hotel_id):
    if not controller_form_is_valid():
        flash("This form expired. Refresh the page and try again.", "error")
        return google_hotel_center_redirect()
    if not google_hotel_exists(hotel_id):
        abort(404)

    property_id = form_text(request.form.get("property_id"))
    google_hotel_id = form_text(request.form.get("google_hotel_id"))
    eligibility_status = form_text(request.form.get("eligibility_status"))
    match_status = form_text(request.form.get("match_status"))
    if not property_id or len(property_id) > 200:
        flash("Enter a stable partner property ID of 1–200 characters.", "error")
        return google_hotel_center_redirect()
    if len(google_hotel_id) > 200:
        flash("Google hotel IDs must be 200 characters or fewer.", "error")
        return google_hotel_center_redirect()
    if eligibility_status not in {
        "pending_review", "approved", "rejected", "suspended"
    }:
        flash("Choose a valid Controller review status.", "error")
        return google_hotel_center_redirect()
    if match_status not in {"unmatched", "matched", "needs_review"}:
        flash("Choose a valid Google matching status.", "error")
        return google_hotel_center_redirect()
    if match_status == "matched" and not google_hotel_id:
        flash("Enter the Google hotel ID before marking this property as matched.", "error")
        return google_hotel_center_redirect()
    if google_hotel_id and match_status == "unmatched":
        flash("Set the match status to matched or needs review when a Google hotel ID is present.", "error")
        return google_hotel_center_redirect()
    if google_mapping_conflict("property_id", property_id, hotel_id):
        flash("That partner property ID is already assigned to another hotel.", "error")
        return google_hotel_center_redirect()
    if google_hotel_id and google_mapping_conflict(
        "google_hotel_id", google_hotel_id, hotel_id
    ):
        flash("That Google hotel ID is already assigned to another hotel.", "error")
        return google_hotel_center_redirect()

    reviewed_at = now_iso() if eligibility_status != "pending_review" else None
    values = {
        "hotel_id": hotel_id,
        "property_id": property_id,
        "google_hotel_id": google_hotel_id or None,
        "eligibility_status": eligibility_status,
        "match_status": match_status,
        "reviewed_by": (
            form_text(session.get("username")) if reviewed_at else None
        ),
        "reviewed_at": reviewed_at,
        "updated_at": now_iso(),
    }
    if SUPABASE_ENABLED:
        existing = get_supabase_admin().table(
            "google_hotel_mappings"
        ).select("property_id, last_synced_at").eq(
            "hotel_id", hotel_id
        ).limit(1).execute().data
        if (
            existing and existing[0].get("last_synced_at")
            and existing[0]["property_id"] != property_id
        ):
            flash("A property ID cannot be changed after it has been synchronized.", "error")
            return google_hotel_center_redirect()
        get_supabase_admin().table("google_hotel_mappings").upsert(
            values, on_conflict="hotel_id"
        ).execute()
    else:
        existing = get_db().execute(
            """SELECT property_id, last_synced_at FROM google_hotel_mappings
            WHERE hotel_id = ?""",
            (hotel_id,),
        ).fetchone()
        if (
            existing and existing["last_synced_at"]
            and existing["property_id"] != property_id
        ):
            flash("A property ID cannot be changed after it has been synchronized.", "error")
            return google_hotel_center_redirect()
        get_db().execute(
            """INSERT INTO google_hotel_mappings
            (hotel_id, property_id, google_hotel_id, eligibility_status,
             match_status, reviewed_by, reviewed_at, updated_at)
            VALUES (:hotel_id, :property_id, :google_hotel_id,
                    :eligibility_status, :match_status, :reviewed_by,
                    :reviewed_at, :updated_at)
            ON CONFLICT(hotel_id) DO UPDATE SET
              property_id = excluded.property_id,
              google_hotel_id = excluded.google_hotel_id,
              eligibility_status = excluded.eligibility_status,
              match_status = excluded.match_status,
              reviewed_by = excluded.reviewed_by,
              reviewed_at = excluded.reviewed_at,
              updated_at = excluded.updated_at""",
            values,
        )
        get_db().commit()
    flash("Google Hotel Center property mapping saved. No data was sent to Google.")
    return google_hotel_center_redirect()


@app.post("/commandcenter/hotels/<hotel_id>/google-room-mapping")
def save_google_room_mapping(hotel_id):
    if not controller_form_is_valid():
        flash("This form expired. Refresh the page and try again.", "error")
        return google_hotel_center_redirect()
    if not google_hotel_exists(hotel_id):
        abort(404)

    room_type = form_text(request.form.get("room_type"))
    google_room_id = form_text(request.form.get("google_room_id"))
    is_active = request.form.get("is_active") == "1"
    category_exists = room_type in hotel_room_categories(hotel_id)
    if SUPABASE_ENABLED:
        existing_mapping = get_supabase_admin().table(
            "google_room_mappings"
        ).select("room_type").eq("hotel_id", hotel_id).eq(
            "room_type", room_type
        ).limit(1).execute().data
    else:
        existing_mapping = get_db().execute(
            """SELECT room_type FROM google_room_mappings
            WHERE hotel_id = ? AND room_type = ?""",
            (hotel_id, room_type),
        ).fetchone()
    if not category_exists and not existing_mapping:
        flash("Choose a room category that belongs to this hotel.", "error")
        return google_hotel_center_redirect()
    if not category_exists and google_room_id and is_active:
        flash("A room category no longer in use cannot be activated.", "error")
        return google_hotel_center_redirect()
    if len(google_room_id) > 200:
        flash("Google room IDs must be 200 characters or fewer.", "error")
        return google_hotel_center_redirect()
    if is_active and not google_room_id:
        flash("Enter a Google room ID before activating this mapping.", "error")
        return google_hotel_center_redirect()

    if not google_room_id:
        if SUPABASE_ENABLED:
            get_supabase_admin().table("google_room_mappings").delete().eq(
                "hotel_id", hotel_id
            ).eq("room_type", room_type).execute()
        else:
            get_db().execute(
                "DELETE FROM google_room_mappings WHERE hotel_id = ? AND room_type = ?",
                (hotel_id, room_type),
            )
            get_db().commit()
        flash("Google room mapping cleared.")
        return google_hotel_center_redirect()

    if SUPABASE_ENABLED:
        duplicate = get_supabase_admin().table("google_room_mappings").select(
            "room_type"
        ).eq("hotel_id", hotel_id).eq(
            "google_room_id", google_room_id
        ).neq("room_type", room_type).limit(1).execute().data
        if duplicate:
            flash("That Google room ID is already mapped to another category.", "error")
            return google_hotel_center_redirect()
    else:
        duplicate = get_db().execute(
            """SELECT 1 FROM google_room_mappings
            WHERE hotel_id = ? AND google_room_id = ? AND room_type != ?""",
            (hotel_id, google_room_id, room_type),
        ).fetchone()
        if duplicate:
            flash("That Google room ID is already mapped to another category.", "error")
            return google_hotel_center_redirect()

    values = {
        "hotel_id": hotel_id,
        "room_type": room_type,
        "google_room_id": google_room_id,
        "is_active": is_active,
        "updated_at": now_iso(),
    }
    if SUPABASE_ENABLED:
        get_supabase_admin().table("google_room_mappings").upsert(
            values, on_conflict="hotel_id,room_type"
        ).execute()
    else:
        get_db().execute(
            """INSERT INTO google_room_mappings
            (hotel_id, room_type, google_room_id, is_active, updated_at)
            VALUES (:hotel_id, :room_type, :google_room_id, :is_active, :updated_at)
            ON CONFLICT(hotel_id, room_type) DO UPDATE SET
              google_room_id = excluded.google_room_id,
              is_active = excluded.is_active,
              updated_at = excluded.updated_at""",
            values,
        )
        get_db().commit()
    flash("Google room mapping saved. No data was sent to Google.")
    return google_hotel_center_redirect()


@app.post("/commandcenter/hotels/<hotel_id>/google-rate-plan-mapping")
def save_google_rate_plan_mapping(hotel_id):
    if not controller_form_is_valid():
        flash("This form expired. Refresh the page and try again.", "error")
        return google_hotel_center_redirect()
    if not google_hotel_exists(hotel_id):
        abort(404)

    source_key = form_text(request.form.get("source_key"))
    existing_source_key = form_text(
        request.form.get("existing_source_key")
    )
    google_package_id = form_text(request.form.get("google_package_id"))
    name = form_text(request.form.get("name"))
    description = form_text(request.form.get("description"))
    try:
        refundable = nullable_google_boolean(
            request.form.get("refundable", "")
        )
        breakfast_included = nullable_google_boolean(
            request.form.get("breakfast_included", "")
        )
    except ValueError as error:
        flash(str(error), "error")
        return google_hotel_center_redirect()
    if (
        not source_key or len(source_key) > 120
        or not google_package_id or len(google_package_id) > 200
        or not name or len(name) > 120 or len(description) > 1000
    ):
        flash("Enter valid source and Google package IDs, a name, and a description within the field limits.", "error")
        return google_hotel_center_redirect()
    if existing_source_key and source_key != existing_source_key:
        flash("A rate-plan source key cannot be changed; deactivate it and add a new mapping.", "error")
        return google_hotel_center_redirect()

    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        if existing_source_key:
            existing = client.table("google_rate_plan_mappings").select(
                "source_key"
            ).eq("hotel_id", hotel_id).eq(
                "source_key", existing_source_key
            ).limit(1).execute().data
            if not existing:
                abort(404)
        duplicate = client.table("google_rate_plan_mappings").select(
            "source_key"
        ).eq("hotel_id", hotel_id).eq(
            "google_package_id", google_package_id
        ).neq("source_key", source_key).limit(1).execute().data
    else:
        if existing_source_key and not get_db().execute(
            """SELECT 1 FROM google_rate_plan_mappings
            WHERE hotel_id = ? AND source_key = ?""",
            (hotel_id, existing_source_key),
        ).fetchone():
            abort(404)
        duplicate = get_db().execute(
            """SELECT 1 FROM google_rate_plan_mappings
            WHERE hotel_id = ? AND google_package_id = ? AND source_key != ?""",
            (hotel_id, google_package_id, source_key),
        ).fetchone()
    if duplicate:
        flash("That Google package ID is already mapped for this hotel.", "error")
        return google_hotel_center_redirect()

    values = {
        "hotel_id": hotel_id,
        "source_key": source_key,
        "google_package_id": google_package_id,
        "name": name,
        "description": description,
        "refundable": refundable,
        "breakfast_included": breakfast_included,
        "is_active": request.form.get("is_active") == "1",
        "updated_at": now_iso(),
    }
    if SUPABASE_ENABLED:
        client.table("google_rate_plan_mappings").upsert(
            values, on_conflict="hotel_id,source_key"
        ).execute()
    else:
        get_db().execute(
            """INSERT INTO google_rate_plan_mappings
            (hotel_id, source_key, google_package_id, name, description,
             refundable, breakfast_included, is_active, updated_at)
            VALUES (:hotel_id, :source_key, :google_package_id, :name,
                    :description, :refundable, :breakfast_included,
                    :is_active, :updated_at)
            ON CONFLICT(hotel_id, source_key) DO UPDATE SET
              google_package_id = excluded.google_package_id,
              name = excluded.name,
              description = excluded.description,
              refundable = excluded.refundable,
              breakfast_included = excluded.breakfast_included,
              is_active = excluded.is_active,
              updated_at = excluded.updated_at""",
            values,
        )
        get_db().commit()
    flash("Google rate-plan mapping saved. No prices or availability were sent.")
    return google_hotel_center_redirect()


@app.get("/commandcenter/payments")
def command_center_payments():
    return render_command_center_page("payments")


@app.post("/commandcenter/hotels/<hotel_id>/discount")
def save_command_center_hotel_discount(hotel_id):
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_pricing"))
    if not any(hotel["id"] == hotel_id for hotel in command_center_hotels()):
        abort(404)
    try:
        percent = int(form_text(request.form.get("discount_percent")))
        starts_on_text = form_text(request.form.get("discount_start_date"))
        ends_on_text = form_text(request.form.get("discount_end_date"))
        starts_on = date.fromisoformat(starts_on_text)
        ends_on = date.fromisoformat(ends_on_text)
    except (TypeError, ValueError):
        flash("Enter a discount percentage and valid start and end dates.", "error")
        return redirect(url_for("command_center_pricing"))
    if not 1 <= percent <= 99:
        flash("Discount must be between 1% and 99%.", "error")
        return redirect(url_for("command_center_pricing"))
    if (
        starts_on.isoformat() != starts_on_text
        or ends_on.isoformat() != ends_on_text
        or starts_on > ends_on
        or ends_on < date.today()
    ):
        flash("Choose a valid promotion date range that has not ended.", "error")
        return redirect(url_for("command_center_pricing"))
    values = {
        "discount_percent": percent,
        "discount_start_date": starts_on.isoformat(),
        "discount_end_date": ends_on.isoformat(),
        "discount_cancelled_at": None,
        "pricing_mode": "discount",
    }
    if SUPABASE_ENABLED:
        result = get_supabase_admin().table("hotels").update(
            values
        ).eq("id", hotel_id).execute()
        if not result.data:
            abort(404)
    else:
        result = get_db().execute(
            """UPDATE hotels SET discount_percent = ?, discount_start_date = ?,
            discount_end_date = ?, discount_cancelled_at = NULL,
            pricing_mode = ? WHERE id = ?""",
            (
                values["discount_percent"], values["discount_start_date"],
                values["discount_end_date"], values["pricing_mode"], hotel_id,
            ),
        )
        if result.rowcount != 1:
            abort(404)
        get_db().commit()
    flash("Hotel discount saved.", "success")
    return redirect(url_for("command_center_pricing"))


@app.post("/commandcenter/hotels/<hotel_id>/flat-rates")
def save_command_center_hotel_flat_rates(hotel_id):
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_pricing"))
    if not any(hotel["id"] == hotel_id for hotel in command_center_hotels()):
        abort(404)

    start_date_text = form_text(request.form.get("event_start_date"))
    end_date_text = form_text(request.form.get("event_end_date"))
    try:
        start_date = date.fromisoformat(start_date_text)
        end_date = date.fromisoformat(end_date_text)
    except ValueError:
        flash("Choose valid event start and end dates.", "error")
        return redirect(url_for("command_center_pricing"))
    if (
        start_date.isoformat() != start_date_text
        or end_date.isoformat() != end_date_text
        or start_date > end_date
    ):
        flash("The event end date must be on or after its start date.", "error")
        return redirect(url_for("command_center_pricing"))

    categories = hotel_room_categories(hotel_id)
    selected_categories = request.form.getlist("selected_room_types")
    if not selected_categories or any(
        category not in categories for category in selected_categories
    ) or len(set(selected_categories)) != len(selected_categories):
        flash("Select at least one valid room category.", "error")
        return redirect(url_for("command_center_pricing"))

    selected_rates = []
    try:
        for index, category in enumerate(categories):
            if category not in selected_categories:
                continue
            rate = int(
                form_text(request.form.get(f"event_booking_rate_{index}"))
            )
            if not 1 <= rate <= 1_000_000_000:
                raise ValueError
            selected_rates.append({
                "hotel_id": hotel_id,
                "room_type": category,
                "nightly_rate": rate,
                "event_start_date": start_date.isoformat(),
                "event_end_date": end_date.isoformat(),
                "updated_at": now_iso(),
            })
    except (TypeError, ValueError):
        flash(
            "Enter a valid event booking rate for each selected room category.",
            "error",
        )
        return redirect(url_for("command_center_pricing"))

    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        existing_rates = hotel_flat_rates(hotel_id)
        for rate in existing_rates:
            if rate["room_type"] not in selected_categories:
                client.table("hotel_flat_rates").delete().eq(
                    "hotel_id", hotel_id
                ).eq("room_type", rate["room_type"]).execute()
        client.table("hotel_flat_rates").upsert(
            selected_rates, on_conflict="hotel_id,room_type"
        ).execute()
        result = client.table("hotels").update({
            "pricing_mode": "flat_rate",
        }).eq("id", hotel_id).execute()
        if not result.data:
            abort(404)
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM hotel_flat_rates WHERE hotel_id = ?", (hotel_id,))
        db.executemany(
            """INSERT INTO hotel_flat_rates
            (hotel_id, room_type, nightly_rate, event_start_date,
             event_end_date, updated_at)
            VALUES (:hotel_id, :room_type, :nightly_rate, :event_start_date,
             :event_end_date, :updated_at)""",
            selected_rates,
        )
        result = db.execute(
            "UPDATE hotels SET pricing_mode = 'flat_rate' WHERE id = ?",
            (hotel_id,),
        )
        if result.rowcount != 1:
            db.rollback()
            abort(404)
        db.commit()
    flash("Hotel flat rates saved.", "success")
    return redirect(url_for("command_center_pricing"))


@app.post("/commandcenter/hotels/<hotel_id>/events")
def save_command_center_hotel_event(hotel_id):
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_events"))
    if not any(hotel["id"] == hotel_id for hotel in command_center_hotels()):
        abort(404)

    try:
        event_id = parse_hotel_event_id(request.form.get("event_id"))
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("command_center_events"))
    try:
        start_text = form_text(request.form.get("start_date"))
        end_text = form_text(request.form.get("end_date"))
        start_date = date.fromisoformat(start_text)
        end_date = date.fromisoformat(end_text)
    except ValueError:
        flash("Enter valid event start and end dates.", "error")
        return redirect(url_for("command_center_events"))

    existing = None
    if event_id:
        existing = hotel_event(hotel_id, event_id, active_only=False)
        if not existing:
            abort(404)
    uploaded_event_image = request.files.get("event_image")
    if not (uploaded_event_image and uploaded_event_image.filename) and not (
        existing and existing.get("image_url")
    ):
        flash("Upload an event image.", "error")
        return redirect(url_for("command_center_events"))
    title = form_text(request.form.get("title"))
    description = form_text(request.form.get("description"))
    read_more_url = form_text(request.form.get("read_more_url"))
    if not title or len(title) > 160:
        flash("Enter an event title of no more than 160 characters.", "error")
        return redirect(url_for("command_center_events"))
    if len(description) > 3000:
        flash("Event write-up must be 3,000 characters or fewer.", "error")
        return redirect(url_for("command_center_events"))
    try:
        premium_packages = parse_event_packages(request.form)
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("command_center_events"))
    for label, value in (("Read more link", read_more_url),):
        if value:
            parsed_url = urlparse(value)
            if (
                parsed_url.scheme != "https"
                or not parsed_url.netloc
                or parsed_url.username
                or parsed_url.password
            ):
                flash(f"{label} must be a complete HTTPS URL.", "error")
                return redirect(url_for("command_center_events"))
    if (
        start_date.isoformat() != start_text
        or end_date.isoformat() != end_text
        or start_date > end_date
    ):
        flash("The event end date must be on or after its start date.", "error")
        return redirect(url_for("command_center_events"))

    categories = hotel_room_categories(hotel_id)
    selected_categories = request.form.getlist("selected_room_types")
    if (
        len(set(selected_categories)) != len(selected_categories)
        or any(category not in categories for category in selected_categories)
    ):
        flash("Select valid room categories for event rates.", "error")
        return redirect(url_for("command_center_events"))
    event_rates = []
    try:
        for index, category in enumerate(categories):
            if category not in selected_categories:
                continue
            nightly_rate = int(
                form_text(request.form.get(f"event_booking_rate_{index}"))
            )
            if not 1 <= nightly_rate <= 1_000_000_000:
                raise ValueError
            event_rates.append({
                "event_id": event_id or "",
                "room_type": category,
                "nightly_rate": nightly_rate,
            })
    except (TypeError, ValueError):
        flash("Enter a valid event booking rate for each selected category.", "error")
        return redirect(url_for("command_center_events"))

    image_url = existing.get("image_url", "") if existing else ""
    if uploaded_event_image and uploaded_event_image.filename:
        try:
            image_url = save_hotel_event_image(hotel_id, uploaded_event_image)
        except ValueError as error:
            flash(str(error), "error")
            return redirect(url_for("command_center_events"))
        except Exception:
            app.logger.exception(
                "Could not upload event image for hotel %s", hotel_id
            )
            flash("Could not upload event image. Please try again.", "error")
            return redirect(url_for("command_center_events"))

    event_id = event_id or str(uuid4())
    timestamp = now_iso()
    event_values = {
        "id": event_id,
        "hotel_id": hotel_id,
        "title": title,
        "description": description,
        "image_url": image_url,
        "read_more_url": read_more_url,
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "premium_packages": premium_packages,
        "is_active": request.form.get("is_active") == "1",
        "created_at": existing["created_at"] if existing else timestamp,
        "updated_at": timestamp,
    }
    if SUPABASE_ENABLED:
        client = get_supabase_admin()
        client.table("hotel_events").upsert(
            event_values, on_conflict="id"
        ).execute()
        client.table("hotel_event_room_rates").delete().eq(
            "event_id", event_id
        ).execute()
        for rate in event_rates:
            rate["event_id"] = event_id
        if event_rates:
            client.table("hotel_event_room_rates").insert(
                event_rates
            ).execute()
        if event_rates:
            client.table("hotels").update({
                "pricing_mode": "flat_rate",
            }).eq("id", hotel_id).execute()
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            """INSERT INTO hotel_events
            (id, hotel_id, title, description, image_url, read_more_url,
             start_date, end_date, premium_packages_json, is_active, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                title = excluded.title,
                description = excluded.description,
                image_url = excluded.image_url,
                read_more_url = excluded.read_more_url,
                start_date = excluded.start_date,
                end_date = excluded.end_date,
                premium_packages_json = excluded.premium_packages_json,
                is_active = excluded.is_active,
                updated_at = excluded.updated_at""",
            (
                event_id, hotel_id, title, description, image_url,
                read_more_url, start_date.isoformat(), end_date.isoformat(),
                json.dumps(premium_packages),
                int(event_values["is_active"]),
                existing["created_at"] if existing else timestamp,
                timestamp,
            ),
        )
        db.execute(
            "DELETE FROM hotel_event_room_rates WHERE event_id = ?",
            (event_id,),
        )
        db.executemany(
            """INSERT INTO hotel_event_room_rates
            (event_id, room_type, nightly_rate) VALUES (?, ?, ?)""",
            [
                (event_id, rate["room_type"], rate["nightly_rate"])
                for rate in event_rates
            ],
        )
        if event_rates:
            db.execute(
                "UPDATE hotels SET pricing_mode = 'flat_rate' WHERE id = ?",
                (hotel_id,),
            )
        db.commit()
    flash("Hotel event saved.", "success")
    return redirect(url_for(
        "command_center_events",
        saved_event_id=event_id,
        _anchor=f"hotel-event-{event_id}",
    ))


@app.post("/commandcenter/hotel-payments/<reference>/remit")
def mark_hotel_booking_remitted_route(reference):
    selected_hotel_id = form_text(
        request.form.get("payout_hotel_id")
    )
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for(
            "command_center_payments",
            payout_hotel_id=selected_hotel_id or None,
        ))
    try:
        whatsapp_url = record_hotel_booking_remittance(
            reference, selected_hotel_id
        )
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for(
            "command_center_payments",
            payout_hotel_id=selected_hotel_id or None,
        ))
    return redirect(whatsapp_url, code=303)


@app.post("/commandcenter/hotels/<hotel_id>/discount/cancel")
def cancel_command_center_hotel_discount(hotel_id):
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_pricing"))
    if not any(hotel["id"] == hotel_id for hotel in command_center_hotels()):
        abort(404)
    if SUPABASE_ENABLED:
        result = get_supabase_admin().table("hotels").update({
            "discount_cancelled_at": now_iso(),
        }).eq("id", hotel_id).execute()
        if not result.data:
            abort(404)
    else:
        result = get_db().execute(
            "UPDATE hotels SET discount_cancelled_at = ? WHERE id = ?",
            (now_iso(), hotel_id),
        )
        if result.rowcount != 1:
            abort(404)
        get_db().commit()
    flash("Hotel discount cancelled.", "success")
    return redirect(url_for("command_center_pricing"))


@app.get("/commandcenter/apartments")
def command_center_apartments():
    try:
        listings = shortlet_listings()
    except Exception:
        app.logger.exception("Could not load shortlet listings for admin.")
        flash("Could not load apartment listings. Please try again.", "error")
        listings = []
    return render_template(
        "apartment_admin.html",
        listings=listings,
        supabase_enabled=SUPABASE_ENABLED,
        controller_csrf_token=session.setdefault(
            "controller_csrf_token", secrets.token_urlsafe(32)
        ),
    )


@app.post("/commandcenter/apartments")
def save_command_center_apartment():
    wants_json = request.accept_mimetypes.best == "application/json"
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        if wants_json:
            return jsonify({
                "error": "This form expired. Refresh the page and try again."
            }), 400
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_apartments"))
    try:
        listing_id = save_shortlet_listing(
            request.form,
            request.files.get("video"),
        )
    except ValueError as error:
        if wants_json:
            return jsonify({"error": str(error)}), 400
        flash(str(error), "error")
    except Exception:
        app.logger.exception("Could not save shortlet listing.")
        if wants_json:
            return jsonify({
                "error": "Could not save the apartment listing. Please try again."
            }), 500
        flash("Could not save the apartment listing. Please try again.", "error")
    else:
        if wants_json:
            return jsonify({
                "listing_id": listing_id,
                "video_upload_url": url_for(
                    "create_shortlet_video_upload",
                    listing_id=listing_id,
                ),
            }), 201
        flash("Apartment listing saved.", "success")
    return redirect(url_for("command_center_apartments"))


@app.post("/commandcenter/apartments/<listing_id>/video-upload")
def create_shortlet_video_upload(listing_id):
    csrf_token = session.get("controller_csrf_token", "")
    payload = request.get_json(silent=True)
    if not csrf_token or not isinstance(payload, dict) or not hmac.compare_digest(
        csrf_token, form_text(payload.get("csrf_token"))
    ):
        return jsonify({"error": "Refresh the page and try uploading again."}), 400
    if not SUPABASE_ENABLED:
        return jsonify({
            "error": "Direct video uploads require Supabase storage."
        }), 503
    if not re.fullmatch(r"[0-9a-f-]{36}", listing_id):
        return jsonify({"error": "Apartment listing not found."}), 404
    filename = secure_filename(form_text(payload.get("filename")))
    extension = Path(filename).suffix.lower()
    video_types = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
    }
    content_type = video_types.get(extension)
    try:
        size = int(payload.get("size", 0))
    except (TypeError, ValueError):
        size = 0
    if not filename or not content_type or payload.get("content_type") != content_type:
        return jsonify({"error": "Choose a valid MP4 or MOV apartment video."}), 400
    if size <= 0 or size > MAX_ROOM_VIDEO_BYTES:
        return jsonify({
            "error": "The apartment video must be between 1 byte and 100 MB."
        }), 400
    admin = get_supabase_admin()
    listing = (
        admin.table("shortlet_listings")
        .select("id")
        .eq("id", listing_id)
        .limit(1)
        .execute()
        .data
    )
    if not listing:
        return jsonify({"error": "Apartment listing not found."}), 404
    path = f"{listing_id}/{uuid4().hex}{extension}"
    try:
        signed_upload = admin.storage.from_(
            SHORTLET_VIDEO_BUCKET
        ).create_signed_upload_url(path)
    except Exception:
        app.logger.exception(
            "Could not create a signed video upload for shortlet %s",
            listing_id,
        )
        return jsonify({
            "error": "Could not prepare the video upload. Please retry."
        }), 502
    storage_host = urlparse(SUPABASE_URL).hostname or ""
    if storage_host.endswith(".supabase.co"):
        project_ref = storage_host.removesuffix(".supabase.co")
        resumable_endpoint = (
            f"https://{project_ref}.storage.supabase.co"
            "/storage/v1/upload/resumable/sign"
        )
    else:
        resumable_endpoint = (
            f"{SUPABASE_URL.rstrip('/')}/storage/v1/upload/resumable/sign"
        )
    return jsonify({
        "path": path,
        "resumable_endpoint": resumable_endpoint,
        "token": signed_upload["token"],
    })


@app.get("/commandcenter/payment-reports.csv")
def command_center_payment_reports():
    reporting_month = request.args.get("month", "")
    selected_hotel_id = request.args.get("hotel_id", "").strip()
    try:
        reporting_month_bounds(reporting_month)
    except ValueError as error:
        return str(error), 400
    hotel_ids = {hotel["id"] for hotel in command_center_hotels()}
    if selected_hotel_id and selected_hotel_id not in hotel_ids:
        abort(404)

    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow((
        "Reported at", "Hotel", "Booking reference", "Guest",
        "Sender account name", "Sender account number", "Amount reported paid",
        "Record status", "WhatsApp message",
    ))
    for event in recent_whatsapp_handoffs(
        hotel_id=selected_hotel_id or None,
        month=reporting_month,
    ):
        writer.writerow((
            event["created_at"],
            spreadsheet_safe_text(event["hotel_name"]),
            spreadsheet_safe_text(event["reservation_id"]),
            spreadsheet_safe_text(event["guest_name"]),
            spreadsheet_safe_text(event["payer_account_name"]),
            spreadsheet_safe_text(event["payer_account_number"]),
            event["amount"],
            event["status"],
            spreadsheet_safe_text(event["message_text"]),
        ))
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={
            "Content-Disposition": (
                f'attachment; filename="payment-reports-{reporting_month}.csv"'
            ),
        },
    )


@app.post("/commandcenter/hotel-ids")
def issue_hotel_id():
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_registrations"))

    try:
        if SUPABASE_ENABLED:
            result = get_supabase_admin().rpc(
                "issue_hotel_registration_id", {}
            ).execute()
            hotel_number = result.data
        else:
            db = get_db()
            db.execute("BEGIN IMMEDIATE")
            hotel_number = db.execute(
                """SELECT MAX(hotel_number) + 1 FROM (
                SELECT hotel_number FROM hotels
                UNION ALL
                SELECT hotel_number FROM hotel_registration_codes)"""
            ).fetchone()[0]
            db.execute(
                """INSERT INTO hotel_registration_codes
                (hotel_number, issued_at) VALUES (?, ?)""",
                (hotel_number, now_iso()),
            )
            db.commit()
    except Exception:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        app.logger.exception("Failed to issue a hotel registration ID")
        flash("Could not issue a hotel ID. Please try again.", "error")
        return redirect(url_for("command_center_registrations"))

    hotel_code = f"HOTEL-{int(hotel_number):04d}"
    flash(f"Hotel ID {hotel_code} is ready to give to the Manager.", "success")
    return redirect(url_for("command_center_registrations"))


@app.get("/room-photos/<path:photo_path>")
def online_room_photo(photo_path):
    valid_path = re.fullmatch(
        r"(?:[0-9a-f-]{36}/)?[a-f0-9]{32}\.(?:jpg|jpeg|png|webp)",
        photo_path,
    )
    if SUPABASE_ENABLED or not valid_path:
        return "", 404
    return send_from_directory(ROOM_PHOTO_DIRECTORY, photo_path)


@app.get("/room-videos/<path:video_path>")
def online_room_video(video_path):
    valid_path = re.fullmatch(
        r"(?:[0-9a-f-]{36}/)?[a-f0-9]{32}\.(?:mp4|mov)",
        video_path,
    )
    if SUPABASE_ENABLED or not valid_path:
        return "", 404
    content_type = (
        "video/quicktime" if video_path.endswith(".mov") else "video/mp4"
    )
    return send_from_directory(
        ROOM_PHOTO_DIRECTORY,
        video_path,
        mimetype=content_type,
        conditional=True,
    )


@app.get("/shortlet-videos/<path:video_path>")
def shortlet_video(video_path):
    valid_path = re.fullmatch(
        r"[0-9a-f-]{36}/[a-f0-9]{32}\.(?:mp4|mov)",
        video_path,
    )
    if SUPABASE_ENABLED or not valid_path:
        return "", 404
    content_type = (
        "video/quicktime" if video_path.endswith(".mov") else "video/mp4"
    )
    video_directory = ROOM_PHOTO_DIRECTORY.parent / "shortlet_videos"
    return send_from_directory(
        video_directory,
        video_path,
        mimetype=content_type,
        conditional=True,
    )


@app.post("/hotel/profile/photos")
def manage_hotel_photos():
    try:
        save_hotel_photos(request.files.getlist("photos"))
        flash("Hotel photos uploaded.", "success")
    except ValueError as error:
        flash(str(error), "error")
    except Exception:
        app.logger.exception(
            "Could not upload hotel photos for hotel %s", current_hotel_id()
        )
        flash("Could not upload hotel photos. Please try again.", "error")
    return redirect(url_for(
        "reference_workspace", role="manager", page="online-settings"
    ))


@app.post("/hotel/profile/advert-video-upload")
def create_hotel_advert_video_upload():
    return _create_hotel_advert_video_upload_response(
        current_hotel_id(), request.get_json(silent=True)
    )


def _create_hotel_advert_video_upload_response(hotel_id, payload):
    if not SUPABASE_ENABLED:
        return jsonify({"error": "Direct video uploads require Supabase storage."}), 503
    if not isinstance(payload, dict):
        return jsonify({"error": "Send the video details as JSON."}), 400
    filename = secure_filename(form_text(payload.get("filename")))
    extension = Path(filename).suffix.lower()
    video_types = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
    }
    content_type = video_types.get(extension)
    try:
        size = int(payload.get("size", 0))
    except (TypeError, ValueError):
        size = 0
    if not filename or not content_type or payload.get("content_type") != content_type:
        return jsonify({"error": "Choose a valid MP4 or MOV hotel advert video."}), 400
    if size <= 0 or size > MAX_ROOM_VIDEO_BYTES:
        return jsonify({"error": "The hotel advert video must be between 1 byte and 100 MB."}), 400

    if not hotel_details(hotel_id):
        return jsonify({"error": "Hotel profile not found."}), 404
    path = f"{hotel_id}/{uuid4().hex}{extension}"
    try:
        signed_upload = get_supabase_admin().storage.from_(
            ROOM_PHOTO_BUCKET
        ).create_signed_upload_url(path)
    except Exception:
        app.logger.exception(
            "Could not create a signed hotel advert video upload for hotel %s",
            hotel_id,
        )
        return jsonify({
            "error": "Could not prepare the video upload. Please retry."
        }), 502
    storage_host = urlparse(SUPABASE_URL).hostname or ""
    if storage_host.endswith(".supabase.co"):
        project_ref = storage_host.removesuffix(".supabase.co")
        resumable_endpoint = (
            f"https://{project_ref}.storage.supabase.co"
            "/storage/v1/upload/resumable/sign"
        )
    else:
        resumable_endpoint = (
            f"{SUPABASE_URL.rstrip('/')}/storage/v1/upload/resumable/sign"
        )
    return jsonify({
        "path": path,
        "resumable_endpoint": resumable_endpoint,
        "token": signed_upload["token"],
    })


@app.post("/commandcenter/hotels/<hotel_id>/advert-video-upload")
def create_command_center_hotel_advert_video_upload(hotel_id):
    payload = request.get_json(silent=True)
    csrf_token = session.get("controller_csrf_token", "")
    if not isinstance(payload, dict):
        return jsonify({"error": "Send the video details as JSON."}), 400
    if not csrf_token or not hmac.compare_digest(
        csrf_token, form_text(payload.get("csrf_token"))
    ):
        return jsonify({"error": "This form expired. Refresh the page and try again."}), 400
    return _create_hotel_advert_video_upload_response(hotel_id, payload)


@app.post("/hotel/profile/advert-video")
def manage_hotel_advert_video():
    try:
        save_hotel_advert_video(
            request.files.get("video"),
            request.form.get("video_path", ""),
            request.form.get("video_duration", ""),
        )
        flash("Hotel advert video saved.", "success")
    except ValueError as error:
        flash(str(error), "error")
    except Exception:
        app.logger.exception(
            "Could not save hotel advert video for hotel %s",
            current_hotel_id(),
        )
        flash("Could not save the hotel advert video. Please try again.", "error")
    return redirect(url_for(
        "reference_workspace", role="manager", page="online-settings"
    ))


@app.post("/commandcenter/hotels/<hotel_id>/advert-video")
def save_command_center_hotel_advert_video(hotel_id):
    csrf_token = session.get("controller_csrf_token", "")
    if not csrf_token or not hmac.compare_digest(
        csrf_token, request.form.get("csrf_token", "")
    ):
        flash("This form expired. Refresh the page and try again.", "error")
        return redirect(url_for("command_center_registrations"))
    if not hotel_details(hotel_id):
        abort(404)
    try:
        save_hotel_advert_video(
            request.files.get("video"),
            request.form.get("video_path", ""),
            request.form.get("video_duration", ""),
            hotel_id=hotel_id,
        )
        flash("Hotel advert video saved.", "success")
    except ValueError as error:
        flash(str(error), "error")
    except Exception:
        app.logger.exception(
            "Could not save the hotel advert video for hotel %s", hotel_id
        )
        flash("Could not save the hotel advert video. Please try again.", "error")
    return redirect(url_for("command_center_registrations"))


@app.post("/rooms/<room_number>/online/video-upload")
def create_room_video_upload(room_number):
    if not SUPABASE_ENABLED:
        return jsonify({"error": "Direct video uploads require Supabase storage."}), 503
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Send the video details as JSON."}), 400
    filename = secure_filename(form_text(payload.get("filename")))
    extension = Path(filename).suffix.lower()
    video_types = {
        ".mp4": "video/mp4",
        ".mov": "video/quicktime",
    }
    content_type = video_types.get(extension)
    try:
        size = int(payload.get("size", 0))
    except (TypeError, ValueError):
        size = 0
    if not filename or not content_type or payload.get("content_type") != content_type:
        return jsonify({"error": "Choose a valid MP4 or MOV room video."}), 400
    if size <= 0 or size > MAX_ROOM_VIDEO_BYTES:
        return jsonify({"error": "The room video must be between 1 byte and 100 MB."}), 400
    admin = get_supabase_admin()
    room = admin.table("rooms").select("number").eq(
        "hotel_id", current_hotel_id()
    ).eq("number", room_number).limit(1).execute().data
    if not room:
        return jsonify({"error": "Room not found."}), 404
    path = f"{current_hotel_id()}/{uuid4().hex}{extension}"
    try:
        signed_upload = admin.storage.from_(ROOM_PHOTO_BUCKET).create_signed_upload_url(
            path
        )
    except Exception:
        app.logger.exception(
            "Could not create a signed video upload for hotel %s room %s",
            current_hotel_id(), room_number,
        )
        return jsonify({"error": "Could not prepare the video upload. Please retry."}), 502
    storage_host = urlparse(SUPABASE_URL).hostname or ""
    if storage_host.endswith(".supabase.co"):
        project_ref = storage_host.removesuffix(".supabase.co")
        resumable_endpoint = (
            f"https://{project_ref}.storage.supabase.co"
            "/storage/v1/upload/resumable/sign"
        )
    else:
        resumable_endpoint = (
            f"{SUPABASE_URL.rstrip('/')}/storage/v1/upload/resumable/sign"
        )
    return jsonify({
        "path": path,
        "resumable_endpoint": resumable_endpoint,
        "token": signed_upload["token"],
    })


@app.route("/rooms/<room_number>/online", methods=["GET", "POST"])
def manage_online_room(room_number):
    if request.method == "GET":
        flash(
            "The previous room media upload may have been interrupted. "
            "Check the room gallery and retry if needed.",
            "error",
        )
        return redirect(url_for(
            "reference_workspace", role="manager", page="online-settings"
        ))
    try:
        uploaded_files = request.files.getlist("photos")
        if not any(uploaded_file.filename for uploaded_file in uploaded_files):
            uploaded_files = [request.files.get("photo")]
        uploaded_videos = request.files.getlist("video")
        if sum(bool(item and item.filename) for item in uploaded_videos) > 1:
            raise ValueError("Upload only one room video.")
        save_room_photos(
            room_number,
            uploaded_files,
            uploaded_videos[0] if uploaded_videos else None,
            request.form.get("video_path", ""),
            request.form.get("video_duration", ""),
        )
        flash(f"Room media for {room_number} uploaded.", "success")
    except ValueError as error:
        flash(str(error), "error")
    except Exception:
        app.logger.exception(
            "Could not save room media for hotel %s room %s",
            current_hotel_id(), room_number,
        )
        flash("Could not save room media. Please retry.", "error")
    return redirect(url_for(
        "reference_workspace", role="manager", page="online-settings"
    ))


@app.post("/online-bookings/<reservation_id>/confirm")
def confirm_online_booking_route(reservation_id):
    try:
        if SUPABASE_ENABLED:
            reservations = get_request_supabase().table("reservations").select(
                "hotel_id, check_in, payment_status"
            ).eq("hotel_id", current_hotel_id()).eq(
                "id", reservation_id
            ).eq("status", "pending_payment").limit(1).execute().data
            reservation = reservations[0] if reservations else None
        else:
            reservation = get_db().execute(
                """SELECT hotel_id, check_in, payment_status FROM reservations
                WHERE hotel_id = ? AND id = ? AND status = 'pending_payment'""",
                (current_hotel_id(), reservation_id),
            ).fetchone()
        if not reservation:
            raise ValueError(
                "This online request is no longer awaiting confirmation."
            )
        if reservation["payment_status"] != "paid":
            raise ValueError(
                "Paystack has not verified this booking payment yet."
            )
        confirm_online_booking(reservation_id, session.get("username", "Reception"))
        try:
            send_booking_receipt_notifications(
                reservation_id,
                str(reservation["hotel_id"]),
            )
        except Exception:
            app.logger.exception(
                "Booking %s was approved, but its receipt notification failed.",
                reservation_id,
            )
        flash(f"Online booking {reservation_id} confirmed and payment recorded.", "success")
        return redirect(url_for(
            "reference_workspace",
            role="reception",
            page="calendar",
            reference_date=reservation["check_in"],
        ))
    except ValueError as error:
        flash(str(error), "error")
    return redirect(url_for("reference_workspace", role="reception", page="online"))


@app.post("/online-bookings/<reservation_id>/cancel")
def cancel_online_booking_route(reservation_id):
    if SUPABASE_ENABLED:
        result = get_request_supabase().table("reservations").update({
            "status": "cancelled",
            "hold_expires_at": None,
        }).eq("id", reservation_id).eq(
            "hotel_id", current_hotel_id()
        ).eq("status", "pending_payment"
        ).select("id").execute().data
        if not result:
            flash("This request has expired or is no longer awaiting payment.", "error")
            return redirect(url_for(
                "reference_workspace", role="reception", page="online"
            ))
        get_supabase_admin().table("hotel_booking_payments").update({
            "status": "refund_required",
            "payout_status": "refund_required",
        }).eq("reservation_id", str(reservation_id)).eq(
            "hotel_id", current_hotel_id()
        ).eq("status", "success").execute()
    else:
        result = get_db().execute(
            """UPDATE reservations SET status = 'cancelled', hold_expires_at = NULL
            WHERE hotel_id = ? AND id = ? AND status = 'pending_payment'""",
            (current_hotel_id(), reservation_id),
        )
        if not result.rowcount:
            flash("This request has expired or is no longer awaiting payment.", "error")
            return redirect(url_for(
                "reference_workspace", role="reception", page="online"
            ))
        get_db().execute(
            """UPDATE hotel_booking_payments SET status = 'refund_required',
            payout_status = 'refund_required'
            WHERE reservation_id = ? AND hotel_id = ? AND status = 'success'""",
            (str(reservation_id), current_hotel_id()),
        )
        get_db().commit()
    flash(f"Online booking request {reservation_id} was released.", "success")
    return redirect(url_for("reference_workspace", role="reception", page="online"))


@app.route("/")
def home():
    if not (FLUTTER_WEB_BUILD_DIRECTORY / "index.html").is_file():
        return "The NaijaRooms app has not been built.", 503
    return send_from_directory(FLUTTER_WEB_BUILD_DIRECTORY, "index.html")


@app.get("/book.admin")
def admin_landing():
    return render_template("admin_landing.html")


@app.get("/health")
def health():
    return {"status": "ok"}, 200


@app.get("/logout")
def logout():
    if SUPABASE_ENABLED and session.get("supabase_access_token"):
        try:
            get_request_supabase().auth.sign_out()
        except Exception:
            pass
    session.clear()
    return redirect(url_for("admin_landing"))


@app.route("/login/<role>", methods=["GET", "POST"])
def login(role):
    if role not in {"controller", "director", "manager", "reception"}:
        return redirect(url_for("admin_landing"))
    if role == "controller":
        account_exists = bool(
            HAIDWARE_CONTROLLER_USERNAME and HAIDWARE_CONTROLLER_PASSWORD
        )
        if request.method == "POST":
            submitted_username = request.form.get("username", "").strip()
            submitted_password = request.form.get("password", "")
            username_matches = account_exists and hmac.compare_digest(
                submitted_username.casefold().encode("utf-8"),
                HAIDWARE_CONTROLLER_USERNAME.casefold().encode("utf-8"),
            )
            password_matches = account_exists and hmac.compare_digest(
                submitted_password.encode("utf-8"),
                HAIDWARE_CONTROLLER_PASSWORD.encode("utf-8"),
            )
            if username_matches and password_matches:
                session.clear()
                session["user_role"] = "controller"
                session["username"] = HAIDWARE_CONTROLLER_USERNAME
                if request.args.get("workspace") == "apartment":
                    return redirect(url_for("command_center_apartments"))
                return redirect(url_for("command_center"))
            return render_template(
                "login.html",
                role=role,
                workspace=request.args.get("workspace", ""),
                account_exists=account_exists,
                error="Invalid login details.",
            )
        return render_template(
            "login.html",
            role=role,
            workspace=request.args.get("workspace", ""),
            account_exists=account_exists,
        )
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        submitted_password = request.form.get("password", "")
        if SUPABASE_ENABLED:
            try:
                client = get_supabase_auth()
                auth_response = client.auth.sign_in_with_password(
                    {"email": auth_email(username), "password": submitted_password}
                )
                user = auth_response.user
                profiles = client.table("profiles").select(
                    "username, role, hotel_id"
                ).eq("id", user.id).limit(1).execute().data
                profile = profiles[0] if profiles else None
                if not profile or profile["role"] != role:
                    client.auth.sign_out()
                    raise ValueError("Role does not match this login.")
                session.clear()
                session["user_role"] = profile["role"]
                session["username"] = profile["username"]
                session["hotel_id"] = profile["hotel_id"]
                session["supabase_user_id"] = user.id
                session["supabase_access_token"] = auth_response.session.access_token
                session["supabase_refresh_token"] = auth_response.session.refresh_token
                return redirect(url_for("reference_workspace", role=role, page="dashboard"))
            except Exception:
                return render_template("login.html", role=role, account_exists=True, error="Invalid login details.")
        user = get_db().execute(
            "SELECT * FROM users WHERE role = ? AND username = ?",
            (role, username),
        ).fetchone()
        if user and password_is_valid(user["password"], submitted_password):
            if not user["password"].startswith("scrypt:"):
                get_db().execute(
                    "UPDATE users SET password = ? WHERE id = ?",
                    (generate_password_hash(submitted_password), user["id"]),
                )
                get_db().commit()
            session["user_role"] = role
            session["username"] = user["username"]
            session["hotel_id"] = user["hotel_id"]
            return redirect(url_for("reference_workspace", role=role, page="dashboard"))
        return render_template("login.html", role=role, account_exists=True, error="Invalid login details.")
    if SUPABASE_ENABLED:
        account_exists = bool(
            get_supabase_admin().table("profiles").select("id").eq(
                "role", role
            ).limit(1).execute().data
        )
    else:
        account_exists = get_db().execute(
            "SELECT 1 FROM users WHERE role = ?", (role,),
        ).fetchone() is not None
    return render_template("login.html", role=role, account_exists=account_exists)


def hotel_slug_from_name(name, hotel_id):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:70].strip("-")
    suffix = (
        "" if hotel_id == DEFAULT_HOTEL_ID
        else f"-{hotel_id.replace('-', '')[:8]}"
    )
    return f"{base or 'hotel'}{suffix}"


@app.route("/signup/manager", methods=["GET", "POST"])
def manager_signup():
    editing = session.get("user_role") == "manager" and bool(session.get("hotel_id"))
    hotel_id = current_hotel_id() if editing else None
    registration_id = ""
    if SUPABASE_ENABLED:
        supabase_admin = get_supabase_admin()
        existing_profiles = (
            supabase_admin.table("profiles").select("id, role, username").eq(
                "hotel_id", hotel_id
            ).execute().data if editing else []
        )
    else:
        supabase_admin = None
        existing_profiles = []
        if editing:
            existing_profiles = [
                dict(row) for row in get_db().execute(
                    "SELECT id, role, username FROM users WHERE hotel_id = ?",
                    (hotel_id,),
                ).fetchall()
            ]
    account_map = {profile["role"]: profile["username"] for profile in existing_profiles}
    current_hotel = hotel_details(hotel_id) if editing else None
    hotel_name = current_hotel["name"] if current_hotel else ""
    hotel_location = {
        "address": current_hotel.get("address", "") if current_hotel else "",
        "city": current_hotel.get("city", "") if current_hotel else "",
        "state": current_hotel.get("state", "") if current_hotel else "",
    }

    def render_signup_page(error=None):
        return render_template(
            "manager_signup.html",
            error=error,
            account_map=account_map,
            editing=editing,
            hotel_name=hotel_name,
            hotel_id=hotel_id,
            registration_id=registration_id,
            hotel_location=hotel_location,
            nigerian_states=NIGERIAN_STATES,
        )

    if request.method == "POST":
        registration_id = request.form.get(
            "hotel_registration_id", ""
        ).strip()
        hotel_number = (
            None if editing
            else parse_hotel_registration_id(registration_id)
        )
        hotel_name = request.form.get("hotel_name", "").strip()
        hotel_location = {
            "address": request.form.get("hotel_address", "").strip(),
            "city": request.form.get("hotel_city", "").strip(),
            "state": request.form.get("hotel_state", "").strip(),
        }
        fields = {
            "director": (request.form.get("director_username", "").strip(), request.form.get("director_password", "")),
            "reception": (request.form.get("reception_username", "").strip(), request.form.get("reception_password", "")),
        }
        if not editing:
            fields["manager"] = (request.form.get("manager_username", "").strip(), request.form.get("manager_password", ""))
        if not 2 <= len(hotel_name) <= 120:
            return render_signup_page("Enter a hotel name between 2 and 120 characters.")
        if not 3 <= len(hotel_location["address"]) <= 300:
            return render_signup_page(
                "Enter a hotel street address between 3 and 300 characters."
            )
        if not 2 <= len(hotel_location["city"]) <= 100:
            return render_signup_page("Enter a city between 2 and 100 characters.")
        if hotel_location["state"] not in NIGERIAN_STATES:
            return render_signup_page("Choose a valid Nigerian state or the FCT.")
        if not editing and hotel_number is None:
            return render_signup_page(
                "Enter a valid hotel ID issued by Haidware Controller."
            )
        if any(not username or not password for username, password in fields.values()):
            return render_signup_page("Complete every required hotel team account.")
        if SUPABASE_ENABLED:
            try:
                if editing:
                    saved_hotel_id = hotel_id
                elif existing_profiles:
                    raise ValueError("This hotel already has a Manager account.")
                else:
                    available_id = supabase_admin.table(
                        "hotel_registration_codes"
                    ).select("hotel_number").eq(
                        "hotel_number", hotel_number
                    ).is_("redeemed_at", "null").limit(1).execute().data
                    if not available_id:
                        return render_signup_page(
                            "That hotel ID is invalid or has already been used. "
                            "Ask Haidware Controller for an available ID."
                        )
                    default_profiles = supabase_admin.table(
                        "profiles"
                    ).select("id").eq(
                        "hotel_id", DEFAULT_HOTEL_ID
                    ).limit(1).execute().data
                    saved_hotel_id = (
                        DEFAULT_HOTEL_ID if not default_profiles
                        else str(uuid4())
                    )
                    supabase_admin.rpc(
                        "register_hotel_with_code",
                        {
                            "p_hotel_number": hotel_number,
                            "p_hotel_id": saved_hotel_id,
                            "p_name": hotel_name,
                            "p_slug": hotel_slug_from_name(
                                hotel_name, saved_hotel_id
                            ),
                            "p_address": hotel_location["address"],
                            "p_city": hotel_location["city"],
                            "p_state": hotel_location["state"],
                        },
                    ).execute()
                    supabase_admin.table("online_booking_settings").upsert({
                        "hotel_id": saved_hotel_id,
                        "bank_name": "",
                        "account_name": "",
                        "account_number": "",
                        "reception_whatsapp": "",
                        "reception_email": "",
                        "updated_at": now_iso(),
                    }).execute()
                supabase_admin.table("hotels").update({
                    "name": hotel_name,
                    "slug": hotel_slug_from_name(hotel_name, saved_hotel_id),
                    **hotel_location,
                }).eq("id", saved_hotel_id).execute()
                existing_by_role = {profile["role"]: profile for profile in existing_profiles}
                for account_role, (username, password) in fields.items():
                    email = auth_email(username)
                    existing_profile = existing_by_role.get(account_role)
                    if existing_profile:
                        user_id = existing_profile["id"]
                        supabase_admin.auth.admin.update_user_by_id(
                            user_id,
                            {
                                "email": email,
                                "password": password,
                                "email_confirm": True,
                                "app_metadata": {
                                    "role": account_role,
                                    "hotel_id": saved_hotel_id,
                                },
                                "user_metadata": {
                                    "username": username,
                                    "hotel_id": saved_hotel_id,
                                },
                            },
                        )
                        supabase_admin.table("profiles").update({
                            "username": username,
                            "hotel_id": saved_hotel_id,
                        }).eq("id", user_id).execute()
                    else:
                        created_user = supabase_admin.auth.admin.create_user(
                            {
                                "email": email,
                                "password": password,
                                "email_confirm": True,
                                "app_metadata": {
                                    "role": account_role,
                                    "hotel_id": saved_hotel_id,
                                },
                                "user_metadata": {
                                    "username": username,
                                    "hotel_id": saved_hotel_id,
                                },
                            }
                        ).user
                        supabase_admin.table("profiles").insert(
                            {
                                "id": created_user.id,
                                "role": account_role,
                                "username": username,
                                "hotel_id": saved_hotel_id,
                                "created_by": session.get("supabase_user_id"),
                            }
                        ).execute()
                return redirect(url_for("login", role="manager"))
            except Exception:
                app.logger.exception("Failed to save hotel team accounts")
                return render_signup_page(
                    "Could not save the hotel accounts. Check usernames and try again."
                )
        db = get_db()
        try:
            db.execute("BEGIN IMMEDIATE")
            if editing:
                saved_hotel_id = hotel_id
                db.execute(
                    """UPDATE hotels SET name = ?, slug = ?, address = ?, city = ?,
                    state = ? WHERE id = ?""",
                    (
                        hotel_name, hotel_slug_from_name(hotel_name, hotel_id),
                        hotel_location["address"], hotel_location["city"],
                        hotel_location["state"], hotel_id,
                    ),
                )
                for account_role, (username, password) in fields.items():
                    db.execute(
                        """UPDATE users SET username = ?, password = ?
                        WHERE hotel_id = ? AND role = ?""",
                        (
                            username, generate_password_hash(password),
                            hotel_id, account_role,
                        ),
                    )
            else:
                available_id = db.execute(
                    """SELECT 1 FROM hotel_registration_codes
                    WHERE hotel_number = ? AND redeemed_at IS NULL""",
                    (hotel_number,),
                ).fetchone()
                if not available_id:
                    raise ValueError(
                        "That hotel ID is invalid or has already been used. "
                        "Ask Haidware Controller for an available ID."
                    )
                saved_hotel_id = str(uuid4())
                reuse_default_hotel = not db.execute(
                    "SELECT 1 FROM users WHERE hotel_id = ? LIMIT 1",
                    (DEFAULT_HOTEL_ID,),
                ).fetchone()
                if reuse_default_hotel:
                    saved_hotel_id = DEFAULT_HOTEL_ID
                    db.execute(
                        """UPDATE hotels SET hotel_number = ?, name = ?,
                        slug = ?, address = ?, city = ?, state = ?, is_active = 1
                        WHERE id = ?""",
                        (
                            hotel_number, hotel_name,
                            hotel_slug_from_name(hotel_name, saved_hotel_id),
                            hotel_location["address"], hotel_location["city"],
                            hotel_location["state"], saved_hotel_id,
                        ),
                    )
                else:
                    db.execute(
                        """INSERT INTO hotels
                        (id, hotel_number, name, slug, address, city, state,
                         is_active, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)""",
                        (
                            saved_hotel_id, hotel_number, hotel_name,
                            hotel_slug_from_name(hotel_name, saved_hotel_id),
                            hotel_location["address"], hotel_location["city"],
                            hotel_location["state"], now_iso(),
                        ),
                    )
                db.execute(
                    """UPDATE hotel_registration_codes
                    SET redeemed_at = ?, hotel_id = ?
                    WHERE hotel_number = ? AND redeemed_at IS NULL""",
                    (now_iso(), saved_hotel_id, hotel_number),
                )
                if db.execute("SELECT changes()").fetchone()[0] != 1:
                    raise ValueError(
                        "That hotel ID is invalid or has already been used. "
                        "Ask Haidware Controller for an available ID."
                    )
                db.execute(
                    """INSERT OR IGNORE INTO online_booking_settings
                    (hotel_id, updated_at) VALUES (?, ?)""",
                    (saved_hotel_id, now_iso()),
                )
                db.executemany(
                    """INSERT INTO users
                    (hotel_id, role, username, password, created_at)
                    VALUES (?, ?, ?, ?, ?)""",
                    [
                        (
                            saved_hotel_id, account_role, username,
                            generate_password_hash(password), now_iso(),
                        )
                        for account_role, (username, password) in fields.items()
                    ],
                )
            db.commit()
        except ValueError as error:
            db.rollback()
            return render_signup_page(str(error))
        except sqlite3.IntegrityError:
            db.rollback()
            return render_signup_page("An account or username already exists.")
        return redirect(url_for("login", role="manager"))
    return render_signup_page()


@app.route("/billing")
def billing():
    if session.get("user_role") == "manager" and session.get("hotel_id"):
        return redirect(url_for(
            "reference_workspace", role="manager", page="dashboard"
        ))
    return redirect(url_for("login", role="manager"))


def billing_manager_required():
    if session.get("user_role") != "manager" or not session.get("hotel_id"):
        return redirect(url_for("login", role="manager"))
    return None


def valid_billing_csrf():
    return bool(
        session.get("billing_csrf_token")
        and hmac.compare_digest(
            session["billing_csrf_token"],
            request.form.get("csrf_token", ""),
        )
    )


def save_billing_email():
    denied = billing_manager_required()
    if denied:
        return denied
    if not valid_billing_csrf():
        return "Invalid billing form. Reload the page and try again.", 400
    email = request.form.get("billing_email", "").strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        flash("Enter a valid billing email address.", "error")
        return redirect(url_for("billing"))
    hotel_id = session["hotel_id"]
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if SUPABASE_ENABLED:
        get_supabase_admin().table("hotel_subscriptions").update({
            "billing_email": email,
            "updated_at": now,
        }).eq("hotel_id", hotel_id).execute()
    else:
        db = get_db()
        db.execute(
            """UPDATE hotel_subscriptions SET billing_email = ?, updated_at = ?
            WHERE hotel_id = ?""",
            (email, now, hotel_id),
        )
        db.commit()
    flash("Billing email saved.", "success")
    return redirect(url_for("billing"))


def start_subscription_payment():
    denied = billing_manager_required()
    if denied:
        return denied
    if not valid_billing_csrf():
        return "Invalid billing form. Reload the page and try again.", 400
    plan = request.form.get("plan", "").strip().lower()
    try:
        checkout_url = initialize_subscription_payment(
            session["hotel_id"], plan
        )
    except (RuntimeError, ValueError) as error:
        app.logger.warning("Could not initialize subscription checkout: %s", error)
        flash(str(error), "error")
        return redirect(url_for("billing"))
    return redirect(checkout_url, code=303)


def verify_paystack_subscription(reference):
    if not reference or len(reference) > 120:
        raise ValueError("The payment reference is invalid.")
    data = paystack_request(
        "/transaction/verify/" + quote(reference, safe="")
    )
    if (
        data.get("status") != "success"
        or data.get("reference") != reference
        or not isinstance(data.get("amount"), int)
        or data.get("currency") != "NGN"
        or data.get("id") is None
    ):
        raise ValueError("Paystack has not confirmed this subscription payment.")
    activate_subscription_payment(
        reference, data["id"], data["amount"], data["currency"]
    )


@app.get("/paystack/callback")
def paystack_callback():
    reference = request.args.get("reference") or request.args.get("trxref")
    try:
        verify_paystack_subscription(reference)
    except ValueError as error:
        app.logger.warning("Subscription callback verification failed: %s", error)
        flash(str(error), "error")
    except Exception:
        app.logger.exception("Subscription callback verification failed")
        flash("Payment could not be verified yet. Please check Plan & Billing.", "error")
    else:
        flash("Payment confirmed. Your subscription is now active.", "success")
    if session.get("hotel_id"):
        return redirect(url_for("billing"))
    return redirect(url_for("login", role="manager"))


@app.get("/paystack/hotel-booking/callback")
def paystack_hotel_booking_callback():
    reference = request.args.get("reference") or request.args.get("trxref")
    payment = hotel_booking_payment(reference) if reference else None
    if not payment:
        return redirect(url_for("home"))
    try:
        verify_hotel_booking_payment(reference)
    except ValueError as error:
        app.logger.warning(
            "Hotel booking payment callback verification failed: %s", error
        )
    except Exception:
        app.logger.exception(
            "Hotel booking payment callback verification failed."
        )
    return redirect(url_for(
        "online_booking_payment_return",
        token=booking_push_token(
            payment["reservation_id"], payment["hotel_id"]
        ),
    ))


@app.post("/paystack/webhook")
def paystack_webhook():
    try:
        secret = paystack_secret_key()
    except ValueError:
        app.logger.error("Paystack webhook received before payments were configured")
        return "Webhook is not configured.", 503
    raw_body = request.get_data(cache=False)
    signature = request.headers.get("x-paystack-signature", "")
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
    if not signature or not hmac.compare_digest(signature, expected):
        return "Invalid signature.", 401
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return "Invalid payload.", 400
    if not isinstance(payload, dict):
        return "Invalid payload.", 400
    if payload.get("event") != "charge.success":
        return "Ignored.", 200
    transaction = payload.get("data") or {}
    reference = transaction.get("reference")
    try:
        if hotel_booking_payment(reference):
            verify_hotel_booking_payment(reference)
        else:
            verify_paystack_subscription(reference)
    except ValueError as error:
        app.logger.warning("Paystack webhook verification failed: %s", error)
        return "Payment not verified.", 400
    except Exception:
        app.logger.exception("Paystack webhook could not verify transaction")
        return "Verification temporarily unavailable.", 503
    return "OK.", 200


def raise_supabase_reservation_conflict(error):
    if error.code == "P0001" and error.message and (
        "already has a booking" in error.message
    ):
        raise ValueError(
            "That room already has a booking during the selected dates."
        ) from error
    raise error


def create_reference_booking(form):
    check_in = datetime.strptime(form["check_in"], "%Y-%m-%d").date()
    check_out = datetime.strptime(form["check_out"], "%Y-%m-%d").date()
    nights = (check_out - check_in).days
    if nights < 1:
        raise ValueError("Check-out must be after check-in.")
    if check_in < date.today():
        raise ValueError("Arrival date cannot be in the past.")
    if check_out <= date.today():
        raise ValueError("Departure date must be in the future.")
    room_number = form["room_number"]
    payment_method = form.get("payment_method", "Cash")
    if payment_method not in {"Cash", "POS", "Transfer"}:
        raise ValueError("Choose a valid payment method.")
    guest_name = form["guest_name"].strip()
    phone = form["phone"].strip()
    if not guest_name or not phone:
        raise ValueError("Guest name and phone number are required.")

    if SUPABASE_ENABLED:
        client = get_request_supabase()
        rooms = client.table("rooms").select("rate, status").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number).limit(1).execute().data
        room = rooms[0] if rooms else None
        if not room or str(room["status"]).lower() in {"unavailable", "cleaning"}:
            raise ValueError("That room is no longer available.")
        occupied_dates = client.table("reservations").select(
            "id, check_in, check_out, status, hold_expires_at"
        ).eq("hotel_id", current_hotel_id()).eq("room_number", room_number).in_(
            "status", ["booked", "checked_in", "pending_payment"]
        ).execute().data
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        room = db.execute(
            "SELECT rate, status FROM rooms WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), room_number),
        ).fetchone()
        if not room or str(room["status"]).lower() in {"unavailable", "cleaning"}:
            db.rollback()
            raise ValueError("That room is no longer available.")
        occupied_dates = db.execute(
            """SELECT id, check_in, check_out, status, hold_expires_at
            FROM reservations WHERE hotel_id = ? AND room_number = ?
            AND status IN ('booked', 'checked_in', 'pending_payment')""",
            (current_hotel_id(), room_number),
        ).fetchall()
    if any(
        (
            stay["status"] != "pending_payment"
            or timestamp_is_future(stay["hold_expires_at"])
        )
        and check_in.isoformat() < stay["check_out"]
        and check_out.isoformat() > stay["check_in"]
        for stay in occupied_dates
    ):
        if not SUPABASE_ENABLED:
            get_db().rollback()
        raise ValueError("That room already has a booking during the selected dates.")

    if SUPABASE_ENABLED:
        amount = int(form.get("total_amount") or nights * room["rate"])
        amount_paid = int(form.get("amount_paid") or 0)
        if amount < 0 or amount_paid < 0 or amount_paid > amount:
            raise ValueError("Check the booking amount and amount paid.")
        payment_status = "paid" if amount_paid == amount else "partial" if amount_paid else "pending"
        from postgrest.exceptions import APIError

        try:
            results = client.table("reservations").insert({
                "hotel_id": current_hotel_id(),
                "guest_name": guest_name,
                "email": form.get("email", "").strip(),
                "phone": phone,
                "room_number": room_number,
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
                "amount": amount,
                "amount_paid": amount_paid,
                "payment_method": payment_method,
                "payment_status": payment_status,
                "status": "checked_in" if check_in == date.today() else "booked",
                "created_by": session.get("supabase_user_id"),
            }).select("*").execute().data
        except APIError as error:
            raise_supabase_reservation_conflict(error)
        if not results:
            raise RuntimeError("Supabase did not return the created booking.")
        result = results[0]
        if check_in == date.today():
            client.table("rooms").update({"status": "occupied"}).eq(
                "hotel_id", current_hotel_id()
            ).eq("number", room_number).execute()
        if amount_paid:
            client.table("payments").insert({
                "hotel_id": current_hotel_id(),
                "reservation_id": result["id"],
                "room_number": room_number,
                "amount": amount_paid,
                "balance": amount - amount_paid,
                "method": payment_method,
                "received_by": session.get("username", "Reception"),
            }).execute()
        return result

    db = get_db()
    amount = int(form.get("total_amount") or nights * room["rate"])
    amount_paid = int(form.get("amount_paid") or 0)
    if amount < 0 or amount_paid < 0 or amount_paid > amount:
        db.rollback()
        raise ValueError("Check the booking amount and amount paid.")
    payment_status = "paid" if amount_paid == amount else "partial" if amount_paid else "pending"
    cursor = db.execute(
        """INSERT INTO reservations
        (hotel_id, guest_name, email, phone, room_number, check_in, check_out, amount, amount_paid,
         payment_method, payment_status, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (current_hotel_id(), guest_name, form.get("email", "").strip(), phone, room_number, check_in.isoformat(),
         check_out.isoformat(), amount, amount_paid, payment_method, payment_status,
         "checked_in" if check_in == date.today() else "booked",
         datetime.now().isoformat(timespec="seconds")),
    )
    if check_in == date.today():
        db.execute(
            "UPDATE rooms SET status = 'occupied' WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), room_number),
        )
    if amount_paid:
        db.execute(
            """INSERT INTO payments
            (hotel_id, reservation_id, room_number, amount, balance, method, received_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (current_hotel_id(), cursor.lastrowid, room_number, amount_paid, amount - amount_paid, payment_method,
             session.get("username", "Reception"), datetime.now().isoformat(timespec="seconds")),
        )
    db.commit()
    return {"id": cursor.lastrowid}


def extend_reference_reservation(reservation_id, form):
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        results = client.table("reservations").select("*").eq(
            "hotel_id", current_hotel_id()
        ).eq("id", reservation_id).limit(1).execute().data
        reservation = results[0] if results else None
    else:
        db = get_db()
        db.execute("BEGIN IMMEDIATE")
        reservation = db.execute(
            "SELECT * FROM reservations WHERE hotel_id = ? AND id = ?",
            (current_hotel_id(), reservation_id),
        ).fetchone()
        reservation = dict(reservation) if reservation else None
    if not reservation or reservation["status"] not in {"booked", "checked_in"}:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        raise ValueError("Only a current stay can be extended.")

    try:
        current_departure = date.fromisoformat(str(reservation["check_out"])[:10])
        new_departure = date.fromisoformat(str(form["check_out"])[:10])
    except (KeyError, TypeError, ValueError) as error:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        raise ValueError("Choose a valid new departure date.") from error
    if new_departure <= current_departure:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        raise ValueError("The new departure date must be after the current departure.")

    if SUPABASE_ENABLED:
        other_stays = client.table("reservations").select(
            "id, check_in, check_out, status, hold_expires_at"
        ).eq("hotel_id", current_hotel_id()).eq(
            "room_number", reservation["room_number"]
        ).in_(
            "status", ["booked", "checked_in", "pending_payment"]
        ).execute().data
        has_conflict = any(
            str(stay["id"]) != str(reservation_id)
            and (
                stay["status"] != "pending_payment"
                or timestamp_is_future(stay.get("hold_expires_at"))
            )
            and date.fromisoformat(str(stay["check_in"])[:10]) < new_departure
            and date.fromisoformat(str(stay["check_out"])[:10]) > current_departure
            for stay in other_stays
        )
        room_results = client.table("rooms").select("rate").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", reservation["room_number"]
        ).limit(1).execute().data
        room = room_results[0] if room_results else None
    else:
        has_conflict = db.execute(
            """SELECT 1 FROM reservations
            WHERE hotel_id = ? AND room_number = ? AND id != ?
              AND status IN ('booked', 'checked_in', 'pending_payment')
              AND (status != 'pending_payment' OR payment_status = 'paid'
                   OR hold_expires_at > ?)
              AND check_in < ? AND check_out > ? LIMIT 1""",
            (
                current_hotel_id(), reservation["room_number"], reservation_id,
                now_iso(), new_departure.isoformat(), current_departure.isoformat(),
            ),
        ).fetchone() is not None
        room = db.execute(
            "SELECT rate FROM rooms WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), reservation["room_number"]),
        ).fetchone()
    if has_conflict:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        raise ValueError("The room has another stay scheduled before that departure date.")
    if not room:
        if not SUPABASE_ENABLED:
            get_db().rollback()
        raise ValueError("The room rate could not be found.")

    extra_nights = (new_departure - current_departure).days
    extension_charge = extra_nights * int(room["rate"])
    updated_amount = int(reservation["amount"]) + extension_charge
    amount_paid = int(reservation["amount_paid"] or 0)
    payment_status = (
        "paid" if amount_paid >= updated_amount
        else "partial" if amount_paid
        else "pending"
    )
    updates = {
        "check_out": new_departure.isoformat(),
        "amount": updated_amount,
        "payment_status": payment_status,
        "status": "checked_in",
    }
    if SUPABASE_ENABLED:
        from postgrest.exceptions import APIError

        try:
            client.table("reservations").update(updates).eq(
                "hotel_id", current_hotel_id()
            ).eq("id", reservation_id).execute()
        except APIError as error:
            raise_supabase_reservation_conflict(error)
    else:
        db.execute(
            """UPDATE reservations SET check_out = ?, amount = ?,
            payment_status = ?, status = ?
            WHERE hotel_id = ? AND id = ?""",
            (
                updates["check_out"], updates["amount"],
                updates["payment_status"], updates["status"],
                current_hotel_id(), reservation_id,
            ),
        )
        db.commit()
    return extra_nights, extension_charge, new_departure


def get_manager_reservation(reservation_id):
    if SUPABASE_ENABLED:
        rows = get_request_supabase().table("reservations").select("*").eq(
            "hotel_id", current_hotel_id()
        ).eq("id", reservation_id
        ).limit(1).execute().data
        return rows[0] if rows else None
    row = get_db().execute(
        "SELECT * FROM reservations WHERE hotel_id = ? AND id = ?",
        (current_hotel_id(), reservation_id),
    ).fetchone()
    return dict(row) if row else None


def update_room_status_from_reservations(room_number):
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        rooms = client.table("rooms").select("status").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number
        ).limit(1).execute().data
        room = rooms[0] if rooms else None
        stays = client.table("reservations").select(
            "status, check_in, check_out"
        ).eq(
            "hotel_id", current_hotel_id()
        ).eq("room_number", room_number
        ).in_("status", ["booked", "checked_in"]).execute().data
    else:
        db = get_db()
        room = db.execute(
            "SELECT status FROM rooms WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), room_number),
        ).fetchone()
        stays = db.execute(
            """SELECT status, check_in, check_out FROM reservations
            WHERE hotel_id = ? AND room_number = ?
            AND status IN ('booked', 'checked_in')""",
            (current_hotel_id(), room_number),
        ).fetchall()
    if not room:
        raise ValueError("The assigned room could not be found.")
    today = date.today()
    current_stays = [
        stay for stay in stays
        if date.fromisoformat(str(stay["check_in"])[:10]) <= today
        < date.fromisoformat(str(stay["check_out"])[:10])
    ]
    if current_stays:
        status = "occupied"
    elif room["status"] in {"booked", "occupied"}:
        status = "available"
    else:
        return
    if SUPABASE_ENABLED:
        get_request_supabase().table("rooms").update({"status": status}).eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number
        ).execute()
    else:
        get_db().execute(
            "UPDATE rooms SET status = ? WHERE hotel_id = ? AND number = ?",
            (status, current_hotel_id(), room_number),
        )


def update_manager_reservation(reservation_id, form):
    reservation = get_manager_reservation(reservation_id)
    if not reservation or reservation["status"] not in {"booked", "checked_in"}:
        raise ValueError("Only an active booking can be edited.")
    guest_name = form.get("guest_name", "").strip()
    phone = form.get("phone", "").strip()
    email = form.get("email", "").strip()
    room_number = form.get("room_number", "").strip()
    payment_method = form.get("payment_method", "")
    if not guest_name or not phone or not room_number:
        raise ValueError("Guest name, phone, and room are required.")
    if payment_method not in {"Cash", "POS", "Transfer"}:
        raise ValueError("Choose a valid payment method.")
    try:
        check_in = date.fromisoformat(form["check_in"])
        check_out = date.fromisoformat(form["check_out"])
        amount = int(form["amount"])
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError("Enter valid stay dates and booking amount.") from error
    if check_out <= check_in:
        raise ValueError("Departure must be after arrival.")
    if amount < 0:
        raise ValueError("Booking amount cannot be negative.")
    amount_paid = int(reservation.get("amount_paid") or 0)
    if amount < amount_paid:
        raise ValueError("Booking amount cannot be less than the amount already paid.")

    if SUPABASE_ENABLED:
        client = get_request_supabase()
        rooms = client.table("rooms").select("number, status").eq(
            "hotel_id", current_hotel_id()
        ).eq("number", room_number
        ).limit(1).execute().data
        other_stays = client.table("reservations").select(
            "id, check_in, check_out, status, hold_expires_at"
        ).eq("hotel_id", current_hotel_id()).eq("room_number", room_number).in_(
            "status", ["booked", "checked_in", "pending_payment"]
        ).execute().data
    else:
        db = get_db()
        rooms = db.execute(
            "SELECT number, status FROM rooms WHERE hotel_id = ? AND number = ?",
            (current_hotel_id(), room_number),
        ).fetchall()
        other_stays = db.execute(
            """SELECT id, check_in, check_out, status, hold_expires_at
            FROM reservations WHERE hotel_id = ? AND room_number = ?
            AND status IN ('booked', 'checked_in', 'pending_payment')""",
            (current_hotel_id(), room_number),
        ).fetchall()
    room = rooms[0] if rooms else None
    if not room:
        raise ValueError("Choose a registered room.")
    if room["status"] in {"unavailable", "cleaning"} and room_number != reservation["room_number"]:
        raise ValueError("Choose a room that is not unavailable or being cleaned.")
    for stay in other_stays:
        if str(stay["id"]) == str(reservation_id):
            continue
        if (
            stay["status"] == "pending_payment"
            and not timestamp_is_future(stay["hold_expires_at"])
        ):
            continue
        other_start = date.fromisoformat(stay["check_in"])
        other_end = date.fromisoformat(stay["check_out"])
        if check_in < other_end and check_out > other_start:
            raise ValueError("That room already has a booking during the selected dates.")

    payment_status = "paid" if amount_paid == amount else "partial" if amount_paid else "pending"
    updates = {
        "guest_name": guest_name,
        "email": email,
        "phone": phone,
        "room_number": room_number,
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "amount": amount,
        "payment_method": payment_method,
        "payment_status": payment_status,
    }
    if SUPABASE_ENABLED:
        from postgrest.exceptions import APIError

        try:
            client.table("reservations").update(updates).eq(
                "hotel_id", current_hotel_id()
            ).eq("id", reservation_id
            ).execute()
        except APIError as error:
            raise_supabase_reservation_conflict(error)
    else:
        db.execute(
            """UPDATE reservations SET guest_name = ?, email = ?, phone = ?,
            room_number = ?, check_in = ?, check_out = ?, amount = ?,
            payment_method = ?, payment_status = ? WHERE hotel_id = ? AND id = ?""",
            (
                guest_name, email, phone, room_number, check_in.isoformat(),
                check_out.isoformat(), amount, payment_method, payment_status,
                current_hotel_id(), reservation_id,
            ),
        )
    if room_number != reservation["room_number"]:
        update_room_status_from_reservations(reservation["room_number"])
    update_room_status_from_reservations(room_number)
    if not SUPABASE_ENABLED:
        get_db().commit()


def cancel_manager_reservation(reservation_id):
    reservation = get_manager_reservation(reservation_id)
    if not reservation or reservation["status"] not in {"booked", "checked_in"}:
        raise ValueError("Only an active booking can be cancelled.")
    if SUPABASE_ENABLED:
        get_request_supabase().table("reservations").update(
            {"status": "cancelled"}
        ).eq("hotel_id", current_hotel_id()).eq("id", reservation_id).execute()
    else:
        get_db().execute(
            "UPDATE reservations SET status = 'cancelled' WHERE hotel_id = ? AND id = ?",
            (current_hotel_id(), reservation_id),
        )
    update_room_status_from_reservations(reservation["room_number"])
    if not SUPABASE_ENABLED:
        get_db().commit()


@app.route("/workspace/<role>/<page>", methods=["GET", "POST"])
def reference_workspace(role, page):
    if role == "reception" and page == "checkin":
        return redirect(url_for("reference_workspace", role=role, page="checkout"))
    pages = {
        "director": {"dashboard", "rooms", "finance"},
        "manager": {"dashboard", "rooms", "bookings", "calendar", "finance", "online-settings"},
        "reception": {"dashboard", "calendar", "new", "checkout", "roomstatus", "payments", "online"},
    }
    if role not in pages or page not in pages[role]:
        return redirect(url_for("admin_landing"))
    expire_online_booking_holds()
    reference_date = date.today()
    if page == "calendar":
        try:
            reference_date = date.fromisoformat(
                request.args.get("reference_date", reference_date.isoformat())
            )
        except ValueError:
            flash("Choose a valid calendar date.", "error")
    if request.method == "POST":
        if role == "manager" and page == "rooms":
            try:
                create_reference_room(request.form)
                flash(f"Room {request.form['number'].strip()} registered.", "success")
                return redirect(url_for("reference_workspace", role=role, page=page))
            except (KeyError, ValueError) as error:
                flash(str(error) or "Complete all room details.", "error")
        elif role == "manager" and page == "online-settings":
            try:
                action = request.form.get("action")
                if action == "settings":
                    save_online_booking_settings(request.form)
                    flash("Online payment and Reception contact details saved.", "success")
                elif action == "listing":
                    room_number = request.form.get("room_number", "").strip()
                    save_online_room_listing(room_number, request.form)
                    flash(f"Online room listing for {room_number} saved.", "success")
                elif action == "hotel_profile":
                    save_hotel_profile(request.form)
                    flash("Hotel description saved.", "success")
                else:
                    raise ValueError("Choose a valid online booking setting.")
                return redirect(url_for(
                    "reference_workspace", role=role, page=page
                ))
            except ValueError as error:
                flash(str(error), "error")
        elif role != "reception" or page != "new":
            return redirect(url_for("reference_workspace", role=role, page=page))
        else:
            try:
                create_reference_booking(request.form)
                flash(f"Booking created for {request.form['guest_name']}.", "success")
                return redirect(url_for("reference_workspace", role=role, page="calendar"))
            except (KeyError, ValueError) as error:
                flash(str(error) or "Complete all booking details.", "error")
    reservations = reference_reservations()
    payments = reference_payments()
    rooms = reference_rooms()
    room_history_numbers = (
        rooms_with_history(rooms) if role == "manager" and page == "rooms" else set()
    )
    online_listings = (
        online_room_listings(manager=True)
        if role == "manager" and page == "online-settings" else []
    )
    booking_settings = (
        online_booking_settings()
        if role == "manager" and page == "online-settings" else {}
    )
    hotel_profile = (
        hotel_details()
        if role == "manager" and page == "online-settings" else {}
    )
    if hotel_profile:
        hotel_profile["advert_video_url"] = online_room_video_url(
            hotel_profile.get("advert_video_path", "")
        )
    available_rooms = [room for room in rooms if room["status"].lower() == "available"]
    calendar_days, calendar_rows = reference_calendar(rooms, reservations, reference_date)
    calendar_week_start = reference_date - timedelta(days=reference_date.weekday())
    return render_template(
        "reference_workspace.html",
        role=role,
        page=page,
        rooms=rooms,
        room_metrics=reference_room_metrics(),
        payment_records=payments,
        bookings=reference_bookings(reservations, rooms),
        booking_rooms=rooms,
        reservations=reservations,
        available_rooms=available_rooms,
        finance=reference_finance(reservations, payments),
        calendar_days=calendar_days,
        calendar_rows=calendar_rows,
        reference_date=reference_date,
        previous_calendar_date=(calendar_week_start - timedelta(days=7)).isoformat(),
        next_calendar_date=(calendar_week_start + timedelta(days=7)).isoformat(),
        room_rates={room["number"]: room["rate"] for room in rooms},
        rooms_with_history=room_history_numbers,
        online_listings=online_listings,
        booking_settings=booking_settings,
        hotel_profile=hotel_profile,
        supabase_enabled=SUPABASE_ENABLED,
        pending_online_bookings=(
            pending_online_bookings()
            if role == "reception" and page == "online" else []
        ),
    )


@app.route("/dashboard")
def dashboard():
    role = request.args.get("role", "reception")
    if role not in {"director", "manager", "reception"}:
        role = "reception"
    rooms, stats = dashboard_stats()
    return render_template("dashboard.html", role=role, rooms=rooms, stats=stats)


@app.route("/reservations")
def reservations():
    role = request.args.get("role", "reception")
    rows = get_db().execute(
        "SELECT * FROM reservations WHERE hotel_id = ? ORDER BY check_in ASC, id DESC",
        (current_hotel_id(),),
    ).fetchall()
    return render_template("reservations.html", reservations=rows, role=role)


@app.route("/reservations/new", methods=["GET", "POST"])
def new_reservation():
    role = request.args.get("role", "reception")
    db = get_db()
    rooms = db.execute(
        """SELECT * FROM rooms WHERE hotel_id = ?
        AND lower(status) NOT IN ('unavailable', 'cleaning') ORDER BY number""",
        (current_hotel_id(),),
    ).fetchall()
    if request.method == "POST":
        try:
            create_reference_booking(request.form)
            flash(f"Reservation created for {request.form['guest_name']}.", "success")
            return redirect(url_for("reservations", role=role))
        except (KeyError, ValueError) as error:
            flash(str(error) or "Please complete all reservation details.", "error")
    return render_template("reservation_form.html", role=role, rooms=rooms)


@app.post("/reservations/<reservation_id>/status")
def update_reservation(reservation_id):
    action = request.form["action"]
    role = request.form.get("role", "reception")
    if action in {"manager_edit", "manager_cancel"}:
        if role != "manager":
            return redirect(url_for("admin_landing"))
        try:
            if action == "manager_edit":
                update_manager_reservation(reservation_id, request.form)
                flash("Booking details updated.", "success")
            else:
                cancel_manager_reservation(reservation_id)
                flash("Booking cancelled. Payment records have been retained.", "success")
        except (KeyError, ValueError) as error:
            flash(str(error) or "Check the booking details and try again.", "error")
        return redirect(url_for("reference_workspace", role="manager", page="bookings"))
    if role != "reception" or action not in {"check_out", "mark_paid", "extend"}:
        return redirect(url_for("admin_landing"))
    if action == "extend":
        try:
            extra_nights, extension_charge, new_departure = extend_reference_reservation(
                reservation_id, request.form
            )
            flash(
                f"Stay extended by {extra_nights} night(s) through {new_departure.isoformat()}. "
                f"Additional charge: ₦{extension_charge:,.0f}.",
                "success",
            )
        except (KeyError, ValueError) as error:
            flash(str(error) or "Enter a valid new departure date.", "error")
        return redirect(url_for("reference_workspace", role="reception", page="checkout"))
    if SUPABASE_ENABLED:
        client = get_request_supabase()
        reservations = client.table("reservations").select("*").eq(
            "hotel_id", current_hotel_id()
        ).eq("id", reservation_id).limit(1).execute().data
        reservation = reservations[0] if reservations else None
        if reservation:
            if action == "check_out" and reservation["status"] in {"booked", "checked_in"}:
                client.table("reservations").update({"status": "checked_out"}).eq(
                    "hotel_id", current_hotel_id()
                ).eq("id", reservation_id).execute()
                client.table("rooms").update({"status": "cleaning"}).eq(
                    "hotel_id", current_hotel_id()
                ).eq("number", reservation["room_number"]).execute()
            elif action == "mark_paid":
                if reservation["status"] == "cancelled":
                    flash("Cancelled bookings cannot receive additional payments.", "error")
                    return redirect(url_for("reference_workspace", role="reception", page=request.form.get("return_page", "payments")))
                balance = reservation["amount"] - reservation.get("amount_paid", 0)
                amount = int(request.form.get("amount", balance))
                if amount < 1 or amount > balance:
                    flash("Enter a payment amount within the outstanding balance.", "error")
                    return redirect(url_for("reference_workspace", role="reception", page=request.form.get("return_page", "payments")))
                new_paid = reservation.get("amount_paid", 0) + amount
                client.table("reservations").update({
                    "amount_paid": new_paid,
                    "payment_status": "paid" if new_paid == reservation["amount"] else "partial",
                }).eq("hotel_id", current_hotel_id()).eq("id", reservation_id).execute()
                client.table("payments").insert({
                    "hotel_id": current_hotel_id(),
                    "reservation_id": reservation_id,
                    "room_number": reservation["room_number"],
                    "amount": amount,
                    "balance": reservation["amount"] - new_paid,
                    "method": request.form.get("payment_method", reservation["payment_method"]),
                    "received_by": session.get("username", "Reception"),
                }).execute()
        if request.form.get("reference") == "true":
            return redirect(url_for("reference_workspace", role="reception", page=request.form.get("return_page", "dashboard")))
        return redirect(url_for("reservations", role=role))

    db = get_db()
    reservation = db.execute(
        "SELECT * FROM reservations WHERE hotel_id = ? AND id = ?",
        (current_hotel_id(), reservation_id),
    ).fetchone()
    if reservation:
        if action == "check_out" and reservation["status"] in {"booked", "checked_in"}:
            db.execute(
                "UPDATE reservations SET status = 'checked_out' WHERE hotel_id = ? AND id = ?",
                (current_hotel_id(), reservation_id),
            )
            db.execute(
                "UPDATE rooms SET status = 'cleaning' WHERE hotel_id = ? AND number = ?",
                (current_hotel_id(), reservation["room_number"]),
            )
        elif action == "mark_paid":
            if reservation["status"] == "cancelled":
                flash("Cancelled bookings cannot receive additional payments.", "error")
                return redirect(url_for("reference_workspace", role="reception", page=request.form.get("return_page", "payments")))
            balance = reservation["amount"] - reservation["amount_paid"]
            amount = int(request.form.get("amount", balance))
            if amount < 1 or amount > balance:
                flash("Enter a payment amount within the outstanding balance.", "error")
                return redirect(url_for("reference_workspace", role="reception", page=request.form.get("return_page", "payments")))
            new_paid = reservation["amount_paid"] + amount
            db.execute(
                """UPDATE reservations SET amount_paid = ?, payment_status = ?
                WHERE hotel_id = ? AND id = ?""",
                (new_paid, "paid" if new_paid == reservation["amount"] else "partial",
                 current_hotel_id(), reservation_id),
            )
            db.execute(
                """INSERT INTO payments
                (hotel_id, reservation_id, room_number, amount, balance, method, received_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (current_hotel_id(), reservation_id, reservation["room_number"], amount, reservation["amount"] - new_paid,
                 request.form.get("payment_method", reservation["payment_method"]), session.get("username", "Reception"),
                 datetime.now().isoformat(timespec="seconds")),
            )
        db.commit()
        flash("Reservation updated.", "success")
    if request.form.get("reference") == "true":
        return redirect(url_for("reference_workspace", role="reception", page=request.form.get("return_page", "dashboard")))
    return redirect(url_for("reservations", role=role))


@app.post("/rooms/<room_number>/status")
def update_room(room_number):
    status = request.form["status"]
    if status in {"available", "booked", "occupied", "cleaning", "unavailable"}:
        if SUPABASE_ENABLED:
            get_request_supabase().table("rooms").update({
                "status": status, "updated_at": datetime.now().isoformat()
            }).eq("hotel_id", current_hotel_id()).eq("number", room_number).execute()
        else:
            db = get_db()
            db.execute(
                "UPDATE rooms SET status = ? WHERE hotel_id = ? AND number = ?",
                (status, current_hotel_id(), room_number),
            )
            db.commit()
        flash(f"Room {room_number} marked {status}.", "success")
    if request.form.get("reference") == "true":
        return redirect(url_for("reference_workspace", role="reception", page="roomstatus"))
    return redirect(url_for("dashboard", role=request.form.get("role", "reception")))


@app.post("/rooms/<room_number>/manage")
def manage_room(room_number):
    action = request.form.get("action")
    try:
        if action == "edit":
            update_reference_room(room_number, request.form)
            flash(f"Room {room_number} details updated.", "success")
        elif action == "remove":
            removed = remove_reference_room(room_number)
            if removed:
                flash(f"Room {room_number} removed.", "success")
            else:
                flash(
                    f"Room {room_number} has booking or payment history, so it was marked unavailable instead of deleted.",
                    "error",
                )
        else:
            raise ValueError("Choose a valid room action.")
    except (KeyError, ValueError) as error:
        flash(str(error) or "Check the room details and try again.", "error")
    return redirect(url_for("reference_workspace", role="manager", page="rooms"))


with app.app_context():
    init_db()


@app.get("/<path:asset_path>")
def flutter_booking_asset(asset_path):
    if not FLUTTER_WEB_BUILD_DIRECTORY.is_dir():
        return "The Flutter booking app has not been built.", 503
    return send_from_directory(FLUTTER_WEB_BUILD_DIRECTORY, asset_path)


if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG", "false").lower() == "true", port=int(os.getenv("PORT", "5000")), host="0.0.0.0")
