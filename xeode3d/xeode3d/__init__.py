"""xeode3d: parametric 3D design from text files. Import names from here in model.py."""
import importlib

__version__ = "0.2.0"

_WHERE = {
    "shapes": "Shape box cylinder tube cone sphere prism polygon revolved slot text pipe corners grid ring inch",
    "plates": "plate",
    "shafts": "shaft",
    "beams": "beam",
    "design": "project part param note pivot slider fasten lay",
    "splitting": "split",
    "hardware": "fit screws standoffs insert nut_trap bearing hinge snap",
    "motors": "motor",
    "gearing": "gear ring_gear bevel gears",
    "wheels": "wheel",
    "imports": "imported",
}
_HOME = {name: module for module, names in _WHERE.items() for name in names.split()}
__all__ = list(_HOME)


def __getattr__(name: str):
    """Load the geometry kernel only when a design needs it, so commands start fast."""
    if name in _HOME:
        return getattr(importlib.import_module(f"{__name__}.{_HOME[name]}"), name)
    raise AttributeError(f"module 'xeode3d' has no attribute {name!r}")
