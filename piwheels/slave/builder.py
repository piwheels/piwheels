# The piwheels project
#   Copyright (c) 2017 Ben Nuttall <https://github.com/bennuttall>
#   Copyright (c) 2017 Dave Jones <dave@waveform.org.uk>
#
# Redistribution and use in source and binary forms, with or without
# modification, are permitted provided that the following conditions are met:
#
#     * Redistributions of source code must retain the above copyright
#       notice, this list of conditions and the following disclaimer.
#     * Redistributions in binary form must reproduce the above copyright
#       notice, this list of conditions and the following disclaimer in the
#       documentation and/or other materials provided with the distribution.
#     * Neither the name of the copyright holder nor the
#       names of its contributors may be used to endorse or promote products
#       derived from this software without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE
# ARE DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE
# LIABLE FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR
# CONSEQUENTIAL DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF
# SUBSTITUTE GOODS OR SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS
# INTERRUPTION) HOWEVER CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN
# CONTRACT, STRICT LIABILITY, OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE)
# ARISING IN ANY WAY OUT OF THE USE OF THIS SOFTWARE, EVEN IF ADVISED OF THE
# POSSIBILITY OF SUCH DAMAGE.

"""
Defines the classes which use ``pip`` to build wheels.

.. autoclass:: Wheel
    :members:

.. autoclass:: Builder
    :members:
"""

import io
import os
import re
import csv
import base64
import zipfile
import hashlib
import resource
import tempfile
import email.parser
from pathlib import Path
from datetime import datetime, timedelta, timezone
from threading import Thread, Event

import apt
from packaging.requirements import Requirement, InvalidRequirement
from packaging.version import Version, InvalidVersion

from .. import proc, const
from ..format import canonicalize_name


UTC = timezone.utc
DEFAULT_LOCATION = "/simple"  # TODO

# The only platform tags we publish. Anything else is either ignored by pip on
# a Raspberry Pi, or (in the case of manylinux armv7l tags) has no armv6l
# equivalent generated for it by the master
VALID_PLATFORMS = {'any', 'linux_armv7l', 'linux_armv6l'}

# Some build backends (notably poetry-core with a build script) tag wheels with
# the most specific tag the build machine supports, e.g. manylinux_2_36_armv7l,
# without running auditwheel. These are really linux_armv7l wheels
_MANYLINUX_ARMV7L = re.compile(r'^manylinux(?:1|2010|2014|_\d+_\d+)_armv7l$')

# A python, ABI or platform tag (or a compressed set of them, separated by
# dots); pip rejects wheel filenames with anything else in these parts. Bad
# tags usually come from a malformed python_tag in setup.cfg, e.g.
# "py3  #universal=1" or "py35, py36"
_VALID_TAG = re.compile(const.VALID_TAG_REGEX)

# The ABI tags pip on a Raspberry Pi will accept (none, abi3, or a CPython
# ABI); see const.VALID_ABI_REGEX
_VALID_ABI = re.compile(const.VALID_ABI_REGEX)


class BadWheel(Exception):
    pass


def _record_hash(data):
    digest = hashlib.sha256(data).digest()
    return 'sha256=' + base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')


def _retag_wheel_metadata(data, platform):
    """
    Return the contents of a :file:`WHEEL` file (*data*, as bytes) with the
    platform part of every ``Tag:`` line replaced by *platform*. Duplicate
    tags (which arise from compressed tag sets) are removed.
    """
    lines = []
    seen = set()
    for line in data.decode('utf-8').splitlines(keepends=True):
        key, sep, value = line.partition(':')
        if sep and key.strip() == 'Tag':
            interpreter, abi, _ = value.strip().split('-')
            tag = '{}-{}-{}'.format(interpreter, abi, platform)
            if tag in seen:
                continue
            seen.add(tag)
            ending = line[len(line.rstrip('\r\n')):]
            line = 'Tag: {}{}'.format(tag, ending)
        lines.append(line)
    return ''.join(lines).encode('utf-8')


def _update_record(data, name, contents):
    """
    Return the contents of a :file:`RECORD` file (*data*, as bytes) with the
    hash and size of the entry *name* updated to match *contents*.
    """
    rows = list(csv.reader(io.StringIO(data.decode('utf-8'))))
    for row in rows:
        if row and row[0] == name:
            row[1:3] = [_record_hash(contents), str(len(contents))]
    out = io.StringIO()
    csv.writer(out, lineterminator='\n').writerows(rows)
    return out.getvalue().encode('utf-8')


