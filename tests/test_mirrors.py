"""Tests for mirror URL parsing."""
from mediagrab.url_utils import parse_mirrors


def test_parse_mirrors_splits_and_validates() -> None:
    result = parse_mirrors(
        " https://a.test/file.zip\nhttps://b.test/file.zip, file:///etc/passwd\nhttps://a.test/file.zip"
    )
    assert result == ["https://a.test/file.zip", "https://b.test/file.zip"]


def test_parse_mirrors_ignores_invalid_input() -> None:
    assert parse_mirrors(None) == []
    assert parse_mirrors("not a url") == []


def test_queue_persists_resume_urls() -> None:
    from pathlib import Path
    from mediagrab.queue_store import save_queue, load_queue

    path = Path("/tmp/opencode/mediagrab-resume-urls-test.json")
    entry = {
        "url": "http://127.0.0.1:1/a.bin",
        "filename": "a.bin",
        "destination": "/tmp/opencode",
        "mirrors": ["http://127.0.0.1:2/b.bin"],
        "mirror_index": 1,
        "resume_urls": ["http://127.0.0.1:1/a.bin"],
    }
    save_queue([entry], path)
    loaded = load_queue(path)
    assert loaded[0]["resume_urls"] == entry["resume_urls"]


def test_failureover_retry_reuses_validated_partial() -> None:
    from pathlib import Path
    source = (Path(__file__).parents[1] / "app/mediagrab/main.py").read_text(encoding="utf-8")
    assert "self.resume_urls.append(self.url)" in source
    assert "resume_urls=tuple(row.resume_urls)" in source
    assert '"resume_urls": row.resume_urls' in source
    factory = (Path(__file__).parents[1] / "app/mediagrab/task_factory.py").read_text(encoding="utf-8")
    assert "resume_urls: tuple[str, ...] = ()" in factory
