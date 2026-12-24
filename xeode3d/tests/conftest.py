import os

import pytest

from xeode3d import design
from xeode3d.project import Project

WINDOWS = os.name == "nt"


def link(place, to):
    """Make a link. Windows lets everyone do that only for folders."""
    if not WINDOWS:
        place.symlink_to(to)
    elif to.is_dir():
        import _winapi
        _winapi.CreateJunction(str(to), str(place))
    else:
        pytest.skip("on Windows only some users can make links to files")


@pytest.fixture(autouse=True)
def fresh():
    """Each test starts with an empty design."""
    design.start({}, {})


@pytest.fixture
def project(tmp_path):
    made = Project.create(tmp_path / "thing")

    def write(text):
        (made.root / "model.py").write_text(text, encoding="utf-8")
        return made
    made.write = write
    return made
