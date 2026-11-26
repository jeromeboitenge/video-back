"""End-to-end tests for server-side rendering: upload real media, save a project, render, verify output."""
import io
import subprocess

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.core.config import settings
from app.main import app
from app.services.render.ffmpeg import ffmpeg_exe, probe
from app.services.render.jobs import claim_next_job, process_job


@pytest.fixture(scope="module")
def media_files(tmp_path_factory):
    root = tmp_path_factory.mktemp("fixtures")
    ff = ffmpeg_exe()
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
                    "-t", "3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(root / "clip.mp4")], check=True)
    subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=44100", "-t", "2", str(root / "tone.wav")], check=True)
    Image.new("RGB", (400, 300), (20, 120, 220)).save(root / "photo.png")
    return root


@pytest.fixture(autouse=True)
def storage_roots(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "media_root", str(tmp_path / "media"))
    monkeypatch.setattr(settings, "render_root", str(tmp_path / "renders"))


def register(client, email="renderer@example.com"):
    response = client.post("/api/v1/auth/register", json={"email": email, "password": "correct horse battery"})
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def upload(client, headers, path, mime):
    response = client.post("/api/v1/media", headers=headers, files={"file": (path.name, path.read_bytes(), mime)})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def tracks():
    return [
        {"id": "video-1", "name": "Video 1", "kind": "video", "color": "#fff", "muted": False, "hidden": False, "locked": False},
        {"id": "video-2", "name": "Video 2", "kind": "video", "color": "#fff", "muted": False, "hidden": False, "locked": False},
        {"id": "audio-1", "name": "Audio 1", "kind": "audio", "color": "#fff", "muted": False, "hidden": False, "locked": False},
    ]


def timeline_document(video_id, image_id, audio_id):
    return {
        "version": 1,
        "project": {"id": "local", "name": "Render test"},
        "canvas": {"width": 640, "height": 360, "fps": 25, "background": "#000000"},
        "tracks": tracks(),
        "assets": [
            {"id": "vid", "name": "clip.mp4", "kind": "video", "mimeType": "video/mp4", "size": 1, "cloudId": video_id},
            {"id": "img", "name": "photo.png", "kind": "image", "mimeType": "image/png", "size": 1, "cloudId": image_id},
            {"id": "aud", "name": "tone.wav", "kind": "audio", "mimeType": "audio/wav", "size": 1, "cloudId": audio_id},
        ],
        "clips": [
            {"id": "c1", "assetId": "vid", "trackId": "video-1", "start": 0, "duration": 2, "sourceOffset": 0.5, "volume": 1},
            {"id": "c2", "assetId": "img", "trackId": "video-2", "start": 2, "duration": 1.5, "sourceOffset": 0,
             "keyframes": [{"time": 0, "x": 0, "y": 0, "scale": 0.5, "rotation": 0, "opacity": 1}, {"time": 1.5, "x": 50, "y": 0, "scale": 1, "rotation": 10, "opacity": 1}]},
            {"id": "c3", "assetId": "aud", "trackId": "audio-1", "start": 1, "duration": 2, "sourceOffset": 0, "volume": 0.5, "transitionIn": 0.2},
        ],
        "imageLayers": [],
        "effects": [{"id": "e1", "assetId": "vid", "type": "monochrome", "strength": 100, "enabled": True}],
        "colorAdjustments": {},
        "textOverlays": [{"id": "t1", "kind": "title", "text": "Rendered title", "start": 0, "duration": 3.5, "position": "center", "fontSize": 60, "color": "#ffffff", "animation": "fade"}],
        "settings": {},
    }


def run_jobs(session_factory):
    processed = 0
    while job_id := claim_next_job(session_factory):
        process_job(job_id, session_factory)
        processed += 1
    return processed


def test_video_render_produces_playable_mp4_with_audio(media_files, session_factory, tmp_path):
    with TestClient(app) as client:
        headers = register(client)
        video_id = upload(client, headers, media_files / "clip.mp4", "video/mp4")
        image_id = upload(client, headers, media_files / "photo.png", "image/png")
        audio_id = upload(client, headers, media_files / "tone.wav", "audio/wav")
        project = client.post("/api/v1/projects", headers=headers, json={"name": "Render test", "document": timeline_document(video_id, image_id, audio_id)})
        assert project.status_code == 201
        project_id = project.json()["id"]

        queued = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "video", "format": "mp4", "resolution": 0.5, "quality": "draft"})
        assert queued.status_code == 202, queued.text
        job = queued.json()
        assert job["status"] == "queued"
        assert client.get(f"/api/v1/renders/{job['id']}/download", headers=headers).status_code == 409

        assert run_jobs(session_factory) == 1
        finished = client.get(f"/api/v1/renders/{job['id']}", headers=headers).json()
        assert finished["status"] == "completed", finished["error"]
        assert finished["progress"] == 1
        assert finished["output_info"]["has_audio"] is True

        download = client.get(f"/api/v1/renders/{job['id']}/download", headers=headers)
        assert download.status_code == 200
        assert download.headers["content-type"] == "video/mp4"
        assert "Render%20test.mp4" in download.headers["content-disposition"]
        output = tmp_path / "downloaded.mp4"
        output.write_bytes(download.content)
        info = probe(output)
        assert info.has_video and info.has_audio
        assert (info.width, info.height) == (320, 180)
        assert info.video_codec == "h264" and info.audio_codec == "aac"
        assert abs(info.duration - 3.5) < 0.15

        listed = client.get(f"/api/v1/renders?project_id={project_id}", headers=headers).json()
        assert [item["id"] for item in listed] == [job["id"]]


