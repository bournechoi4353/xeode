"""Errors the model can act on: what went wrong, and what to try."""


class DesignError(Exception):
    def __init__(self, cause: str, fix: str = ""):
        super().__init__(cause)
        self.cause, self.fix = cause, fix


class NoSuch(DesignError, AttributeError):
    """A name that doesn't exist. Also an AttributeError, so getattr's default works."""


class ProjectError(Exception):
    """Something the user or the model can put right."""


class InUse(ProjectError, PermissionError):
    """Another program keeps us from changing a file."""


class Linked(ProjectError, OSError):
    """There is a link where a file or a folder of the design should be."""
