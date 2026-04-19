import unittest
import os
import tempfile
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.main import (
    TIKTOK_API_HOSTNAME_FALLBACKS,
    app,
    _download_video_to_temp_file,
    _parse_tiktok_page,
)


class DownloadApiTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app, raise_server_exceptions=False)

    def test_rejects_non_tiktok_urls(self):
        response = self.client.post(
            "/api/download",
            json={"url": "https://example.com/video"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["detail"],
            "Only TikTok video or profile URLs are supported by this endpoint.",
        )

    def test_get_download_without_url_returns_help_message(self):
        response = self.client.get("/api/download")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["scanned_count"], 0)
        self.assertIn("Use POST /api/download", response.json()["message"])

    def test_download_file_retries_with_alt_api_hostname_on_unexpected_response(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            expected_path = os.path.join(temp_dir, "video.mp4")

            def fake_download(_url, opts):
                if "extractor_args" not in opts:
                    raise Exception("Unexpected response from webpage request")
                with open(expected_path, "wb") as handle:
                    handle.write(b"video-bytes")

            with patch("app.main.tempfile.mkdtemp", return_value=temp_dir):
                with patch("app.main._run_yt_dlp_download", side_effect=fake_download) as mock_run:
                    actual_dir, actual_path = _download_video_to_temp_file(
                        "https://www.tiktok.com/@creator/video/1234567890",
                        {"quiet": True},
                    )

            self.assertEqual(actual_dir, temp_dir)
            self.assertEqual(actual_path, expected_path)
            self.assertEqual(mock_run.call_count, 2)
            self.assertEqual(
                mock_run.call_args_list[1].args[1]["extractor_args"]["TikTok"]["api_hostname"],
                TIKTOK_API_HOSTNAME_FALLBACKS,
            )

    @patch("app.main._download_video_to_temp_file")
    def test_download_file_accepts_tiktok_page_url(self, mock_download):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_file = os.path.join(temp_dir, "video.mp4")
            with open(temp_file, "wb") as handle:
                handle.write(b"video-bytes")

            mock_download.return_value = (temp_dir, temp_file)

            response = self.client.get(
                "/api/download-file",
                params={
                    "url": "https://www.tiktok.com/@creator/video/1234567890",
                    "filename": "custom-name.mp4",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"video-bytes")
        self.assertIn("custom-name.mp4", response.headers["content-disposition"])
        mock_download.assert_called_once()

    @patch("app.main._extract_profile_entries")
    @patch("app.main._resolve_video_payload", new_callable=AsyncMock)
    def test_profile_respects_requested_max_results(self, mock_resolve, mock_profile):
        mock_profile.return_value = {
            "_type": "playlist",
            "title": "creator123",
            "uploader": "creator123",
            "entries": [
                {"id": "111", "title": "Video one", "url": "https://www.tiktok.com/@creator/video/111"},
                {"id": "222", "title": "Video two", "url": "https://www.tiktok.com/@creator/video/222"},
                {"id": "333", "title": "Video three", "url": "https://www.tiktok.com/@creator/video/333"},
            ],
        }
        mock_resolve.return_value = {
            "video_id": "111",
            "title": "Video one",
            "download_url": "https://cdn.example/video-1.mp4",
            "thumbnail_url": "https://cdn.example/thumb-1.jpg",
            "webpage_url": "https://www.tiktok.com/@creator/video/111",
        }

        response = self.client.post(
            "/api/download",
            json={"url": "https://www.tiktok.com/@creator", "max_results": 1},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["video_count"], 1)
        self.assertEqual(payload["scanned_count"], 1)
        self.assertEqual(len(payload["videos"]), 1)
        self.assertEqual(mock_resolve.await_count, 1)

    @patch("app.main._extract_video_info")
    @patch("app.main._fetch_tiktok_fallback", new_callable=AsyncMock)
    def test_fallback_failures_return_502(self, mock_fallback, mock_extract):
        mock_extract.side_effect = Exception("Unexpected response from webpage request")
        mock_fallback.side_effect = RuntimeError("fallback exploded")

        response = self.client.post(
            "/api/download",
            json={"url": "https://www.tiktok.com/@creator/video/1234567890"},
        )

        self.assertEqual(response.status_code, 502)
        self.assertIn("HTML fallback extraction failed", response.json()["detail"])

    @patch("app.main._extract_video_info")
    def test_success_response_includes_count_and_thumbnail(self, mock_extract):
        mock_extract.return_value = {
            "id": "123",
            "url": "https://cdn.example/video.mp4",
            "thumbnail": "https://cdn.example/thumb.jpg",
            "title": "Test title",
            "uploader": "creator123",
            "webpage_url": "https://www.tiktok.com/@creator/video/123",
        }

        response = self.client.post(
            "/api/download",
            json={"url": "https://www.tiktok.com/@creator/video/1234567890"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "mode": "video",
                "video_count": 1,
                "scanned_count": 1,
                "has_more": False,
                "next_start_index": None,
                "total_entries": 1,
                "download_url": "https://cdn.example/video.mp4",
                "thumbnail_url": "https://cdn.example/thumb.jpg",
                "title": "Test title",
                "uploader": "creator123",
                "videos": [
                    {
                        "video_id": "123",
                        "title": "Test title",
                        "download_url": "https://cdn.example/video.mp4",
                        "thumbnail_url": "https://cdn.example/thumb.jpg",
                        "webpage_url": "https://www.tiktok.com/@creator/video/123",
                    }
                ],
                "message": "Video info extracted successfully.",
            },
        )

    @patch("app.main._extract_video_info")
    def test_get_download_with_url_uses_same_flow(self, mock_extract):
        mock_extract.return_value = {
            "id": "123",
            "url": "https://cdn.example/video.mp4",
            "thumbnail": "https://cdn.example/thumb.jpg",
            "title": "Test title",
            "uploader": "creator123",
            "webpage_url": "https://www.tiktok.com/@creator/video/123",
        }

        response = self.client.get(
            "/api/download",
            params={"url": "https://www.tiktok.com/@creator/video/1234567890"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["mode"], "video")
        self.assertEqual(response.json()["scanned_count"], 1)
        self.assertEqual(response.json()["download_url"], "https://cdn.example/video.mp4")

    @patch("app.main._extract_profile_entries")
    @patch("app.main._resolve_video_payload", new_callable=AsyncMock)
    def test_get_download_accepts_max_results_query(self, mock_resolve, mock_profile):
        mock_profile.return_value = {
            "_type": "playlist",
            "title": "creator123",
            "uploader": "creator123",
            "entries": [
                {"id": "111", "title": "Video one", "url": "https://www.tiktok.com/@creator/video/111"},
                {"id": "222", "title": "Video two", "url": "https://www.tiktok.com/@creator/video/222"},
            ],
        }
        mock_resolve.return_value = {
            "video_id": "111",
            "title": "Video one",
            "download_url": "https://cdn.example/video-1.mp4",
            "thumbnail_url": "https://cdn.example/thumb-1.jpg",
            "webpage_url": "https://www.tiktok.com/@creator/video/111",
        }

        response = self.client.get(
            "/api/download",
            params={"url": "https://www.tiktok.com/@creator", "max_results": 1},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["video_count"], 1)
        self.assertEqual(response.json()["scanned_count"], 1)
        self.assertEqual(mock_resolve.await_count, 1)

    @patch("app.main._extract_profile_entries")
    @patch("app.main._resolve_video_payload", new_callable=AsyncMock)
    def test_profile_supports_start_index_for_load_more(self, mock_resolve, mock_profile):
        mock_profile.return_value = {
            "_type": "playlist",
            "title": "creator123",
            "uploader": "creator123",
            "entries": [
                {"id": "111", "title": "Video one", "url": "https://www.tiktok.com/@creator/video/111"},
                {"id": "222", "title": "Video two", "url": "https://www.tiktok.com/@creator/video/222"},
                {"id": "333", "title": "Video three", "url": "https://www.tiktok.com/@creator/video/333"},
            ],
        }
        mock_resolve.return_value = {
            "video_id": "222",
            "title": "Video two",
            "download_url": "https://cdn.example/video-2.mp4",
            "thumbnail_url": "https://cdn.example/thumb-2.jpg",
            "webpage_url": "https://www.tiktok.com/@creator/video/222",
        }

        response = self.client.post(
            "/api/download",
            json={"url": "https://www.tiktok.com/@creator", "max_results": 1, "start_index": 1},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["mode"], "profile")
        self.assertEqual(payload["video_count"], 1)
        self.assertEqual(payload["scanned_count"], 1)
        self.assertTrue(payload["has_more"])
        self.assertEqual(payload["next_start_index"], 2)
        self.assertEqual(payload["total_entries"], 3)
        self.assertEqual(payload["videos"][0]["video_id"], "222")
        self.assertEqual(mock_resolve.await_count, 1)

    @patch("app.main._extract_profile_entries")
    @patch("app.main._resolve_video_payload", new_callable=AsyncMock)
    def test_profile_response_includes_video_list(self, mock_resolve, mock_profile):
        mock_profile.return_value = {
            "_type": "playlist",
            "title": "creator123",
            "uploader": "creator123",
            "entries": [
                {
                    "id": "111",
                    "title": "Video one",
                    "url": "https://www.tiktok.com/@creator/video/111",
                },
                {
                    "id": "222",
                    "title": "Video two",
                    "url": "https://www.tiktok.com/@creator/video/222",
                },
            ],
        }
        mock_resolve.side_effect = [
            {
                "video_id": "111",
                "title": "Video one",
                "download_url": "https://cdn.example/video-1.mp4",
                "thumbnail_url": "https://cdn.example/thumb-1.jpg",
                "webpage_url": "https://www.tiktok.com/@creator/video/111",
            },
            {
                "video_id": "222",
                "title": "Video two",
                "download_url": "https://cdn.example/video-2.mp4",
                "thumbnail_url": "https://cdn.example/thumb-2.jpg",
                "webpage_url": "https://www.tiktok.com/@creator/video/222",
            },
        ]

        response = self.client.post(
            "/api/download",
            json={"url": "https://www.tiktok.com/@creator"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["mode"], "profile")
        self.assertEqual(payload["video_count"], 2)
        self.assertEqual(payload["scanned_count"], 2)
        self.assertFalse(payload["has_more"])
        self.assertIsNone(payload["next_start_index"])
        self.assertIsNone(payload["total_entries"])
        self.assertEqual(payload["uploader"], "creator123")
        self.assertEqual(len(payload["videos"]), 2)
        self.assertEqual(payload["videos"][0]["video_id"], "111")
        self.assertEqual(payload["videos"][1]["download_url"], "https://cdn.example/video-2.mp4")
        self.assertIn("Loaded 2 downloadable videos", payload["message"])

    @patch("app.main._extract_profile_entries")
    @patch("app.main._resolve_video_payload", new_callable=AsyncMock)
    def test_profile_skips_unresolvable_videos(self, mock_resolve, mock_profile):
        mock_profile.return_value = {
            "_type": "playlist",
            "title": "creator123",
            "uploader": "creator123",
            "entries": [
                {
                    "id": "111",
                    "title": "Video one",
                    "url": "https://www.tiktok.com/@creator/video/111",
                },
                {
                    "id": "222",
                    "title": "Video two",
                    "url": "https://www.tiktok.com/@creator/video/222",
                },
            ],
        }
        mock_resolve.side_effect = [
            {
                "video_id": "111",
                "title": "Video one",
                "download_url": "https://cdn.example/video-1.mp4",
                "thumbnail_url": "https://cdn.example/thumb-1.jpg",
                "webpage_url": "https://www.tiktok.com/@creator/video/111",
            },
            HTTPException(status_code=502, detail="Failed to extract video info"),
        ]

        response = self.client.post(
            "/api/download",
            json={"url": "https://www.tiktok.com/@creator"},
        )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["mode"], "profile")
        self.assertEqual(payload["video_count"], 1)
        self.assertEqual(payload["scanned_count"], 2)
        self.assertFalse(payload["has_more"])
        self.assertIsNone(payload["next_start_index"])
        self.assertIsNone(payload["total_entries"])
        self.assertEqual(payload["uploader"], "creator123")
        self.assertEqual(len(payload["videos"]), 1)
        self.assertEqual(payload["videos"][0]["video_id"], "111")
        self.assertIn("Skipped 1 entries", payload["message"])

    def test_parse_tiktok_page_supports_universal_data(self):
        html = """
        <html>
          <body>
            <script id="__UNIVERSAL_DATA_FOR_REHYDRATION__" type="application/json">
              {
                "__DEFAULT_SCOPE__": {
                  "webapp.video-detail": {
                    "itemInfo": {
                      "itemStruct": {
                        "desc": "Example title",
                        "author": {"uniqueId": "creator123"},
                        "video": {
                          "downloadAddr": "https://cdn.example/video.mp4",
                          "cover": "https://cdn.example/thumb.jpg"
                        }
                      }
                    }
                  }
                }
              }
            </script>
          </body>
        </html>
        """

        result = _parse_tiktok_page(html)

        self.assertEqual(
            result,
            {
                "video_count": 1,
                "video_id": None,
                "download_url": "https://cdn.example/video.mp4",
                "thumbnail_url": "https://cdn.example/thumb.jpg",
                "title": "Example title",
                "uploader": "creator123",
                "webpage_url": None,
            },
        )

    def test_parse_tiktok_page_supports_next_data(self):
        html = """
        <html>
          <body>
            <script id="__NEXT_DATA__" type="application/json">
              {
                "props": {
                  "pageProps": {
                    "itemInfo": {
                      "itemStruct": {
                        "desc": "Next data title",
                        "author": {"nickname": "next-creator"},
                        "video": {
                          "playAddr": "https://cdn.example/next-video.mp4",
                          "originCover": "https://cdn.example/next-thumb.jpg"
                        }
                      }
                    }
                  }
                }
              }
            </script>
          </body>
        </html>
        """

        result = _parse_tiktok_page(html)

        self.assertEqual(
            result,
            {
                "video_count": 1,
                "video_id": None,
                "download_url": "https://cdn.example/next-video.mp4",
                "thumbnail_url": "https://cdn.example/next-thumb.jpg",
                "title": "Next data title",
                "uploader": "next-creator",
                "webpage_url": None,
            },
        )


if __name__ == "__main__":
    unittest.main()
