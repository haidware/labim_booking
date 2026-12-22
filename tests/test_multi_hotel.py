import importlib.util
from email.message import Message
from io import BytesIO
import json
import sqlite3
import shutil
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from werkzeug.datastructures import FileStorage


class MultiHotelFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_directory = tempfile.TemporaryDirectory()
        cls.app_directory = Path(cls.temp_directory.name)
        source_directory = Path(__file__).resolve().parents[1]
        shutil.copy2(source_directory / "app.py", cls.app_directory / "app.py")
        shutil.copytree(source_directory / "templates", cls.app_directory / "templates")
        shutil.copytree(source_directory / "static", cls.app_directory / "static")
        sys.path.insert(0, str(cls.app_directory))
        spec = importlib.util.spec_from_file_location(
            "multi_hotel_test_app", cls.app_directory / "app.py"
        )
        cls.app_module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.app_module
        spec.loader.exec_module(cls.app_module)
        cls.app_module.SUPABASE_ENABLED = False
        cls.app_module.app.config.update(TESTING=True)

        def fake_paystack_request(path, method="GET", payload=None):
            if path == "/transaction/initialize":
                return {
                    "authorization_url": (
                        "https://checkout.paystack.com/test-payment"
                    ),
                }
            if path.startswith("/transaction/verify/"):
                reference = path.rsplit("/", 1)[-1]
                with cls.app_module.app.app_context():
                    payment = cls.app_module.get_db().execute(
                        """SELECT amount FROM hotel_booking_payments
                        WHERE reference = ?""",
                        (reference,),
                    ).fetchone()
                if not payment:
                    raise ValueError("Unknown test payment reference.")
                return {
                    "id": int(reference.rsplit("-", 1)[-1][:12], 16),
                    "status": "success",
                    "reference": reference,
                    "amount": payment["amount"],
                    "currency": "NGN",
                }
            raise AssertionError(f"Unexpected Paystack request: {path}")

        cls.app_module.paystack_request = fake_paystack_request

    @classmethod
    def tearDownClass(cls):
        sys.modules.pop("multi_hotel_test_app", None)
        sys.path.remove(str(cls.app_directory))
        cls.temp_directory.cleanup()

    def issue_hotel_registration_id(self):
        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        dashboard = controller.get("/commandcenter")
        self.assertEqual(dashboard.status_code, 200)
        with controller.session_transaction() as current_session:
            csrf_token = current_session["controller_csrf_token"]
        response = controller.post("/commandcenter/hotel-ids", data={
            "csrf_token": csrf_token,
        })
        self.assertEqual(response.status_code, 302)
        with self.app_module.app.app_context():
            row = self.app_module.get_db().execute(
                """SELECT hotel_number FROM hotel_registration_codes
                WHERE redeemed_at IS NULL ORDER BY hotel_number DESC LIMIT 1"""
            ).fetchone()
        self.assertIsNotNone(row)
        return f"HOTEL-{row['hotel_number']:04d}"

    def hotel_registration_data(
        self, name, username_suffix, registration_id, address, city, state
    ):
        return {
            "hotel_registration_id": registration_id,
            "hotel_name": name,
            "hotel_address": address,
            "hotel_city": city,
            "hotel_state": state,
            "manager_username": f"manager-{username_suffix}",
            "manager_password": "ManagerPass123!",
            "director_username": f"director-{username_suffix}",
            "director_password": "DirectorPass123!",
            "reception_username": f"reception-{username_suffix}",
            "reception_password": "ReceptionPass123!",
        }

    def register_hotel(
        self, client, name, username_suffix, address, city, state,
        registration_id=None,
    ):
        registration_id = (
            registration_id or self.issue_hotel_registration_id()
        )
        response = client.post(
            "/signup/manager",
            data=self.hotel_registration_data(
                name, username_suffix, registration_id,
                address, city, state,
            ),
        )
        self.assertEqual(response.status_code, 302)
        response = client.post("/login/manager", data={
            "username": f"manager-{username_suffix}",
            "password": "ManagerPass123!",
        })
        self.assertEqual(response.status_code, 302)
        with client.session_transaction() as current_session:
            return current_session["hotel_id"]

    def configure_online_booking(self, client, hotel_id, room_name, rate):
        response = client.post("/workspace/manager/rooms", data={
            "number": "101",
            "name": room_name,
            "beds": "1",
            "rate": str(rate),
        })
        self.assertEqual(response.status_code, 302)
        response = client.post("/workspace/manager/online-settings", data={
            "action": "settings",
            "bank_name": f"{room_name} Bank",
            "account_name": f"{room_name} Hotel",
            "account_number": "12345678",
            "reception_whatsapp": "+2348012345678",
            "reception_email": f"reception-{hotel_id[:8]}@example.com",
        })
        self.assertEqual(response.status_code, 302)
        with self.app_module.app.app_context():
            self.app_module.get_db().execute(
                """INSERT INTO online_room_listings
                (hotel_id, room_number, description, photo_path, enabled, updated_at)
                VALUES (?, '101', ?, ?, 1, ?)""",
                (
                    hotel_id, f"{room_name} guest room",
                    f"{hotel_id}/{'a' * 32}.jpg", self.app_module.now_iso(),
                ),
            )
            self.app_module.get_db().commit()

    def test_shortlet_admin_manages_published_public_listings(self):
        client = self.app_module.app.test_client()
        self.assertEqual(
            client.get("/commandcenter/apartments").status_code, 302
        )
        with client.session_transaction() as current_session:
            current_session["user_role"] = "controller"
            current_session["controller_csrf_token"] = "shortlet-test-token"
        admin_page = client.get("/commandcenter/apartments")
        self.assertEqual(admin_page.status_code, 200)
        self.assertIn(b"apartment-admin-fields", admin_page.data)
        self.assertIn(b"No apartments listed yet", admin_page.data)
        self.assertIn(b"data-upload-url-template", admin_page.data)
        self.assertIn(b"Apartment video", admin_page.data)
        admin_page.close()
        admin_styles = client.get("/static/apartment_admin.css")
        self.assertEqual(admin_styles.status_code, 200)
        self.assertIn(b"@media (max-width: 520px)", admin_styles.data)
        admin_styles.close()

        base_listing = {
            "title": "Lagos serviced apartment",
            "description": "Furnished shortlet.",
            "address": "12 Palm Avenue",
            "city": "Lagos",
            "state": "Lagos",
            "property_type": "2 bedroom apartment",
            "bedrooms": "2",
            "bathrooms": "1",
            "nightly_rate": "75000",
            "manager_whatsapp": "+2348012345678",
            "photo_urls": "https://example.com/apartment.jpg",
        }
        rejected = client.post(
            "/commandcenter/apartments",
            data={**base_listing, "status": "published"},
        )
        self.assertEqual(rejected.status_code, 302)
        with self.app_module.app.app_context():
            self.assertEqual(
                self.app_module.get_db().execute(
                    "SELECT COUNT(*) FROM shortlet_listings"
                ).fetchone()[0],
                0,
            )

        listing_response = client.post(
            "/commandcenter/apartments",
            data={
                **base_listing,
                "status": "published",
                "csrf_token": "shortlet-test-token",
            },
            headers={"Accept": "application/json"},
        )
        self.assertEqual(listing_response.status_code, 201)
        listing_id = listing_response.json["listing_id"]
        self.assertIn(
            f"/commandcenter/apartments/{listing_id}/video-upload",
            listing_response.json["video_upload_url"],
        )
        admin_page = client.get("/commandcenter/apartments")
        self.assertIn(b"data-shortlet-video-upload", admin_page.data)
        self.assertIn(b'name="video"', admin_page.data)
        admin_page.close()
        upload_route = f"/commandcenter/apartments/{listing_id}/video-upload"
        self.assertEqual(
            client.post(
                upload_route,
                json={
                    "filename": "apartment-tour.mp4",
                    "content_type": "video/mp4",
                    "size": 2048,
                    "csrf_token": "invalid",
                },
            ).status_code,
            400,
        )
        storage_bucket = Mock()
        storage_bucket.create_signed_upload_url.return_value = {
            "signed_url": "https://storage.example.test/signed-upload",
            "token": "shortlet-video-token",
        }
        storage_bucket.info.return_value = {
            "metadata": {"mimetype": "video/mp4", "size": 2048},
        }
        supabase_table = Mock()
        supabase_table.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"id": listing_id, "video_path": ""},
        ]
        supabase_admin = Mock()
        supabase_admin.table.return_value = supabase_table
        supabase_admin.storage.from_.return_value = storage_bucket
        with (
            patch.object(self.app_module, "SUPABASE_ENABLED", True),
            patch.object(
                self.app_module, "get_supabase_admin", return_value=supabase_admin
            ),
        ):
            signed_upload = client.post(
                upload_route,
                json={
                    "filename": "apartment-tour.mp4",
                    "content_type": "video/mp4",
                    "size": 2048,
                    "csrf_token": "shortlet-test-token",
                },
            )
            self.assertEqual(signed_upload.status_code, 200)
            signed_details = signed_upload.json
            self.assertTrue(
                signed_details["path"].startswith(f"{listing_id}/")
            )
            self.assertEqual(
                storage_bucket.create_signed_upload_url.call_args.args[0],
                signed_details["path"],
            )
            invalid_duration = client.post(
                "/commandcenter/apartments",
                data={
                    **base_listing,
                    "listing_id": listing_id,
                    "status": "published",
                    "csrf_token": "shortlet-test-token",
                    "video_path": signed_details["path"],
                    "video_duration": "NaN",
                },
            )
            self.assertEqual(invalid_duration.status_code, 302)
            storage_bucket.info.assert_not_called()
            finalized_upload = client.post(
                "/commandcenter/apartments",
                data={
                    **base_listing,
                    "listing_id": listing_id,
                    "title": "Lagos serviced apartment",
                    "status": "published",
                    "csrf_token": "shortlet-test-token",
                    "video_path": signed_details["path"],
                    "video_duration": "60",
                },
            )
            self.assertEqual(finalized_upload.status_code, 302)
            self.assertEqual(
                supabase_table.update.call_args.args[0]["video_path"],
                signed_details["path"],
            )
        with self.app_module.app.app_context():
            self.app_module.get_db().execute(
                "UPDATE shortlet_listings SET video_path = ? WHERE id = ?",
                (f"{listing_id}/{'a' * 32}.mp4", listing_id),
            )
            self.app_module.get_db().commit()
        update_response = client.post(
            "/commandcenter/apartments",
            data={
                **base_listing,
                "listing_id": listing_id,
                "title": "Updated Lagos apartment",
                "status": "published",
                "csrf_token": "shortlet-test-token",
            },
        )
        self.assertEqual(update_response.status_code, 302)
        draft_response = client.post(
            "/commandcenter/apartments",
            data={
                **base_listing,
                "title": "Unpublished apartment",
                "status": "draft",
                "csrf_token": "shortlet-test-token",
            },
        )
        self.assertEqual(draft_response.status_code, 302)

        check_in = date.today() + timedelta(days=10)
        check_out = check_in + timedelta(days=2)
        search = client.get(
            "/api/public/apartments",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
                "state": "Lagos",
                "city": "lag",
                "price_range": "50000-100000",
            },
        )
        self.assertEqual(search.status_code, 200)
        self.assertEqual(
            [apartment["name"] for apartment in search.json["apartments"]],
            ["Updated Lagos apartment"],
        )
        self.assertEqual(
            search.json["apartments"][0]["manager_whatsapp"],
            "+2348012345678",
        )
        self.assertIn("/shortlet-videos/", search.json["apartments"][0]["video_url"])
        slug = search.json["apartments"][0]["slug"]
        shared_apartment = client.get(
            "/api/public/apartments",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
                "hotel": slug,
            },
        )
        self.assertEqual(shared_apartment.status_code, 200)
        self.assertEqual(
            [apartment["slug"] for apartment in shared_apartment.json["apartments"]],
            [slug],
        )

        details = client.get(
            f"/api/public/apartments/{slug}/rooms",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
            },
        )
        self.assertEqual(details.status_code, 200)
        self.assertEqual(details.json["rooms"][0]["rate"], 75000)
        self.assertEqual(
            details.json["rooms"][0]["type"], "2 bedroom apartment"
        )
        self.assertEqual(
            details.json["rooms"][0]["video_url"],
            search.json["apartments"][0]["video_url"],
        )

        with patch.object(
            self.app_module,
            "_video_container_duration_seconds",
            return_value=60,
        ):
            multipart_video = client.post(
                "/commandcenter/apartments",
                data={
                    **base_listing,
                    "title": "Shortlet with initial video",
                    "status": "published",
                    "csrf_token": "shortlet-test-token",
                    "video": (
                        BytesIO(b"test apartment video"),
                        "apartment-tour.mp4",
                        "video/mp4",
                    ),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(multipart_video.status_code, 302)
        with self.app_module.app.app_context():
            saved_video_path = self.app_module.get_db().execute(
                "SELECT video_path FROM shortlet_listings WHERE title = ?",
                ("Shortlet with initial video",),
            ).fetchone()["video_path"]
        self.assertRegex(
            saved_video_path,
            r"^[0-9a-f-]{36}/[a-f0-9]{32}\.mp4$",
        )
        served_video = client.get(
            f"/shortlet-videos/{saved_video_path}",
            headers={"Range": "bytes=0-3"},
        )
        self.assertEqual(served_video.status_code, 206)
        self.assertEqual(served_video.data, b"test")
        served_video.close()

    def test_category_preview_routes_serve_flutter_app(self):
        with tempfile.TemporaryDirectory() as build_directory:
            build_path = Path(build_directory)
            (build_path / "index.html").write_text(
                "<!doctype html><title>Rooms</title>",
                encoding="utf-8",
            )
            with patch.object(
                self.app_module, "FLUTTER_WEB_BUILD_DIRECTORY", build_path
            ):
                client = self.app_module.app.test_client()
                for path in ("/rental", "/apartment", "/land-properties"):
                    with self.subTest(path=path):
                        response = client.get(path)
                        self.assertEqual(response.status_code, 200)
                        self.assertIn(b"<title>Rooms</title>", response.data)
                        response.close()

                        trailing_slash = client.get(f"{path}/")
                        self.assertEqual(trailing_slash.status_code, 308)
                        self.assertEqual(
                            trailing_slash.headers["Location"],
                            path,
                        )

    def test_rental_proxy_keeps_marketplace_routes_on_rooms_origin(self):
        response_from_rental = Mock()
        response_from_rental.status = 200
        response_from_rental.headers = Message()
        response_from_rental.headers["Content-Type"] = "text/html; charset=utf-8"
        response_from_rental.read.return_value = (
            b'<base href="/"><script src="/flutter_bootstrap.js"></script>'
        )
        response_from_rental.__enter__ = Mock(return_value=response_from_rental)
        response_from_rental.__exit__ = Mock(return_value=False)

        with patch.object(
            self.app_module, "urlopen", return_value=response_from_rental
        ) as open_upstream:
            response = self.app_module.app.test_client().get(
                "/rentals/land?transaction_type=sale"
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<base href="/rentals/">', response.data)
        self.assertIn(b'src="/rentals/flutter_bootstrap.js"', response.data)
        upstream_request = open_upstream.call_args.args[0]
        self.assertEqual(
            upstream_request.full_url,
            "https://labimhouserental-production.up.railway.app/land?transaction_type=sale",
        )

    def test_rental_home_route_proxies_to_rental_homepage(self):
        upstream_response = Mock()
        upstream_response.status = 200
        upstream_response.headers = Message()
        upstream_response.headers["Content-Type"] = "text/html; charset=utf-8"
        upstream_response.read.return_value = b"<html><head></head></html>"
        upstream_response.__enter__ = Mock(return_value=upstream_response)
        upstream_response.__exit__ = Mock(return_value=False)

        with patch.object(
            self.app_module, "urlopen", return_value=upstream_response
        ) as open_upstream:
            response = self.app_module.app.test_client().get("/rentals")

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<base href="/rentals/">', response.data)
        self.assertEqual(
            open_upstream.call_args.args[0].full_url,
            "https://labimhouserental-production.up.railway.app/",
        )

    def test_rental_home_route_retries_transient_gateway_errors(self):
        gateway_errors = [
            self.app_module.HTTPError(
                "https://labimhouserental-production.up.railway.app/",
                502,
                "Bad Gateway",
                Message(),
                BytesIO(b"temporary gateway error"),
            )
            for _ in range(5)
        ]
        upstream_response = Mock()
        upstream_response.status = 200
        upstream_response.headers = Message()
        upstream_response.headers["Content-Type"] = "text/html; charset=utf-8"
        upstream_response.read.return_value = b"<html><head></head></html>"
        upstream_response.__enter__ = Mock(return_value=upstream_response)
        upstream_response.__exit__ = Mock(return_value=False)

        with patch.object(
            self.app_module,
            "urlopen",
            side_effect=[*gateway_errors, upstream_response],
        ) as open_upstream, patch.object(self.app_module.time, "sleep") as sleep:
            response = self.app_module.app.test_client().get("/rentals")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(open_upstream.call_count, 6)
        self.assertEqual(
            [call.args[0] for call in sleep.call_args_list],
            [1, 2, 4, 8, 15],
        )

    def test_rental_proxy_does_not_retry_state_changing_requests(self):
        gateway_error = self.app_module.HTTPError(
            "https://labimhouserental-production.up.railway.app/api/public/property-requests/",
            502,
            "Bad Gateway",
            Message(),
            BytesIO(b"temporary gateway error"),
        )

        with patch.object(
            self.app_module,
            "urlopen",
            side_effect=gateway_error,
        ) as open_upstream, patch.object(self.app_module.time, "sleep") as sleep:
            response = self.app_module.app.test_client().post(
                "/rentals/api/public/property-requests/",
                data=b'{"name":"Guest"}',
                content_type="application/json",
            )

        self.assertEqual(response.status_code, 502)
        open_upstream.assert_called_once()
        sleep.assert_not_called()

    def test_rental_proxy_mounts_admin_pages_and_static_paths(self):
        upstream_response = Mock()
        upstream_response.status = 200
        upstream_response.headers = Message()
        upstream_response.headers["Content-Type"] = "text/html; charset=utf-8"
        upstream_response.read.return_value = (
            b'<html><head><link href="/static/admin.css"></head>'
            b'<body><form action="/accounts/login/"></form></body></html>'
        )
        upstream_response.__enter__ = Mock(return_value=upstream_response)
        upstream_response.__exit__ = Mock(return_value=False)

        with patch.object(self.app_module, "urlopen", return_value=upstream_response):
            response = self.app_module.app.test_client().get(
                "/rentals/accounts/login/"
            )

        self.assertIn(b'<base href="/rentals/">', response.data)
        self.assertIn(b'href="/rentals/static/admin.css"', response.data)
        self.assertIn(b'action="/rentals/accounts/login/"', response.data)

    def test_rental_proxy_forwards_only_rental_cookies_and_rewrites_csrf_origin(self):
        response_from_rental = Mock()
        response_from_rental.status = 201
        response_from_rental.headers = Message()
        response_from_rental.headers["Content-Type"] = "application/json"
        response_from_rental.headers.add_header(
            "Set-Cookie",
            "csrftoken=new-token; Path=/; SameSite=Lax",
        )
        response_from_rental.read.return_value = b'{"saved":true}'
        response_from_rental.__enter__ = Mock(return_value=response_from_rental)
        response_from_rental.__exit__ = Mock(return_value=False)

        client = self.app_module.app.test_client()
        client.set_cookie(
            "session",
            "hotel-session",
            domain="rooms-uamy.onrender.com",
        )
        client.set_cookie(
            "csrftoken",
            "rental-token",
            domain="rooms-uamy.onrender.com",
        )
        client.set_cookie(
            "sessionid",
            "rental-session",
            domain="rooms-uamy.onrender.com",
        )
        with patch.object(
            self.app_module, "urlopen", return_value=response_from_rental
        ) as open_upstream:
            response = client.post(
                "/rentals/api/public/property-requests/",
                json={"name": "Guest"},
                base_url="https://rooms-uamy.onrender.com",
                headers={
                    "Origin": "https://rooms-uamy.onrender.com",
                    "Referer": "https://rooms-uamy.onrender.com/rentals/",
                    "X-CSRFToken": "rental-token",
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertIn("Path=/rentals;", response.headers["Set-Cookie"])
        upstream_request = open_upstream.call_args.args[0]
        self.assertEqual(
            upstream_request.get_header("Origin"),
            "https://labimhouserental-production.up.railway.app",
        )
        self.assertEqual(
            upstream_request.get_header("Cookie"),
            "csrftoken=rental-token; sessionid=rental-session",
        )
        self.assertEqual(
            upstream_request.get_header("Referer"),
            "https://labimhouserental-production.up.railway.app/",
        )

    def test_rental_proxy_does_not_trust_an_unrelated_origin(self):
        upstream_response = Mock()
        upstream_response.status = 200
        upstream_response.headers = Message()
        upstream_response.read.return_value = b"{}"
        upstream_response.__enter__ = Mock(return_value=upstream_response)
        upstream_response.__exit__ = Mock(return_value=False)

        with patch.object(
            self.app_module, "urlopen", return_value=upstream_response
        ) as open_upstream:
            self.app_module.app.test_client().post(
                "/rentals/api/public/property-requests/",
                data="{}",
                base_url="https://rooms-uamy.onrender.com",
                headers={"Origin": "https://attacker.example"},
            )

        upstream_request = open_upstream.call_args.args[0]
        self.assertEqual(
            upstream_request.get_header("Origin"),
            "https://attacker.example",
        )

    def test_calendar_shows_booked_and_approved_online_stays(self):
        week_start = date.today() - timedelta(days=date.today().weekday())
        calendar_days, calendar_rows = self.app_module.reference_calendar(
            [{"number": "101"}],
            [
                {
                    "id": "manual-booking",
                    "room_number": 101,
                    "guest_name": "Manual Guest",
                    "status": "BOOKED",
                    "check_in": week_start,
                    "check_out": week_start + timedelta(days=2),
                    "booking_source": "reception",
                },
                {
                    "id": "approved-online-booking",
                    "room_number": "101",
                    "guest_name": "Online Guest",
                    "status": "booked",
                    "check_in": week_start + timedelta(days=2),
                    "check_out": week_start + timedelta(days=4),
                    "booking_source": "online",
                },
                {
                    "id": "cancelled-booking",
                    "room_number": "101",
                    "guest_name": "Cancelled Guest",
                    "status": "cancelled",
                    "check_in": week_start,
                    "check_out": week_start + timedelta(days=4),
                    "booking_source": "reception",
                },
            ],
            week_start,
        )

        self.assertEqual(len(calendar_days), 7)
        cells = calendar_rows[0]["cells"]
        self.assertEqual(cells[0]["guest"], "Manual Guest")
        self.assertEqual(cells[0]["status"], "booked")
        self.assertEqual(cells[1]["guest"], "Manual Guest")
        self.assertEqual(cells[2]["guest"], "Online Guest")
        self.assertEqual(cells[2]["source"], "Online")
        self.assertEqual(cells[3]["guest"], "Online Guest")
        self.assertEqual(cells[4]["status"], "")

    def test_future_reception_stays_show_in_calendar_without_date_clashes(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Calendar Test Hotel", "calendar",
            "1 Main Road", "Lagos", "Lagos",
        )
        response = manager.post("/workspace/manager/rooms", data={
            "number": "101", "name": "Standard", "beds": "1", "rate": "50000",
        })
        self.assertEqual(response.status_code, 302)

        reception = self.app_module.app.test_client()
        response = reception.post("/login/reception", data={
            "username": "reception-calendar",
            "password": "ReceptionPass123!",
        })
        self.assertEqual(response.status_code, 302)
        response = reception.post("/rooms/101/status", data={
            "status": "available", "reference": "true",
        })
        self.assertEqual(response.status_code, 302)

        arrival = date.today() + timedelta(days=3)
        departure = date.today() + timedelta(days=6)
        response = reception.post("/workspace/reception/new", data={
            "room_number": "101",
            "guest_name": "Tobi",
            "phone": "08000000000",
            "email": "tobi@example.com",
            "check_in": arrival.isoformat(),
            "check_out": departure.isoformat(),
            "total_amount": "150000",
            "amount_paid": "150000",
            "payment_method": "Transfer",
        })
        self.assertEqual(response.status_code, 302)

        calendar = reception.get("/workspace/reception/calendar", query_string={
            "reference_date": arrival.isoformat(),
        })
        self.assertEqual(calendar.status_code, 200)
        self.assertIn(b"Tobi", calendar.data)
        self.assertIn(b"Booked", calendar.data)
        checkout = reception.get("/workspace/reception/checkout")
        self.assertEqual(checkout.status_code, 200)
        self.assertNotIn(b"Tobi", checkout.data)

        response = reception.post("/workspace/reception/new", data={
            "room_number": "101",
            "guest_name": "Clashing Guest",
            "phone": "08000000001",
            "email": "clash@example.com",
            "check_in": (arrival + timedelta(days=2)).isoformat(),
            "check_out": (departure + timedelta(days=1)).isoformat(),
            "total_amount": "100000",
            "amount_paid": "0",
            "payment_method": "Cash",
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"already has a booking", response.data)

        response = reception.post(
            "/reservations/new?role=reception",
            data={
                "room_number": "101",
                "guest_name": "Legacy Clashing Guest",
                "phone": "08000000003",
                "email": "legacy-clash@example.com",
                "check_in": (arrival + timedelta(days=1)).isoformat(),
                "check_out": (departure + timedelta(days=1)).isoformat(),
                "payment_method": "Cash",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"already has a booking", response.data)

        response = reception.post("/workspace/reception/new", data={
            "room_number": "101",
            "guest_name": "Next Guest",
            "phone": "08000000002",
            "email": "next@example.com",
            "check_in": departure.isoformat(),
            "check_out": (departure + timedelta(days=2)).isoformat(),
            "total_amount": "100000",
            "amount_paid": "0",
            "payment_method": "Cash",
        })
        self.assertEqual(response.status_code, 302)
        with self.app_module.app.app_context():
            bookings = self.app_module.get_db().execute(
                """SELECT guest_name, status FROM reservations
                WHERE hotel_id = ? AND room_number = '101'
                ORDER BY check_in""",
                (hotel_id,),
            ).fetchall()
            self.assertEqual(
                [(row["guest_name"], row["status"]) for row in bookings],
                [("Tobi", "booked"), ("Next Guest", "booked")],
            )
            tobi = self.app_module.get_db().execute(
                "SELECT id FROM reservations WHERE guest_name = 'Tobi'"
            ).fetchone()

        response = reception.post(
            f"/reservations/{tobi['id']}/status",
            data={
                "role": "reception",
                "action": "extend",
                "check_out": (departure + timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(response.status_code, 302)
        checkout = reception.get("/workspace/reception/checkout")
        self.assertIn(
            b"another stay scheduled before that departure date",
            checkout.data,
        )
        with self.app_module.app.app_context():
            tobi_checkout = self.app_module.get_db().execute(
                "SELECT check_out FROM reservations WHERE id = ?",
                (tobi["id"],),
            ).fetchone()["check_out"]
            self.assertEqual(tobi_checkout, departure.isoformat())

    def test_manager_and_director_use_one_top_navigation_across_pages(self):
        manager = self.app_module.app.test_client()
        self.register_hotel(
            manager, "Navigation Test Hotel", "navigation",
            "1 Main Road", "Lagos", "Lagos",
        )

        for page, expected_link in (
            ("dashboard", b"Operational Overview"),
            ("rooms", b">Rooms</a>"),
            ("bookings", b">Bookings</a>"),
            ("calendar", b"Booking Calendar"),
            ("finance", b">Finance</a>"),
            ("online-settings", b"Online Booking Setup"),
        ):
            response = manager.get(f"/workspace/manager/{page}")
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected_link, response.data)
            self.assertEqual(response.data.count(b'class="header-nav"'), 1)
            self.assertNotIn(b'class="reference-sidebar"', response.data)

        team_page = manager.get("/signup/manager")
        self.assertEqual(team_page.status_code, 200)
        self.assertEqual(team_page.data.count(b'class="header-nav"'), 1)
        self.assertNotIn(b'class="reference-sidebar"', team_page.data)

        director = self.app_module.app.test_client()
        response = director.post("/login/director", data={
            "username": "director-navigation",
            "password": "DirectorPass123!",
        })
        self.assertEqual(response.status_code, 302)
        for page, expected_link in (
            ("dashboard", b">Dashboard</a>"),
            ("rooms", b">Rooms</a>"),
            ("finance", b">Finance</a>"),
        ):
            response = director.get(f"/workspace/director/{page}")
            self.assertEqual(response.status_code, 200)
            self.assertIn(expected_link, response.data)
            self.assertEqual(response.data.count(b'class="header-nav"'), 1)
            self.assertNotIn(b'class="reference-sidebar"', response.data)

    def test_online_room_price_ranges_are_non_overlapping(self):
        rooms = [{"rate": rate} for rate in (
            9_999, 10_000, 50_000, 50_001, 100_000,
            100_001, 200_000, 200_001,
        )]
        expected_rates = {
            "10000-50000": [10_000, 50_000],
            "50000-100000": [50_001, 100_000],
            "100000-200000": [100_001, 200_000],
            "200000-plus": [200_001],
        }
        for price_range, expected in expected_rates.items():
            with self.subTest(price_range=price_range):
                self.assertEqual(
                    [
                        room["rate"] for room
                        in self.app_module.filter_rooms_by_price_range(
                            rooms, price_range
                        )
                    ],
                    expected,
                )

    def test_signup_assigns_sequential_hotel_ids_without_subscription_fields(self):
        client = self.app_module.app.test_client()
        signup_page = client.get("/signup/manager")
        self.assertEqual(signup_page.status_code, 200)
        self.assertNotIn(b"Choose a plan", signup_page.data)
        self.assertNotIn(b"Billing email", signup_page.data)
        self.assertIn(b'name="hotel_registration_id"', signup_page.data)

        first_id = self.register_hotel(
            client, "Hotel ID First", "hotel-id-first",
            "16 Market Road", "Lagos", "Lagos",
        )
        second_client = self.app_module.app.test_client()
        second_id = self.register_hotel(
            second_client, "Hotel ID Second", "hotel-id-second",
            "17 Market Road", "Abuja", "Federal Capital Territory",
        )
        with self.app_module.app.app_context():
            first_number = self.app_module.hotel_details(first_id)["hotel_number"]
            second_number = self.app_module.hotel_details(second_id)["hotel_number"]
        self.assertEqual(second_number, first_number + 1)

    def test_signup_rejects_unissued_and_already_used_hotel_ids(self):
        invalid_client = self.app_module.app.test_client()
        invalid_response = invalid_client.post(
            "/signup/manager",
            data=self.hotel_registration_data(
                "Unissued ID Hotel", "unissued",
                "HOTEL-9999", "19 Market Road", "Lagos", "Lagos",
            ),
        )
        self.assertEqual(invalid_response.status_code, 200)
        self.assertIn(b"invalid or has already been used", invalid_response.data)

        registration_id = self.issue_hotel_registration_id()
        first_client = self.app_module.app.test_client()
        first_hotel_id = self.register_hotel(
            first_client, "Used ID Hotel", "used-id",
            "20 Market Road", "Lagos", "Lagos", registration_id,
        )

        second_client = self.app_module.app.test_client()
        duplicate_response = second_client.post(
            "/signup/manager",
            data=self.hotel_registration_data(
                "Duplicate ID Hotel", "duplicate-id", registration_id,
                "21 Market Road", "Lagos", "Lagos",
            ),
        )
        self.assertEqual(duplicate_response.status_code, 200)
        self.assertIn(b"has already been used", duplicate_response.data)
        with self.app_module.app.app_context():
            hotel = self.app_module.hotel_details(first_hotel_id)
            registration = self.app_module.get_db().execute(
                """SELECT hotel_id, redeemed_at FROM hotel_registration_codes
                WHERE hotel_number = ?""",
                (hotel["hotel_number"],),
            ).fetchone()
            duplicate_count = self.app_module.get_db().execute(
                "SELECT COUNT(*) FROM hotels WHERE name = 'Duplicate ID Hotel'"
            ).fetchone()[0]
        self.assertEqual(registration["hotel_id"], first_hotel_id)
        self.assertIsNotNone(registration["redeemed_at"])
        self.assertEqual(duplicate_count, 0)

    def test_expired_legacy_subscription_does_not_block_staff_access(self):
        client = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            client, "Legacy Expired Hotel", "legacy-expired",
            "18 Market Road", "Lagos", "Lagos",
        )
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                """INSERT INTO hotel_subscriptions
                (hotel_id, plan, status, trial_ends_at, updated_at)
                VALUES (?, 'trial', 'expired', '2000-01-01T00:00:00+00:00', ?)""",
                (hotel_id, self.app_module.now_iso()),
            )
            db.commit()

        public_directory = self.app_module.app.test_client().get("/book-legacy")
        self.assertNotIn(b"Legacy Expired Hotel", public_directory.data)
        for role in ("manager", "director", "reception"):
            with self.subTest(role=role):
                with client.session_transaction() as current_session:
                    current_session["user_role"] = role
                    current_session["hotel_id"] = hotel_id
                response = client.get(f"/workspace/{role}/dashboard")
                self.assertEqual(response.status_code, 200)

        with client.session_transaction() as current_session:
            current_session["user_role"] = "manager"
        billing_redirect = client.get("/billing")
        self.assertEqual(billing_redirect.status_code, 302)
        self.assertIn(
            "/workspace/manager/dashboard",
            billing_redirect.headers["Location"],
        )

    def test_flutter_public_api_search_room_and_booking_flow(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Flutter API Hotel", "flutter-api",
            "15 Market Road", "Flutter City", "Lagos",
        )
        self.configure_online_booking(
            manager, hotel_id, "API Suite", 75000
        )
        today = date.today()
        created_at = self.app_module.now_iso()
        event_rows = [
            (
                f"{hotel_id}-featured-event",
                hotel_id,
                "Featured Hotel Event",
                "The event shown on the homepage.",
                "https://example.com/featured-event.jpg",
                "https://example.com/featured-event",
                (today + timedelta(days=10)).isoformat(),
                (today + timedelta(days=11)).isoformat(),
                1,
                created_at,
                created_at,
            ),
            (
                f"{hotel_id}-later-event",
                hotel_id,
                "Later Hotel Event",
                "A later event.",
                "",
                "",
                (today + timedelta(days=20)).isoformat(),
                (today + timedelta(days=21)).isoformat(),
                1,
                created_at,
                created_at,
            ),
            (
                f"{hotel_id}-past-event",
                hotel_id,
                "Past Hotel Event",
                "An event that has already ended.",
                "",
                "",
                (today - timedelta(days=10)).isoformat(),
                (today - timedelta(days=9)).isoformat(),
                1,
                created_at,
                created_at,
            ),
        ]
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.executemany(
                """INSERT INTO hotel_events
                (id, hotel_id, title, description, image_url, read_more_url,
                 start_date, end_date, premium_packages_json, is_active,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, ?, ?)""",
                event_rows,
            )
            db.commit()
        hotel_description = "A quiet city hotel with breakfast and secure parking."
        profile_save = manager.post(
            "/workspace/manager/online-settings",
            data={
                "action": "hotel_profile",
                "description": hotel_description,
            },
        )
        self.assertEqual(profile_save.status_code, 302)
        profile_page = manager.get("/workspace/manager/online-settings")
        self.assertIn(hotel_description.encode(), profile_page.data)
        photo_upload = manager.post(
            "/hotel/profile/photos",
            data={
                "photos": (
                    BytesIO(b"\x89PNG\r\n\x1a\nhotel profile photo"),
                    "hotel-profile.png",
                    "image/png",
                ),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(photo_upload.status_code, 302)
        profile_page = manager.get("/workspace/manager/online-settings")
        self.assertNotIn(b"Flutter API Hotel photo 1", profile_page.data)
        photo_upload = manager.post(
            "/hotel/profile/photos",
            data={
                "photos": (
                    BytesIO(b"\x89PNG\r\n\x1a\nsecond hotel profile photo"),
                    "hotel-profile-second.png",
                    "image/png",
                ),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(photo_upload.status_code, 302)
        profile_page = manager.get("/workspace/manager/online-settings")
        self.assertNotIn(b"hotel-photo-gallery", profile_page.data)
        self.assertIn(b"Post hotel advert video", profile_page.data)
        self.assertIn(b'name="video"', profile_page.data)
        with self.app_module.app.app_context():
            saved_photos = self.app_module.hotel_photo_paths(
                self.app_module.hotel_details(hotel_id)
            )
        self.assertEqual(len(saved_photos), 2)
        self.assertTrue(all(
            (self.app_module.ROOM_PHOTO_DIRECTORY / photo_path).is_file()
            for photo_path in saved_photos
        ))
        with self.app_module.app.test_request_context():
            self.app_module.session["hotel_id"] = hotel_id
            with self.assertRaisesRegex(ValueError, "Add no more than 3 more"):
                self.app_module.save_hotel_photos([
                    FileStorage(
                        stream=BytesIO(b"\x89PNG\r\n\x1a\nextra photo"),
                        filename=f"extra-hotel-photo-{index}.png",
                        content_type="image/png",
                    )
                    for index in range(4)
                ])
            self.assertEqual(
                self.app_module.hotel_photo_paths(
                    self.app_module.hotel_details(hotel_id)
                ),
                saved_photos,
            )
        with patch.object(
            self.app_module, "_video_container_duration_seconds", return_value=45
        ):
            video_upload = manager.post(
                "/hotel/profile/advert-video",
                data={
                    "video": (
                        BytesIO(b"valid hotel advert video content"),
                        "hotel-advert.mp4",
                        "video/mp4",
                    ),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(video_upload.status_code, 302)
        profile_page = manager.get("/workspace/manager/online-settings")
        self.assertIn(b"hotel-advert-video-preview", profile_page.data)
        self.assertNotIn(b"Flutter API Hotel photo 1", profile_page.data)
        with self.app_module.app.app_context():
            saved_video_path = self.app_module.hotel_details(hotel_id)[
                "advert_video_path"
            ]
        self.assertTrue(saved_video_path.startswith(f"{hotel_id}/"))
        self.assertTrue(
            (self.app_module.ROOM_PHOTO_DIRECTORY / saved_video_path).is_file()
        )
        with patch.object(
            self.app_module, "_video_container_duration_seconds", return_value=60
        ):
            replacement_video = manager.post(
                "/hotel/profile/advert-video",
                data={
                    "video": (
                        BytesIO(b"replacement hotel advert video content"),
                        "hotel-advert-replacement.mov",
                        "video/quicktime",
                    ),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(replacement_video.status_code, 302)
        self.assertFalse(
            (self.app_module.ROOM_PHOTO_DIRECTORY / saved_video_path).exists()
        )
        with self.app_module.app.app_context():
            saved_video_path = self.app_module.hotel_details(hotel_id)[
                "advert_video_path"
            ]
        self.assertTrue(saved_video_path.endswith(".mov"))
        unavailable_manager = self.app_module.app.test_client()
        unavailable_hotel_id = self.register_hotel(
            unavailable_manager, "Flutter No Vacancy Hotel",
            "flutter-no-vacancy", "17 Market Road", "Flutter City", "Lagos",
        )
        self.configure_online_booking(
            unavailable_manager, unavailable_hotel_id, "Unavailable Suite", 68000
        )
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                """UPDATE rooms SET status = 'available'
                WHERE hotel_id = ? AND number = '101'""",
                (hotel_id,),
            )
            db.execute(
                """UPDATE rooms SET status = 'unavailable'
                WHERE hotel_id = ? AND number = '101'""",
                (unavailable_hotel_id,),
            )
            db.execute(
                """INSERT INTO rooms
                (number, hotel_id, name, beds, rate, status)
                VALUES ('102', ?, 'Premium Suite', 2, 95000, 'available')""",
                (hotel_id,),
            )
            db.execute(
                """INSERT INTO online_room_listings
                (hotel_id, room_number, description, photo_path, enabled, updated_at)
                VALUES (?, '102', 'Premium room', ?, 1, ?)""",
                (
                    hotel_id, f"{hotel_id}/{'b' * 32}.jpg",
                    self.app_module.now_iso(),
                ),
            )
            db.execute(
                """INSERT INTO rooms
                (number, hotel_id, name, beds, rate, status)
                VALUES ('103', ?, 'Video-only room', 1, 84000, 'Available')""",
                (hotel_id,),
            )
            db.execute(
                """INSERT INTO online_room_listings
                (hotel_id, room_number, description, photo_path, photo_paths,
                 video_path, enabled, updated_at)
                VALUES (?, '103', 'Video-only room', '', '[]', ?, 1, ?)""",
                (
                    hotel_id, f"{hotel_id}/{'c' * 32}.mp4",
                    self.app_module.now_iso(),
                ),
            )
            for room_number, status in (
                ("104", "booked"),
                ("105", "occupied"),
                ("106", "cleaning"),
                ("107", "unavailable"),
            ):
                db.execute(
                    """INSERT INTO rooms
                    (number, hotel_id, name, beds, rate, status)
                    VALUES (?, ?, 'Unavailable room', 1, 80000, ?)""",
                    (room_number, hotel_id, status),
                )
                db.execute(
                    """INSERT INTO online_room_listings
                    (hotel_id, room_number, description, photo_path, enabled,
                     updated_at)
                    VALUES (?, ?, 'Unavailable room', ?, 1, ?)""",
                    (
                        hotel_id, room_number,
                        f"{hotel_id}/{room_number * 8}.jpg",
                        self.app_module.now_iso(),
                    ),
                )
            db.commit()
        guest = self.app_module.app.test_client()
        config_response = guest.get("/api/public/config")
        self.assertEqual(config_response.status_code, 200)
        self.assertIn(
            "Lagos",
            config_response.get_json()["states"],
        )
        self.assertIn(
            "10000-50000",
            {
                price_range["key"]
                for price_range in config_response.get_json()["price_ranges"]
            },
        )

        check_in = (date.today() + timedelta(days=4)).isoformat()
        check_out = (date.today() + timedelta(days=5)).isoformat()
        hotel_directory = guest.get("/book-legacy", query_string={
            "check_in": check_in,
            "check_out": check_out,
            "city": "flutter",
        })
        self.assertEqual(hotel_directory.status_code, 200)
        self.assertIn(b"Flutter API Hotel", hotel_directory.data)
        self.assertIn(f"/room-videos/{hotel_id}/".encode(), hotel_directory.data)
        self.assertNotIn(b"hotel-photo-gallery", hotel_directory.data)
        self.assertNotIn(b"Flutter No Vacancy Hotel", hotel_directory.data)
        with patch.object(
            self.app_module,
            "expire_online_booking_holds",
            wraps=self.app_module.expire_online_booking_holds,
        ) as expire_holds:
            hotels_response = guest.get("/api/public/hotels", query_string={
                "check_in": check_in,
                "check_out": check_out,
                "city": "flutter",
            })
        self.assertEqual(expire_holds.call_count, 1)
        self.assertEqual(hotels_response.status_code, 200)
        self.assertEqual(
            hotels_response.headers["Access-Control-Allow-Origin"], "*"
        )
        self.assertEqual(hotels_response.headers["Cache-Control"], "no-store")
        hotels = hotels_response.get_json()["hotels"]
        self.assertEqual(len(hotels), 1)
        self.assertEqual(hotels[0]["id"], hotel_id)
        hotel_result = hotels[0]
        self.assertTrue(hotel_result["slug"].startswith("flutter-api-hotel"))
        self.assertEqual(hotel_result["description"], hotel_description)
        self.assertEqual(len(hotel_result["photo_urls"]), 2)
        self.assertTrue(all(
            photo_url.startswith(f"http://localhost/room-photos/{hotel_id}/")
            for photo_url in hotel_result["photo_urls"]
        ))
        self.assertNotIn("photo_paths", hotel_result)
        self.assertEqual(hotel_result["available_room_count"], 3)
        self.assertEqual(
            hotel_result["cover_photo_url"], hotel_result["photo_urls"][0]
        )
        self.assertIn(f"/room-videos/{hotel_id}/", hotel_result["video_url"])
        events_response = guest.get(
            f"/api/public/hotels/{hotel_result['slug']}/events"
        )
        self.assertEqual(events_response.status_code, 200)
        self.assertEqual(
            hotel_result["upcoming_event"],
            events_response.get_json()["events"][0],
        )
        self.assertEqual(
            hotel_result["upcoming_event"]["id"],
            f"{hotel_id}-featured-event",
        )
        event_names_response = guest.get("/api/public/hotel-event-names")
        self.assertEqual(event_names_response.status_code, 200)
        self.assertIn(
            "Featured Hotel Event",
            event_names_response.get_json()["event_names"],
        )
        event_search_response = guest.get(
            "/api/public/hotels",
            query_string={
                "check_in": check_in,
                "check_out": check_out,
                "event_name": "featured hotel event",
            },
        )
        self.assertEqual(event_search_response.status_code, 200)
        self.assertEqual(
            [hotel["slug"] for hotel in event_search_response.get_json()["hotels"]],
            [hotel_result["slug"]],
        )

        rooms_response = guest.get(
            f"/api/public/hotels/{hotel_result['slug']}/rooms",
            query_string={
                "check_in": check_in,
                "check_out": check_out,
            },
        )
        self.assertEqual(rooms_response.status_code, 200)
        self.assertEqual(rooms_response.headers["Cache-Control"], "no-store")
        room_results = rooms_response.get_json()["rooms"]
        self.assertEqual(
            {room["number"] for room in room_results}, {"101", "102", "103"}
        )
        self.assertEqual(
            {room["type"] for room in room_results},
            {"API Suite", "Premium Suite", "Video-only room"},
        )
        room_result = next(
            room for room in room_results if room["number"] == "101"
        )
        self.assertEqual(room_result["type"], "API Suite")
        self.assertEqual(room_result["rate"], 75000)
        video_room = next(
            room for room in room_results if room["number"] == "103"
        )
        self.assertEqual(video_room["photo_urls"], [])
        self.assertTrue(video_room["video_url"])

        with patch.object(
            self.app_module, "send_reception_booking_email"
        ) as send_reception_email:
            response = guest.post(
                "/api/public/bookings",
                json={
                    "hotel_id": hotel_id,
                    "hotel_slug": hotel_result["slug"],
                    "room_number": room_result["number"],
                    "check_in": check_in,
                    "check_out": check_out,
                    "guest_name": "Flutter Guest",
                    "email": "flutter-guest@example.com",
                    "phone": "08000000000",
                },
            )
        self.assertEqual(response.status_code, 201)
        booking_result = response.get_json()["booking"]
        self.assertEqual(booking_result["hotel_name"], "Flutter API Hotel")
        self.assertEqual(booking_result["amount"], 75000)
        self.assertTrue(
            booking_result["checkout_url"].startswith(
                "https://checkout.paystack.com/"
            )
        )
        self.assertTrue(booking_result["push_token"])
        self.assertIn("push_public_key", booking_result)
        self.assertNotIn("bank_name", booking_result)
        with patch.object(self.app_module, "send_reception_booking_email"):
            unavailable_date_response = guest.post(
                "/api/public/bookings",
                json={
                    "hotel_id": hotel_id,
                    "hotel_slug": hotel_result["slug"],
                    "room_number": room_result["number"],
                    "check_in": check_in,
                    "check_out": check_out,
                    "guest_name": "Second Flutter Guest",
                    "email": "second-flutter-guest@example.com",
                    "phone": "08000000001",
                },
            )
            video_only_response = guest.post(
                "/api/public/bookings",
                json={
                    "hotel_id": hotel_id,
                    "hotel_slug": hotel_result["slug"],
                    "room_number": video_room["number"],
                    "check_in": check_in,
                    "check_out": check_out,
                    "guest_name": "Video Flutter Guest",
                    "email": "video-flutter-guest@example.com",
                    "phone": "08000000002",
                },
            )
        self.assertEqual(unavailable_date_response.status_code, 409)
        self.assertIn(
            "no longer available for the selected dates",
            unavailable_date_response.get_json()["error"],
        )
        self.assertEqual(video_only_response.status_code, 201)
        self.assertEqual(
            video_only_response.get_json()["booking"]["room_number"], "103"
        )
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                """INSERT INTO reservations
                (hotel_id, guest_name, email, phone, room_number, check_in,
                 check_out, amount, amount_paid, payment_method, payment_status,
                 status, created_at, booking_source, hold_expires_at)
                VALUES (?, 'Reception Guest', 'reception@example.com',
                '08000000003', '102', ?, ?, 95000, 0, 'Transfer', 'pending',
                'pending_payment', ?, 'online', ?)""",
                (
                    hotel_id, check_in, check_out, self.app_module.now_iso(),
                    (
                        datetime.now().astimezone() + timedelta(minutes=30)
                    ).isoformat(),
                ),
            )
            db.commit()
        held_room_response = guest.get(
            f"/api/public/hotels/{hotel_result['slug']}/rooms",
            query_string={"check_in": check_in, "check_out": check_out},
        )
        self.assertEqual(held_room_response.status_code, 200)
        self.assertEqual(
            {room["number"] for room in held_room_response.get_json()["rooms"]},
            set(),
        )
        pending_status = guest.get(
            "/api/public/booking-status",
            query_string={"token": booking_result["push_token"]},
        )
        self.assertEqual(pending_status.status_code, 200)
        self.assertFalse(pending_status.get_json()["booking_approved"])
        self.assertEqual(pending_status.get_json()["status"], "pending")
        self.assertFalse(pending_status.get_json()["payment_received"])
        self.assertFalse(pending_status.get_json()["receipt_url"])
        with patch.dict(
            "os.environ", {"HAIDWARE_CONTROLLER_WHATSAPP": "+2348012345678"}
        ):
            with self.app_module.app.app_context():
                payment_reference = self.app_module.hotel_booking_payment_for_reservation(
                    booking_result["reference"], hotel_id
                )["reference"]
            payment = self.app_module.app.test_client().get(
                "/paystack/hotel-booking/callback",
                query_string={"reference": payment_reference},
            )
            self.assertEqual(payment.status_code, 302)
            self.assertIn(
                "/booking/payment-return",
                payment.headers["Location"],
            )
            paid_status = guest.get(
                "/api/public/booking-status",
                query_string={"token": booking_result["push_token"]},
            )
        self.assertTrue(paid_status.get_json()["payment_received"])
        self.assertTrue(
            paid_status.get_json()["controller_whatsapp_url"].startswith(
                "https://wa.me/2348012345678?"
            )
        )

        with (
            patch.object(self.app_module, "VAPID_PUBLIC_KEY", "test-public-key"),
            patch.object(self.app_module, "VAPID_PRIVATE_KEY", "test-private-key"),
            patch.object(self.app_module, "webpush", return_value={}) as send_push,
        ):
            subscription_response = guest.post(
                "/api/public/push-subscriptions",
                json={
                    "token": booking_result["push_token"],
                    "subscription": {
                        "endpoint": "https://push.example.test/subscription/42",
                        "keys": {"p256dh": "public-key", "auth": "auth-key"},
                    },
                },
            )
            self.assertEqual(subscription_response.status_code, 201)
            self.assertTrue(subscription_response.get_json()["enabled"])

            unapproved_receipt_token = self.app_module.URLSafeTimedSerializer(
                self.app_module.app.config["SECRET_KEY"],
                salt="public-booking-receipt",
            ).dumps({
                "reservation_id": booking_result["reference"],
                "hotel_id": hotel_id,
            })
            unapproved_receipt = guest.get(
                "/booking/receipt",
                query_string={"token": unapproved_receipt_token},
            )
            self.assertEqual(unapproved_receipt.status_code, 404)

            reception = self.app_module.app.test_client()
            reception_login = reception.post("/login/reception", data={
                "username": "reception-flutter-api",
                "password": "ReceptionPass123!",
            })
            self.assertEqual(reception_login.status_code, 302)
            approval = reception.post(
                f"/online-bookings/{booking_result['reference']}/confirm"
            )
            self.assertEqual(approval.status_code, 302)
            send_push.assert_called_once()
            approved_status = guest.get(
                "/api/public/booking-status",
                query_string={"token": booking_result["push_token"]},
            )
            self.assertEqual(approved_status.status_code, 200)
            self.assertTrue(approved_status.get_json()["booking_approved"])
            self.assertEqual(approved_status.get_json()["status"], "approved")
            self.assertTrue(approved_status.get_json()["notification_sent"])
            status_receipt_url = urlparse(approved_status.get_json()["receipt_url"])
            self.assertEqual(status_receipt_url.path, "/booking/receipt")
            status_receipt = guest.get(
                status_receipt_url.path + "?" + status_receipt_url.query
            )
            self.assertEqual(status_receipt.status_code, 200)
            self.assertIn(b"data:image/svg+xml;base64,", status_receipt.data)
            self.assertIn(b"Print / Save as PDF", status_receipt.data)
            notification = json.loads(send_push.call_args.kwargs["data"])
            self.assertEqual(notification["title"], "Booking approved")
            self.assertIn(booking_result["reference"], notification["body"])
            receipt_url = urlparse(notification["url"])
            receipt = guest.get(receipt_url.path + "?" + receipt_url.query)
            self.assertEqual(receipt.status_code, 200)
            self.assertIn(b"Your booking receipt", receipt.data)
            self.assertIn(b"Payment verified", receipt.data)

            late_subscription = guest.post(
                "/api/public/push-subscriptions",
                json={
                    "token": booking_result["push_token"],
                    "subscription": {
                        "endpoint": "https://push.example.test/subscription/late",
                        "keys": {"p256dh": "public-key", "auth": "auth-key"},
                    },
                },
            )
            self.assertEqual(late_subscription.status_code, 201)
            self.assertTrue(late_subscription.get_json()["booking_approved"])
            self.assertTrue(late_subscription.get_json()["notification_sent"])
            self.assertEqual(send_push.call_count, 2)
            self.assertEqual(
                json.loads(send_push.call_args.kwargs["data"])["title"],
                "Booking approved",
            )
            self.assertEqual(
                send_push.call_args.kwargs["subscription_info"]["endpoint"],
                "https://push.example.test/subscription/late",
            )

        with self.app_module.app.app_context():
            saved_subscription = self.app_module.get_db().execute(
                """SELECT notified_at FROM web_push_subscriptions
                WHERE reservation_id = ?""",
                (booking_result["reference"],),
            ).fetchone()
            self.assertIsNotNone(saved_subscription["notified_at"])
        send_reception_email.assert_called_once()

    def test_booking_receipt_page_loads_supabase_details_and_qr(self):
        reservation_query = Mock()
        hotel_query = Mock()
        room_query = Mock()
        for query in (reservation_query, hotel_query, room_query):
            query.select.return_value = query
            query.eq.return_value = query
            query.limit.return_value = query
        reservation_query.execute.return_value.data = [{
            "id": "booking-123",
            "hotel_id": "hotel-123",
            "guest_name": "Receipt Guest",
            "room_number": "101",
            "check_in": "2026-12-10",
            "check_out": "2026-12-11",
            "amount": 128000,
            "amount_paid": 128000,
            "payment_method": "Paystack",
            "payment_status": "paid",
            "status": "booked",
        }]
        hotel_query.execute.return_value.data = [{"name": "Receipt Hotel"}]
        room_query.execute.return_value.data = [{"name": "Receipt Suite"}]
        client = Mock()
        client.table.side_effect = lambda table_name: {
            "reservations": reservation_query,
            "hotels": hotel_query,
            "rooms": room_query,
        }[table_name]
        token = self.app_module.URLSafeTimedSerializer(
            self.app_module.app.config["SECRET_KEY"],
            salt="public-booking-receipt",
        ).dumps({
            "reservation_id": "booking-123",
            "hotel_id": "hotel-123",
        })
        with (
            patch.object(self.app_module, "SUPABASE_ENABLED", True),
            patch.object(
                self.app_module, "get_supabase_admin", return_value=client
            ),
        ):
            response = self.app_module.app.test_client().get(
                "/booking/receipt",
                query_string={"token": token},
            )
            pdf_response = self.app_module.app.test_client().get(
                "/booking/receipt.pdf",
                query_string={"token": token},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Receipt Guest", response.data)
        self.assertIn(b"data:image/svg+xml;base64,", response.data)
        self.assertIn(b"booking/receipt.pdf?token=", response.data)
        self.assertIn(b"Print / Save as PDF", response.data)
        reservation_query.eq.assert_any_call("payment_status", "paid")
        self.assertEqual(pdf_response.status_code, 200)
        self.assertEqual(pdf_response.mimetype, "application/pdf")
        self.assertTrue(pdf_response.data.startswith(b"%PDF-"))

    def test_shared_hotel_link_loads_hotel_even_when_no_rooms_are_available(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Shared Hotel", "shared-hotel",
            "1 Main Road", "Lagos", "Lagos",
        )
        self.configure_online_booking(manager, hotel_id, "Shared Suite", 50000)
        with self.app_module.app.app_context():
            self.app_module.get_db().execute(
                """UPDATE rooms SET status = 'unavailable'
                WHERE hotel_id = ? AND number = '101'""",
                (hotel_id,),
            )
            self.app_module.get_db().commit()
            hotel_slug = self.app_module.hotel_details(hotel_id)["slug"]

        check_in = date.today() + timedelta(days=1)
        check_out = check_in + timedelta(days=1)
        guest = self.app_module.app.test_client()
        hotel_response = guest.get(
            "/api/public/hotels",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
                "hotel": hotel_slug,
            },
        )
        self.assertEqual(hotel_response.status_code, 200)
        self.assertEqual(len(hotel_response.json["hotels"]), 1)
        self.assertEqual(hotel_response.json["hotels"][0]["slug"], hotel_slug)
        self.assertEqual(
            hotel_response.json["hotels"][0]["available_room_count"], 0
        )
        self.assertIsNone(hotel_response.json["hotels"][0]["lowest_rate"])

        hotel_page_response = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
            },
        )
        self.assertEqual(hotel_page_response.status_code, 200)
        self.assertEqual(hotel_page_response.json["hotel"]["slug"], hotel_slug)
        self.assertEqual(hotel_page_response.json["rooms"], [])

    def test_command_center_reports_hotel_and_apartment_listing_traffic(self):
        hotel_id = "traffic-hotel-test-id"
        second_hotel_id = "traffic-second-hotel-test-id"
        apartment_id = "traffic-apartment-test-id"

        def cleanup_traffic_fixtures():
            with self.app_module.app.app_context():
                db = self.app_module.get_db()
                db.execute(
                    """DELETE FROM listing_view_events
                    WHERE listing_id IN (?, ?, ?)""",
                    (hotel_id, second_hotel_id, apartment_id),
                )
                db.execute(
                    "DELETE FROM shortlet_listings WHERE id = ?",
                    (apartment_id,),
                )
                db.execute(
                    "DELETE FROM hotels WHERE id IN (?, ?)",
                    (hotel_id, second_hotel_id),
                )
                db.commit()

        self.addCleanup(cleanup_traffic_fixtures)
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute("DELETE FROM listing_view_events")
            db.execute(
                """INSERT INTO hotels
                (id, hotel_number, name, slug, city, state, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                (
                    hotel_id, 9999999, "Traffic Test Hotel",
                    "traffic-test-hotel", "Lagos", "Lagos",
                    self.app_module.now_iso(),
                ),
            )
            db.execute(
                """INSERT INTO hotels
                (id, hotel_number, name, slug, city, state, is_active, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 1, ?)""",
                (
                    second_hotel_id, 9999998, "Traffic Second Hotel",
                    "traffic-second-hotel", "Abuja", "FCT",
                    self.app_module.now_iso(),
                ),
            )
            db.execute(
                """INSERT INTO shortlet_listings
                (id, slug, title, city, state, nightly_rate,
                manager_whatsapp, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 'published', ?, ?)""",
                (
                    apartment_id, "traffic-test-apartment",
                    "Traffic Test Apartment", "Abuja", "FCT", 50000,
                    "+2348012345678", self.app_module.now_iso(),
                    self.app_module.now_iso(),
                ),
            )
            db.commit()

        guest = self.app_module.app.test_client()
        hotel_view = guest.post(
            "/api/public/listing-views",
            json={"listing_type": "hotel", "slug": "traffic-test-hotel"},
        )
        self.assertEqual(hotel_view.status_code, 200)
        self.assertTrue(hotel_view.json["recorded"])
        visitor_token = hotel_view.headers["Set-Cookie"].split(";", 1)[0].split("=", 1)[1]
        second_hotel_view = guest.post(
            "/api/public/listing-views",
            json={"listing_type": "hotel", "slug": "traffic-test-hotel"},
        )
        other_hotel_view = guest.post(
            "/api/public/listing-views",
            json={
                "listing_type": "hotel",
                "slug": "traffic-second-hotel",
            },
        )
        apartment_view = guest.post(
            "/api/public/listing-views",
            json={
                "listing_type": "apartment",
                "slug": "traffic-test-apartment",
            },
        )
        self.assertEqual(second_hotel_view.status_code, 200)
        self.assertEqual(other_hotel_view.status_code, 200)
        self.assertEqual(apartment_view.status_code, 200)

        with self.app_module.app.app_context():
            event_rows = self.app_module.get_db().execute(
                """SELECT listing_type, listing_id, COUNT(*) AS views,
                COUNT(DISTINCT visitor_hash) AS visitors,
                MIN(visitor_hash) AS visitor_hash
                FROM listing_view_events
                GROUP BY listing_type, listing_id"""
            ).fetchall()
        events = {
            (row["listing_type"], row["listing_id"]): dict(row)
            for row in event_rows
        }
        hotel_event = events[("hotel", hotel_id)]
        apartment_event = events[("apartment", apartment_id)]
        self.assertEqual(hotel_event["views"], 2)
        self.assertEqual(hotel_event["visitors"], 1)
        self.assertEqual(events[("hotel", second_hotel_id)]["views"], 1)
        self.assertEqual(apartment_event["views"], 1)
        self.assertEqual(apartment_event["visitors"], 1)
        self.assertNotEqual(hotel_event["visitor_hash"], visitor_token)

        staff = self.app_module.app.test_client()
        with staff.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        excluded_view = staff.post(
            "/api/public/listing-views",
            json={"listing_type": "hotel", "slug": "traffic-test-hotel"},
        )
        self.assertEqual(excluded_view.status_code, 200)
        self.assertFalse(excluded_view.json["recorded"])

        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        dashboard = controller.get("/commandcenter/traffic")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Hotel and apartment traffic", dashboard.data)
        self.assertIn(b"Traffic Test Hotel", dashboard.data)
        self.assertIn(b"Traffic Test Apartment", dashboard.data)
        self.assertIn(b"3 / 1", dashboard.data)
        self.assertIn(b"2 / 1", dashboard.data)
        self.assertIn(b"1 / 1", dashboard.data)

    def test_listing_traffic_rejects_unavailable_or_invalid_listings(self):
        guest = self.app_module.app.test_client()
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute("DELETE FROM listing_view_events")
            db.commit()
        invalid_type = guest.post(
            "/api/public/listing-views",
            json={"listing_type": "rental", "slug": "not-a-listing"},
        )
        missing_listing = guest.post(
            "/api/public/listing-views",
            json={"listing_type": "hotel", "slug": "not-a-listing"},
        )
        self.assertEqual(invalid_type.status_code, 400)
        self.assertEqual(missing_listing.status_code, 404)
        with self.app_module.app.app_context():
            event_count = self.app_module.get_db().execute(
                "SELECT COUNT(*) FROM listing_view_events"
            ).fetchone()[0]
        self.assertEqual(event_count, 0)

    def test_listing_traffic_aggregates_each_reporting_window(self):
        listing_id = "traffic-window-test-id"

        def cleanup_window_events():
            with self.app_module.app.app_context():
                db = self.app_module.get_db()
                db.execute(
                    "DELETE FROM listing_view_events WHERE listing_id = ?",
                    (listing_id,),
                )
                db.commit()

        self.addCleanup(cleanup_window_events)
        now = datetime.now(timezone.utc)
        events = [
            (now, "a" * 64),
            (now, "a" * 64),
            (now - timedelta(days=6), "a" * 64),
            (now - timedelta(days=8), "b" * 64),
            (now - timedelta(days=31), "c" * 64),
        ]
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                "DELETE FROM listing_view_events WHERE listing_id = ?",
                (listing_id,),
            )
            db.executemany(
                """INSERT INTO listing_view_events
                (listing_type, listing_id, visitor_hash, created_at)
                VALUES ('hotel', ?, ?, ?)""",
                [
                    (listing_id, visitor_hash, created_at.isoformat())
                    for created_at, visitor_hash in events
                ],
            )
            db.commit()
            rows = self.app_module.command_center_listing_traffic()

        listing_stats = next(
            row for row in rows
            if row["listing_type"] == "hotel"
            and row["listing_id"] == listing_id
        )
        self.assertEqual(listing_stats["views_all_time"], 5)
        self.assertEqual(listing_stats["visitors_all_time"], 3)
        self.assertEqual(listing_stats["views_today"], 2)
        self.assertEqual(listing_stats["visitors_today"], 1)
        self.assertEqual(listing_stats["views_7_days"], 3)
        self.assertEqual(listing_stats["visitors_7_days"], 1)
        self.assertEqual(listing_stats["views_30_days"], 4)
        self.assertEqual(listing_stats["visitors_30_days"], 2)

    def test_command_center_hotel_discount_controls_booking_price(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Discount Test Hotel", "discount",
            "1 Main Road", "Lagos", "Lagos",
        )
        self.configure_online_booking(
            manager, hotel_id, "Discount Suite", 50000
        )
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                "UPDATE rooms SET status = 'available' WHERE hotel_id = ? AND number = '101'",
                (hotel_id,),
            )
            db.commit()

        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        dashboard = controller.get("/commandcenter/pricing")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Hotel booking pricing", dashboard.data)
        with controller.session_transaction() as current_session:
            csrf_token = current_session["controller_csrf_token"]

        today = date.today()
        discount_response = controller.post(
            f"/commandcenter/hotels/{hotel_id}/discount",
            data={
                "csrf_token": csrf_token,
                "discount_percent": "5",
                "discount_start_date": today.isoformat(),
                "discount_end_date": today.isoformat(),
            },
        )
        self.assertEqual(discount_response.status_code, 302)

        check_in = today + timedelta(days=4)
        check_out = check_in + timedelta(days=1)
        guest = self.app_module.app.test_client()
        hotel_response = guest.get(
            "/api/public/hotels",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
            },
        )
        self.assertEqual(hotel_response.status_code, 200)
        hotel_result = next(
            item for item in hotel_response.get_json()["hotels"]
            if item["id"] == hotel_id
        )
        self.assertEqual(hotel_result["lowest_rate"], 47500)
        self.assertEqual(hotel_result["lowest_original_rate"], 50000)
        self.assertEqual(hotel_result["discount_percent"], 5)
        hotel_slug = hotel_result["slug"]

        rooms_response = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
            },
        )
        self.assertEqual(rooms_response.status_code, 200)
        room = rooms_response.get_json()["rooms"][0]
        self.assertEqual(room["original_rate"], 50000)
        self.assertEqual(room["rate"], 47500)
        self.assertEqual(room["discount_percent"], 5)

        with patch.object(self.app_module, "send_reception_booking_email"):
            booking_response = guest.post(
                "/api/public/bookings",
                json={
                    "hotel_id": hotel_id,
                    "hotel_slug": hotel_slug,
                    "room_number": "101",
                    "check_in": check_in.isoformat(),
                    "check_out": check_out.isoformat(),
                    "guest_name": "Discount Guest",
                    "email": "discount-guest@example.com",
                    "phone": "08000000000",
                },
            )
        self.assertEqual(booking_response.status_code, 201)
        self.assertEqual(
            booking_response.get_json()["booking"]["amount"], 47500
        )
        with self.app_module.app.app_context():
            booking = self.app_module.get_db().execute(
                "SELECT amount FROM reservations WHERE hotel_id = ? AND guest_name = ?",
                (hotel_id, "Discount Guest"),
            ).fetchone()
            self.assertEqual(booking["amount"], 47500)

            yesterday = (today - timedelta(days=1)).isoformat()
            self.app_module.get_db().execute(
                """UPDATE hotels SET discount_start_date = ?,
                discount_end_date = ? WHERE id = ?""",
                (yesterday, yesterday, hotel_id),
            )
            self.app_module.get_db().commit()
        later_check_in = today + timedelta(days=8)
        after_expiry = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": later_check_in.isoformat(),
                "check_out": (later_check_in + timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(after_expiry.status_code, 200)
        self.assertEqual(after_expiry.get_json()["rooms"][0]["rate"], 50000)

        cancel_response = controller.post(
            f"/commandcenter/hotels/{hotel_id}/discount/cancel",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(cancel_response.status_code, 302)
        with self.app_module.app.app_context():
            cancelled_at = self.app_module.get_db().execute(
                "SELECT discount_cancelled_at FROM hotels WHERE id = ?",
                (hotel_id,),
            ).fetchone()["discount_cancelled_at"]
            self.assertIsNotNone(cancelled_at)

    def test_public_hotel_event_permalink_is_indexable(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Search Results Hotel", "search-event",
            "1 Main Road", "Lagos", "Lagos",
        )
        today = date.today()
        event_id = "search-results-event"
        timestamp = self.app_module.now_iso()
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            hotel = db.execute(
                "SELECT slug FROM hotels WHERE id = ?", (hotel_id,)
            ).fetchone()
            db.execute(
                """INSERT INTO hotel_events
                (id, hotel_id, title, description, image_url, read_more_url,
                 start_date, end_date, premium_packages_json, is_active,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, '[]', 1, ?, ?)""",
                (
                    event_id,
                    hotel_id,
                    "Summer & Sound Festival",
                    "Live music at the Search Results Hotel.",
                    "https://example.com/summer-sound.jpg",
                    "",
                    (today + timedelta(days=14)).isoformat(),
                    (today + timedelta(days=15)).isoformat(),
                    timestamp,
                    timestamp,
                ),
            )
            db.commit()
        with tempfile.TemporaryDirectory() as build_directory:
            build_path = Path(build_directory)
            (build_path / "index.html").write_text(
                '<!doctype html><html><head><meta name="description" '
                'content="NaijaRooms"><title>NaijaRooms</title></head>'
                '<body><script src="flutter_bootstrap.js" async></script>'
                '</body></html>',
                encoding="utf-8",
            )
            with patch.object(
                self.app_module,
                "FLUTTER_WEB_BUILD_DIRECTORY",
                build_path,
            ):
                guest = self.app_module.app.test_client()
                event_path = f"/events/{hotel['slug']}/{event_id}"
                response = guest.get(event_path)
                self.assertEqual(response.status_code, 200)
                document = response.get_data(as_text=True)
                self.assertIn(
                    "<title>Summer &amp; Sound Festival at Search Results Hotel",
                    document,
                )
                self.assertIn('name="description"', document)
                self.assertIn(
                    f'<link rel="canonical" href="http://localhost{event_path}">',
                    document,
                )
                self.assertIn('property="og:title"', document)
                self.assertIn('type="application/ld+json"', document)
                self.assertIn('"@type": "Event"', document)
                self.assertIn("flutter_bootstrap.js", document)

                hotel_path = f"/hotels/{hotel['slug']}"
                hotel_response = guest.get(hotel_path)
                self.assertEqual(hotel_response.status_code, 200)
                hotel_document = hotel_response.get_data(as_text=True)
                self.assertIn(
                    "<title>Search Results Hotel | Upcoming event: "
                    "Summer &amp; Sound Festival | NaijaRooms</title>",
                    hotel_document,
                )
                self.assertIn("Upcoming event: Summer &amp; Sound Festival.", hotel_document)
                self.assertIn('"@type": "Hotel"', hotel_document)
                self.assertIn(
                    f'<link rel="canonical" href="http://localhost{hotel_path}">',
                    hotel_document,
                )

                sitemap = guest.get("/sitemap.xml")
                self.assertEqual(sitemap.status_code, 200)
                self.assertIn(event_path.encode(), sitemap.data)
                self.assertIn(hotel_path.encode(), sitemap.data)
                robots = guest.get("/robots.txt")
                self.assertIn(b"Sitemap: http://localhost/sitemap.xml", robots.data)

    def test_event_partner_fee_requires_controller_selection(self):
        package_form = {
            "package_count": "1",
            "packages[0][name]": "Premium Festival",
            "packages[0][partner_fee]": "12000",
        }
        package = self.app_module.parse_event_packages(package_form)[0]
        self.assertEqual(package["partner_fee"], 0)

        package_form["packages[0][partner_fee_enabled]"] = "1"
        package = self.app_module.parse_event_packages(package_form)[0]
        self.assertEqual(package["partner_fee"], 12000)

    def test_saved_hotel_event_can_replace_or_keep_its_image(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Editable Event Hotel", "editable-event",
            "1 Main Road", "Lagos", "Lagos",
        )
        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        events_page = controller.get("/commandcenter/events")
        self.assertEqual(events_page.status_code, 200)
        self.assertIn(
            b'<label data-partner-fee-field hidden>Guaranteed partner fee',
            events_page.data,
        )
        with controller.session_transaction() as current_session:
            csrf_token = current_session["controller_csrf_token"]

        event_start = date.today() + timedelta(days=4)
        event_data = {
            "csrf_token": csrf_token,
            "title": "Editable Festival",
            "description": "Original description.",
            "read_more_url": "https://example.com/editable-festival",
            "start_date": event_start.isoformat(),
            "end_date": event_start.isoformat(),
            "package_count": "0",
            "is_active": "1",
        }
        created = controller.post(
            f"/commandcenter/hotels/{hotel_id}/events",
            data={
                **event_data,
                "event_image": (
                    BytesIO(b"\x89PNG\r\n\x1a\noriginal image"),
                    "original.png",
                    "image/png",
                ),
            },
        )
        self.assertEqual(created.status_code, 302)
        with self.app_module.app.app_context():
            saved = self.app_module.get_db().execute(
                """SELECT id, image_url, created_at FROM hotel_events
                WHERE hotel_id = ?""",
                (hotel_id,),
            ).fetchone()
            event_id = saved["id"]
            original_created_at = saved["created_at"]
            original_image_url = saved["image_url"]

        edited = controller.post(
            f"/commandcenter/hotels/{hotel_id}/events",
            data={
                **event_data,
                "event_id": event_id,
                "title": "Edited Festival",
                "description": "Updated description.",
                "event_image": (
                    BytesIO(b"\x89PNG\r\n\x1a\nreplacement image"),
                    "replacement.png",
                    "image/png",
                ),
            },
        )
        self.assertEqual(edited.status_code, 302)
        with self.app_module.app.app_context():
            saved = self.app_module.get_db().execute(
                "SELECT title, image_url, created_at FROM hotel_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            replaced_image_url = saved["image_url"]
            self.assertEqual(saved["title"], "Edited Festival")
            self.assertNotEqual(replaced_image_url, original_image_url)
            self.assertEqual(saved["created_at"], original_created_at)

        edited_without_replacement = controller.post(
            f"/commandcenter/hotels/{hotel_id}/events",
            data={
                **event_data,
                "event_id": event_id,
                "title": "Edited Festival",
                "description": "Updated description.",
            },
        )
        self.assertEqual(edited_without_replacement.status_code, 302)
        with self.app_module.app.app_context():
            saved = self.app_module.get_db().execute(
                "SELECT image_url FROM hotel_events WHERE id = ?",
                (event_id,),
            ).fetchone()
            self.assertEqual(saved["image_url"], replaced_image_url)

    def test_hotel_event_rates_apply_only_after_event_selection(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Event Rate Test Hotel", "event-rate",
            "1 Main Road", "Lagos", "Lagos",
        )
        self.configure_online_booking(manager, hotel_id, "Standard Suite", 50000)
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                "UPDATE rooms SET status = 'available' WHERE hotel_id = ? AND number = '101'",
                (hotel_id,),
            )
            db.commit()

        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        dashboard = controller.get("/commandcenter/events")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Standard Suite", dashboard.data)
        self.assertIn(b'name="start_date"', dashboard.data)
        self.assertIn(b'name="end_date"', dashboard.data)
        self.assertIn(b"Event booking rate", dashboard.data)
        self.assertIn(b'name="event_image"', dashboard.data)
        self.assertIn(b'enctype="multipart/form-data"', dashboard.data)
        self.assertNotIn(b"Image URL (HTTPS)", dashboard.data)
        with controller.session_transaction() as current_session:
            csrf_token = current_session["controller_csrf_token"]

        event_start = date.today() + timedelta(days=4)
        event_end = event_start + timedelta(days=2)
        response = controller.post(
            f"/commandcenter/hotels/{hotel_id}/events",
            data={
                "csrf_token": csrf_token,
                "title": "Summer Festival",
                "description": "A weekend of live music and local food.",
                "event_image": (
                    BytesIO(b"\x89PNG\r\n\x1a\nsummer festival image"),
                    "summer-festival.png",
                    "image/png",
                ),
                "read_more_url": "https://example.com/summer-festival",
                "start_date": event_start.isoformat(),
                "end_date": event_end.isoformat(),
                "selected_room_types": ["Standard Suite"],
                "event_booking_rate_0": "42000",
                "package_count": "1",
                "packages[0][id]": "17bb559b-15db-4bfc-a0ca-37f3c5a1f2c8",
                "packages[0][name]": "Premium Festival",
                "packages[0][description]": "Includes event entry.",
                "packages[0][ticket_fee]": "7000",
                "packages[0][partner_fee_enabled]": "1",
                "packages[0][partner_fee]": "12000",
                "packages[0][charge_count]": "1",
                "packages[0][charges][0][name]": "Festival shuttle",
                "packages[0][charges][0][amount]": "3000",
                "is_active": "1",
            },
        )
        self.assertEqual(response.status_code, 302)
        with self.app_module.app.app_context():
            hotel_slug = self.app_module.hotel_details(hotel_id)["slug"]
            event = self.app_module.get_db().execute(
                """SELECT id, title, start_date, end_date, is_active
                FROM hotel_events WHERE hotel_id = ?""",
                (hotel_id,),
            ).fetchone()
            event_id = event["id"]
            self.assertIn(
                f"saved_event_id={event_id}", response.headers["Location"]
            )
            self.assertIn(f"#hotel-event-{event_id}", response.headers["Location"])
            saved_rate = self.app_module.get_db().execute(
                """SELECT nightly_rate FROM hotel_event_room_rates
                WHERE event_id = ? AND room_type = 'Standard Suite'""",
                (event_id,),
            ).fetchone()
            self.assertEqual(event["title"], "Summer Festival")
            self.assertEqual(event["start_date"], event_start.isoformat())
            self.assertEqual(event["end_date"], event_end.isoformat())
            self.assertEqual(event["is_active"], 1)
            self.assertEqual(saved_rate["nightly_rate"], 42000)
        event_dashboard = controller.get(response.headers["Location"])
        self.assertEqual(event_dashboard.status_code, 200)
        self.assertIn(b"Summer Festival", event_dashboard.data)
        self.assertRegex(
            event_dashboard.data.decode(),
            rf'<details[^>]*id="hotel-event-{event_id}"[^>]*open',
        )
        self.assertIn(b'value="42000"', event_dashboard.data)
        self.assertIn(b"Public event page", event_dashboard.data)
        self.assertIn(
            f"/events/{hotel_slug}/{event_id}".encode(),
            event_dashboard.data,
        )
        self.assertIn(b"Premium Festival hotel and event link", event_dashboard.data)
        self.assertIn(b"Include guaranteed partner fee", event_dashboard.data)
        self.assertIn(
            b'<label data-partner-fee-field>Guaranteed partner fee',
            event_dashboard.data,
        )
        self.assertIn(
            b"Open hotel description with this event and package",
            event_dashboard.data,
        )
        self.assertIn(
            b'data-package-field="partner_fee_enabled" value="1" checked',
            event_dashboard.data,
        )
        self.assertIn(f"event={event_id}".encode(), event_dashboard.data)
        self.assertIn(
            b"package=17bb559b-15db-4bfc-a0ca-37f3c5a1f2c8",
            event_dashboard.data,
        )
        events_response = self.app_module.app.test_client().get(
            f"/api/public/hotels/{hotel_slug}/events"
        )
        self.assertEqual(events_response.status_code, 200)
        event_payload = events_response.get_json()["events"][0]
        self.assertEqual(event_payload["id"], event_id)
        self.assertIn("/room-photos/", event_payload["image_url"])
        self.assertEqual(event_payload["read_more_url"], "https://example.com/summer-festival")
        uploaded_image = self.app_module.app.test_client().get(
            urlparse(event_payload["image_url"]).path
        )
        self.assertEqual(uploaded_image.status_code, 200)
        self.assertTrue(uploaded_image.data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(
            event_payload["premium_packages"][0]["id"],
            "17bb559b-15db-4bfc-a0ca-37f3c5a1f2c8",
        )
        self.assertEqual(
            event_payload["premium_packages"][0]["additional_charges"],
            [{"name": "Festival shuttle", "amount": 3000}],
        )

        guest = self.app_module.app.test_client()
        ordinary_rooms = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": event_start.isoformat(),
                "check_out": (event_end + timedelta(days=1)).isoformat(),
            },
        )
        self.assertEqual(ordinary_rooms.status_code, 200)
        self.assertEqual(ordinary_rooms.get_json()["rooms"][0]["rate"], 50000)
        rooms = self.app_module.app.test_client().get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": event_start.isoformat(),
                "check_out": (event_end + timedelta(days=1)).isoformat(),
                "event_id": event_id,
            },
        )
        self.assertEqual(rooms.status_code, 200)
        room = rooms.get_json()["rooms"][0]
        self.assertEqual(room["original_rate"], 50000)
        self.assertEqual(room["rate"], 42000)
        self.assertEqual(room["discount_percent"], 0)
        crossing_event_start = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": (event_start - timedelta(days=1)).isoformat(),
                "check_out": (event_start + timedelta(days=1)).isoformat(),
                "event_id": event_id,
            },
        )
        self.assertEqual(crossing_event_start.status_code, 400)
        crossing_event_end = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": event_end.isoformat(),
                "check_out": (event_end + timedelta(days=2)).isoformat(),
                "event_id": event_id,
            },
        )
        self.assertEqual(crossing_event_end.status_code, 400)
        invalid_event_id = guest.get(
            f"/api/public/hotels/{hotel_slug}/rooms",
            query_string={
                "check_in": event_start.isoformat(),
                "check_out": (event_start + timedelta(days=1)).isoformat(),
                "event_id": "not-an-event-id",
            },
        )
        self.assertEqual(invalid_event_id.status_code, 400)
        other_manager = self.app_module.app.test_client()
        other_hotel_id = self.register_hotel(
            other_manager, "Other Event Hotel", "other-event-rate",
            "2 Main Road", "Lagos", "Lagos",
        )
        with self.app_module.app.app_context():
            other_hotel_slug = self.app_module.hotel_details(
                other_hotel_id
            )["slug"]
        event_from_another_hotel = guest.get(
            f"/api/public/hotels/{other_hotel_slug}/rooms",
            query_string={
                "check_in": event_start.isoformat(),
                "check_out": (event_start + timedelta(days=1)).isoformat(),
                "event_id": event_id,
            },
        )
        self.assertEqual(event_from_another_hotel.status_code, 400)

        invalid_package_response = guest.post(
            "/api/public/bookings",
            json={
                "hotel_id": hotel_id,
                "hotel_slug": hotel_slug,
                "room_number": "101",
                "check_in": event_start.isoformat(),
                "check_out": (event_end + timedelta(days=1)).isoformat(),
                "guest_name": "Invalid Package Guest",
                "email": "invalid-package@example.com",
                "phone": "08000000000",
                "event_id": event_id,
                "event_package_id": "c1be472c-b2da-4a63-ae9a-b8a606cbff28",
            },
        )
        self.assertEqual(invalid_package_response.status_code, 400)
        with patch.object(self.app_module, "send_reception_booking_email"):
            booking_response = guest.post(
                "/api/public/bookings",
                json={
                    "hotel_id": hotel_id,
                    "hotel_slug": hotel_slug,
                    "room_number": "101",
                    "check_in": event_start.isoformat(),
                    "check_out": (event_end + timedelta(days=1)).isoformat(),
                    "guest_name": "Event Guest",
                    "email": "event-guest@example.com",
                    "phone": "08000000000",
                    "event_id": event_id,
                    "event_package_id": "17bb559b-15db-4bfc-a0ca-37f3c5a1f2c8",
                },
            )
        self.assertEqual(booking_response.status_code, 201)
        booking = booking_response.get_json()["booking"]
        self.assertEqual(booking["amount"], 148000)
        self.assertEqual(booking["event_title"], "Summer Festival")
        self.assertEqual(booking["package_name"], "Premium Festival")
        self.assertEqual(booking["ticket_quantity"], 1)
        self.assertEqual(booking["room_subtotal"], 126000)
        self.assertEqual(booking["ticket_fee"], 7000)
        self.assertEqual(booking["partner_fee"], 12000)
        self.assertEqual(
            booking["additional_charges"],
            [{"name": "Festival shuttle", "amount": 3000}],
        )
        with self.app_module.app.app_context():
            reservation = self.app_module.get_db().execute(
                """SELECT amount, event_id, event_package_json FROM reservations
                WHERE guest_name = 'Event Guest'""",
            ).fetchone()
            self.assertEqual(reservation["amount"], 148000)
            self.assertEqual(reservation["event_id"], event_id)
            self.assertEqual(
                json.loads(reservation["event_package_json"])["ticket_quantity"],
                1,
            )

    def test_paystack_payment_requires_reception_approval_before_remittance(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Paystack Approval Hotel", "paystack-approval",
            "1 Main Road", "Lagos", "Lagos",
        )
        self.configure_online_booking(manager, hotel_id, "Paystack Suite", 64000)
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            db.execute(
                "UPDATE rooms SET status = 'available' WHERE hotel_id = ? AND number = '101'",
                (hotel_id,),
            )
            db.commit()
            hotel_slug = self.app_module.hotel_details(hotel_id)["slug"]

        guest = self.app_module.app.test_client()
        check_in = (date.today() + timedelta(days=5)).isoformat()
        check_out = (date.today() + timedelta(days=7)).isoformat()
        with patch.object(self.app_module, "send_reception_booking_email"):
            created = guest.post("/api/public/bookings", json={
                "hotel_id": hotel_id,
                "hotel_slug": hotel_slug,
                "room_number": "101",
                "check_in": check_in,
                "check_out": check_out,
                "guest_name": "Paystack Guest",
                "email": "paystack-guest@example.com",
                "phone": "08000000000",
            })
        self.assertEqual(created.status_code, 201)
        booking = created.get_json()["booking"]
        self.assertEqual(booking["amount"], 128000)
        with self.app_module.app.app_context():
            payment = self.app_module.hotel_booking_payment_for_reservation(
                booking["reference"], hotel_id
            )

        reception = self.app_module.app.test_client()
        reception.post("/login/reception", data={
            "username": "reception-paystack-approval",
            "password": "ReceptionPass123!",
        })
        unverified = reception.post(
            f"/online-bookings/{booking['reference']}/confirm"
        )
        self.assertEqual(unverified.status_code, 302)
        with self.app_module.app.app_context():
            reservation = self.app_module.get_db().execute(
                "SELECT status, payment_status FROM reservations WHERE id = ?",
                (booking["reference"],),
            ).fetchone()
            self.assertEqual(reservation["status"], "pending_payment")
            self.assertEqual(reservation["payment_status"], "pending")

        with patch.dict(
            "os.environ", {"HAIDWARE_CONTROLLER_WHATSAPP": "+2348012345678"}
        ):
            callback = guest.get(
                "/paystack/hotel-booking/callback",
                query_string={"reference": payment["reference"]},
            )
            self.assertEqual(callback.status_code, 302)
            payment_return = guest.get(callback.headers["Location"])
            self.assertEqual(payment_return.status_code, 200)
            self.assertIn(
                b"Send booking confirmation to Controller on WhatsApp",
                payment_return.data,
            )
            self.assertIn(
                b"https://wa.me/2348012345678?",
                payment_return.data,
            )
            status = guest.get(
                "/api/public/booking-status",
                query_string={"token": booking["push_token"]},
            ).get_json()
        self.assertTrue(status["payment_received"])
        message = parse_qs(
            urlparse(status["controller_whatsapp_url"]).query
        )["text"][0]
        self.assertIn("Paystack payment confirmed", message)
        self.assertIn("Paystack Guest", message)
        self.assertIn("Room: Paystack Suite (101)", message)
        self.assertIn(f"Stay: {check_in} to {check_out}", message)

        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
            current_session["username"] = "Haidware Controller"
            current_session["controller_csrf_token"] = "remit-token"
        remittance_url = f"/commandcenter/hotel-payments/{payment['reference']}/remit"
        pending_dashboard = controller.get(
            "/commandcenter/payments",
            query_string={"payout_hotel_id": hotel_id},
        )
        self.assertEqual(pending_dashboard.status_code, 200)
        self.assertIn(b"Awaiting booking approval", pending_dashboard.data)
        self.assertIn(b"Send payment confirmation", pending_dashboard.data)
        with self.app_module.app.app_context():
            pending_payments = self.app_module.command_center_booking_payments(
                hotel_id=hotel_id
            )
            self.assertEqual(len(pending_payments), 1)
            confirmation_url = pending_payments[0][
                "manager_payment_confirmation_url"
            ]
        self.assertTrue(confirmation_url.startswith("https://wa.me/2348012345678?"))
        confirmation_message = parse_qs(
            urlparse(confirmation_url).query
        )["text"][0]
        self.assertIn("guest payment confirmation", confirmation_message)
        self.assertIn("Paystack Guest", confirmation_message)
        self.assertIn("Paystack reference:", confirmation_message)
        self.assertIn("Reception approval: Pending", confirmation_message)
        self.assertIn("not a remittance notice", confirmation_message)
        not_approved = controller.post(
            remittance_url,
            data={
                "csrf_token": "remit-token",
                "payout_hotel_id": hotel_id,
            },
        )
        self.assertEqual(not_approved.status_code, 302)
        with self.app_module.app.app_context():
            payout_state = self.app_module.get_db().execute(
                """SELECT payout_status FROM hotel_booking_payments
                WHERE reference = ?""",
                (payment["reference"],),
            ).fetchone()["payout_status"]
            self.assertEqual(payout_state, "awaiting_approval")

        approved = reception.post(
            f"/online-bookings/{booking['reference']}/confirm"
        )
        self.assertEqual(approved.status_code, 302)
        with self.app_module.app.app_context():
            payments = self.app_module.get_db().execute(
                """SELECT method, amount FROM payments
                WHERE reservation_id = ?""",
                (booking["reference"],),
            ).fetchall()
            payout_state = self.app_module.get_db().execute(
                """SELECT payout_status FROM hotel_booking_payments
                WHERE reference = ?""",
                (payment["reference"],),
            ).fetchone()["payout_status"]
            self.assertEqual(len(payments), 1)
            self.assertEqual(payments[0]["method"], "Paystack")
            self.assertEqual(payments[0]["amount"], 128000)
            self.assertEqual(payout_state, "awaiting_remittance")

        dashboard = controller.get("/commandcenter/payments")
        self.assertEqual(dashboard.status_code, 200)
        self.assertIn(b"Paystack Approval Hotel", dashboard.data)
        self.assertIn(b"Select a hotel", dashboard.data)
        selected_dashboard = controller.get(
            "/commandcenter/payments",
            query_string={"payout_hotel_id": hotel_id},
        )
        self.assertEqual(selected_dashboard.status_code, 200)
        self.assertIn(b"Transfer destination", selected_dashboard.data)
        self.assertIn(b"Paystack Suite Bank", selected_dashboard.data)
        self.assertIn(b"12345678", selected_dashboard.data)
        self.assertIn(b"+2348012345678", selected_dashboard.data)
        self.assertIn(b"Send payment confirmation", selected_dashboard.data)
        self.assertIn(b"Reception approved", selected_dashboard.data)
        self.assertIn(b"Send receipt to guest", selected_dashboard.data)
        self.assertIn(b"wa.me/2348000000000", selected_dashboard.data)
        self.assertIn(b"receipt.pdf%3Ftoken%3D", selected_dashboard.data)
        self.assertIn(b"Confirm payment sent &amp; open WhatsApp", selected_dashboard.data)
        with self.app_module.app.test_request_context():
            booking_details = self.app_module.online_booking_handoff_details(
                booking["reference"], hotel_id
            )
            booking_details["amount_paid"] = int(booking_details["amount"])
            receipt_url = self.app_module.public_booking_receipt_pdf_url(
                booking["reference"], hotel_id
            )
            guest_receipt_url = (
                self.app_module.controller_guest_receipt_whatsapp_url(
                    booking_details, receipt_url
                )
            )
        guest_receipt_message = parse_qs(
            urlparse(guest_receipt_url).query
        )["text"][0]
        self.assertIn("Your QR code receipt PDF:", guest_receipt_message)
        self.assertIn("/booking/receipt.pdf?token=", receipt_url)
        self.assertIn(receipt_url, guest_receipt_message)
        remittance = controller.post(
            remittance_url,
            data={"csrf_token": "remit-token"},
        )
        self.assertEqual(remittance.status_code, 302)
        with self.app_module.app.app_context():
            payout_state = self.app_module.get_db().execute(
                """SELECT payout_status FROM hotel_booking_payments
                WHERE reference = ?""",
                (payment["reference"],),
            ).fetchone()["payout_status"]
            self.assertEqual(payout_state, "awaiting_remittance")

        wrong_hotel = controller.post(
            remittance_url,
            data={
                "csrf_token": "remit-token",
                "payout_hotel_id": "another-hotel",
            },
        )
        self.assertEqual(wrong_hotel.status_code, 302)
        with self.app_module.app.app_context():
            payout_state = self.app_module.get_db().execute(
                """SELECT payout_status FROM hotel_booking_payments
                WHERE reference = ?""",
                (payment["reference"],),
            ).fetchone()["payout_status"]
            self.assertEqual(payout_state, "awaiting_remittance")

        with self.app_module.app.app_context():
            self.app_module.get_db().execute(
                """UPDATE online_booking_settings SET account_number = ''
                WHERE hotel_id = ?""",
                (hotel_id,),
            )
            self.app_module.get_db().commit()
        incomplete_details = controller.post(
            remittance_url,
            data={
                "csrf_token": "remit-token",
                "payout_hotel_id": hotel_id,
            },
        )
        self.assertEqual(incomplete_details.status_code, 302)
        with self.app_module.app.app_context():
            payout_state = self.app_module.get_db().execute(
                """SELECT payout_status FROM hotel_booking_payments
                WHERE reference = ?""",
                (payment["reference"],),
            ).fetchone()["payout_status"]
            self.assertEqual(payout_state, "awaiting_remittance")
            self.app_module.get_db().execute(
                """UPDATE online_booking_settings SET account_number = '12345678'
                WHERE hotel_id = ?""",
                (hotel_id,),
            )
            self.app_module.get_db().commit()

        remittance = controller.post(
            remittance_url,
            data={
                "csrf_token": "remit-token",
                "payout_hotel_id": hotel_id,
            },
        )
        self.assertEqual(remittance.status_code, 303)
        self.assertTrue(remittance.headers["Location"].startswith("https://wa.me/"))
        manager_message = parse_qs(
            urlparse(remittance.headers["Location"]).query
        )["text"][0]
        self.assertIn("payment remittance confirmation", manager_message)
        self.assertIn("Paystack Suite Bank", manager_message)
        with self.app_module.app.app_context():
            payout_state = self.app_module.get_db().execute(
                """SELECT payout_status, remitted_by, remitted_at
                FROM hotel_booking_payments WHERE reference = ?""",
                (payment["reference"],),
            ).fetchone()
            self.assertEqual(payout_state["payout_status"], "remitted")
            self.assertEqual(payout_state["remitted_by"], "Haidware Controller")
            self.assertIsNotNone(payout_state["remitted_at"])
        booking_month = booking["check_in"][:7]
        history_page = controller.get(
            "/commandcenter/payments",
            query_string={
                "payout_hotel_id": hotel_id,
                "month": booking_month,
            },
        )
        self.assertEqual(history_page.status_code, 200)
        self.assertIn(b"Hotel booking history", history_page.data)
        self.assertIn(b"Paystack Guest", history_page.data)
        self.assertIn(b"128,000", history_page.data)
        self.assertIn(b"Share booking summary", history_page.data)
        with self.app_module.app.app_context():
            history = self.app_module.command_center_hotel_booking_history(
                hotel_id, booking_month
            )
            self.assertEqual(history["booking_count"], 1)
            self.assertEqual(history["total_remitted"], 128000)
            hotel = next(
                hotel for hotel in self.app_module.command_center_hotels()
                if hotel["id"] == hotel_id
            )
            settings = self.app_module.online_booking_settings(
                public=True, hotel_id=hotel_id
            )
            share_url = (
                self.app_module.controller_booking_history_whatsapp_url(
                    hotel, booking_month, history, settings
                )
            )
        share_message = parse_qs(urlparse(share_url).query)["text"][0]
        self.assertIn("Bookings (excluding cancelled): 1", share_message)
        self.assertIn("Total remitted: NGN 128,000", share_message)

    def test_whatsapp_handoff_command_center_is_controller_only(self):
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager, "Handoff Test Hotel", "handoff",
            "1 Main Road", "Lagos", "Lagos",
        )
        self.configure_online_booking(
            manager, hotel_id, "Handoff Suite", 75000
        )
        with self.app_module.app.app_context():
            hotel_number = self.app_module.hotel_details(hotel_id)[
                "hotel_number"
            ]
            self.app_module.get_db().execute(
                """UPDATE rooms SET status = 'available'
                WHERE hotel_id = ? AND number = '101'""",
                (hotel_id,),
            )
            self.app_module.get_db().commit()

        guest = self.app_module.app.test_client()
        check_in = (date.today() + timedelta(days=3)).isoformat()
        check_out = (date.today() + timedelta(days=4)).isoformat()
        with patch.object(self.app_module, "send_reception_booking_email"):
            booking_response = guest.post(
                "/api/public/bookings",
                json={
                    "hotel_id": hotel_id,
                    "hotel_slug": "handoff-test-hotel",
                    "room_number": "101",
                    "check_in": check_in,
                    "check_out": check_out,
                    "guest_name": "Handoff Guest",
                    "email": "handoff-guest@example.com",
                    "phone": "08000000000",
                },
            )
        self.assertEqual(booking_response.status_code, 201)
        booking = booking_response.get_json()["booking"]
        self.assertTrue(booking["checkout_url"].startswith(
            "https://checkout.paystack.com/"
        ))
        handoff_response = guest.post(
            "/api/public/whatsapp-handoff?token=legacy",
            json={
                "payer_account_name": "Handoff Sender",
                "payer_account_number": "1234567890",
            },
        )
        self.assertEqual(handoff_response.status_code, 410)
        with self.app_module.app.app_context():
            self.assertEqual(self.app_module.get_db().execute(
                """SELECT COUNT(*) FROM whatsapp_handoff_events
                WHERE reservation_id = ?""",
                (booking["reference"],),
            ).fetchone()[0], 0)
            self.app_module.get_db().execute(
                """INSERT INTO whatsapp_handoff_events
                (hotel_id, reservation_id, hotel_name, guest_name, message_text,
                 status, created_at)
                VALUES (?, 'other', 'Other Hotel', 'Other Guest',
                        'private other message', 'handoff_requested', ?)""",
                ("other-hotel", self.app_module.now_iso()),
            )
            self.app_module.get_db().commit()

        director = self.app_module.app.test_client()
        login_response = director.post("/login/director", data={
            "username": "director-handoff",
            "password": "DirectorPass123!",
        })
        self.assertEqual(login_response.status_code, 302)
        command_center = director.get("/commandcenter")
        self.assertEqual(command_center.status_code, 302)
        self.assertIn("/login/controller", command_center.headers["Location"])
        director_dashboard = director.get("/workspace/director/dashboard")
        self.assertEqual(director_dashboard.status_code, 200)
        self.assertNotIn(b"Haidware Command Center", director_dashboard.data)

        unauthenticated = self.app_module.app.test_client().get("/commandcenter")
        self.assertEqual(unauthenticated.status_code, 302)
        self.assertIn("/login/controller", unauthenticated.headers["Location"])
        manager_response = manager.get("/commandcenter")
        self.assertEqual(manager_response.status_code, 302)
        self.assertIn("/login/controller", manager_response.headers["Location"])
        for controller_path in (
            "/commandcenter/registrations",
            "/commandcenter/traffic",
            "/commandcenter/pricing",
            "/commandcenter/events",
            "/commandcenter/google-hotel-center",
            "/commandcenter/payments",
            "/commandcenter/apartments",
        ):
            restricted_page = manager.get(controller_path)
            self.assertEqual(restricted_page.status_code, 302)
            self.assertIn("/login/controller", restricted_page.headers["Location"])
        manager_issue = manager.post("/commandcenter/hotel-ids")
        self.assertEqual(manager_issue.status_code, 302)
        self.assertIn("/login/controller", manager_issue.headers["Location"])

        controller = self.app_module.app.test_client()
        with patch.object(
            self.app_module, "HAIDWARE_CONTROLLER_USERNAME", "haidware-admin"
        ), patch.object(
            self.app_module, "HAIDWARE_CONTROLLER_PASSWORD", "ControllerPass123!"
        ):
            invalid_login = controller.post("/login/controller", data={
                "username": "haidware-admin",
                "password": "wrong-password",
            })
            self.assertEqual(invalid_login.status_code, 200)
            self.assertIn(b"Invalid login details", invalid_login.data)

            controller_login = controller.post("/login/controller", data={
                "username": "haidware-admin",
                "password": "ControllerPass123!",
            })
            self.assertEqual(controller_login.status_code, 302)
            self.assertIn("/commandcenter", controller_login.headers["Location"])
            apartment_admin_login = controller.post(
                "/login/controller?workspace=apartment",
                data={
                    "username": "haidware-admin",
                    "password": "ControllerPass123!",
                },
            )
            self.assertEqual(apartment_admin_login.status_code, 302)
            self.assertIn("/commandcenter", apartment_admin_login.headers["Location"])
            controller_center = controller.get("/commandcenter")
            self.assertEqual(controller_center.status_code, 200)
            self.assertIn(b"<title>Haidware Command Center</title>", controller_center.data)
            self.assertIn(b"aria-label=\"Controller pages\"", controller_center.data)
            self.assertIn(b"Hotel registrations", controller_center.data)
            self.assertNotIn(b"Hotel booking pricing", controller_center.data)
            self.assertNotIn(b"Paystack hotel payments and remittances", controller_center.data)
            registrations_page = controller.get("/commandcenter/registrations")
            self.assertEqual(registrations_page.status_code, 200)
            self.assertIn(b"Registered hotels", registrations_page.data)
            self.assertIn(
                f"HOTEL-{hotel_number:04d}".encode(), registrations_page.data
            )
            self.assertIn(b"Handoff Test Hotel", registrations_page.data)
            payments_page = controller.get("/commandcenter/payments")
            self.assertEqual(payments_page.status_code, 200)
            self.assertIn(b"Paystack hotel payments and remittances", payments_page.data)
            self.assertNotIn(b"Guest payment reports", payments_page.data)
            self.assertNotIn(b"private other message", payments_page.data)
            self.assertIn(
                f"hotel_id={hotel_id}".encode(), registrations_page.data
            )
            self.assertNotIn(b"payment-reports.csv", payments_page.data)
            selected_hotel_history = controller.get(
                "/commandcenter/payments",
                query_string={
                    "month": date.today().strftime("%Y-%m"),
                    "payout_hotel_id": hotel_id,
                },
            )
            self.assertEqual(selected_hotel_history.status_code, 200)
            self.assertIn(b"Hotel booking history", selected_hotel_history.data)
            self.assertIn(b"Handoff Guest", selected_hotel_history.data)
            self.assertIn(b"Bookings (excluding cancelled)", selected_hotel_history.data)
            self.assertIn(b"Total remitted", selected_hotel_history.data)
            self.assertIn(b"Share booking summary", selected_hotel_history.data)
            self.assertNotIn(b"private other message", selected_hotel_history.data)
            unknown_hotel_history = controller.get(
                "/commandcenter/payments",
                query_string={
                    "month": date.today().strftime("%Y-%m"),
                    "payout_hotel_id": "unknown-hotel",
                },
            )
            self.assertEqual(unknown_hotel_history.status_code, 404)
            monthly_export = controller.get(
                "/commandcenter/payment-reports.csv",
                query_string={"month": date.today().strftime("%Y-%m")},
            )
            self.assertEqual(monthly_export.status_code, 200)
            self.assertIn(b"Sender account name", monthly_export.data)
            self.assertIn(b"private other message", monthly_export.data)
            selected_export = controller.get(
                "/commandcenter/payment-reports.csv",
                query_string={
                    "month": date.today().strftime("%Y-%m"),
                    "hotel_id": hotel_id,
                },
            )
            self.assertEqual(selected_export.status_code, 200)
            self.assertIn(b"Reported at,Hotel,Booking reference", selected_export.data)
            self.assertNotIn(b"private other message", selected_export.data)
            self.assertNotIn(b"Operational Overview", controller_center.data)
            self.assertNotIn(b"Director Dashboard", controller_center.data)
            with controller.session_transaction() as controller_session:
                self.assertEqual(controller_session["user_role"], "controller")
                self.assertNotIn("hotel_id", controller_session)

    def test_controller_hotel_report_uses_supabase_admin_client(self):
        query = Mock()
        query.select.return_value = query
        query.eq.return_value = query
        query.gte.return_value = query
        query.lt.return_value = query
        query.order.return_value = query
        query.range.return_value = query
        query.execute.return_value.data = []
        client = Mock()
        client.table.return_value = query
        with (
            self.app_module.app.test_request_context("/commandcenter"),
            patch.object(self.app_module, "SUPABASE_ENABLED", True),
            patch.object(
                self.app_module, "get_supabase_admin", return_value=client
            ) as get_admin,
            patch.object(
                self.app_module, "get_request_supabase"
            ) as get_request_client,
        ):
            from flask import session as request_session

            request_session["user_role"] = "controller"
            self.assertEqual(
                self.app_module.recent_whatsapp_handoffs(
                    hotel_id="hotel-123",
                    month=date.today().strftime("%Y-%m"),
                ),
                [],
            )
        get_admin.assert_called_once_with()
        get_request_client.assert_not_called()
        query.eq.assert_called_once_with("hotel_id", "hotel-123")

    def test_controller_can_upload_hotel_advert_from_registrations(self):
        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
        self.assertEqual(
            controller.get("/commandcenter/registrations").status_code, 200
        )
        with controller.session_transaction() as current_session:
            csrf_token = current_session["controller_csrf_token"]

        registration_id = self.issue_hotel_registration_id()
        manager = self.app_module.app.test_client()
        hotel_id = self.register_hotel(
            manager,
            "Controller Advert Hotel",
            "controller-advert",
            "8 Market Road",
            "Preview City",
            "Lagos",
            registration_id=registration_id,
        )
        registrations_page = controller.get("/commandcenter/registrations")
        self.assertEqual(registrations_page.status_code, 200)
        self.assertIn(b"Add video", registrations_page.data)
        self.assertIn(
            f"hotel-advert-{hotel_id}".encode(), registrations_page.data
        )
        self.assertIn(b"room_video_upload.js", registrations_page.data)
        self.assertIn(
            f"/commandcenter/hotels/{hotel_id}/advert-video".encode(),
            registrations_page.data,
        )
        registrations_page.close()

        manager_upload = manager.post(
            f"/commandcenter/hotels/{hotel_id}/advert-video",
            data={"csrf_token": csrf_token},
        )
        self.assertEqual(manager_upload.status_code, 302)
        self.assertIn(
            "/login/controller", manager_upload.headers["Location"]
        )
        invalid_csrf = controller.post(
            f"/commandcenter/hotels/{hotel_id}/advert-video",
            data={"csrf_token": "invalid"},
        )
        self.assertEqual(invalid_csrf.status_code, 302)

        with patch.object(
            self.app_module, "_video_container_duration_seconds", return_value=45
        ):
            upload_response = controller.post(
                f"/commandcenter/hotels/{hotel_id}/advert-video",
                data={
                    "csrf_token": csrf_token,
                    "video": (
                        BytesIO(b"controller hotel advert video"),
                        "hotel-advert.mp4",
                        "video/mp4",
                    ),
                },
                content_type="multipart/form-data",
            )
        self.assertEqual(upload_response.status_code, 302)
        self.assertIn(
            "/commandcenter/registrations",
            upload_response.headers["Location"],
        )
        with self.app_module.app.app_context():
            saved_video_path = self.app_module.hotel_details(hotel_id)[
                "advert_video_path"
            ]
        self.assertTrue(saved_video_path.startswith(f"{hotel_id}/"))
        self.assertTrue(
            (self.app_module.ROOM_PHOTO_DIRECTORY / saved_video_path).is_file()
        )
        registrations_page = controller.get("/commandcenter/registrations")
        self.assertIn(b"Replace video", registrations_page.data)
        self.assertIn(b"controller-advert-preview", registrations_page.data)

    def test_controller_advert_resumable_upload_uses_csrf_and_selected_hotel(self):
        hotel_id = "controller-advert-hotel"
        client = self.app_module.app.test_client()
        with client.session_transaction() as current_session:
            current_session["user_role"] = "controller"
            current_session["controller_csrf_token"] = "controller-video-token"

        bucket = Mock()
        bucket.create_signed_upload_url.return_value = {
            "signed_url": "https://storage.example.test/signed-upload",
            "token": "controller-video-signature",
        }
        supabase_admin = Mock()
        supabase_admin.storage.from_.return_value = bucket
        endpoint = (
            f"/commandcenter/hotels/{hotel_id}/advert-video-upload"
        )
        with (
            patch.object(self.app_module, "SUPABASE_ENABLED", True),
            patch.object(
                self.app_module, "SUPABASE_URL",
                "https://rooms-project.supabase.co",
            ),
            patch.object(
                self.app_module, "hotel_details", return_value={"id": hotel_id}
            ),
            patch.object(
                self.app_module, "get_supabase_admin",
                return_value=supabase_admin,
            ),
        ):
            invalid_csrf = client.post(
                endpoint,
                json={
                    "filename": "hotel-advert.mp4",
                    "content_type": "video/mp4",
                    "size": 2048,
                    "csrf_token": "invalid",
                },
            )
            self.assertEqual(invalid_csrf.status_code, 400)
            bucket.create_signed_upload_url.assert_not_called()

            upload_response = client.post(
                endpoint,
                json={
                    "filename": "hotel-advert.mp4",
                    "content_type": "video/mp4",
                    "size": 2048,
                    "csrf_token": "controller-video-token",
                },
            )
        self.assertEqual(upload_response.status_code, 200)
        self.assertTrue(upload_response.json["path"].startswith(f"{hotel_id}/"))
        self.assertEqual(
            upload_response.json["resumable_endpoint"],
            "https://rooms-project.storage.supabase.co"
            "/storage/v1/upload/resumable/sign",
        )
        self.assertEqual(
            upload_response.json["token"], "controller-video-signature"
        )
        bucket.create_signed_upload_url.assert_called_once_with(
            upload_response.json["path"]
        )

    def test_controller_booking_history_uses_supabase_admin_and_remittances(self):
        reservations_query = Mock()
        remittances_query = Mock()
        for query in (reservations_query, remittances_query):
            for method in ("select", "eq", "gte", "lt", "order", "in_"):
                getattr(query, method).return_value = query
        reservations_query.execute.return_value.data = [{
            "id": "booking-123",
            "hotel_id": "hotel-123",
            "guest_name": "Supabase Guest",
            "room_number": "101",
            "check_in": "2026-12-12",
            "check_out": "2026-12-13",
            "amount": 128000,
            "amount_paid": 128000,
            "payment_method": "Paystack",
            "payment_status": "paid",
            "status": "booked",
            "created_at": "2026-12-01T10:00:00Z",
        }]
        remittances_query.execute.return_value.data = [{
            "reservation_id": "booking-123",
            "amount": 12800000,
        }]
        client = Mock()
        client.table.side_effect = lambda table_name: {
            "reservations": reservations_query,
            "hotel_booking_payments": remittances_query,
        }[table_name]
        with (
            patch.object(self.app_module, "SUPABASE_ENABLED", True),
            patch.object(
                self.app_module, "get_supabase_admin", return_value=client
            ) as get_admin,
        ):
            history = self.app_module.command_center_hotel_booking_history(
                "hotel-123", "2026-12"
            )

        self.assertEqual(history["booking_count"], 1)
        self.assertEqual(history["total_remitted"], 128000)
        self.assertEqual(history["bookings"][0]["remitted_amount"], 128000)
        self.assertEqual(client.table.call_count, 2)
        get_admin.assert_called_with()
        remittances_query.in_.assert_called_once_with(
            "reservation_id", ["booking-123"]
        )

    def test_reference_booking_flow_is_at_book_and_flutter_pwa_at_book_app(self):
        with tempfile.TemporaryDirectory() as build_directory:
            build_path = Path(build_directory)
            (build_path / "index.html").write_text(
                '<base href="/"><link rel="manifest" href="manifest.json">',
                encoding="utf-8",
            )
            (build_path / "manifest.json").write_text(
                '{"start_url":"/","scope":"/"}',
                encoding="utf-8",
            )
            (build_path / "flutter_bootstrap.js").write_text(
                "window.flutterBootstrapLoaded = true;",
                encoding="utf-8",
            )
            client = self.app_module.app.test_client()
            with patch.object(
                self.app_module,
                "FLUTTER_WEB_BUILD_DIRECTORY",
                build_path,
            ):
                landing = client.get("/")
                self.assertEqual(landing.status_code, 200)
                self.assertIn(b'<base href="/">', landing.data)
                landing.close()

                admin_landing = client.get("/book.admin")
                self.assertEqual(admin_landing.status_code, 200)
                self.assertIn(b"HAIDWARE HOTEL BOOKING PLATFORM", admin_landing.data)
                self.assertIn(b"Hotel Manager? Register your hotel", admin_landing.data)
                self.assertIn(b"Haidware Controller", admin_landing.data)
                self.assertIn(b"Apartment Admin", admin_landing.data)
                self.assertIn(b"workspace=apartment", admin_landing.data)
                self.assertIn(b"Hotel Director", admin_landing.data)
                admin_landing.close()
                apartment_admin_login = client.get(
                    "/login/controller?workspace=apartment"
                )
                self.assertEqual(apartment_admin_login.status_code, 200)
                self.assertIn(b"Apartment Admin", apartment_admin_login.data)
                apartment_admin_login.close()

                trailing_slash = client.get(
                    "/book/?hotel=test-hotel",
                    follow_redirects=False,
                )
                self.assertEqual(trailing_slash.status_code, 308)
                self.assertEqual(
                    trailing_slash.headers["Location"],
                    "/?hotel=test-hotel",
                )

                hotel_home_redirect = client.get(
                    "/book?hotel=test-hotel",
                    follow_redirects=False,
                )
                self.assertEqual(hotel_home_redirect.status_code, 308)
                self.assertEqual(
                    hotel_home_redirect.headers["Location"],
                    "/?hotel=test-hotel",
                )

                app_slash = client.get(
                    "/book-app/?hotel=test-hotel",
                    follow_redirects=False,
                )
                self.assertEqual(app_slash.status_code, 308)
                self.assertEqual(
                    app_slash.headers["Location"],
                    "/book-app?hotel=test-hotel",
                )

                app_page = client.get("/book-app?hotel=test-hotel")
                self.assertEqual(app_page.status_code, 200)
                self.assertIn(b'<base href="/">', app_page.data)
                self.assertIn(b"hotel=test-hotel", app_page.request.query_string)
                app_page.close()

                manifest = client.get("/manifest.json")
                self.assertEqual(manifest.status_code, 200)
                self.assertIn(b'"start_url":"/"', manifest.data)
                manifest.close()

                bootstrap = client.get("/flutter_bootstrap.js")
                self.assertEqual(bootstrap.status_code, 200)
                self.assertIn(b"flutterBootstrapLoaded", bootstrap.data)
                bootstrap.close()

        legacy_page = client.get("/book-legacy")
        self.assertEqual(legacy_page.status_code, 200)

    def test_signup_guest_selection_booking_and_staff_isolation(self):
        hotel_one_manager = self.app_module.app.test_client()
        hotel_one_id = self.register_hotel(
            hotel_one_manager, "Labim Test Hotel", "one",
            "1 Beach Road", "Lagos", "Lagos",
        )
        self.configure_online_booking(
            hotel_one_manager, hotel_one_id, "Standard", 50000
        )

        hotel_two_manager = self.app_module.app.test_client()
        hotel_two_id = self.register_hotel(
            hotel_two_manager, "Other Test Hotel", "two",
            "14 Independence Avenue", "Enugu", "Enugu",
        )
        self.configure_online_booking(
            hotel_two_manager, hotel_two_id, "Suite", 90000
        )
        self.assertNotEqual(hotel_one_id, hotel_two_id)
        with self.app_module.app.app_context():
            hotel_two_location = self.app_module.hotel_details(hotel_two_id)
            self.assertEqual(
                (hotel_two_location["address"], hotel_two_location["city"],
                 hotel_two_location["state"]),
                ("14 Independence Avenue", "Enugu", "Enugu"),
            )
        for photo_count in range(2, 6):
            with self.subTest(photo_count=photo_count):
                photo_upload = hotel_two_manager.post(
                    "/rooms/101/online",
                    data={
                        "photos": [
                            (
                                BytesIO(
                                    b"\x89PNG\r\n\x1a\nimage "
                                    + str(index).encode()
                                ),
                                f"room-{photo_count}-{index}.png",
                                "image/png",
                            )
                            for index in range(1, photo_count + 1)
                        ],
                    },
                    content_type="multipart/form-data",
                )
                self.assertEqual(photo_upload.status_code, 302)
                with self.app_module.app.app_context():
                    listing = self.app_module.get_db().execute(
                        """SELECT photo_path, photo_paths, enabled
                        FROM online_room_listings
                        WHERE hotel_id = ? AND room_number = '101'""",
                        (hotel_two_id,),
                    ).fetchone()
                    self.assertEqual(
                        len(self.app_module.room_photo_paths(dict(listing))),
                        photo_count,
                    )
                    self.assertTrue(listing["enabled"])
                manager_page = hotel_two_manager.get(
                    "/workspace/manager/online-settings"
                )
                self.assertIn(
                    f"Room 101 photo {photo_count}".encode(),
                    manager_page.data,
                )
                self.assertNotIn(
                    f"Room 101 photo {photo_count + 1}".encode(),
                    manager_page.data,
                )

        too_many_photos = hotel_two_manager.post(
            "/rooms/101/online",
            data={
                "photos": [
                    (
                        BytesIO(
                            b"\x89PNG\r\n\x1a\nextra "
                            + str(index).encode()
                        ),
                        f"extra-{index}.png",
                        "image/png",
                    )
                    for index in range(1, 7)
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(too_many_photos.status_code, 302)
        online_settings = hotel_two_manager.get(
            "/workspace/manager/online-settings"
        )
        self.assertIn(b"Upload no more than 5 room photos", online_settings.data)
        self.assertIn(b"up to 5 JPG", online_settings.data)
        self.assertIn(b"room_video_upload.js", online_settings.data)
        self.assertIn(b"data-room-video-upload", online_settings.data)
        with self.app_module.app.app_context():
            saved_listing = self.app_module.get_db().execute(
                """SELECT photo_path, photo_paths FROM online_room_listings
                WHERE hotel_id = ? AND room_number = '101'""",
                (hotel_two_id,),
            ).fetchone()
            self.assertEqual(
                len(self.app_module.room_photo_paths(dict(saved_listing))),
                5,
            )

        storage_bucket = Mock()
        storage_bucket.create_signed_upload_url.return_value = {
            "signed_url": "https://storage.example.test/signed-upload?token=short-lived",
            "token": "short-lived",
        }
        storage_bucket.info.return_value = {
            "metadata": {
                "mimetype": "application/octet-stream",
                "size": 2048,
            },
            "contentType": "video/quicktime; charset=binary",
        }
        supabase_admin = Mock()
        supabase_admin.table.return_value.select.return_value.eq.return_value.eq.return_value.limit.return_value.execute.return_value.data = [
            {"number": "101"},
        ]
        supabase_admin.storage.from_.return_value = storage_bucket
        with (
            patch.object(self.app_module, "SUPABASE_ENABLED", True),
            patch.object(
                self.app_module, "get_supabase_admin", return_value=supabase_admin
            ),
        ):
            signed_upload = hotel_two_manager.post(
                "/rooms/101/online/video-upload",
                json={
                    "filename": "room-tour.mov",
                    "content_type": "video/quicktime",
                    "size": 2048,
                },
            )
            self.assertEqual(signed_upload.status_code, 200)
            signed_details = signed_upload.get_json()
            self.assertIn(hotel_two_id, signed_details["path"])
            self.assertEqual(
                signed_details["token"],
                "short-lived",
            )
            self.assertEqual(
                signed_details["resumable_endpoint"],
                "https://frmekmypefrwvocepjmg.storage.supabase.co"
                "/storage/v1/upload/resumable/sign",
            )
            finalized_upload = hotel_two_manager.post(
                "/rooms/101/online",
                data={
                    "video_path": signed_details["path"],
                    "video_duration": "60",
                },
            )
            self.assertEqual(finalized_upload.status_code, 302)
            saved_video_path = (
                supabase_admin.table.return_value.upsert.call_args.args[0][
                    "video_path"
                ]
            )
            self.assertEqual(saved_video_path, signed_details["path"])

        interrupted_upload = hotel_two_manager.get("/rooms/101/online")
        self.assertEqual(interrupted_upload.status_code, 302)
        self.assertIn(
            "/workspace/manager/online-settings",
            interrupted_upload.headers["Location"],
        )

        def video_container(duration_seconds, brand=b"isom"):
            def atom(kind, payload):
                return (
                    (len(payload) + 8).to_bytes(4, "big")
                    + kind
                    + payload
                )

            movie_header = (
                b"\x00\x00\x00\x00"
                + b"\x00" * 8
                + (1000).to_bytes(4, "big")
                + (duration_seconds * 1000).to_bytes(4, "big")
            )
            video_handler = (
                b"\x00" * 8
                + b"vide"
                + b"\x00" * 12
            )
            file_type = atom(
                b"ftyp",
                brand + b"\x00\x00\x02\x00" + brand,
            )
            return file_type + atom(
                b"moov",
                atom(b"mvhd", movie_header)
                + atom(b"trak", atom(b"mdia", atom(b"hdlr", video_handler))),
            )

        video_upload = hotel_two_manager.post(
            "/rooms/101/online",
            data={
                "video": (
                    BytesIO(video_container(180)),
                    "room-tour.mp4",
                    "video/mp4",
                ),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(video_upload.status_code, 302)
        with self.app_module.app.app_context():
            saved_listing = self.app_module.get_db().execute(
                """SELECT photo_paths, video_path, enabled
                FROM online_room_listings WHERE hotel_id = ? AND room_number = '101'""",
                (hotel_two_id,),
            ).fetchone()
            self.assertEqual(len(json.loads(saved_listing["photo_paths"])), 5)
            self.assertRegex(saved_listing["video_path"], r"^[0-9a-f-]{36}/[a-f0-9]{32}\.mp4$")
            self.assertTrue(saved_listing["enabled"])
            self.app_module.get_db().execute(
                """UPDATE rooms SET status = 'available'
                WHERE hotel_id = ? AND number = '101'""",
                (hotel_two_id,),
            )
            self.app_module.get_db().commit()
        check_in = (date.today() + timedelta(days=1)).isoformat()
        check_out = (date.today() + timedelta(days=2)).isoformat()
        public_hotels = hotel_two_manager.get(
            "/api/public/hotels",
            query_string={"check_in": check_in, "check_out": check_out},
        ).get_json()["hotels"]
        hotel_two_slug = next(
            hotel["slug"] for hotel in public_hotels if hotel["id"] == hotel_two_id
        )
        guest_rooms = hotel_two_manager.get(
            f"/api/public/hotels/{hotel_two_slug}/rooms",
            query_string={"check_in": check_in, "check_out": check_out},
        )
        self.assertEqual(guest_rooms.status_code, 200)
        room_media = guest_rooms.get_json()["rooms"][0]
        self.assertEqual(len(room_media["photo_urls"]), 5)
        self.assertIn("/room-videos/", room_media["video_url"])
        served_video = hotel_two_manager.get(
            urlparse(room_media["video_url"]).path,
            headers={"Range": "bytes=0-15"},
        )
        self.assertEqual(served_video.status_code, 206)
        self.assertEqual(served_video.mimetype, "video/mp4")
        served_video.close()

        mov_upload = hotel_two_manager.post(
            "/rooms/101/online",
            data={
                "video": (
                    BytesIO(video_container(60, brand=b"qt  ")),
                    "room-tour.mov",
                    "video/quicktime",
                ),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(mov_upload.status_code, 302)
        manager_page = hotel_two_manager.get(
            "/workspace/manager/online-settings"
        )
        self.assertIn(b"MP4 or MOV video", manager_page.data)
        with self.app_module.app.app_context():
            saved_listing = self.app_module.get_db().execute(
                """SELECT video_path FROM online_room_listings
                WHERE hotel_id = ? AND room_number = '101'""",
                (hotel_two_id,),
            ).fetchone()
            self.assertRegex(
                saved_listing["video_path"],
                r"^[0-9a-f-]{36}/[a-f0-9]{32}\.mov$",
            )
        guest_rooms = hotel_two_manager.get(
            f"/api/public/hotels/{hotel_two_slug}/rooms",
            query_string={"check_in": check_in, "check_out": check_out},
        )
        room_media = guest_rooms.get_json()["rooms"][0]
        served_mov = hotel_two_manager.get(
            urlparse(room_media["video_url"]).path,
            headers={"Range": "bytes=0-15"},
        )
        self.assertEqual(served_mov.status_code, 206)
        self.assertEqual(served_mov.mimetype, "video/quicktime")
        served_mov.close()

        long_video_upload = hotel_two_manager.post(
            "/rooms/101/online",
            data={
                "video": (
                    BytesIO(video_container(181, brand=b"qt  ")),
                    "too-long.mov",
                    "video/quicktime",
                ),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(long_video_upload.status_code, 302)
        manager_page = hotel_two_manager.get(
            "/workspace/manager/online-settings"
        )
        self.assertIn(b"The room video must be 3 minutes or shorter", manager_page.data)
        self.assertIn(b"online-room-video-preview", manager_page.data)
        with self.app_module.app.app_context():
            saved_listing = self.app_module.get_db().execute(
                """SELECT video_path FROM online_room_listings
                WHERE hotel_id = ? AND room_number = '101'""",
                (hotel_two_id,),
            ).fetchone()
            self.assertTrue(saved_listing["video_path"].endswith(".mov"))

        one_workspace = hotel_one_manager.get("/workspace/manager/rooms")
        two_workspace = hotel_two_manager.get("/workspace/manager/rooms")
        self.assertIn("Standard • ₦50,000".encode(), one_workspace.data)
        self.assertNotIn("Suite • ₦90,000".encode(), one_workspace.data)
        self.assertIn("Suite • ₦90,000".encode(), two_workspace.data)
        self.assertNotIn("Standard • ₦50,000".encode(), two_workspace.data)

        stay_start = (date.today() + timedelta(days=3)).isoformat()
        stay_end = (date.today() + timedelta(days=4)).isoformat()
        with self.app_module.app.app_context():
            hotel_two = self.app_module.hotel_details(hotel_two_id)

        reception = self.app_module.app.test_client()
        response = reception.post("/login/reception", data={
            "username": "reception-two",
            "password": "ReceptionPass123!",
        })
        self.assertEqual(response.status_code, 302)
        response = reception.post("/rooms/101/status", data={
            "status": "cleaning",
            "reference": "true",
        })
        self.assertEqual(response.status_code, 302)
        guest = self.app_module.app.test_client()
        hotel_directory = guest.get("/book-legacy")
        self.assertEqual(hotel_directory.status_code, 200)
        self.assertNotIn(b"Labim Test Hotel", hotel_directory.data)
        self.assertNotIn(b"Other Test Hotel", hotel_directory.data)
        self.assertNotIn(b'<select name="hotel"', hotel_directory.data)
        filtered_directory = guest.get("/book-legacy", query_string={
            "state": "Enugu",
            "city": "enu",
        })
        self.assertEqual(filtered_directory.status_code, 200)
        self.assertNotIn(b"Other Test Hotel", filtered_directory.data)
        self.assertNotIn(b"Labim Test Hotel", filtered_directory.data)
        search = guest.get("/book-legacy", query_string={
            "hotel": hotel_two["slug"],
            "check_in": stay_start,
            "check_out": stay_end,
        })
        self.assertEqual(search.status_code, 200)
        self.assertIn(b"No listed rooms available", search.data)
        self.assertNotIn(b"Photo 1 of Room 101", search.data)

        response = reception.post("/rooms/101/status", data={
            "status": "available",
            "reference": "true",
        })
        self.assertEqual(response.status_code, 302)
        search = guest.get("/book-legacy", query_string={
            "hotel": hotel_two["slug"],
            "check_in": stay_start,
            "check_out": stay_end,
        })
        self.assertEqual(search.status_code, 200)
        self.assertIn(b"Other Test Hotel", search.data)
        self.assertIn(b"Suite", search.data)
        self.assertIn(b"Photo 1 of Room 101", search.data)
        self.assertIn(b"Photo 2 of Room 101", search.data)
        self.assertIn(b"Photo 5 of Room 101", search.data)
        self.assertIn(b'<dialog class="public-guest-dialog"', search.data)
        self.assertIn(b'id="public-guest-details-title">Guest details', search.data)
        self.assertIn(b"static/app.js", search.data)

        price_filtered_directory = guest.get("/book-legacy", query_string={
            "check_in": stay_start,
            "check_out": stay_end,
            "price_range": "50000-100000",
        })
        self.assertEqual(price_filtered_directory.status_code, 200)
        self.assertIn(b"Other Test Hotel", price_filtered_directory.data)
        self.assertIn(b"1 available room from", price_filtered_directory.data)
        self.assertNotIn(b"Labim Test Hotel", price_filtered_directory.data)

        price_filtered_search = guest.get("/book-legacy", query_string={
            "hotel": hotel_two["slug"],
            "check_in": stay_start,
            "check_out": stay_end,
            "price_range": "100000-200000",
        })
        self.assertEqual(price_filtered_search.status_code, 200)
        self.assertIn(b"No listed rooms available", price_filtered_search.data)

        with guest.session_transaction() as guest_session:
            csrf_token = guest_session["public_booking_csrf"]

        with patch.object(
            self.app_module,
            "send_reception_booking_email",
        ) as send_reception_email:
            send_reception_email.return_value = None
            response = guest.post("/book-legacy", data={
                "csrf_token": csrf_token,
                "hotel_id": hotel_two_id,
                "hotel_slug": hotel_two["slug"],
                "room_number": "101",
                "check_in": stay_start,
                "check_out": stay_end,
                "guest_name": "Guest Two",
                "email": "guest@example.com",
                "phone": "08000000000",
            })
        self.assertEqual(response.status_code, 302)
        send_reception_email.assert_called_once()
        email_args = send_reception_email.call_args.args
        self.assertEqual(
            (email_args[0], email_args[1], *email_args[3:]),
            (f"reception-{hotel_two_id[:8]}@example.com", "Other Test Hotel",
             "Guest Two", "guest@example.com", "08000000000", "101",
             stay_start, stay_end, 90000),
        )
        confirmation = guest.get("/booking/confirmation")
        self.assertEqual(confirmation.status_code, 200)
        self.assertIn(b"Other Test Hotel", confirmation.data)
        self.assertIn(b"Paystack", confirmation.data)
        self.assertIn(b"notification has been emailed", confirmation.data)
        self.assertIn(b"checkout.paystack.com", confirmation.data)

        with self.app_module.app.app_context():
            booking = self.app_module.get_db().execute(
                "SELECT * FROM reservations WHERE guest_name = 'Guest Two'"
            ).fetchone()
            self.assertEqual(booking["hotel_id"], hotel_two_id)
            self.assertEqual(booking["room_number"], "101")
            self.assertEqual(
                self.app_module.get_db().execute(
                    "SELECT hotel_id FROM online_booking_settings WHERE hotel_id = ?",
                    (hotel_two_id,),
                ).fetchone()["hotel_id"],
                hotel_two_id,
            )
            booking_payment = self.app_module.get_db().execute(
                """SELECT reference, amount, status, payout_status
                FROM hotel_booking_payments WHERE reservation_id = ?""",
                (booking["id"],),
            ).fetchone()
            self.assertEqual(booking_payment["amount"], 9000000)
            self.assertEqual(booking_payment["status"], "pending")
        with patch.dict(
            "os.environ", {"HAIDWARE_CONTROLLER_WHATSAPP": "+2348012345678"}
        ):
            payment_return = guest.get(
                "/paystack/hotel-booking/callback",
                query_string={"reference": booking_payment["reference"]},
            )
        self.assertEqual(payment_return.status_code, 302)
        payment_status = guest.get(
            "/api/public/booking-status",
            query_string={
                "token": self.app_module.booking_push_token(
                    booking["id"], hotel_two_id
                ),
            },
        )
        self.assertTrue(payment_status.get_json()["payment_received"])
        self.assertFalse(payment_status.get_json()["booking_approved"])

        response = reception.post(
            f"/online-bookings/{booking['id']}/confirm"
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(
            f"/workspace/reception/calendar?reference_date={stay_start}",
            response.headers["Location"],
        )
        approved_calendar = reception.get(response.headers["Location"])
        self.assertEqual(approved_calendar.status_code, 200)
        self.assertIn(b"Booked", approved_calendar.data)
        self.assertIn(b"Guest Two \xc2\xb7 Online", approved_calendar.data)
        checkout_page = reception.get("/workspace/reception/checkout")
        self.assertEqual(checkout_page.status_code, 200)
        self.assertNotIn(b"Guest Two", checkout_page.data)
        with self.app_module.app.app_context():
            confirmed = self.app_module.get_db().execute(
                "SELECT status, amount_paid FROM reservations WHERE id = ?",
                (booking["id"],),
            ).fetchone()
            room_after_confirmation = self.app_module.get_db().execute(
                "SELECT status FROM rooms WHERE hotel_id = ? AND number = '101'",
                (hotel_two_id,),
            ).fetchone()
            payment = self.app_module.get_db().execute(
                "SELECT hotel_id, amount FROM payments WHERE reservation_id = ?",
                (booking["id"],),
            ).fetchone()
            self.assertEqual(confirmed["status"], "booked")
            self.assertEqual(confirmed["amount_paid"], 90000)
            self.assertEqual(room_after_confirmation["status"], "available")
            self.assertEqual(payment["hotel_id"], hotel_two_id)
            self.assertEqual(payment["amount"], 90000)

        with self.app_module.app.app_context():
            future_room = self.app_module.reference_rooms(
                hotel_id=hotel_two_id,
                as_of_date=date.fromisoformat(stay_start),
            )[0]
        self.assertEqual(future_room["status"], "Booked")
        self.assertEqual(future_room["guest"], "Guest Two")

        manager_dashboard = hotel_two_manager.get("/workspace/manager/dashboard")
        self.assertEqual(manager_dashboard.status_code, 200)
        self.assertIn(b"Available", manager_dashboard.data)

        response = reception.post("/rooms/101/status", data={
            "status": "cleaning",
            "reference": "true",
        })
        self.assertEqual(response.status_code, 302)
        manager_dashboard = hotel_two_manager.get("/workspace/manager/dashboard")
        self.assertIn(b"Cleaning", manager_dashboard.data)
        with self.app_module.app.app_context():
            future_room = self.app_module.reference_rooms(
                hotel_id=hotel_two_id,
                as_of_date=date.fromisoformat(stay_start),
            )[0]
        self.assertEqual(future_room["status"], "Cleaning")
        with self.app_module.app.app_context():
            self.assertEqual(
                self.app_module.get_db().execute(
                    "SELECT status FROM rooms WHERE hotel_id = ? AND number = '101'",
                    (hotel_two_id,),
                ).fetchone()["status"],
                "cleaning",
            )

        hotel_two_availability = guest.get("/book-legacy", query_string={
            "hotel": hotel_two["slug"],
            "check_in": stay_start,
            "check_out": stay_end,
        })
        self.assertIn(b"No listed rooms available", hotel_two_availability.data)
        with self.app_module.app.app_context():
            hotel_one = self.app_module.hotel_details(hotel_one_id)
        hotel_one_availability = guest.get("/book-legacy", query_string={
            "hotel": hotel_one["slug"],
            "check_in": stay_start,
            "check_out": stay_end,
        })
        self.assertIn(b"No listed rooms available", hotel_one_availability.data)
        reception_one = self.app_module.app.test_client()
        response = reception_one.post("/login/reception", data={
            "username": "reception-one",
            "password": "ReceptionPass123!",
        })
        self.assertEqual(response.status_code, 302)
        response = reception_one.post("/rooms/101/status", data={
            "status": "available",
            "reference": "true",
        })
        self.assertEqual(response.status_code, 302)
        hotel_one_availability = guest.get("/book-legacy", query_string={
            "hotel": hotel_one["slug"],
            "check_in": stay_start,
            "check_out": stay_end,
        })
        self.assertIn("Standard · Room 101".encode(), hotel_one_availability.data)
        self.assertNotIn("Suite · Room 101".encode(), hotel_one_availability.data)
        multiple_photos = hotel_two_manager.post(
            "/rooms/101/online",
            data={
                "photos": [
                    (BytesIO(b"\x89PNG\r\n\x1a\nfirst"), "first.png", "image/png"),
                    (BytesIO(b"\x89PNG\r\n\x1a\nsecond"), "second.png", "image/png"),
                ],
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(multiple_photos.status_code, 302)
        with self.app_module.app.app_context():
            saved_listing = self.app_module.get_db().execute(
                """SELECT photo_path, photo_paths FROM online_room_listings
                WHERE hotel_id = ? AND room_number = '101'""",
                (hotel_two_id,),
            ).fetchone()
            self.assertEqual(
                len(self.app_module.room_photo_paths(dict(saved_listing))),
                2,
            )

    def test_legacy_sqlite_records_are_assigned_to_labim(self):
        legacy_directory = Path(tempfile.mkdtemp())
        try:
            shutil.copy2(
                Path(__file__).resolve().parents[1] / "app.py",
                legacy_directory / "app.py",
            )
            shutil.copytree(
                Path(__file__).resolve().parents[1] / "templates",
                legacy_directory / "templates",
            )
            shutil.copytree(
                Path(__file__).resolve().parents[1] / "static",
                legacy_directory / "static",
            )
            (legacy_directory / "instance").mkdir()
            connection = sqlite3.connect(
                legacy_directory / "instance" / "booking_os.sqlite3"
            )
            connection.executescript(
                """
                CREATE TABLE rooms (
                    number TEXT PRIMARY KEY, name TEXT NOT NULL,
                    beds INTEGER NOT NULL, rate INTEGER NOT NULL, status TEXT NOT NULL
                );
                INSERT INTO rooms VALUES ('101', 'Standard', 1, 50000, 'available');
                CREATE TABLE reservations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, guest_name TEXT NOT NULL,
                    email TEXT NOT NULL, phone TEXT NOT NULL, room_number TEXT NOT NULL,
                    check_in TEXT NOT NULL, check_out TEXT NOT NULL, amount INTEGER NOT NULL,
                    payment_method TEXT NOT NULL, payment_status TEXT NOT NULL DEFAULT 'pending',
                    status TEXT NOT NULL DEFAULT 'checked_in', created_at TEXT NOT NULL
                );
                INSERT INTO reservations VALUES
                    (1, 'Legacy Guest', '', '0800000000', '101', '2030-01-01',
                     '2030-01-02', 50000, 'Transfer', 'paid', 'booked', 'now');
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT NOT NULL UNIQUE,
                    username TEXT NOT NULL UNIQUE, password TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                INSERT INTO users VALUES (1, 'manager', 'legacy-manager', 'hash', 'now');
                CREATE TABLE payments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, reservation_id INTEGER NOT NULL,
                    room_number TEXT NOT NULL, amount INTEGER NOT NULL, balance INTEGER NOT NULL,
                    method TEXT NOT NULL, received_by TEXT NOT NULL, created_at TEXT NOT NULL
                );
                INSERT INTO payments VALUES
                    (1, 1, '101', 50000, 0, 'Transfer', 'Reception', 'now');
                CREATE TABLE app_migrations (name TEXT PRIMARY KEY);
                CREATE TABLE online_room_listings (
                    room_number TEXT PRIMARY KEY, description TEXT NOT NULL DEFAULT '',
                    photo_path TEXT NOT NULL DEFAULT '', enabled INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO online_room_listings VALUES ('101', 'Legacy room', '', 0, 'now');
                CREATE TABLE online_booking_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1), bank_name TEXT NOT NULL DEFAULT '',
                    account_name TEXT NOT NULL DEFAULT '', account_number TEXT NOT NULL DEFAULT '',
                    reception_whatsapp TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL
                );
                INSERT INTO online_booking_settings
                    VALUES (1, 'Legacy Bank', 'Labim Hotel', '12345678', '+2348012345678', 'now');
                """
            )
            connection.commit()
            connection.close()

            spec = importlib.util.spec_from_file_location(
                "legacy_sqlite_test_app", legacy_directory / "app.py"
            )
            legacy_app = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = legacy_app
            spec.loader.exec_module(legacy_app)
            legacy_app.SUPABASE_ENABLED = False
            with legacy_app.app.app_context():
                db = legacy_app.get_db()
                hotel_id = legacy_app.DEFAULT_HOTEL_ID
                self.assertEqual(
                    db.execute("SELECT hotel_id FROM rooms WHERE number = '101'").fetchone()[0],
                    hotel_id,
                )
                self.assertEqual(
                    db.execute("SELECT hotel_id FROM reservations WHERE id = 1").fetchone()[0],
                    hotel_id,
                )
                self.assertEqual(
                    db.execute("SELECT hotel_id FROM users WHERE username = 'legacy-manager'").fetchone()[0],
                    hotel_id,
                )
                self.assertEqual(
                    db.execute("SELECT bank_name FROM online_booking_settings WHERE hotel_id = ?", (hotel_id,)).fetchone()[0],
                    "Legacy Bank",
                )
                self.assertEqual(
                    db.execute(
                        "SELECT reception_email FROM online_booking_settings WHERE hotel_id = ?",
                        (hotel_id,),
                    ).fetchone()[0],
                    "",
                )
                db.execute(
                    "INSERT INTO hotels (id, name, slug, created_at) VALUES ('tenant-two', 'Second Hotel', 'second-hotel', 'now')"
                )
                db.execute(
                    "INSERT INTO rooms (number, hotel_id, name, beds, rate, status) VALUES ('101', 'tenant-two', 'Suite', 2, 90000, 'available')"
                )
                self.assertEqual(
                    db.execute("SELECT COUNT(*) FROM rooms WHERE number = '101'").fetchone()[0],
                    2,
                )
            sys.modules.pop(spec.name, None)
        finally:
            shutil.rmtree(legacy_directory)

    def test_reception_booking_email_uses_tls_and_includes_review_link(self):
        with self.app_module.app.test_request_context():
            with (
                patch.dict("os.environ", {
                    "SMTP_HOST": "smtp.example.com",
                    "SMTP_PORT": "587",
                    "SMTP_FROM_EMAIL": "bookings@example.com",
                    "SMTP_USERNAME": "smtp-user",
                    "SMTP_PASSWORD": "smtp-password",
                }),
                patch.object(self.app_module.smtplib, "SMTP") as smtp_factory,
            ):
                smtp = smtp_factory.return_value.__enter__.return_value
                self.app_module.send_reception_booking_email(
                    "reception@example.com",
                    "Test Hotel",
                    "booking-123",
                    "Guest Name",
                    "guest@example.com",
                    "+2348000000000",
                    "101",
                    "2030-01-01",
                    "2030-01-02",
                    50000,
                )

        smtp.starttls.assert_called_once()
        smtp.login.assert_called_once_with("smtp-user", "smtp-password")
        sent_message = smtp.send_message.call_args.args[0]
        self.assertEqual(sent_message["To"], "reception@example.com")
        self.assertIn("booking-123", sent_message.get_content())
        self.assertIn("Guest Name", sent_message.get_content())
        self.assertIn("/workspace/reception/online", sent_message.get_content())

    def test_google_hotel_distribution_schema_is_additive_and_idempotent(self):
        with self.app_module.app.app_context():
            self.app_module.init_db()
            db = self.app_module.get_db()
            tables = {
                row["name"] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            self.assertTrue({
                "google_hotel_mappings",
                "google_room_mappings",
                "google_rate_plan_mappings",
                "google_sync_outbox",
                "google_sync_attempts",
            }.issubset(tables))

            hotel_id = "google-schema-test-hotel"
            db.execute(
                """INSERT INTO hotels (id, name, slug, created_at)
                VALUES (?, 'Google Schema Test Hotel', ?, CURRENT_TIMESTAMP)""",
                (hotel_id, "google-schema-test-hotel"),
            )
            other_hotel_id = "google-schema-tenant-two"
            db.execute(
                """INSERT INTO hotels (id, name, slug, created_at)
                VALUES (?, 'Second Google Test Hotel', ?, CURRENT_TIMESTAMP)""",
                (other_hotel_id, "google-schema-tenant-two"),
            )
            db.execute(
                """INSERT INTO google_hotel_mappings
                (hotel_id, property_id, created_at, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                (hotel_id, "partner-hotel-schema-test"),
            )
            db.execute(
                """INSERT INTO google_hotel_mappings
                (hotel_id, property_id, created_at, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                (other_hotel_id, "partner-hotel-schema-test-two"),
            )
            for tenant_id in (hotel_id, other_hotel_id):
                db.execute(
                    """INSERT INTO google_room_mappings
                    (hotel_id, room_type, google_room_id, created_at, updated_at)
                    VALUES (?, 'Standard', 'standard', CURRENT_TIMESTAMP,
                            CURRENT_TIMESTAMP)""",
                    (tenant_id,),
                )
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM google_room_mappings WHERE room_type = 'Standard'"
                ).fetchone()[0],
                2,
            )
            db.execute(
                """INSERT INTO google_sync_outbox
                (id, hotel_id, event_type, dedupe_key, next_attempt_at,
                 created_at, updated_at)
                VALUES (?, ?, 'full_sync', ?, CURRENT_TIMESTAMP,
                        CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                ("google-outbox-schema-test", hotel_id, "schema-test-dedupe"),
            )
            db.execute(
                """INSERT INTO google_sync_attempts
                (outbox_id, attempt_number, attempted_at)
                VALUES (?, 1, CURRENT_TIMESTAMP)""",
                ("google-outbox-schema-test",),
            )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    """INSERT INTO google_sync_outbox
                    (id, hotel_id, event_type, dedupe_key, next_attempt_at,
                     created_at, updated_at)
                    VALUES (?, ?, 'full_sync', ?, CURRENT_TIMESTAMP,
                            CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""",
                    ("google-outbox-duplicate-test", hotel_id, "schema-test-dedupe"),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    """INSERT INTO google_sync_attempts
                    (outbox_id, attempt_number, attempted_at)
                    VALUES (?, 1, CURRENT_TIMESTAMP)""",
                    ("google-outbox-schema-test",),
                )

    def test_controller_can_manage_google_hotel_mappings_without_syncing(self):
        controller = self.app_module.app.test_client()
        with controller.session_transaction() as current_session:
            current_session["user_role"] = "controller"
            current_session["username"] = "mapping-controller"
        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            hotel_id = self.app_module.DEFAULT_HOTEL_ID
            db.execute(
                """INSERT INTO rooms
                (number, hotel_id, name, beds, rate, status)
                VALUES ('google-map-test-room', ?, 'Google Mapping Test',
                        1, 50000, 'available')""",
                (hotel_id,),
            )
            db.commit()
            outbox_before = db.execute(
                "SELECT COUNT(*) FROM google_sync_outbox WHERE hotel_id = ?",
                (hotel_id,),
            ).fetchone()[0]

        page = controller.get("/commandcenter/google-hotel-center")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Google Hotel Center mapping workspace", page.data)
        self.assertIn(b"Google Mapping Test", page.data)
        with controller.session_transaction() as current_session:
            csrf_token = current_session["controller_csrf_token"]

        invalid_match = controller.post(
            f"/commandcenter/hotels/{hotel_id}/google-mapping",
            data={
                "csrf_token": csrf_token,
                "property_id": "naijarooms-test-property",
                "google_hotel_id": "",
                "eligibility_status": "pending_review",
                "match_status": "matched",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Enter the Google hotel ID", invalid_match.data)
        saved_property = controller.post(
            f"/commandcenter/hotels/{hotel_id}/google-mapping",
            data={
                "csrf_token": csrf_token,
                "property_id": "naijarooms-test-property",
                "google_hotel_id": "",
                "eligibility_status": "pending_review",
                "match_status": "unmatched",
            },
        )
        self.assertEqual(saved_property.status_code, 302)
        saved_room = controller.post(
            f"/commandcenter/hotels/{hotel_id}/google-room-mapping",
            data={
                "csrf_token": csrf_token,
                "room_type": "Google Mapping Test",
                "google_room_id": "google-test-room",
                "is_active": "1",
            },
        )
        self.assertEqual(saved_room.status_code, 302)
        saved_rate_plan = controller.post(
            f"/commandcenter/hotels/{hotel_id}/google-rate-plan-mapping",
            data={
                "csrf_token": csrf_token,
                "source_key": "base-test",
                "google_package_id": "base-test",
                "name": "Base rate",
                "description": "Maps the existing room rate.",
                "refundable": "",
                "breakfast_included": "",
                "is_active": "1",
            },
        )
        self.assertEqual(saved_rate_plan.status_code, 302)

        with self.app_module.app.app_context():
            db = self.app_module.get_db()
            mapping = db.execute(
                "SELECT property_id, eligibility_status FROM google_hotel_mappings WHERE hotel_id = ?",
                (hotel_id,),
            ).fetchone()
            self.assertEqual(mapping["property_id"], "naijarooms-test-property")
            self.assertEqual(mapping["eligibility_status"], "pending_review")
            room_mapping = db.execute(
                """SELECT google_room_id, is_active FROM google_room_mappings
                WHERE hotel_id = ? AND room_type = 'Google Mapping Test'""",
                (hotel_id,),
            ).fetchone()
            self.assertEqual(room_mapping["google_room_id"], "google-test-room")
            self.assertEqual(room_mapping["is_active"], 1)
            rate_plan = db.execute(
                """SELECT source_key, google_package_id, refundable,
                breakfast_included, is_active FROM google_rate_plan_mappings
                WHERE hotel_id = ? AND source_key = 'base-test'""",
                (hotel_id,),
            ).fetchone()
            self.assertEqual(rate_plan["google_package_id"], "base-test")
            self.assertIsNone(rate_plan["refundable"])
            self.assertIsNone(rate_plan["breakfast_included"])
            self.assertEqual(rate_plan["is_active"], 1)
            self.assertEqual(
                db.execute(
                    "SELECT COUNT(*) FROM google_sync_outbox WHERE hotel_id = ?",
                    (hotel_id,),
                ).fetchone()[0],
                outbox_before,
            )


if __name__ == "__main__":
    unittest.main()
