"""End-to-end security regression tests for the fixed sandbox copy.

Run from the fixed app directory with the isolated demo venv:
    python -m unittest discover -s ../verification -p "test_*.py" -v
"""

from __future__ import annotations

import io
import os
import socket
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from PIL import Image

APP_DIR = Path(
    os.environ.get(
        "REPOPILOT_DEMO_APP_DIR",
        r"C:\Users\mino\AppData\Local\Temp\opencode\repopilot-realworld\vuln-flask-web-app",
    )
).resolve()
os.chdir(APP_DIR)
if str(APP_DIR) not in sys.path:
    sys.path.insert(0, str(APP_DIR))

os.environ.setdefault("FLASK_SECRET_KEY", "repopilot-demo-test-secret")
os.environ.pop("VULN_FLASK_APP_API_KEY", None)

from app import app  # noqa: E402
from db_helper import db_helper  # noqa: E402
from vulns.ssrf import ssrf as ssrf_module  # noqa: E402

app.config.update(TESTING=True)


def make_png(size=(4, 4)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buffer, format="PNG")
    return buffer.getvalue()


class FixedAppSecurityTests(unittest.TestCase):
    def setUp(self):
        app.config.update(TESTING=True)
        self.client = app.test_client()
        db_helper.reset_database()

    # ------------------------------------------------------------------ auth
    def test_passwords_are_salted_hashes_not_md5(self):
        rows = dict(db_helper.execute_read("SELECT username, password FROM users"))
        self.assertEqual(set(rows), {"admin", "robso"})
        for value in rows.values():
            self.assertNotEqual(len(value), 32)
            self.assertTrue(value.startswith(("scrypt:", "pbkdf2:")))
        self.assertNotEqual(rows["admin"], rows["robso"])

    def test_sql_injection_login_does_not_bypass_authentication(self):
        for username, password in [
            ("admin' --", "anything"),
            ("admin' OR '1'='1' --", "anything"),
            ("' OR 1=1 --", "' OR 1=1 --"),
        ]:
            response = self.client.post(
                "/sql-injection/login",
                data={"username": username, "password": password},
            )
            body = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200)
            self.assertIn("Invalid Credentials", body)
            self.assertNotIn("Login successful!", body)

        success = self.client.post(
            "/sql-injection/login",
            data={"username": "admin", "password": "Admin123"},
        )
        self.assertIn("Login successful!", success.get_data(as_text=True))
        self.assertEqual(db_helper.execute_read("SELECT COUNT(*) FROM users")[0][0], 2)

    def test_sql_injection_search_is_parameterized(self):
        normal = self.client.get("/sql-injection/search", query_string={"q": "Uno"})
        body = normal.get_data(as_text=True)
        self.assertEqual(normal.status_code, 200)
        self.assertIn("Uno", body)
        self.assertNotIn("Sword", body)

        attack = self.client.get("/sql-injection/search", query_string={"q": "' OR 1=1 --"})
        attack_body = attack.get_data(as_text=True)
        self.assertEqual(attack.status_code, 200)
        self.assertNotIn("Uno", attack_body)
        self.assertNotIn("Sword", attack_body)

    def test_idor_uses_signed_session_and_cannot_be_switched_with_cookie(self):
        self.assertEqual(self.client.get("/idor/profile").status_code, 302)

        bad_login = self.client.post(
            "/idor/login", data={"username": "admin", "password": "wrong"}
        )
        self.assertEqual(bad_login.status_code, 200)

        login = self.client.post(
            "/idor/login",
            data={"username": "robso", "password": "robso1980"},
            follow_redirects=False,
        )
        self.assertEqual(login.status_code, 302)
        self.assertIn("/idor/profile", login.headers["Location"])

        profile = self.client.get("/idor/profile")
        self.assertEqual(profile.status_code, 200)
        self.assertIn("Logged User: 2 - robso", profile.get_data(as_text=True))

        # Legacy attack: forcing user_id=1 in a readable cookie must not switch
        # the authenticated identity to the admin account.
        self.client.set_cookie("user_id", "1")
        self.client.set_cookie("session_token", "anything")
        after = self.client.get("/idor/profile")
        body = after.get_data(as_text=True)
        self.assertEqual(after.status_code, 200)
        self.assertIn("Logged User: 2 - robso", body)
        self.assertNotIn("admin", body)

    # ------------------------------------------------------------------- xss
    def test_reflected_xss_is_escaped(self):
        payload = '<script>alert("repopilot-xss")</script>'
        response = self.client.get("/xss/reflected", query_string={"search": payload})
        body = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(payload, body)
        self.assertIn("&lt;script&gt;alert", body)

    def test_stored_xss_is_escaped(self):
        payload = '<img src=x onerror=alert("repopilot-stored")>'
        post = self.client.post("/xss/stored", data={"message": payload})
        self.assertEqual(post.status_code, 200)
        self.assertNotIn(payload, post.get_data(as_text=True))
        self.assertIn("&lt;img src=x onerror=", post.get_data(as_text=True))

        page = self.client.get("/xss/stored")
        self.assertNotIn(payload, page.get_data(as_text=True))
        self.assertIn("&lt;img src=x onerror=", page.get_data(as_text=True))

    # --------------------------------------------------------- path traversal
    def test_path_traversal_is_blocked(self):
        for payload in ("../../Dockerfile", "..\\..\\Dockerfile", "../app.py"):
            response = self.client.get("/path-traversal-img", query_string={"img": payload})
            self.assertEqual(response.status_code, 404, payload)
            self.assertNotIn("FROM python", response.get_data(as_text=True))

        valid = self.client.get(
            "/path-traversal-img", query_string={"img": "84721189311536093217.jpg"}
        )
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.mimetype, "image/jpeg")
        valid.close()

    # ---------------------------------------------------------------- iframe
    def test_iframe_injection_is_restricted_to_local_pages(self):
        for payload in (
            "https://evil.example/phish",
            "javascript:alert(1)",
            "//evil.example/frame",
            "/static/pages/../../app.py",
        ):
            response = self.client.get("/iframe-injection", query_string={"page": payload})
            body = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn("evil.example", body)
            self.assertNotIn("javascript:", body)
            self.assertIn('src="/static/pages/about.html"', body)

        legacy = self.client.get(
            "/iframe-injection", query_string={"page": "/static/pages/about.html"}
        )
        self.assertIn('src="/static/pages/about.html"', legacy.get_data(as_text=True))

    # ---------------------------------------------------------------- upload
    def test_file_upload_sanitizes_names_and_never_calls_a_shell(self):
        png = make_png()
        uploads = Path(app.config["PUBLIC_UPLOAD_FOLDER"])

        with mock.patch("os.system", side_effect=AssertionError("shell must not be used")):
            traversal = self.client.post(
                "/file-upload",
                data={"file": (io.BytesIO(png), "../../photo.png")},
                content_type="multipart/form-data",
            )
            command_name = r'evil\" & echo pwned > pwned.txt & \".png'
            command_injection = self.client.post(
                "/file-upload",
                data={"file": (io.BytesIO(png), command_name)},
                content_type="multipart/form-data",
            )

        self.assertEqual(traversal.status_code, 200)
        self.assertIn("/static/uploads/photo.min.png", traversal.get_data(as_text=True))
        self.assertTrue((uploads / "photo.min.png").is_file())
        self.assertFalse((APP_DIR / "photo.png").exists())
        self.assertFalse((APP_DIR / "photo.png.min.png").exists())

        self.assertEqual(command_injection.status_code, 200)
        self.assertFalse((APP_DIR / "pwned.txt").exists())
        command_file = uploads / "evil__echo_pwned__pwned.txt__.min.png"
        self.assertTrue(command_file.is_file())
        self.assertNotIn("&", command_file.name)
        self.assertNotIn(" ", command_file.name)

        with Image.open(uploads / "photo.min.png") as resized:
            self.assertEqual(resized.format, "PNG")
            self.assertEqual(resized.size, (2, 2))

    def test_file_upload_rejects_invalid_extensions_and_fake_images(self):
        png = make_png()
        uploads = Path(app.config["PUBLIC_UPLOAD_FOLDER"])
        before = {path.name for path in uploads.iterdir()}

        invalid_extension = self.client.post(
            "/file-upload",
            data={"file": (io.BytesIO(png), "shell.py")},
            content_type="multipart/form-data",
        )
        self.assertEqual(invalid_extension.status_code, 422)

        fake_image = self.client.post(
            "/file-upload",
            data={"file": (io.BytesIO(b"not an image"), "fake.png")},
            content_type="multipart/form-data",
        )
        self.assertEqual(fake_image.status_code, 422)

        missing_file = self.client.post("/file-upload", data={}, content_type="multipart/form-data")
        self.assertEqual(missing_file.status_code, 400)
        self.assertEqual({path.name for path in uploads.iterdir()}, before)

    # ------------------------------------------------------------------ ssrf
    def test_ssrf_blocks_file_private_loopback_metadata_and_odd_ports(self):
        uploads = Path(app.config["PUBLIC_UPLOAD_FOLDER"])
        downloaded = uploads / "downloaded-image.png"
        downloaded.unlink(missing_ok=True)

        blocked_urls = [
            "file:///etc/passwd",
            "http://127.0.0.1/",
            "http://localhost:5000/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal.png",
            "http://[::1]/",
            "http://example.com@127.0.0.1/",
            "http://example.com:22/image.png",
            "ftp://example.com/image.png",
        ]
        for url in blocked_urls:
            response = self.client.post(
                "/ssrf",
                data={"name": "demo", "email": "demo@example.test", "imageUrl": url},
            )
            body = response.get_data(as_text=True)
            self.assertEqual(response.status_code, 400, url)
            self.assertIn("must be a public http(s) URL", body, url)
            self.assertNotIn("root:x:0:0", body)
            self.assertFalse(downloaded.exists(), url)

    def test_ssrf_validator_requires_every_resolved_address_to_be_public(self):
        def getaddrinfo_for(*addresses):
            return [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))
                for address in addresses
            ]

        with mock.patch.object(
            ssrf_module.socket, "getaddrinfo", return_value=getaddrinfo_for("93.184.216.34")
        ):
            self.assertTrue(ssrf_module._is_public_http_url("https://example.com/image.png"))

        with mock.patch.object(
            ssrf_module.socket, "getaddrinfo", return_value=getaddrinfo_for("10.0.0.5")
        ):
            self.assertFalse(ssrf_module._is_public_http_url("http://internal.example/image.png"))

        with mock.patch.object(
            ssrf_module.socket,
            "getaddrinfo",
            return_value=getaddrinfo_for("93.184.216.34", "127.0.0.1"),
        ):
            self.assertFalse(ssrf_module._is_public_http_url("https://mixed.example/image.png"))

        with self.assertRaises(urllib.error.URLError):
            ssrf_module._SafeRedirectHandler().redirect_request(
                mock.Mock(), None, 302, "Found", {}, "http://127.0.0.1/admin"
            )

    # ------------------------------------------------------ secrets / headers
    def test_no_known_secret_literals_render_or_remain_in_fixed_sources(self):
        home = self.client.get("/").get_data(as_text=True)
        self.assertNotIn("6LeIxAcTAAAA", home)
        self.assertNotIn("googleCatpchaSecretKey", home)

        for relative in ("api_keys.py", "db_helper.py", "templates/base.html"):
            text = (APP_DIR / relative).read_text(encoding="utf-8")
            for marker in ("6LeIxAcTAAAA", "M1DbPassword", "e64b78fc3bc91bcbc7dc232ba8ec59e0"):
                self.assertNotIn(marker, text, f"{marker} in {relative}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