def is_retaggable_platform(platform_tag):
    """
    Returns :data:`True` if *platform_tag* (which may be a compressed tag set
    like ``manylinux_2_17_armv7l.manylinux2014_armv7l``) consists solely of
    manylinux armv7l tags, which :func:`retag_wheel` will rewrite as
    ``linux_armv7l``.
    """
    return all(_MANYLINUX_ARMV7L.match(p) for p in platform_tag.split('.'))


def retag_wheel(path):
    """
    If the wheel at *path* is tagged with manylinux armv7l platform tag(s),
    rewrite it as a ``linux_armv7l`` wheel (renaming the file, and updating
    the ``Tag:`` lines in :file:`WHEEL` and the corresponding entry in
    :file:`RECORD`). Returns the (possibly new) path of the wheel.

    Wheels produced by our builders have not been through auditwheel, so the
    manylinux tag is just a claim about the build machine's glibc. Retagging
    them means pip on armv7l treats them like any other piwheels wheel, and
    the master generates the usual armv6l copy.
    """
    parts = path.stem.split('-')
    if len(parts) not in (5, 6) or not is_retaggable_platform(parts[-1]):
        return path
    parts[-1] = 'linux_armv7l'
    new_path = path.with_name('-'.join(parts) + path.suffix)
    if new_path.exists():
        raise BadWheel(
            'Unable to retag %s as %s; file already exists' % (
                path.name, new_path.name))
    try:
        with zipfile.ZipFile(str(path)) as src, \
                zipfile.ZipFile(str(new_path), 'w') as dest:
            infos = src.infolist()
            wheel_name = next((
                info.filename for info in infos
                if info.filename.count('/') == 1
                and info.filename.endswith('.dist-info/WHEEL')), None)
            if wheel_name is None:
                record_name = wheel_data = None
            else:
                record_name = wheel_name[:-len('WHEEL')] + 'RECORD'
                wheel_data = _retag_wheel_metadata(
                    src.read(wheel_name), 'linux_armv7l')
            for info in infos:
                if info.filename == wheel_name:
                    data = wheel_data
                elif info.filename == record_name:
                    data = _update_record(
                        src.read(info), wheel_name, wheel_data)
                else:
                    data = src.read(info)
                dest.writestr(info, data)
    except (zipfile.BadZipFile, UnicodeDecodeError, ValueError) as exc:
        if new_path.exists():
            new_path.unlink()
        raise BadWheel('Unable to retag %s: %s' % (path.name, exc))
    path.unlink()
    return new_path


def _versions_match(tag, version):
    # Both must be valid PEP 440 versions: a tag that isn't (e.g. a version
    # stamped from a failing command at build time, like "fatal: not a git
    # repository") is never right, and pip no longer installs wheels for
    # legacy (non-PEP 440) versions anyway
    try:
        return Version(tag) == Version(version)
    except InvalidVersion:
        return False


def tag_problem(filename, package_tag, version_tag, py_tag, abi_tag,
                platform_tag, package, version):
    """
    Return a message describing why the wheel *filename* (with the given
    tags) can't be used to install *version* of *package* from piwheels, or
    :data:`None` if it can. pip ignores a wheel whose filename has a malformed
    python, ABI or platform tag, a package tag that doesn't match the package,
    or an ABI or platform tag that pip on a Raspberry Pi won't accept. A
    wheel whose version tag doesn't match *version* isn't ignored, but pip
    treats it as a release of the version in its filename instead, which is
    usually one that doesn't exist (e.g. a version stamped at build time).
    """
    for name, tag in (('python', py_tag), ('ABI', abi_tag),
                      ('platform', platform_tag)):
        if not _VALID_TAG.match(tag):
            return 'Wheel %s has malformed %s tag %r; pip would ignore it' % (
                filename, name, tag)
    if not _VALID_ABI.match(abi_tag):
        return (
            'Wheel %s has ABI tag %r; expected none, abi3 or a CPython ABI '
            '(e.g. cp311); pip would ignore it' % (filename, abi_tag))
    if canonicalize_name(package_tag) != canonicalize_name(package):
        return (
            'Wheel %s has package tag %r which does not match package %r; '
            'pip would ignore it' % (filename, package_tag, package))
    if not _versions_match(version_tag, version):
        return (
            'Wheel %s has version tag %r which does not match version %r; '
            'pip would treat it as version %s' % (
                filename, version_tag, version, version_tag))
    if platform_tag not in VALID_PLATFORMS:
        return (
            'Wheel %s has platform tag %r; expected one of %s' % (
                filename, platform_tag, ', '.join(sorted(VALID_PLATFORMS))))
    return None


