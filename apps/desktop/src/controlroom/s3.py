"""S3-compatible upload for finished HLS packages. Stdlib only.

Objects are playlists and short segments, well under the 5 GB single-PUT
limit. HeadBucket and PutObject use AWS Signature V4, which Amazon S3,
Cloudflare R2, and other S3-compatible stores speak.

Several accounts live in s3.json mode 0600, next to the GUI's app.json.
Secrets are never returned to the page.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

# README content-type table. Anything else is a generic binary.
CONTENT_TYPES = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".ts": "video/mp2t",
    ".m4s": "video/iso.segment",
    ".mp4": "video/mp4",
    ".vtt": "text/vtt",
}
CACHE_CONTROL = "public, max-age=3600"
# Playback CORS. The Delivery step shows this same rule as JSON to paste.
# Apply sends it as XML and replaces whatever CORS rules the bucket had.
_CORS_ORIGINS = ("*",)
_CORS_METHODS = ("GET", "HEAD")
_CORS_HEADERS = ("*",)
_CORS_EXPOSE = ("Content-Length", "Content-Range", "Accept-Ranges")
_CORS_MAX_AGE = 3600
_EMPTY_HASH = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
_PROVIDERS = ("aws", "r2", "other")
_PUBLIC_KEYS = (
    "provider", "access_key_id", "bucket", "region", "endpoint",
    "account_id", "prefix", "public_base_url", "path_style",
)
_ACCOUNT_FIELDS = ("id", "label", *_PUBLIC_KEYS)


class S3Error(Exception):
    """A request failed. The message is safe to show: no secrets."""


def credentials_path() -> Path:
    from .config import config_dir
    return config_dir() / "s3.json"


def content_type(path: str | Path) -> str:
    return CONTENT_TYPES.get(Path(path).suffix.lower(), "application/octet-stream")


def load_raw(path: Path | None = None) -> dict:
    path = path or credentials_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _default_label(raw: dict) -> str:
    provider = raw.get("provider") if raw.get("provider") in _PROVIDERS else "aws"
    names = {"aws": "Amazon S3", "r2": "Cloudflare R2", "other": "S3"}
    base = names.get(provider, "S3")
    bucket = str(raw.get("bucket") or "").strip()
    return f"{base} {bucket}".strip() if bucket else base


def _clean_account(raw: dict, secret: str | None = None) -> dict:
    provider = raw.get("provider") if raw.get("provider") in _PROVIDERS else "aws"
    account_id = str(raw.get("id") or "").strip() or uuid.uuid4().hex[:12]
    label = str(raw.get("label") or "").strip() or _default_label(raw)
    region = str(raw.get("region") or "").strip()
    if provider == "r2" and not region:
        region = "auto"
    if provider == "aws" and not region:
        region = "us-east-1"
    if secret is None:
        secret = str(raw.get("secret_access_key") or "")
    return {
        "id": account_id,
        "label": label,
        "provider": provider,
        "access_key_id": str(raw.get("access_key_id") or ""),
        "bucket": str(raw.get("bucket") or ""),
        "region": region,
        "endpoint": str(raw.get("endpoint") or ""),
        "account_id": str(raw.get("account_id") or ""),
        "prefix": str(raw.get("prefix") or ""),
        "public_base_url": str(raw.get("public_base_url") or ""),
        "path_style": bool(raw.get("path_style")),
        "secret_access_key": secret or "",
    }


def _legacy_account(raw: dict) -> dict | None:
    if not any(raw.get(key) for key in (
        "provider", "access_key_id", "bucket", "secret_access_key", "endpoint",
        "account_id",
    )):
        return None
    copied = dict(raw)
    copied["id"] = str(raw.get("id") or "").strip() or "default"
    return _clean_account(copied)


def load_store(path: Path | None = None) -> dict:
    """Accounts on disk. A file written by the old single profile is one account."""
    raw = load_raw(path)
    if not raw:
        return {"accounts": []}
    listed = raw.get("accounts")
    if isinstance(listed, list):
        accounts = []
        for item in listed:
            if isinstance(item, dict):
                accounts.append(_clean_account(item))
        return {"accounts": accounts}
    legacy = _legacy_account(raw)
    return {"accounts": [legacy] if legacy else []}


def public_account(account: dict) -> dict:
    out = {key: account.get(key) or "" for key in _ACCOUNT_FIELDS if key != "path_style"}
    out["path_style"] = bool(account.get("path_style"))
    out["secret_set"] = bool(account.get("secret_access_key"))
    return out


def public_accounts(path: Path | None = None) -> list[dict]:
    return [public_account(account) for account in load_store(path)["accounts"]]


def _write_store(store: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    accounts = []
    for account in store.get("accounts") or []:
        if not isinstance(account, dict):
            continue
        cleaned = _clean_account(account)
        stored = {key: cleaned.get(key) for key in (*_ACCOUNT_FIELDS, "secret_access_key")}
        stored["path_style"] = bool(stored["path_style"])
        stored["secret_access_key"] = stored.get("secret_access_key") or ""
        accounts.append(stored)
    payload = json.dumps({"accounts": accounts}, indent=2, sort_keys=True) + "\n"
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def save_account(incoming: dict, path: Path | None = None) -> dict:
    """Create or update one account. An empty secret keeps the saved one."""
    path = path or credentials_path()
    store = load_store(path)
    incoming = incoming if isinstance(incoming, dict) else {}
    target_id = str(incoming.get("id") or "").strip()
    current = next((item for item in store["accounts"] if item["id"] == target_id), None) if target_id else None
    secret = incoming.get("secret")
    if isinstance(secret, str) and secret != "":
        secret_value = secret
    elif current:
        secret_value = current.get("secret_access_key") or ""
    else:
        secret_value = ""
    merged = dict(current or {})
    for key in _ACCOUNT_FIELDS:
        if key in incoming and incoming[key] is not None:
            merged[key] = incoming[key]
    if not target_id:
        merged["id"] = ""
    account = _clean_account(merged, secret=secret_value)
    if current:
        store["accounts"] = [
            account if item["id"] == current["id"] else item for item in store["accounts"]
        ]
    else:
        store["accounts"].append(account)
    _write_store(store, path)
    return public_account(account)


def delete_account(account_id: str, path: Path | None = None) -> list[dict]:
    path = path or credentials_path()
    store = load_store(path)
    store["accounts"] = [item for item in store["accounts"] if item["id"] != account_id]
    _write_store(store, path)
    return public_accounts(path)


def profile_for_job(account_id: str | None, bucket: str | None = None,
                    prefix: str | None = None, path: Path | None = None) -> dict:
    """The stored account, with this conversion's bucket and path applied."""
    store = load_store(path)
    chosen = str(account_id or "").strip()
    if chosen:
        account = next((item for item in store["accounts"] if item["id"] == chosen), None)
    else:
        account = store["accounts"][0] if len(store["accounts"]) == 1 else None
    if not account:
        raise S3Error("Choose an account.")
    profile = dict(account)
    if bucket is not None and str(bucket).strip():
        profile["bucket"] = str(bucket).strip()
    if prefix is not None:
        profile["prefix"] = str(prefix)
    return profile


