import pytest
import yt_dlp

import rtk


@pytest.fixture(autouse=True)
def no_ffmpeg(monkeypatch):
    """Default: no ffmpeg, so only FB_FORMATS are tried (tests opt in to merging)."""
    monkeypatch.setattr(rtk, "_ffmpeg_path", lambda: None)


def make_fake(ok_formats, info_extra=None, raise_for=None, calls=None, extract_calls=None):
    class Fake:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True, process=True):
            if extract_calls is not None:
                extract_calls.append(self.opts.get("proxy"))
            if raise_for and self.opts.get("proxy") in raise_for:
                raise RuntimeError("proxy down")
            d = {"title": "T", "description": "D", "thumbnail": "th"}
            d.update(info_extra or {})
            return d

        def process_ie_result(self, info, download=True):
            if calls is not None:
                calls.append((self.opts["format"], self.opts.get("proxy")))
            if self.opts["format"] in ok_formats:
                with open(self.opts["outtmpl"] % {"ext": "mp4"}, "wb") as f:
                    f.write(b"video")
            return info

    return Fake


def test_first_selector(monkeypatch):
    calls = []
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake(set(rtk.FB_FORMATS), calls=calls))
    data, mime, info = rtk.fetch_social_media("u")
    assert data == b"video" and mime == "video/mp4"
    assert info == {"description": "D", "thumbnail": "th", "title": "T"}
    assert [c[0] for c in calls] == [rtk.FB_FORMATS[0]]


def test_falls_through_to_third(monkeypatch):
    calls = []
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake({rtk.FB_FORMATS[2]}, calls=calls))
    data, _, _ = rtk.fetch_social_media("u")
    assert data == b"video"
    assert [c[0] for c in calls] == list(rtk.FB_FORMATS)


def test_all_empty_too_large(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake(set(), {"filesize_approx": 40 * 1024 * 1024}))
    with pytest.raises(RuntimeError, match="too large"):
        rtk.fetch_social_media("u")


def test_all_empty_unknown_size(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake(set()))
    with pytest.raises(RuntimeError, match="No downloadable video file"):
        rtk.fetch_social_media("u")


def test_proxy_fallback(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake(set(rtk.FB_FORMATS), raise_for={"p1"}))
    data, _, _ = rtk.fetch_social_media("u", proxy_urls=("p1", "p2"))
    assert data == b"video"


def test_alias():
    assert rtk.fetch_facebook_media is rtk.fetch_social_media


def _raising(msg):
    class Fake:
        def __init__(self, opts):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True, process=True):
            raise yt_dlp.utils.DownloadError(msg)

    return Fake


def test_login_error_translated(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _raising("ERROR: [Instagram] x: login required"))
    with pytest.raises(RuntimeError) as ei:
        rtk.fetch_social_media("https://www.instagram.com/reel/x/")
    assert "login" in str(ei.value) and "yt-dlp" not in str(ei.value)
    assert ei.value.__cause__ is not None


def test_other_error_propagates(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _raising("ERROR: boom"))
    with pytest.raises(yt_dlp.utils.DownloadError, match="boom"):
        rtk.fetch_social_media("u")


def test_size_error_not_translated(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake(set(), {"filesize": 50 * 1024 * 1024}))
    with pytest.raises(RuntimeError, match="too large"):
        rtk.fetch_social_media("u")


# ---- merge formats / oversize retry / redaction
def make_sized(outcomes, calls):
    """outcomes: selector -> 'na' (DownloadError), int (file size) or missing (no file)."""
    class Fake:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True, process=True):
            return {"title": "T"}

        def process_ie_result(self, info, download=True):
            fmt = self.opts["format"]
            calls.append((fmt, dict(self.opts)))
            out = outcomes.get(fmt)
            if out == "na":
                raise yt_dlp.utils.DownloadError("ERROR: Requested format is not available")
            if isinstance(out, int):
                with open(self.opts["outtmpl"] % {"ext": "mp4"}, "wb") as f:
                    f.write(b"x" * out)
            return {"title": "T"}

    return Fake