def validate_wheel(wheel, package, version):
    """
    Raise :exc:`BadWheel` if *wheel* (a :class:`Wheel` instance) can't be
    used to install *version* of *package* from piwheels (see
    :func:`tag_problem`).
    """
    problem = tag_problem(
        wheel.filename, wheel.package_tag, wheel.package_version_tag,
        wheel.py_version_tag, wheel.abi_tag, wheel.platform_tag, package,
        version)
    if problem is not None:
        raise BadWheel(problem)


class Wheel:
    """
    Records the state of a build artifact, i.e. a wheel package. The filename
    is deconstructed into the fields specified by :pep:`425`.

    :param pathlib.Path path:
        The path to the wheel on the local filesystem.

    :param set or None apt_dependencies:
        A set of apt dependencies that are required to use this particular
        wheel file. Defaults to ``None`` (no dependencies).
    """
    def __init__(self, path, apt_dependencies=None):
        self.wheel_file = path
        self._filesize = path.stat().st_size
        self._filehash = None
        if apt_dependencies is None:
            apt_dependencies = []
        self._parts = list(path.stem.split('-'))
        # XXX This should be on the master
        # Fix up retired tags (noabi->none)
        if self._parts[-2] == 'noabi':
            self._parts[-2] = 'none'
        # We read metadata now rather than lazily evaluating it to ensure that
        # we can report corrupt (or invalid) wheels upon construction rather
        # than waiting to find out later when metadata is queried
        with zipfile.ZipFile(self.open()) as wheel:
            filenames = (
                '{self.package_tag}-{self.package_version_tag}.dist-info/'
                'METADATA'.format(self=self),
                '{self.package_canon}-{self.package_version_tag}.dist-info/'
                'METADATA'.format(self=self),
            )
            for filename in filenames:
                try:
                    with wheel.open(filename) as metadata:
                        parser = email.parser.BytesParser()
                        self._metadata = parser.parse(metadata)
                except KeyError:
                    pass
                else:
                    break
            else:
                raise BadWheel(
                    'Unable to locate METADATA in %s; attempted: %r; '
                    'possible files: %r' % (
                        self.wheel_file, filenames, {
                            info.filename for info in wheel.infolist()
                            if info.filename.endswith('METADATA')}))
        self._dependencies = {
            "apt": apt_dependencies,
            "pip": self.calc_pip_dependencies(),
            "": [],
        }

    def as_message(self):
        """
        Return the state as a list suitable for use in the ``BUILT`` message
        of :program:`piw-slave`.
        """
        return (
            self.filename,
            self.filesize,
            self.filehash,
            self.package_tag,
            self.package_version_tag,
            self.py_version_tag,
            self.abi_tag,
            self.platform_tag,
            self.requires_python,
            self.dependencies,
            DEFAULT_LOCATION,
        )

    @property
    def filename(self):
        """
        Return the filename of the wheel as a simple string (with no path
        components).
        """
        return self.wheel_file.name

    @property
    def filesize(self):
        """
        Return the size of the wheel in bytes.
        """
        return self._filesize

    @property
    def filehash(self):
        """
        Return an SHA256 digest of the wheel's contents.
        """
        # This is lazily evaluated as we can be sure that we can always
        # calculate it (unless the FS itself is unreadable)
        if self._filehash is None:
            s = hashlib.sha256()
            with self.wheel_file.open('rb') as f:
                while True:
                    buf = f.read(65536)
                    if buf:
                        s.update(buf)
                    else:
                        break
            self._filehash = s.hexdigest().lower()
        return self._filehash

    @property
    def package_tag(self):
        """
        Return the package part of the wheel's filename (the first "-"
        separated element).
        """
        return self._parts[0]

    @property
    def package_canon(self):
        """
        Return the package part of the wheel's filename, canonicalized
        according to PyPI's rules.
        """
        return canonicalize_name(self.package_tag)

    @property
    def package_version_tag(self):
        """
        Return the version part of the wheel's filename (the second "-"
        separated element).
        """
        return self._parts[1]

    @property
    def platform_tag(self):
        """
        Return the platform part of the wheel's filename (the last "-"
        separated element).
        """
        return self._parts[-1]

    @property
    def abi_tag(self):
        """
        Return the ABI part of the wheel's filename (the penultimate "-"
        separated element).
        """
        return self._parts[-2]

    @property
    def py_version_tag(self):
        """
        Return the python version part of the wheel's filename (third from last
        "-" separated element).
        """
        return self._parts[-3]

    @property
    def build_tag(self):
        """
        Return the optional build part of the wheel's filename (the third "-"
        separated element when 6 elements exist in total).
        """
        return self._parts[2] if len(self._parts) == 6 else None

    def open(self):
        """
        Open the wheel in binary mode and return the open file object.
        """
        return self.wheel_file.open('rb')

    @property
    def requires_python(self):
        """
        Return the contents of the ``Requires-Python`` specification from the
        wheel metadata.
        """
        return self.metadata['Requires-Python']

    @property
    def apt_dependencies(self):
        "Return the apt dependencies required by the wheel."
        return sorted(self._dependencies["apt"])

    @property
    def pip_dependencies(self):
        "Return the pip dependencies required by the wheel."
        return sorted(self._dependencies["pip"])

    @property
    def orphan_dependencies(self):
        "Return the orphan dependencies required by the wheel."
        return sorted(self._dependencies[""])

    @property
    def dependencies(self):
        """
        Return the dependencies required by the wheel as a mapping of
        dependency system (e.g. "apt", "pip", etc.) to set of package names for
        that system.
        """
        return self._dependencies

    @property
    def metadata(self):
        """
        Return the contents of the :file:`METADATA` file inside the wheel.
        """
        return self._metadata
    
    def calc_pip_dependencies(self):
        """
        Return the pip dependencies required by the wheel, as a set of
        package names. This is derived from the ``Requires-Dist`` metadata
        field, and only includes mandatory dependencies (not extras).
        """
        deps = set()
        for key, value in self.metadata.items():
            if key != 'Requires-Dist':
                continue
            value = value.strip()
            if not value:
                continue
            try:
                req = Requirement(value)
            except InvalidRequirement:
                continue  # Skip malformed requirements
            if req.marker and 'extra' in str(req.marker):
                continue  # Skip optional extras
            if len(req.name) > 255:
                continue  # Skip requirements with too long names
            deps.add(canonicalize_name(req.name))
        return sorted(deps)

    def transfer(self, queue, slave_id):
        """
        Transfer the wheel via the specified *queue*. This is the client side
        implementation of the :class:`.file_juggler.FileJuggler` protocol.
        """
        with self.open() as f:
            timeout = 0
            while True:
                if not queue.poll(timeout):
                    # Initially, send HELLO immediately; in subsequent loops if
                    # we hear nothing from the server for 5 seconds then it's
                    # dropped a *lot* of packets; prod the master with HELLO
                    queue.send_multipart(
                        [b'HELLO', str(slave_id).encode('ascii')]
                    )
                    timeout = 5
                else:
                    req, *args = queue.recv_multipart()
                    if req == b'DONE':
                        return
                    elif req == b'FETCH':
                        offset, size = args
                        f.seek(int(offset))
                        queue.send_multipart([b'CHUNK', offset, f.read(int(size))])