# ---------------------------------------------------------------- signing


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def signing_key(secret: str, datestamp: str, region: str, service: str) -> bytes:
    key = _hmac(("AWS4" + secret).encode("utf-8"), datestamp)
    key = _hmac(key, region)
    key = _hmac(key, service)
    return _hmac(key, "aws4_request")


def canonical_uri(path: str) -> str:
    if not path.startswith("/"):
        path = "/" + path
    return "/".join(urllib.parse.quote(part, safe="-_.~") for part in path.split("/"))


def canonical_query(query: str) -> str:
    if not query:
        return ""
    pairs = urllib.parse.parse_qsl(query, keep_blank_values=True)
    encoded = sorted(
        (urllib.parse.quote(k, safe="-_.~"), urllib.parse.quote(v, safe="-_.~"))
        for k, v in pairs
    )
    return "&".join(f"{k}={v}" for k, v in encoded)


def canonical_headers(headers: dict[str, str]) -> tuple[str, str]:
    """Return (canonical header block, signed header names)."""
    items = []
    for name, value in headers.items():
        lower = name.lower().strip()
        if lower in {"authorization", "content-length"}:
            continue
        collapsed = " ".join(str(value).strip().split())
        items.append((lower, collapsed))
    items.sort()
    block = "".join(f"{name}:{value}\n" for name, value in items)
    signed = ";".join(name for name, _value in items)
    return block, signed


def canonical_request(method: str, uri: str, query: str,
                      headers: dict[str, str], payload_hash: str) -> str:
    block, signed = canonical_headers(headers)
    return "\n".join([
        method.upper(),
        canonical_uri(uri),
        canonical_query(query),
        block,
        signed,
        payload_hash,
    ])


def string_to_sign(amz_date: str, region: str, service: str,
                   canonical: str) -> str:
    scope = f"{amz_date[:8]}/{region}/{service}/aws4_request"
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, digest])


