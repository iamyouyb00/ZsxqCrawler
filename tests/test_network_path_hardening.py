import os
from pathlib import Path
from unittest.mock import Mock

import pytest

from backend import db_path_manager as db_path_module
from backend import image_blob_store, image_cache_manager


PUBLIC_DNS = [(2, 1, 6, "", ("93.184.216.34", 443))]
PRIVATE_DNS = [(2, 1, 6, "", ("127.0.0.1", 443))]
IMAGE_BYTES = b"\x89PNG\r\n\x1a\n" + b"network-path-hardening" * 2
TEST_COOKIE = "session=test-only"


class FakeResponse:
    def __init__(self, chunks=(), content_type="image/png", content_length=None, status=200, location=""):
        self.headers = {"content-type": content_type}
        if content_length is not None:
            self.headers["Content-Length"] = str(content_length)
        if location:
            self.headers["Location"] = location
        self.status_code = status
        self.is_redirect = status in (301, 302, 303, 307, 308)
        self._chunks = tuple(chunks)
        self.closed = False
        self.iter_calls = 0

    def raise_for_status(self):
        if self.status_code >= 400:
            raise image_cache_manager.requests.HTTPError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size=8192):
        self.iter_calls += 1
        yield from self._chunks

    def close(self):
        self.closed = True


@pytest.fixture
def public_dns(monkeypatch):
    dns = Mock(return_value=list(PUBLIC_DNS))
    monkeypatch.setattr(image_cache_manager.socket, "getaddrinfo", dns)
    return dns


@pytest.mark.parametrize(
    "url",
    [
        "http://images.zsxq.com/a.png",
        "https://127.0.0.1/a.png",
        "https://images.zsxq.com.evil.example/a.png",
        "https://user:pass@images.zsxq.com/a.png",
        "https://images.zsxq.com:8443/a.png",
        "file:///etc/passwd",
    ],
)
def test_validate_image_url_rejects_unsafe_targets(public_dns, url):
    with pytest.raises(ValueError):
        image_cache_manager.validate_image_url(url)
    public_dns.assert_not_called()


def test_validate_image_url_rejects_private_dns(public_dns):
    public_dns.return_value = list(PRIVATE_DNS)
    with pytest.raises(ValueError, match="非公网"):
        image_cache_manager.validate_image_url("https://images.zsxq.com/a.png")


def test_blob_fetch_rejects_private_dns_before_request(public_dns, monkeypatch):
    public_dns.return_value = list(PRIVATE_DNS)
    get = Mock()
    monkeypatch.setattr(image_cache_manager.requests, "get", get)

    assert image_blob_store.fetch_url("https://images.zsxq.com/a.png", cookie=TEST_COOKIE) is None
    get.assert_not_called()


def test_blob_fetch_rejects_http_before_request(public_dns, monkeypatch):
    get = Mock()
    monkeypatch.setattr(image_cache_manager.requests, "get", get)

    assert image_blob_store.fetch_url("http://images.zsxq.com/a.png", cookie=TEST_COOKIE) is None
    get.assert_not_called()
    public_dns.assert_not_called()


def test_blob_fetch_rejects_cross_host_redirect(public_dns, monkeypatch):
    redirect = FakeResponse(status=302, location="https://evil.example/a.png")
    get = Mock(return_value=redirect)
    monkeypatch.setattr(image_cache_manager.requests, "get", get)

    assert image_blob_store.fetch_url("https://images.zsxq.com/a.png", cookie=TEST_COOKIE) is None
    assert get.call_count == 1
    assert get.call_args.kwargs["allow_redirects"] is False
    assert get.call_args.kwargs["headers"]["Cookie"] == TEST_COOKIE
    assert redirect.closed is True


def test_blob_fetch_strips_cookie_on_trusted_cross_host_redirect(public_dns, monkeypatch):
    redirect = FakeResponse(status=302, location="https://file.zsxq.com/a.png")
    final = FakeResponse(chunks=[IMAGE_BYTES], content_length=len(IMAGE_BYTES))
    get = Mock(side_effect=[redirect, final])
    monkeypatch.setattr(image_cache_manager.requests, "get", get)

    assert image_blob_store.fetch_url("https://images.zsxq.com/a.png", cookie=TEST_COOKIE) == (
        IMAGE_BYTES,
        "image/png",
    )
    assert get.call_count == 2
    assert get.call_args_list[0].kwargs["headers"]["Cookie"] == TEST_COOKIE
    assert "Cookie" not in get.call_args_list[1].kwargs["headers"]