class Builder(Thread):
    """
    Class responsible for building wheels for a given *version* of a *package*.
    Note that this class derives from :class:`~threading.Thread` and hence is
    expected to run in the background after calling
    :meth:`~threading.Thread.start`.

    :param str package:
        The name of the package to attempt to build wheels for.

    :param str version:
        The version of the package to attempt to build.

    :param datetime.timedelta timeout:
        The number of seconds to wait for ``pip`` to finish before raising
        :exc:`subprocess.TimeoutExpired`.

    :param str index_url:
        The URL of the :pep:`503` compliant repository from which to fetch
        packages for building.

    :param set extra_index_urls:
        The URLs of any additional :pep:`503` compliant repositories from which
        to fetch packages.

    :param str dir:
        The directory in which to store wheel and log output.
    """
    apt_cache = None

    def __init__(self, package, version, *, timeout=timedelta(minutes=5),
                 index_url='https://pypi.python.org/simple',
                 extra_index_urls={'https://www.piwheels.org/simple'},
                 dir=None):
        super().__init__()
        self._wheel_dir = tempfile.TemporaryDirectory(dir=dir)
        self._package = package
        self._version = version
        self._timeout = timeout
        self._index_url = index_url
        self._extra_index_urls = extra_index_urls
        self._duration = None
        self._output = ''
        self._wheels = []
        self._status = False
        self._stopped = Event()

    def close(self):
        """
        Remove the temporary build directory and all its contents.
        """
        if self._wheel_dir is not None:
            self._wheel_dir.cleanup()
            self._wheel_dir = None

    @property
    def package(self):
        """
        The package that the builder will attempt to build.
        """
        return self._package

    @property
    def version(self):
        """
        The version of :attr:`package` that the builder will attempt to build.
        """
        return self._version

    @property
    def timeout(self):
        """
        The :class:`~datetime.timedelta` after which the builder will assume
        the build has failed.
        """
        return self._timeout

    @property
    def index_url(self):
        """
        The URL of primary index from which the builder will attempt to obtain
        the source to build.
        """
        return self._index_url

    @property
    def extra_index_urls(self):
        """
        The URLs of any additional indexes from which the builder will also
        check when retrieving packages. This is intended to be used for fetching
        compiled platform wheels for specified *build dependencies*.
        """
        return self._extra_index_urls

    @property
    def wheels(self):
        """
        A list of :class:`Wheel` instances generated by the build.
        """
        return [] if self.is_alive() else self._wheels

    @property
    def output(self):
        """
        The log output from the build.
        """
        return None if self.is_alive() else self._output

    @property
    def duration(self):
        """
        The :class:`~datetime.timedelta` indicating how long the actual build
        took (without any extraneous tasks like dependency calculation). This
        is an indication of how long a user would spend installing the package
        without piwheels.
        """
        return None if self.is_alive() else self._duration

    @property
    def status(self):
        """
        A :class:`bool` indicating if the build succeeded or failed. If the
        build is still on-going, returns :data:`None`.
        """
        return None if self.is_alive() else self._status

    def stop(self):
        """
        Tell the build to stop prematurely.
        """
        self._stopped.set()

    def as_message(self):
        """
        Return the state as a list suitable for use in the ``BUILT`` message
        of :program:`piw-slave`.
        """
        return [
            self.package,
            self.version,
            self.status,
            self.duration,
            self.output,
            [pkg.as_message() for pkg in self._wheels]
        ]

    def build_environment(self):
        """
        Configure the environment for the build.
        """
        # Limit the data segment of this process (and all children) to 1Gb
        # in size. This doesn't guarantee that stuff can't grow until it
        # crashes (multiple children can violate the limit together while
        # obeying it individually), but it should reduce the incidence of
        # huge C++ compiles killing the build slaves
        resource.setrlimit(resource.RLIMIT_DATA, (1024**3, 1024**3))
        env = os.environ.copy()
        # Force git to fail if it needs to prompt for anything (a
        # disturbing minority of packages try to run git clone during their
        # setup.py)
        env['GIT_ALLOW_PROTOCOL'] = 'file'
        
        # allow projects to detect they are built in piwheels
        env['PIWHEELS_BUILD'] = "1"
        
        # workaround for cryptography package which requires static linking
        # see https://github.com/pyca/cryptography/issues/11370
        env['OPENSSL_STATIC'] = "1"

        # rapidfuzz quietly falls back to a pure-Python wheel if its C++
        # extension fails to compile; make the build fail instead, so the
        # fallback wheel doesn't stop other ABIs being built
        env['RAPIDFUZZ_BUILD_EXTENSION'] = "1"

        # Add Rust compiler to PATH if missing
        if '.cargo/bin' not in env['PATH']:
            env['PATH'] = f"{env['HOME']}/.cargo/bin:{env['PATH']}"

        return env

    def build_command(self, log_file):
        """
        Generate the pip command line used to run the build.
        """
        cmd = [
            'pip3', 'wheel',
            '{}=={}'.format(self.package, self.version),
            '--wheel-dir={}'.format(self._wheel_dir.name),
            '--log={}'.format(log_file.name),
            '--no-deps',                   # don't build dependencies
            '--no-cache-dir',              # disable the cache directory
            '--no-binary={}'.format(self.package), # always build the specified
                                                   # package from source
            '--prefer-binary',             # prefer binary packages over source
                                           # (for build dependencies)
            '--exists-action=w',           # wipe existing paths
            '--no-python-version-warning', # don't warn about python version
            '--disable-pip-version-check', # don't check for new pip
            '--index-url={}'.format(self.index_url),
        ]

        for url in self._extra_index_urls:
            cmd.append('--extra-index-url={}'.format(url))
        return cmd

    def build_wheel(self, log_file):
        """
        Call pip and attempt to build the wheel; handle killing the subprocess
        if termination is requested, and watch the clock for a build timeout.
        """
        # Ensure stdin is /dev/null; this causes anything stupid enough
        # to use input() in its setup.py to fail immediately. Also
        # ignore all output (goes to log_file instead)
        return proc.call(
            self.build_command(log_file),
            env=self.build_environment(), event=self._stopped,
            timeout=self.timeout.total_seconds(),
            stdin=proc.DEVNULL, stdout=proc.DEVNULL, stderr=proc.DEVNULL)

    def calc_apt_dependencies(self, wheel):
        """
        Calculate the apt dependencies of *wheel* (which is a :class:`Wheel`
        instance representing a built wheel).
        """
        apt_cache = apt.cache.Cache()
        find_re = re.compile(r'^\s*(.*)\s=>\s(/.*)\s\(0x[0-9a-fA-F]+\)$')
        apt_deps = set()
        orphan_deps = set()
        whl_libs = set()
        dep_libs = set()
        with tempfile.TemporaryDirectory() as tempdir:
            with zipfile.ZipFile(wheel.open()) as zip_dir:
                for info in zip_dir.infolist():
                    if info.filename.endswith('.so') or '.so.' in info.filename:
                        with zip_dir.open(info) as testfile:
                            is_elf = testfile.read(4) == b'\x7FELF'
                        if is_elf:
                            whl_libs.add(zip_dir.extract(info, path=tempdir))
            for lib in whl_libs:
                try:
                    out = proc.check_output(['ldd', lib],
                                            timeout=30, event=self._stopped)
                except proc.CalledProcessError:
                    continue
                out = out.decode('ascii', 'replace')
                for line in out.splitlines():
                    match = find_re.search(line)
                    if match is not None:
                        try:
                            lib_path = Path(match.group(2))
                            # This nonsense is purely because Py3.6 introduced
                            # the "strict" parameter for Path.resolve, with a
                            # default *different* to the behaviour of Py3.5!
                            try:
                                lib_path = str(lib_path.resolve(strict=True))
                            except TypeError:
                                lib_path = str(lib_path.resolve())
                        except FileNotFoundError:
                            continue
                        dep_libs.add(lib_path)
        
        for lib in dep_libs:
            providers = {
                pkg.name for pkg in apt_cache
                if pkg.installed is not None
                and lib in pkg.installed_files}
            assert len(providers) <= 1
            try:
                apt_deps.add(providers.pop())
            except KeyError:
                orphan_deps.add(lib)
            if self._stopped.wait(0):
                raise proc.ProcessTerminated(['dpkg', '--search', lib],
                                             self._stopped)
        wheel._dependencies["apt"] = sorted(apt_deps)
        wheel._dependencies[""] = sorted(orphan_deps)

    def run(self):
        """
        Attempt to build the package within the configured timeout.
        """
        with tempfile.NamedTemporaryFile('w+', dir=self._wheel_dir.name,
                                         suffix='.log',
                                         encoding='utf-8') as log_file:
            start = datetime.now(UTC)
            try:
                rc = self.build_wheel(log_file)
            except Exception as exc:
                log_file.seek(0, os.SEEK_END)
                log_file.write('\n' + str(exc))
                self._status = False
            else:
                self._status = rc == 0
            finally:
                # Build duration is purely the time to build the wheel; it
                # does not include time to calculate the dependencies (which
                # users wouldn't have to do)
                self._duration = datetime.now(UTC) - start
            if self._status:
                try:
                    # Materialize the list as retag_wheel adds files to the
                    # directory we're iterating over
                    paths = sorted(Path(self._wheel_dir.name).glob('*.whl'))
                    for path in paths:
                        new_path = retag_wheel(path)
                        if new_path != path:
                            log_file.seek(0, os.SEEK_END)
                            log_file.write('\nRetagged %s as %s' % (
                                path.name, new_path.name))
                        wheel = Wheel(new_path)
                        validate_wheel(wheel, self.package, self.version)
                        self.calc_apt_dependencies(wheel)
                        self._wheels.append(wheel)
                except (proc.TimeoutExpired, proc.ProcessTerminated) as exc:
                    self.stop()
                    log_file.seek(0, os.SEEK_END)
                    if exc.output is not None:
                        log_file.write('\n')
                        log_file.write(exc.output.decode('ascii', 'replace'))
                    log_file.write('\n')
                    log_file.write(str(exc))
                except BadWheel as exc:
                    self.stop()
                    log_file.seek(0, os.SEEK_END)
                    log_file.write('\n')
                    log_file.write(str(exc))
                if self._stopped.wait(0):
                    self._status = False
                    self._wheels.clear()
            log_file.seek(0)
            self._output = log_file.read()