def test_merge_formats_tried_in_order(monkeypatch):
    monkeypatch.setattr(rtk, "_ffmpeg_path", lambda: "/fake/ffmpeg")
    calls = []
    outcomes = {f: "na" for f in rtk.FB_FORMATS}
    outcomes[rtk.MERGE_FORMATS[1]] = 10
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_sized(outcomes, calls))
    data, mime, _ = rtk.fetch_social_media("u")
    assert len(data) == 10 and mime == "video/mp4"
    assert [c[0] for c in calls] == list(rtk.FB_FORMATS) + list(rtk.MERGE_FORMATS[:2])
    for fmt, opts in calls:
        if fmt in rtk.MERGE_FORMATS:
            assert opts["ffmpeg_location"] == "/fake/ffmpeg"
            assert opts["merge_output_format"] == "mp4"
        else:
            assert "ffmpeg_location" not in opts
        assert opts["max_filesize"] == rtk.MAX_MEDIA_BYTES


def test_merge_formats_skipped_without_ffmpeg(monkeypatch):
    calls = []
    monkeypatch.setattr(yt_dlp, "YoutubeDL",
                        make_sized({f: "na" for f in rtk.FB_FORMATS + rtk.MERGE_FORMATS}, calls))
    with pytest.raises(RuntimeError, match="No downloadable video file"):
        rtk.fetch_social_media("u")
    assert [c[0] for c in calls] == list(rtk.FB_FORMATS)


def test_oversize_file_retries_next_selector(monkeypatch):
    calls = []
    big = rtk.MAX_MEDIA_BYTES + 1
    monkeypatch.setattr(yt_dlp, "YoutubeDL",
                        make_sized({rtk.FB_FORMATS[0]: big, rtk.FB_FORMATS[1]: 5}, calls))
    data, _, _ = rtk.fetch_social_media("u")
    assert data == b"x" * 5
    assert [c[0] for c in calls] == list(rtk.FB_FORMATS[:2])


def test_all_oversize_raises_too_large(monkeypatch):
    calls = []
    big = rtk.MAX_MEDIA_BYTES + 1024 * 1024
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_sized({f: big for f in rtk.FB_FORMATS}, calls))
    with pytest.raises(RuntimeError, match="too large"):
        rtk.fetch_social_media("u")
    assert len(calls) == len(rtk.FB_FORMATS)


def test_redact():
    assert rtk._redact("fail http://user:pa55@proxy.io:80/x") == "fail http://***@proxy.io:80/x"
    assert rtk._redact("no creds https://example.com/a") == "no creds https://example.com/a"
    assert rtk._redact("a://u:p@h b://x:y@z") == "a://***@h b://***@z"


def test_ffmpeg_path_none_on_failure(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)  # import raises ImportError
    monkeypatch.undo()
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)
    assert rtk._ffmpeg_path() is None


def test_intermediate_only_attempt_is_skipped(monkeypatch):
    import os
    calls = []

    class Fake:
        def __init__(self, opts):
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, url, download=True, process=True):
            return {"title": "T"}

        def process_ie_result(self, info, download=True):
            calls.append(self.opts["format"])
            d = os.path.dirname(self.opts["outtmpl"])
            if len(calls) == 1:
                with open(os.path.join(d, "media.f140.m4a"), "wb") as f:
                    f.write(b"audio")
            else:
                assert not os.path.exists(os.path.join(d, "media.f140.m4a"))
                with open(self.opts["outtmpl"] % {"ext": "mp4"}, "wb") as f:
                    f.write(b"video")
            return {"title": "T"}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    data, mime, _ = rtk.fetch_social_media("u")
    assert data == b"video" and mime == "video/mp4"
    assert len(calls) == 2


def test_extract_once_per_proxy(monkeypatch):
    calls, ext = [], []
    monkeypatch.setattr(yt_dlp, "YoutubeDL", make_fake({rtk.FB_FORMATS[2]}, calls=calls, extract_calls=ext))
    data, _, info = rtk.fetch_social_media("u")
    assert data == b"video" and info["description"] == "D"
    assert len(calls) == 3
    assert len(ext) == 1


