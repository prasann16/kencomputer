"""Files named in an apps call become what the tool can take, on this computer (apps_files.py), exactly as the tool's
schema says: a `file_uploadable` input gets the staged file, a link input gets a link, any other input is left alone,
and so is everything when the schema can't be read. Haiku told Swapnil it couldn't post an Instagram story for want of
a public link (2026-12-03); the first version guessed file or link from the input's name (owner, 2026-12-04: read it)."""
import apps
import apps_files

FIELDS = {
    "INSTAGRAM_POST_IG_USER_MEDIA": {"files": ["image_file", "video_file"], "links": ["cover_url", "image_url", "video_url"]},
    "INSTAGRAM_CREATE_CAROUSEL_CONTAINER": {"files": ["child_image_files[]", "child_video_files[]"], "links": ["child_image_urls[]", "child_video_urls[]"]},
    "LINKEDIN_CREATE_POST": {"files": ["images[].file"], "links": []},
}


def _setup(monkeypatch, tmp_path, *names):
    monkeypatch.setattr(apps_files, "ROOTS", (tmp_path,))
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    monkeypatch.setattr(apps_files, "_fields", lambda slug: FIELDS[slug])
    done = []
    monkeypatch.setattr(apps_files, "_handoff", lambda slug, kind, path: done.append((slug, kind, path.name)) or
                        (f"https://site/m/{path.name}" if kind == "link" else {"name": path.name, "s3key": "k"}))
    return done


def test_follows_the_schema_file_link_and_lists(monkeypatch, tmp_path):
    done = _setup(monkeypatch, tmp_path, "story.mp4", "a.mp4", "b.jpg", "pic.jpg", "c.mp4")
    p = lambda n: str(tmp_path / n)
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "COMPOSIO_MULTI_EXECUTE_TOOL", "arguments": {"tools": [
        {"tool_slug": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_file": p("story.mp4"), "caption": p("c.mp4"), "media_type": "STORIES"}},
        {"tool_slug": "INSTAGRAM_CREATE_CAROUSEL_CONTAINER", "arguments": {"child_video_files": [p("a.mp4")], "child_image_urls": [p("b.jpg")]}},
        {"tool_slug": "LINKEDIN_CREATE_POST", "arguments": {"images": [{"file": p("pic.jpg"), "alt": "x"}]}},
    ]}}}
    assert apps_files.rewrite(body) is True
    one, two, three = (t["arguments"] for t in body["params"]["arguments"]["tools"])
    # A path in an input that takes neither (the caption) stays as it is.
    assert one == {"video_file": {"name": "story.mp4", "s3key": "k"}, "caption": p("c.mp4"), "media_type": "STORIES"}
    assert two == {"child_video_files": [{"name": "a.mp4", "s3key": "k"}], "child_image_urls": ["https://site/m/b.jpg"]}
    assert three == {"images": [{"file": {"name": "pic.jpg", "s3key": "k"}, "alt": "x"}]}
    assert done == [("INSTAGRAM_POST_IG_USER_MEDIA", "file", "story.mp4"), ("INSTAGRAM_CREATE_CAROUSEL_CONTAINER", "file", "a.mp4"),
                    ("INSTAGRAM_CREATE_CAROUSEL_CONTAINER", "link", "b.jpg"), ("LINKEDIN_CREATE_POST", "file", "pic.jpg")]


def test_a_link_input_gets_a_link(monkeypatch, tmp_path):
    done = _setup(monkeypatch, tmp_path, "story.mp4")
    body = {"method": "tools/call", "params": {"name": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_url": str(tmp_path / "story.mp4")}}}
    assert apps_files.rewrite(body) is True
    assert body["params"]["arguments"] == {"video_url": "https://site/m/story.mp4"}
    assert done == [("INSTAGRAM_POST_IG_USER_MEDIA", "link", "story.mp4")]


def test_left_alone_outside_their_files_on_failure_unreadable_schema_and_composios_own_tools(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path / "home")
    (tmp_path / "home").mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("x")
    inside = tmp_path / "home" / "a.mp4"
    inside.write_bytes(b"v")
    body = {"method": "tools/call", "params": {"name": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_file": str(outside)}}}
    assert apps_files.rewrite(body) is False

    def boom(*a):
        raise RuntimeError("down")
    monkeypatch.setattr(apps_files, "_handoff", boom)
    body = {"method": "tools/call", "params": {"name": "INSTAGRAM_POST_IG_USER_MEDIA", "arguments": {"video_file": str(inside)}}}
    assert apps_files.rewrite(body) is False and body["params"]["arguments"]["video_file"] == str(inside)
    monkeypatch.setattr(apps_files, "_fields", boom)
    assert apps_files.rewrite(body) is False and body["params"]["arguments"]["video_file"] == str(inside)
    search = {"method": "tools/call", "params": {"name": "COMPOSIO_SEARCH_TOOLS", "arguments": {"q": str(inside)}}}
    assert apps_files.rewrite(search) is False
    assert apps_files.rewrite([{"method": "initialize"}]) is False


def test_no_schema_lookup_without_a_file_in_the_call(monkeypatch, tmp_path):
    monkeypatch.setattr(apps_files, "ROOTS", (tmp_path,))
    asked = []
    monkeypatch.setattr(apps_files, "_fields", lambda slug: asked.append(slug) or {"files": [], "links": []})
    body = {"method": "tools/call", "params": {"name": "GMAIL_SEND_EMAIL", "arguments": {"to": "a@b.c", "body": "hi"}}}
    assert apps_files.rewrite(body) is False and asked == []


def test_file_fields_asks_the_host_once_an_hour(monkeypatch):
    monkeypatch.setenv("KEN_KEEPALIVE_URL", "https://site/box/keepalive")
    monkeypatch.setenv("KEN_KEEPALIVE_TOKEN", "tok")
    monkeypatch.setattr(apps, "_FIELDS", {})
    seen = []

    class R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"tool": "INSTAGRAM_POST_IG_USER_MEDIA", "files": ["video_file"], "links": ["video_url"]}'

    def fake(req, timeout=0):
        seen.append((req.full_url, req.get_header("Authorization")))
        return R()
    monkeypatch.setattr(apps.urllib.request, "urlopen", fake)
    assert apps.file_fields("instagram_post_ig_user_media") == {"files": ["video_file"], "links": ["video_url"]}
    assert apps.file_fields("INSTAGRAM_POST_IG_USER_MEDIA")["files"] == ["video_file"]
    assert seen == [("https://site/box/apps-fields?tool=INSTAGRAM_POST_IG_USER_MEDIA", "Bearer tok")]
