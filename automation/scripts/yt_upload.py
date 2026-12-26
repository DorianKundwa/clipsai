"""Upload one video to a YouTube channel with RepostFlow's stored OAuth token. Prints the Shorts URL.

Runs inside RepostFlow's venv; post.py calls it like this:
    <RepostFlow>/venv/Scripts/python.exe yt_upload.py <channel_id> <video> <title> <description> [cover]
"""
import os
import sys

sys.path.insert(0, os.getcwd())  # RepostFlow folder (post.py sets cwd)
from googleapiclient.http import MediaFileUpload  # noqa: E402

from app import create_app  # noqa: E402
from app.models import YouTubeChannel  # noqa: E402
from app.services.youtube_service import get_youtube_client  # noqa: E402

channel_id, video, title, description = sys.argv[1:5]
cover = sys.argv[5] if len(sys.argv) > 5 else ""
body = {
    "snippet": {"title": title[:100], "description": description, "categoryId": "10"},
    "status": {"privacyStatus": "public", "selfDeclaredMadeForKids": False},
}

with create_app().app_context():
    ch = YouTubeChannel.query.filter_by(channel_id=channel_id).one()
    yt, err = get_youtube_client(ch.connected_account)
    if err:
        sys.exit(f"auth error for {ch.channel_name}: {err}")
    # One OAuth token can manage several channels; refuse to post to the wrong one.
    mine = [c["id"] for c in yt.channels().list(part="id", mine=True).execute().get("items", [])]
    if channel_id not in mine:
        sys.exit(f"token for {ch.channel_name} does not own {channel_id} (owns {mine})")
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(video, chunksize=5 * 1024 * 1024, resumable=True))
    resp = None
    while resp is None:
        _, resp = req.next_chunk()
    vid = resp["id"]
    if cover and os.path.exists(cover):
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(cover)).execute()
        except Exception as exc:  # unverified channels cannot set thumbnails; the video is still live
            print(f"thumbnail skipped: {exc}", file=sys.stderr)
    print(f"https://youtube.com/shorts/{vid}")
