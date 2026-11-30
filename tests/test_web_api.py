"""The Studio's HTTP surface: uploads, previews, covers, waveform, queue."""

import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clipsai.web_server import create_app

SAME_ORIGIN = {"origin": "http://testserver"}


@pytest.fixture()
def media(tmp_path):
    path = tmp_path / "clip.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-f", "lavfi", "-i", "testsrc2=s=320x360:d=2:r=30",
            "-f", "lavfi", "-i", "sine=frequency=330:duration=2",
            "-shortest", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


@pytest.fixture()
def client(tmp_path, monkeypatch, media):
    # The allowlist replaces its defaults when set, which lets the test prove
    # both halves: inside the folder works, outside it is refused.
    monkeypatch.setenv("CLIPSAI_ALLOWED_ROOTS", str(tmp_path))
    app = create_app(output_dir=tmp_path / "outputs", static_dir=tmp_path / "web")
    return TestClient(app, base_url="http://testserver")


def test_upload_stores_a_supporting_file(client, tmp_path):
    response = client.post(
        "/api/pipeline/uploads",
        files={"file": ("brand.json", b'{"name": "campaign"}', "application/json")},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 200, response.text
    data = response.json()
    stored = Path(data["path"])
    assert stored.is_file() and stored.parent.name == ".library"
    assert stored.read_bytes() == b'{"name": "campaign"}'
    assert data["name"] == "brand.json"
    assert data["size"] == len(b'{"name": "campaign"}')


def test_upload_refuses_an_unsupported_extension(client):
    response = client.post(
        "/api/pipeline/uploads",
        files={"file": ("payload.exe", b"MZ", "application/octet-stream")},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 400
    assert "not accepted" in response.json()["error"]


def test_upload_requires_a_file(client):
    response = client.post(
        "/api/pipeline/uploads",
        files={"other": ("note.txt", b"hi", "text/plain")},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 400


def test_preview_outside_the_allowlist_is_forbidden(client, tmp_path):
    outside = tmp_path.parent / "outside.mp4"
    outside.write_bytes(b"not a video")
    response = client.post(
        "/api/pipeline/preview/look",
        json={"source_path": str(outside)},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 403
    assert "allowed media folders" in response.json()["detail"]


def test_preview_renders_the_named_looks(client, media):
    response = client.post(
        "/api/pipeline/preview/look",
        json={"source_path": str(media), "at": 0.5},
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 200, response.text
    frames = response.json()["frames"]
    assert len(frames) == 5
    assert frames[0]["image"].startswith("data:image/")
    assert {frame["name"] for frame in frames} == {
        "campaign", "punch", "cinema", "mono", "clean"
    }


def test_montage_needs_a_source(client):
    response = client.post("/api/montage", json={}, headers=SAME_ORIGIN)
    assert response.status_code == 400


def test_queue_rejects_an_unknown_job(client):
    response = client.post(
        "/api/pipeline/queue", json={"job_id": "does-not-exist"}, headers=SAME_ORIGIN
    )
    assert response.status_code == 400
    assert "Unknown job" in response.json()["error"]


def test_cancel_and_waveform_report_a_missing_job(client):
    assert client.post("/api/pipeline/jobs/nope/cancel").status_code == 404
    assert client.get("/api/pipeline/jobs/nope/waveform").status_code == 404


def test_job_accepts_and_validates_per_clip_overrides(client, media):
    response = client.post(
        "/api/pipeline/jobs",
        json={
            "source_path": str(media),
            "export_profile": "shorts",
            "clip_overrides": {"0": {"grade": "warm", "hook_seconds": 2}},
        },
        headers=SAME_ORIGIN,
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["config"]["clip_overrides"]["0"]["grade"] == "warm"

    rejected = client.post(
        "/api/pipeline/jobs",
        json={"source_path": str(media), "clip_overrides": {"0": {"grade": "neon"}}},
        headers=SAME_ORIGIN,
    )
    assert rejected.status_code == 400
    assert "neon" in rejected.json()["error"]


def test_poster_and_waveform_explain_that_no_clip_is_rendered_yet(client, media):
    job = client.post(
        "/api/pipeline/jobs",
        json={"source_path": str(media), "export_profile": "shorts"},
        headers=SAME_ORIGIN,
    ).json()
    job_id = job["job_id"]

    poster = client.post(
        f"/api/pipeline/jobs/{job_id}/poster", json={"index": 0}, headers=SAME_ORIGIN
    )
    assert poster.status_code == 400
    assert "no rendered video" in poster.json()["error"]

    waveform = client.get(f"/api/pipeline/jobs/{job_id}/waveform?index=0")
    assert waveform.status_code == 400


def test_stage_timings_are_reported_in_the_job_payload(client, media):
    job = client.post(
        "/api/pipeline/jobs",
        json={"source_path": str(media), "export_profile": "shorts"},
        headers=SAME_ORIGIN,
    )
    assert job.status_code == 201
    payload = job.json()
    assert "timings" in payload and isinstance(payload["timings"], dict)
    json.dumps(payload)  # the payload stays serialisable for the SSE stream
