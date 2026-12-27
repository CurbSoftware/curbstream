"""SigV4 against the published AWS example, plus credential handling."""

from controlroom import s3

# AWS docs, "Signature Calculations for the Authorization Header",
# example GET https://iam.amazonaws.com/?Action=ListUsers&Version=2010-05-08
_CANONICAL = (
    "GET\n"
    "/\n"
    "Action=ListUsers&Version=2010-05-08\n"
    "content-type:application/x-www-form-urlencoded; charset=utf-8\n"
    "host:iam.amazonaws.com\n"
    "x-amz-date:20150830T123600Z\n"
    "\n"
    "content-type;host;x-amz-date\n"
    "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
)
_SECRET = "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY"
_SIGNATURE = "5d672d79c15b13162d9279b0855cfba6789a8edb4c82c400e06b5924a6f2b5d7"


def test_canonical_request_matches_the_aws_example():
    headers = {
        "Content-Type": "application/x-www-form-urlencoded; charset=utf-8",
        "Host": "iam.amazonaws.com",
        "X-Amz-Date": "20150830T123600Z",
    }
    got = s3.canonical_request(
        "GET", "/", "Action=ListUsers&Version=2010-05-08",
        headers, "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    )
    assert got == _CANONICAL


def test_signature_matches_the_aws_example():
    auth = s3.authorization(
        "AKIDEXAMPLE", _SECRET, "20150830T123600Z", "us-east-1", "iam",
        "content-type;host;x-amz-date", _CANONICAL,
    )
    assert auth.endswith(f"Signature={_SIGNATURE}")
    assert "SignedHeaders=content-type;host;x-amz-date" in auth


def test_content_types_follow_the_readme():
    assert s3.content_type("master.m3u8") == "application/vnd.apple.mpegurl"
    assert s3.content_type("seg_000001.ts") == "video/mp2t"
    assert s3.content_type("seg_000001.m4s") == "video/iso.segment"
    assert s3.content_type("init.mp4") == "video/mp4"
    assert s3.content_type("en.vtt") == "text/vtt"
    assert s3.content_type("package.json") == "application/octet-stream"


def test_targets_for_aws_r2_and_other():
    aws = s3.resolve_target({"provider": "aws", "bucket": "streams", "region": "eu-west-1"})
    assert aws.host == "streams.s3.eu-west-1.amazonaws.com"
    assert aws.path_style is False
    assert aws.object_uri("videos/a/master.m3u8") == "/videos/a/master.m3u8"

    r2 = s3.resolve_target({"provider": "r2", "bucket": "streams", "account_id": "acct"})
    assert r2.host == "acct.r2.cloudflarestorage.com"
    assert r2.region == "auto" and r2.path_style is True
    assert r2.object_uri("a/master.m3u8") == "/streams/a/master.m3u8"

    other = s3.resolve_target({
        "provider": "other", "bucket": "streams",
        "endpoint": "https://s3.example.com", "region": "us-east-1",
        "path_style": True,
    })
    assert other.host == "s3.example.com"
    assert other.bucket_uri() == "/streams"
    assert other.object_uri("videos/a/master.m3u8") == "/streams/videos/a/master.m3u8"

    virtual = s3.resolve_target({
        "provider": "other", "bucket": "streams",
        "endpoint": "https://s3.example.com", "region": "us-east-1",
        "path_style": False,
    })
    assert virtual.host == "streams.s3.example.com"
    assert virtual.path_style is False
    assert virtual.object_uri("videos/a/master.m3u8") == "/videos/a/master.m3u8"


def test_playback_url_includes_prefix_and_folder():
    url = s3.playback_url(
        {"public_base_url": "https://cdn.example.com/", "prefix": "videos"},
        "Beach",
    )
    assert url == "https://cdn.example.com/videos/Beach/master.m3u8"
    assert s3.playback_url({"public_base_url": ""}, "Beach") is None


def test_put_bucket_cors_replaces_rules_with_get_and_head(monkeypatch):
    import base64
    import hashlib

    seen = {}

    def capture(method, url, headers, payload, timeout):
        seen.update(method=method, url=url, headers=headers, payload=payload)
        return 200

    monkeypatch.setattr(s3, "_request", capture)
    s3.put_bucket_cors({
        "provider": "aws", "bucket": "streams", "region": "us-east-1",
        "access_key_id": "AKIDEXAMPLE", "secret_access_key": _SECRET,
    })
    body = seen["payload"].decode()
    assert seen["method"] == "PUT"
    assert seen["url"] == "https://streams.s3.us-east-1.amazonaws.com/?cors"
    assert "<AllowedOrigin>*</AllowedOrigin>" in body
    assert "<AllowedMethod>GET</AllowedMethod>" in body
    assert "<AllowedMethod>HEAD</AllowedMethod>" in body
    assert "<ExposeHeader>Content-Range</ExposeHeader>" in body
    assert _SECRET not in body
    assert seen["headers"]["authorization"].startswith("AWS4-HMAC-SHA256")
    digest = base64.b64encode(hashlib.md5(seen["payload"]).digest()).decode()
    assert seen["headers"]["content-md5"] == digest


def test_secret_file_is_private_and_an_empty_secret_keeps_the_old_one(tmp_path):
    path = tmp_path / "s3.json"
    public = s3.save_account(
        {"provider": "aws", "access_key_id": "AKIA", "secret": "super",
         "bucket": "streams", "region": "us-east-1", "label": "Main"},
        path,
    )
    assert public["secret_set"] is True
    assert "secret_access_key" not in public
    assert "super" not in str(public)
    assert path.stat().st_mode & 0o777 == 0o600
    assert s3.load_store(path)["accounts"][0]["secret_access_key"] == "super"

    again = s3.save_account(
        {"id": public["id"], "bucket": "other", "secret": ""}, path)
    assert again["bucket"] == "other"
    assert again["secret_set"] is True
    assert s3.load_store(path)["accounts"][0]["secret_access_key"] == "super"


def test_legacy_profile_loads_as_one_account(tmp_path):
    path = tmp_path / "s3.json"
    path.write_text(
        '{"provider": "r2", "access_key_id": "AKIA", '
        '"secret_access_key": "super", "bucket": "streams", "account_id": "acct"}\n',
        encoding="utf-8",
    )
    accounts = s3.public_accounts(path)
    assert len(accounts) == 1
    assert accounts[0]["id"] == "default"
    assert accounts[0]["provider"] == "r2"
    assert accounts[0]["secret_set"] is True
    assert "super" not in str(accounts)


def test_several_accounts_and_a_job_bucket_override(tmp_path):
    path = tmp_path / "s3.json"
    first = s3.save_account(
        {"label": "A", "provider": "aws", "secret": "one", "bucket": "a"}, path)
    second = s3.save_account(
        {"label": "B", "provider": "other", "endpoint": "https://s3.example.com",
         "secret": "two", "bucket": "b", "path_style": True},
        path,
    )
    assert [item["label"] for item in s3.public_accounts(path)] == ["A", "B"]
    left = s3.delete_account(first["id"], path)
    assert [item["id"] for item in left] == [second["id"]]
    job = s3.profile_for_job(
        second["id"], bucket="other-bucket", prefix="vids", path=path)
    assert job["bucket"] == "other-bucket"
    assert job["prefix"] == "vids"
    assert job["secret_access_key"] == "two"
    assert job["endpoint"] == "https://s3.example.com"


def test_upload_includes_the_original_only_when_asked(tmp_path, monkeypatch):
    package = tmp_path / "Beach"
    (package / "720p").mkdir(parents=True)
    (package / "master.m3u8").write_text("#EXTM3U\n")
    (package / "720p" / "index.m3u8").write_text("#EXTM3U\n")
    source = tmp_path / "beach.mp4"
    source.write_bytes(b"video")
    seen = []

    def capture(profile, key, payload, content, timeout=120.0):
        seen.append(key)

    monkeypatch.setattr(s3, "put_object", capture)
    profile = {
        "prefix": "videos", "public_base_url": "", "bucket": "streams",
        "provider": "aws", "region": "us-east-1",
        "access_key_id": "AKIA", "secret_access_key": _SECRET,
    }
    plain = s3.upload_package(profile, "Beach", package, source=source)
    assert plain["ok"] is True
    assert plain["total"] == 2
    assert set(seen) == {
        "videos/Beach/720p/index.m3u8",
        "videos/Beach/master.m3u8",
    }
    seen.clear()
    with_src = s3.upload_package(
        profile, "Beach", package, source=source, include_source=True)
    assert with_src["ok"] is True
    assert with_src["total"] == 3
    assert seen[-1] == "videos/Beach/original/beach.mp4"
    assert set(seen) == {
        "videos/Beach/720p/index.m3u8",
        "videos/Beach/master.m3u8",
        "videos/Beach/original/beach.mp4",
    }