import unittest

from website_reader import _validate_public_url, extract_pdf_text


class WebsiteReaderTests(unittest.TestCase):
    def test_rejects_non_http_scheme(self):
        with self.assertRaises(ValueError):
            _validate_public_url("file:///etc/passwd")

    def test_rejects_localhost(self):
        with self.assertRaises(ValueError):
            _validate_public_url("http://localhost:5000")

    def test_rejects_private_ip(self):
        with self.assertRaises(ValueError):
            _validate_public_url("http://127.0.0.1")

    def test_rejects_non_pdf_bytes(self):
        with self.assertRaises(ValueError):
            extract_pdf_text(b"not a pdf")


if __name__ == "__main__":
    unittest.main()