def test_429_translated(monkeypatch):
    monkeypatch.setattr(yt_dlp, "YoutubeDL",
                        _raising("ERROR: [Instagram] x: HTTP Error 429: Too Many Requests"))
    with pytest.raises(RuntimeError, match="login or blocked the request"):
        rtk.fetch_social_media("https://www.instagram.com/reel/x/")


def test_second_proxy_extracts_once(monkeypatch):
    calls, ext = [], []
    monkeypatch.setattr(yt_dlp, "YoutubeDL",
                        make_fake(set(rtk.FB_FORMATS), raise_for={"p1"}, calls=calls, extract_calls=ext))
    data, _, _ = rtk.fetch_social_media("u", proxy_urls=("p1", "p2"))
    assert data == b"video"
    assert ext == ["p1", "p2"]
    assert calls == [(rtk.FB_FORMATS[0], "p2")]


def test_finished_files(tmp_path):
    names = {"media.mp4": True, "media.webm": True, "media.f137.mp4": False,
             "media.f140.m4a": False, "media.mp4.part": False, "media.mp4.ytdl": False}
    for n in names:
        (tmp_path / n).write_bytes(b"x")
    got = {p.name for p in rtk._finished_files(tmp_path)}
    assert got == {n for n, ok in names.items() if ok}


HINT = "WEBSHARE_PROXY_USERNAME"


def test_empty_media_response_no_proxy_has_hint(monkeypatch):
    msg = "ERROR: [Instagram] x: Instagram sent an empty media response. Check if this post is accessible"
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _raising(msg))
    with pytest.raises(RuntimeError) as ei:
        rtk.fetch_social_media("https://www.instagram.com/reel/x/", proxy_urls=(None,))
    assert str(ei.value).startswith("This site asked for a login or blocked the request")
    assert HINT in str(ei.value) and "WEBSHARE_PROXY_PASSWORD" in str(ei.value)


def test_empty_media_response_with_proxy_no_hint(monkeypatch):
    msg = "ERROR: [Instagram] x: Instagram sent an empty media response."
    monkeypatch.setattr(yt_dlp, "YoutubeDL", _raising(msg))
    with pytest.raises(RuntimeError) as ei:
        rtk.fetch_social_media("https://www.instagram.com/reel/x/", proxy_urls=("http://u:p@h:1", None))
    assert str(ei.value).startswith("This site asked for a login or blocked the request")
    assert HINT not in str(ei.value)


def test_fast_fail_options(monkeypatch):
    seen = []
    Fake = make_fake(set(rtk.FB_FORMATS))
    orig = Fake.__init__

    def init(self, opts):
        seen.append(dict(opts))
        orig(self, opts)

    Fake.__init__ = init
    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    rtk.fetch_social_media("https://www.facebook.com/reel/1")
    assert seen
    for o in seen:
        assert o["socket_timeout"] == 15 and o["retries"] == 1 and o["extractor_retries"] == 1


def test_proxy_attempt_uses_longer_socket_timeout(monkeypatch):
    seen = []

    class Fake:
        def __init__(self, opts):
            seen.append(dict(opts))
            self.opts = opts

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def extract_info(self, *a, **k):
            if self.opts.get("proxy"):
                raise yt_dlp.utils.DownloadError("ERROR: proxy attempt failed")
            return {}

        def process_ie_result(self, *a, **k):
            return {}

    monkeypatch.setattr(yt_dlp, "YoutubeDL", Fake)
    try:
        rtk.fetch_social_media("https://www.facebook.com/reel/1", proxy_urls=("http://u:p@h:1", None))
    except Exception:
        pass
    proxied = [o for o in seen if o.get("proxy")]
    direct = [o for o in seen if not o.get("proxy")]
    assert proxied and direct
    assert all(o["socket_timeout"] == 45 and o["retries"] == 1 and o["extractor_retries"] == 1 for o in proxied)
    assert all(o["socket_timeout"] == 15 and o["retries"] == 1 and o["extractor_retries"] == 1 for o in direct)
