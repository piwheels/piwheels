"""
Defines :func:`parse_version`, used to sort a package's releases for its
pages.
"""

from functools import total_ordering

from packaging.version import Version, InvalidVersion


@total_ordering
class ReleaseVersion:
    """
    A release's version, which keeps the *original* string (so it can be
    used to look up the release; e.g. "0.1a" parses to "0.1a0").

    Valid (PEP 440) versions sort by their parsed value. Legacy (invalid)
    versions, which piwheels no longer adds but which may remain from before
    (see #384), sort below all valid versions, by their string.
    """
    __slots__ = ('original', '_version', '_key')

    def __init__(self, s):
        self.original = s
        try:
            self._version = Version(s)
        except InvalidVersion:
            self._version = None
            self._key = (0, s, s)
        else:
            # The original string breaks ties (e.g. "1.0" and "1.0.0") so
            # that distinct releases are never equal
            self._key = (1, self._version, s)

    @property
    def is_prerelease(self):
        return self._version is not None and self._version.is_prerelease

    def __eq__(self, other):
        if not isinstance(other, ReleaseVersion):
            return NotImplemented
        return self._key == other._key

    def __lt__(self, other):
        if not isinstance(other, ReleaseVersion):
            return NotImplemented
        return self._key < other._key

    def __hash__(self):
        return hash(self._key)

    def __str__(self):
        return self.original

    def __repr__(self):
        return '<ReleaseVersion %r>' % self.original


def parse_version(s):
    return ReleaseVersion(s)
