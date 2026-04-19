# TikTok Video Downloader

A starter web app scaffold for a TikTok download service using:

- Backend: Python + FastAPI
- Frontend: React + Vite

## Project structure

- `backend/` — FastAPI backend service
- `frontend/` — React frontend app

## Setup

### Backend

```bash
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

This backend uses `yt-dlp` to extract TikTok video metadata and direct download URLs from TikTok pages.

## Known limitations

- TikTok frequently changes their page format, which can break the `yt-dlp` extractor
- If you get "Unexpected response from webpage request", update `yt-dlp` and try again
- If the issue persists, it may be due to TikTok's anti-bot measures or page changes
- For production use, consider using official TikTok APIs or approved third-party services

### Frontend

```bash
cd frontend
npm install
npm run dev
```

The Vite dev server proxies `/api` requests to `http://localhost:8000`, so keep the FastAPI backend running on that port during local development.

## Notes

- This starter includes a placeholder backend endpoint for TikTok downloads.
- TikTok video downloading may be restricted by terms of service and local law.
- Use official TikTok APIs or approved integration paths when building a production app.