def test_blob_fetch_enforces_content_length_limit(public_dns, monkeypatch):
    response = FakeResponse(chunks=[IMAGE_BYTES], content_length=image_cache_manager.MAX_IMAGE_BYTES + 1)
    monkeypatch.setattr(image_cache_manager.requests, "get", Mock(return_value=response))

    assert image_blob_store.fetch_url("https://images.zsxq.com/a.png") is None
    assert response.iter_calls == 0
    assert response.closed is True


def test_blob_fetch_enforces_streaming_limit_without_content_length(public_dns, monkeypatch):
    response = FakeResponse(chunks=[b"x" * 10, b"x" * 10], content_type="application/octet-stream")
    monkeypatch.setattr(image_cache_manager.requests, "get", Mock(return_value=response))
    monkeypatch.setattr(image_cache_manager, "MAX_IMAGE_BYTES", 16)

    assert image_blob_store.fetch_url("https://images.zsxq.com/a.png") is None
    assert response.closed is True


def test_blob_fetch_returns_original_image_bytes(public_dns, monkeypatch):
    response = FakeResponse(chunks=[IMAGE_BYTES], content_length=len(IMAGE_BYTES))
    monkeypatch.setattr(image_cache_manager.requests, "get", Mock(return_value=response))

    assert image_blob_store.fetch_url("https://images.zsxq.com/a.png") == (IMAGE_BYTES, "image/png")
    assert response.closed is True


def test_cache_download_still_stores_valid_image(tmp_path, public_dns, monkeypatch):
    response = FakeResponse(chunks=[IMAGE_BYTES], content_length=len(IMAGE_BYTES))
    monkeypatch.setattr(image_cache_manager.requests, "get", Mock(return_value=response))
    manager = image_cache_manager.ImageCacheManager(str(tmp_path))

    ok, path, error = manager.download_and_cache("https://images.zsxq.com/a.png")

    assert ok is True
    assert error is None
    assert path.read_bytes() == IMAGE_BYTES
    assert not list(tmp_path.glob("*.part"))


@pytest.fixture
def path_manager(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(db_path_module, "get_data_dir", lambda: str(data_dir))
    monkeypatch.setattr(db_path_module, "get_project_root", lambda: str(tmp_path))
    return db_path_module.DatabasePathManager(str(tmp_path / "databases"))


@pytest.mark.parametrize(
    "group_id",
    [
        "../escape",
        r"..\escape",
        r"..\..\escape",
        r"C:\temp",
        "1/../../escape",
        "１２３",
        "123 ",
        "",
        None,
        True,
    ],
)
def test_group_paths_reject_non_numeric_or_traversal_ids(path_manager, tmp_path, group_id):
    with pytest.raises(ValueError, match="数字"):
        path_manager.get_group_dir(group_id)
    assert not (tmp_path / "escape").exists()


@pytest.mark.parametrize("group_id", ["123", 123])
def test_group_paths_allow_numeric_ids_and_stay_within_base(path_manager, group_id):
    base_real = os.path.realpath(path_manager.base_dir)
    generated_paths = [
        path_manager.get_group_dir(group_id),
        path_manager.get_topics_db_path(group_id),
        path_manager.get_files_db_path(group_id),
        path_manager.get_columns_db_path(group_id),
        path_manager.get_config_db_path(),
    ]

    for generated_path in generated_paths:
        assert os.path.commonpath([base_real, os.path.realpath(generated_path)]) == base_real
    assert Path(path_manager.get_topics_db_path(group_id)).name == "zsxq_topics_123.db"


def test_group_path_rejects_realpath_escape(path_manager, tmp_path, monkeypatch):
    original_realpath = os.path.realpath

    def fake_realpath(path):
        if os.path.normpath(os.fspath(path)).endswith(os.sep + "123"):
            return str(tmp_path / "outside")
        return original_realpath(path)

    monkeypatch.setattr(db_path_module.os.path, "realpath", fake_realpath)

    with pytest.raises(ValueError, match="越界"):
        path_manager.get_group_dir("123")
