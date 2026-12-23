import pytest

from xeode3d import design
from xeode3d.project import Project


@pytest.fixture(autouse=True)
def fresh():
    """Each test starts with an empty design."""
    design.start({}, {})


@pytest.fixture
def project(tmp_path):
    made = Project.create(tmp_path / "thing")

    def write(text):
        (made.root / "model.py").write_text(text)
        return made
    made.write = write
    return made