def test_webm_and_audio_exports_respect_format(media_files, session_factory, tmp_path):
    with TestClient(app) as client:
        headers = register(client)
        ids = [upload(client, headers, media_files / n, m) for n, m in (("clip.mp4", "video/mp4"), ("photo.png", "image/png"), ("tone.wav", "audio/wav"))]
        project_id = client.post("/api/v1/projects", headers=headers, json={"name": "Formats", "document": timeline_document(*ids)}).json()["id"]
        webm = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "video", "format": "webm", "resolution": 0.25, "quality": "draft", "include_audio": False}).json()
        audio = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "audio", "format": "wav"}).json()
        assert run_jobs(session_factory) == 2
        for job, check in ((webm, lambda i: i.video_codec == "vp9" and not i.has_audio and i.width == 160), (audio, lambda i: i.has_audio and not i.has_video)):
            body = client.get(f"/api/v1/renders/{job['id']}/download", headers=headers)
            assert body.status_code == 200, client.get(f"/api/v1/renders/{job['id']}", headers=headers).json()
            path = tmp_path / f"{job['id']}.{job['output_format']}"
            path.write_bytes(body.content)
            assert check(probe(path))


def test_image_render_composes_image_text_and_shape_layers(media_files, session_factory):
    with TestClient(app) as client:
        headers = register(client)
        image_id = upload(client, headers, media_files / "photo.png", "image/png")
        document = {
            "version": 1, "project": {"id": "p", "name": "Poster"},
            "canvas": {"width": 400, "height": 300, "fps": 30, "background": "#000000"},
            "tracks": [], "clips": [], "settings": {}, "effects": [], "textOverlays": [],
            "assets": [{"id": "img", "name": "photo.png", "kind": "image", "mimeType": "image/png", "size": 1, "cloudId": image_id}],
            "imageLayers": [
                {"id": "base", "type": "image", "assetId": "img", "name": "Photo"},
                {"id": "box", "type": "shape", "name": "Box", "shape": "rectangle", "fill": "#ff0000", "width": 20, "height": 20, "x": 30, "y": 0},
                {"id": "title", "type": "text", "name": "Title", "text": "Hi", "fontSize": 40, "color": "#00ff00", "y": -30},
            ],
        }
        created = client.post("/api/v1/projects", headers=headers, json={"name": "Poster", "document": document})
        assert created.status_code == 201, created.text
        layers = created.json()["document"]["imageLayers"]
        assert [layer["type"] for layer in layers] == ["image", "shape", "text"]
        assert layers[1]["fill"] == "#ff0000" and layers[2]["text"] == "Hi"
        fetched = client.get(f"/api/v1/projects/{created.json()['id']}", headers=headers).json()
        assert fetched["document"]["imageLayers"] == layers

        job = client.post(f"/api/v1/projects/{created.json()['id']}/renders", headers=headers, json={"kind": "image", "format": "png"}).json()
        run_jobs(session_factory)
        assert client.get(f"/api/v1/renders/{job['id']}", headers=headers).json()["status"] == "completed"
        image = Image.open(io.BytesIO(client.get(f"/api/v1/renders/{job['id']}/download", headers=headers).content)).convert("RGB")
        assert image.size == (400, 300)
        assert image.getpixel((320, 150)) == (255, 0, 0)  # shape centered at +30% x
        assert image.getpixel((50, 150)) == (20, 120, 220)  # photo underneath
        green = sum(1 for x in range(150, 250) for y in range(40, 80) if image.getpixel((x, y))[1] > 200 and image.getpixel((x, y))[0] < 80)
        assert green > 50  # text pixels around 30% above center


