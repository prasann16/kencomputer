"""Files named in an apps call become what the tool can take, on this computer (apps_files.py): a link for a link
field, the staged file for any other; a path that isn't a file of theirs, or a failure, is left as it was. Haiku told
Swapnil it couldn't post an Instagram story for want of a public link (2026-12-03)."""
import apps_files


def test_a_file_becomes_a_link_or_a_staged_file(monkeypatch, tmp_path):
    monkeypatch.setattr(apps_files, "ROOTS", (tmp_path,))
    video, pic = tmp_path / "story.mp4", tmp_path / "pic.jpg"
    video.write_bytes(b"v")
    pic.write_bytes(b"p")
    done = []
    monkeypatch.setattr(apps_files, "_handoff", lambda slug, key, path: done.append((slug, key, path.name)) or
                        ("https://site/m/x" if "url" in key.lower() else {"name": path.name, "s3key": "k"}))
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "COMPOSIO_MULTI_EXECUTE_TOOL", "arguments": {"tools": [
        {"tool_slug": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_url": str(video), "caption": "/not/a/file here", "media_type": "STORIES"}},
        {"tool_slug": "LINKEDIN_UPLOAD_IMAGE", "arguments": {"image": {"file": str(pic)}}},
    ]}}}
    assert apps_files.rewrite(body) is True
    first, second = body["params"]["arguments"]["tools"]
    assert first["arguments"] == {"video_url": "https://site/m/x", "caption": "/not/a/file here", "media_type": "STORIES"}
    assert second["arguments"] == {"image": {"file": {"name": "pic.jpg", "s3key": "k"}}}
    assert done == [("INSTAGRAM_POST_IG_USER_MEDIA", "video_url", "story.mp4"), ("LINKEDIN_UPLOAD_IMAGE", "file", "pic.jpg")]


def test_left_alone_outside_their_files_on_failure_and_for_composios_own_tools(monkeypatch, tmp_path):
    monkeypatch.setattr(apps_files, "ROOTS", (tmp_path / "home",))
    (tmp_path / "home").mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    inside = tmp_path / "home" / "a.mp4"
    inside.write_bytes(b"v")
    body = {"method": "tools/call", "params": {"name": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_url": str(outside)}}}
    assert apps_files.rewrite(body) is False
    def boom(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(apps_files, "_handoff", boom)
    body = {"method": "tools/call", "params": {"name": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_url": str(inside)}}}
    assert apps_files.rewrite(body) is False and body["params"]["arguments"]["video_url"] == str(inside)
    search = {"method": "tools/call", "params": {"name": "COMPOSIO_SEARCH_TOOLS", "arguments": {"q": str(inside)}}}
    assert apps_files.rewrite(search) is False
    assert apps_files.rewrite([{"method": "initialize"}]) is False
