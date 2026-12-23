from pathlib import Path

from noticer.catalog import ClipCatalog, thumbnail_path_for


def fake_thumbnailer(video: Path, thumbnail: Path) -> bool:
    thumbnail.parent.mkdir(parents=True, exist_ok=True)
    thumbnail.write_bytes(b"thumb")
    return True


def fake_duration(path: Path) -> float:
    return 42.0


def make_clip(clips_dir: Path, stem: str, size: int) -> None:
    (clips_dir / f"{stem}.mp4").write_bytes(b"x" * size)


def test_load_backfills_thumbnails_and_sorts_newest_first(tmp_path):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    make_clip(clips_dir, "20260101-000001", 10)
    make_clip(clips_dir, "20260102-000001", 10)
    (clips_dir / ".tmp-20260103-000001.mp4").write_bytes(b"partial")
    (clips_dir / "notes.txt").write_text("keep me")
    catalog = ClipCatalog(
        clips_dir,
        10**6,
        thumbnailer=fake_thumbnailer,
        duration_probe=fake_duration,
    )
    catalog.load()
    assert [clip.stem for clip in catalog.list_clips()] == [
        "20260102-000001",
        "20260101-000001",
    ]
    assert thumbnail_path_for(clips_dir, "20260101-000001").exists()
    assert not (clips_dir / ".tmp-20260103-000001.mp4").exists()
    assert (clips_dir / "notes.txt").exists()
    assert catalog.total_bytes() == 2 * (10 + 5)
    assert catalog.get("20260102-000001").duration_seconds == 42.0
    assert catalog.get("20260102-000001").duration_text == "0:42"


def test_load_prunes_oldest_to_fit_limit(tmp_path):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    for day in range(1, 4):
        make_clip(clips_dir, f"2026010{day}-000001", 100)
    catalog = ClipCatalog(
        clips_dir,
        220,
        thumbnailer=fake_thumbnailer,
        duration_probe=fake_duration,
    )
    catalog.load()
    assert [clip.stem for clip in catalog.list_clips()] == [
        "20260103-000001",
        "20260102-000001",
    ]
    assert not (clips_dir / "20260101-000001.mp4").exists()
    assert not thumbnail_path_for(clips_dir, "20260101-000001").exists()
    assert catalog.total_bytes() == 2 * 105
    assert catalog.total_bytes() <= catalog.max_size


def test_add_clip_returns_added_and_removed(tmp_path):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    make_clip(clips_dir, "20260101-000001", 100)
    make_clip(clips_dir, "20260102-000001", 100)
    catalog = ClipCatalog(
        clips_dir,
        250,
        thumbnailer=fake_thumbnailer,
        duration_probe=fake_duration,
    )
    catalog.load()
    make_clip(clips_dir, "20260103-000001", 100)
    thumbnail_path_for(clips_dir, "20260103-000001").write_bytes(b"thumb")
    added, removed = catalog.add_clip("20260103-000001")
    assert added is not None and added.stem == "20260103-000001"
    assert [clip.stem for clip in removed] == ["20260101-000001"]
    assert catalog.count() == 2
    assert catalog.total_bytes() == 210


def test_clip_larger_than_limit_is_not_kept(tmp_path):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    make_clip(clips_dir, "20260101-000001", 100)
    catalog = ClipCatalog(
        clips_dir,
        150,
        thumbnailer=fake_thumbnailer,
        duration_probe=fake_duration,
    )
    catalog.load()
    assert catalog.count() == 1
    make_clip(clips_dir, "20260102-000001", 200)
    thumbnail_path_for(clips_dir, "20260102-000001").write_bytes(b"thumb")
    added, removed = catalog.add_clip("20260102-000001")
    assert added is None
    assert {clip.stem for clip in removed} == {
        "20260101-000001",
        "20260102-000001",
    }
    assert catalog.count() == 0
    assert catalog.total_bytes() == 0


def test_zero_limit_removes_everything(tmp_path):
    clips_dir = tmp_path / "clips"
    clips_dir.mkdir()
    make_clip(clips_dir, "20260101-000001", 10)
    catalog = ClipCatalog(
        clips_dir,
        0,
        thumbnailer=fake_thumbnailer,
        duration_probe=fake_duration,
    )
    catalog.load()
    assert catalog.count() == 0
    assert not (clips_dir / "20260101-000001.mp4").exists()