def test_render_requires_uploaded_media_and_owner(media_files, session_factory):
    with TestClient(app) as client:
        headers = register(client)
        document = timeline_document("missing-1", "missing-2", "missing-3")
        project_id = client.post("/api/v1/projects", headers=headers, json={"name": "Local only", "document": document}).json()["id"]
        rejected = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "video", "format": "mp4"})
        assert rejected.status_code == 422
        assert "clip.mp4" in rejected.json()["detail"]
        assert client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "video", "format": "png"}).status_code == 422

        other = register(client, "someone-else@example.com")
        assert client.post(f"/api/v1/projects/{project_id}/renders", headers=other, json={"kind": "video", "format": "mp4"}).status_code == 404


def test_cancel_delete_and_project_cleanup(media_files, session_factory, tmp_path):
    with TestClient(app) as client:
        headers = register(client)
        ids = [upload(client, headers, media_files / n, m) for n, m in (("clip.mp4", "video/mp4"), ("photo.png", "image/png"), ("tone.wav", "audio/wav"))]
        project_id = client.post("/api/v1/projects", headers=headers, json={"name": "Cleanup", "document": timeline_document(*ids)}).json()["id"]
        cancelled = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "audio", "format": "m4a"}).json()
        assert client.post(f"/api/v1/renders/{cancelled['id']}/cancel", headers=headers).json()["status"] == "cancelled"
        assert run_jobs(session_factory) == 0

        done = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "audio", "format": "m4a"}).json()
        run_jobs(session_factory)
        status = client.get(f"/api/v1/renders/{done['id']}", headers=headers).json()
        assert status["status"] == "completed", status["error"]
        other = register(client, "intruder@example.com")
        assert client.get(f"/api/v1/renders/{done['id']}/download", headers=other).status_code == 404
        outputs = list((tmp_path / "renders").rglob("*.m4a"))
        assert len(outputs) == 1

        assert client.delete(f"/api/v1/projects/{project_id}", headers=headers).status_code == 204
        assert client.get(f"/api/v1/renders/{done['id']}", headers=headers).status_code == 404
        assert not outputs[0].exists()


def test_failed_render_reports_error(media_files, session_factory, tmp_path):
    with TestClient(app) as client:
        headers = register(client)
        ids = [upload(client, headers, media_files / n, m) for n, m in (("clip.mp4", "video/mp4"), ("photo.png", "image/png"), ("tone.wav", "audio/wav"))]
        project_id = client.post("/api/v1/projects", headers=headers, json={"name": "Broken", "document": timeline_document(*ids)}).json()["id"]
        job = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "video", "format": "mp4", "resolution": 0.25}).json()
        for path in (tmp_path / "media").rglob("*.mp4"):
            path.write_bytes(b"not a video")  # corrupt the source after the job was queued
        run_jobs(session_factory)
        failed = client.get(f"/api/v1/renders/{job['id']}", headers=headers).json()
        assert failed["status"] == "failed"
        assert failed["error"]


def test_bundled_manrope_matches_editor_default_font():
    from app.services.render.fonts import load_font

    regular, bold = load_font("Manrope", False, False, 48), load_font(None, True, False, 48)
    assert regular.getname() == ("Manrope", "Regular")
    assert bold.getname() == ("Manrope", "Bold")
    assert bold.getlength("Frameforge") > regular.getlength("Frameforge")


def test_gif_and_frame_exports(media_files, session_factory):
    with TestClient(app) as client:
        headers = register(client)
        ids = [upload(client, headers, media_files / n, m) for n, m in (("clip.mp4", "video/mp4"), ("photo.png", "image/png"), ("tone.wav", "audio/wav"))]
        project_id = client.post("/api/v1/projects", headers=headers, json={"name": "Stills", "document": timeline_document(*ids)}).json()["id"]
        gif = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "video", "format": "gif", "resolution": 0.25, "fps": 30}).json()
        assert gif["status"] == "queued"
        # Frame at 2.75 s: the photo clip (image track) is on top after the video clip ended at 2 s.
        frame = client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "frame", "format": "jpeg", "time": 2.75, "quality": "high"}).json()
        assert client.post(f"/api/v1/projects/{project_id}/renders", headers=headers, json={"kind": "frame", "format": "mp4"}).status_code == 422
        assert run_jobs(session_factory) == 2

        body = client.get(f"/api/v1/renders/{gif['id']}/download", headers=headers)
        assert body.status_code == 200, client.get(f"/api/v1/renders/{gif['id']}", headers=headers).json()
        assert body.headers["content-type"] == "image/gif"
        animation = Image.open(io.BytesIO(body.content))
        assert animation.format == "GIF" and animation.size == (160, 90)
        assert animation.n_frames >= 40  # 3.5 s capped at 15 fps
        assert animation.info.get("loop") == 0

        still = Image.open(io.BytesIO(client.get(f"/api/v1/renders/{frame['id']}/download", headers=headers).content)).convert("RGB")
        assert still.size == (640, 360)
        r, g, b = still.getpixel((320, 270))  # below the centered title
        assert b > 150 and r < 90  # the blue photo, not the monochrome test pattern
