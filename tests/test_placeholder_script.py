import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "make_placeholder_images.py"
spec = importlib.util.spec_from_file_location("make_placeholder_images", SCRIPT)
script = importlib.util.module_from_spec(spec)
spec.loader.exec_module(script)


def test_new_product_gets_a_jpg_placeholder(tmp_path):
    assert script.target_for(tmp_path, "SKU-1", overwrite=False) == tmp_path / "SKU-1.jpg"


@pytest.mark.parametrize("ext", [".jpg", ".jpeg", ".png"])
def test_product_with_any_image_is_skipped(tmp_path, ext):
    (tmp_path / f"SKU-1{ext}").write_bytes(b"real photo")
    assert script.target_for(tmp_path, "SKU-1", overwrite=False) is None


def test_overwrite_replaces_the_existing_file_not_a_new_jpg(tmp_path):
    (tmp_path / "SKU-1.jpeg").write_bytes(b"real photo")
    assert script.target_for(tmp_path, "SKU-1", overwrite=True) == tmp_path / "SKU-1.jpeg"
