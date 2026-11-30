"""Keep source link normalization inside the registered repository boundary."""

import json

import pytest

from coding_agent.swebench_batch import materialize_source_links


def test_internal_file_links_keep_target_contents(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "original.txt").write_text("original data")
    link = source / "link.txt"
    link.symlink_to("original.txt")
    report = tmp_path / "links.json"

    materialize_source_links(source, report)

    assert not link.is_symlink()
    assert link.read_text() == "original data"
    assert (source / "original.txt").read_text() == "original data"
    assert json.loads(report.read_text())["materialized_internal_file_links"][0]["target"] == (
        "original.txt"
    )


def test_external_file_links_are_rejected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (tmp_path / "outside.txt").write_text("outside data")
    link = source / "link.txt"
    link.symlink_to("../outside.txt")

    with pytest.raises(RuntimeError, match="不支持的源码链接"):
        materialize_source_links(source, tmp_path / "links.json")

    assert link.is_symlink()