def authorization(access_key: str, secret: str, amz_date: str, region: str,
                  service: str, signed_headers: str, canonical: str) -> str:
    to_sign = string_to_sign(amz_date, region, service, canonical)
    signature = hmac.new(
        signing_key(secret, amz_date[:8], region, service),
        to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    scope = f"{amz_date[:8]}/{region}/{service}/aws4_request"
    return (
        "AWS4-HMAC-SHA256 "
        f"Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, "
        f"Signature={signature}"
    )


# ---------------------------------------------------------------- requests


@dataclass
class Target:
    host: str
    region: str
    bucket: str
    path_style: bool
    scheme: str = "https"

    def object_uri(self, key: str) -> str:
        key = key.lstrip("/")
        if self.path_style:
            return f"/{self.bucket}/{key}" if key else f"/{self.bucket}"
        return f"/{key}" if key else "/"

    def bucket_uri(self) -> str:
        return f"/{self.bucket}" if self.path_style else "/"

    def url(self, uri: str) -> str:
        return f"{self.scheme}://{self.host}{canonical_uri(uri)}"


def resolve_target(profile: dict) -> Target:
    provider = profile.get("provider") or "aws"
    bucket = str(profile.get("bucket") or "").strip()
    if not bucket or "/" in bucket:
        raise S3Error("Enter a bucket name.")
    if provider == "r2":
        account = str(profile.get("account_id") or "").strip()
        if not account or "/" in account:
            raise S3Error("Enter the Cloudflare account id.")
        return Target(
            host=f"{account}.r2.cloudflarestorage.com",
            region="auto",
            bucket=bucket,
            path_style=True,
        )
    if provider == "other":
        endpoint = str(profile.get("endpoint") or "").strip()
        if not endpoint:
            raise S3Error("Enter the S3 endpoint.")
        if "://" not in endpoint:
            endpoint = "https://" + endpoint
        parsed = urllib.parse.urlparse(endpoint)
        if not parsed.netloc:
            raise S3Error("The endpoint needs a host name.")
        region = str(profile.get("region") or "").strip() or "us-east-1"
        host = parsed.netloc
        path_style = bool(profile.get("path_style", True))
        if not path_style:
            host = f"{bucket}.{host}"
        return Target(host=host, region=region, bucket=bucket,
                      path_style=path_style, scheme=parsed.scheme or "https")
    region = str(profile.get("region") or "").strip() or "us-east-1"
    return Target(
        host=f"{bucket}.s3.{region}.amazonaws.com",
        region=region,
        bucket=bucket,
        path_style=False,
    )


def _signed_headers(method: str, target: Target, uri: str, payload: bytes,
                    extra: dict[str, str], profile: dict,
                    amz_date: str | None = None, query: str = "") -> dict[str, str]:
    access = str(profile.get("access_key_id") or "")
    secret = str(profile.get("secret_access_key") or "")
    if not access or not secret:
        raise S3Error("Enter an access key and a secret.")
    payload_hash = hashlib.sha256(payload).hexdigest() if payload else _EMPTY_HASH
    amz_date = amz_date or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    headers = {
        "host": target.host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        **extra,
    }
    canonical = canonical_request(method, uri, query, headers, payload_hash)
    _block, signed = canonical_headers(headers)
    headers["authorization"] = authorization(
        access, secret, amz_date, target.region, "s3", signed, canonical)
    return headers


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _request(method: str, url: str, headers: dict[str, str],
             payload: bytes, timeout: float) -> int:
    req = urllib.request.Request(url, data=payload or None, headers=headers,
                                 method=method)
    try:
        with _OPENER.open(req, timeout=timeout) as resp:
            resp.read()
            return resp.status
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")[:300].strip()
        detail = f"HTTP {exc.code}"
        if body:
            detail = f"{detail}: {body}"
        raise S3Error(detail) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise S3Error(f"Could not reach the bucket: {exc}") from None


def _xml_text(value: str) -> str:
    return (value.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def cors_body() -> bytes:
    """PutBucketCors document for website playback of an HLS package."""
    parts = ["<CORSConfiguration><CORSRule>"]
    for origin in _CORS_ORIGINS:
        parts.append(f"<AllowedOrigin>{_xml_text(origin)}</AllowedOrigin>")
    for method in _CORS_METHODS:
        parts.append(f"<AllowedMethod>{_xml_text(method)}</AllowedMethod>")
    for header in _CORS_HEADERS:
        parts.append(f"<AllowedHeader>{_xml_text(header)}</AllowedHeader>")
    for header in _CORS_EXPOSE:
        parts.append(f"<ExposeHeader>{_xml_text(header)}</ExposeHeader>")
    parts.append(f"<MaxAgeSeconds>{_CORS_MAX_AGE}</MaxAgeSeconds>")
    parts.append("</CORSRule></CORSConfiguration>")
    return "".join(parts).encode("utf-8")


def put_bucket_cors(profile: dict, timeout: float = 20.0) -> None:
    """Replace the bucket's CORS rules with the playback rule."""
    target = resolve_target(profile)
    uri = target.bucket_uri()
    payload = cors_body()
    content_md5 = base64.b64encode(hashlib.md5(payload).digest()).decode("ascii")
    headers = _signed_headers("PUT", target, uri, payload, {
        "content-type": "application/xml",
        "content-md5": content_md5,
    }, profile, query="cors")
    headers["Content-Length"] = str(len(payload))
    _request("PUT", target.url(uri) + "?cors", headers, payload, timeout)


def head_bucket(profile: dict, timeout: float = 20.0) -> None:
    target = resolve_target(profile)
    uri = target.bucket_uri()
    headers = _signed_headers("HEAD", target, uri, b"", {}, profile)
    _request("HEAD", target.url(uri), headers, b"", timeout)


def put_object(profile: dict, key: str, payload: bytes, content: str,
               timeout: float = 120.0) -> None:
    target = resolve_target(profile)
    uri = target.object_uri(key)
    headers = _signed_headers("PUT", target, uri, payload, {
        "content-type": content,
        "cache-control": CACHE_CONTROL,
    }, profile)
    headers["Content-Length"] = str(len(payload))
    _request("PUT", target.url(uri), headers, payload, timeout)


def object_key(prefix: str, folder: str, rel: str) -> str:
    parts = [p.strip("/") for p in (prefix, folder, rel) if p and str(p).strip("/")]
    return "/".join(parts)


def playback_url(profile: dict, folder: str) -> str | None:
    base = str(profile.get("public_base_url") or "").strip().rstrip("/")
    if not base:
        return None
    key = object_key(str(profile.get("prefix") or ""), folder, "master.m3u8")
    return f"{base}/{key}"


def _package_files(root: Path) -> list[Path]:
    files = []
    for path in sorted(root.rglob("*")):
        if path.is_file():
            files.append(path)
    return files


def upload_package(profile: dict, folder: str, package_dir: Path,
                   on_progress=None, source: Path | None = None,
                   include_source: bool = False) -> dict:
    """Upload one published package. Local files are left in place on failure.

    When include_source is set, the original video is uploaded after the
    HLS files at <prefix>/<folder>/original/<filename>. on_progress(done,
    total) may be called from worker threads.
    """
    master = package_dir / "master.m3u8"
    if not master.is_file():
        return {"name": folder, "ok": False, "done": 0, "total": 0,
                "error": "No published package to upload.",
                "url": None}
    files = _package_files(package_dir)
    original = Path(source) if include_source and source else None
    missing_original = bool(include_source) and (original is None or not original.is_file())
    total = len(files) + (1 if include_source else 0)
    done = 0
    errors: list[str] = []
    lock = threading.Lock()

    def one(path: Path) -> None:
        nonlocal done
        rel = path.relative_to(package_dir).as_posix()
        key = object_key(str(profile.get("prefix") or ""), folder, rel)
        try:
            payload = path.read_bytes()
            put_object(profile, key, payload, content_type(path))
        except (S3Error, OSError) as exc:
            with lock:
                if len(errors) < 5:
                    errors.append(f"{rel}: {exc}")
            return
        with lock:
            done += 1
            current = done
        if on_progress:
            on_progress(current, total)

    # ponytail: 4 workers. Segment uploads are latency-bound; raise this
    # only if a long package is still waiting on the network.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(one, files))

    if missing_original:
        if len(errors) < 5:
            errors.append("original: The original video is missing.")
    elif original is not None:
        rel = f"original/{original.name}"
        key = object_key(str(profile.get("prefix") or ""), folder, rel)
        try:
            put_object(profile, key, original.read_bytes(), content_type(original))
        except (S3Error, OSError) as exc:
            if len(errors) < 5:
                errors.append(f"{rel}: {exc}")
        else:
            done += 1
            if on_progress:
                on_progress(done, total)

    url = playback_url(profile, folder) if not errors else None
    return {
        "name": folder,
        "ok": not errors and done == total,
        "done": done,
        "total": total,
        "error": "; ".join(errors) if errors else None,
        "url": url,
    }
