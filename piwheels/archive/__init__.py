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
Contains the functions that implement the :program:`piw-archive` script, and
the file-movement helpers shared with :class:`~piwheels.master.the_archivist.TheArchivist`.

.. autofunction:: main

.. autofunction:: do_archive

.. autofunction:: archive_mounted

.. autofunction:: ensure_package_dir

.. autofunction:: copy_file

.. autofunction:: delete_file
"""

import os
import sys
import logging
from pathlib import Path
import shutil

from .. import __version__, terminal, const, info


#: Default minimum free space (in GB) to leave on the archive server when
#: archiving; matches the default of :option:`piw-master --archive-min-free`
ARCHIVE_MIN_FREE = 50

#: Default minimum free space (in GB) to leave on the master when
#: unarchiving; matches the default of
#: :option:`piw-master --unarchive-min-free`
UNARCHIVE_MIN_FREE = 20


def main(args=None):
    """
    This is the main function for the :program:`piw-archive` script.
    """
    sys.excepthook = terminal.error_handler
    terminal.error_handler[RuntimeError] = (
        terminal.error_handler.exc_message, 1)
    logging.getLogger().name = 'import'
    parser = terminal.configure_parser("""\
The piw-archive script is used to manually move files from the master to the
archive or vice-versa. This script must be run on the same node as the
piw-master script. It only copies the files themselves; it does not update
the database's record of each file's location. It's intended as a manual
override alongside the automatic daily archiving performed by piw-master
(see TheArchivist); for a one-off move, follow it with a manual database
update.
""")
    parser.add_argument(
        'files_file', help="The text file containing the list of wheels to "
        "archive, one 'package/filename' per line")
    parser.add_argument(
        '-o', '--output-path', metavar='PATH', default=const.OUTPUT_PATH,
        help="The path under which the website is stored")
    parser.add_argument(
        '--archive-dir', required=True,
        help="The archive's web root (the directory containing its "
        "\"simple\" directory) on the archive server's mount")
    parser.add_argument(
        '--unarchive', action='store_true',
        help="Move files from the archive back to the master")
    parser.add_argument(
        '--min-free', metavar='GB', type=float, default=None,
        help="Stop before copying any file that would leave the destination "
        "with less than this much free space (default: %d when archiving, "
        "%d when unarchiving)" % (ARCHIVE_MIN_FREE, UNARCHIVE_MIN_FREE))
    config = parser.parse_args(args)
    if config.min_free is None:
        config.min_free = (
            UNARCHIVE_MIN_FREE if config.unarchive else ARCHIVE_MIN_FREE)

    config.output_path = Path(os.path.expanduser(config.output_path))
    config.archive_dir = Path(os.path.expanduser(config.archive_dir))
    config.files_file = Path(os.path.expanduser(config.files_file))

    logging.info("PiWheels Archiver version %s", __version__)
    do_archive(config)


def do_archive(config):
    """
    Move files from the master to the archive or vice-versa

    :param config:
        The configuration obtained from parsing the command line.
    """
    if not archive_mounted(config.archive_dir, config.output_path):
        raise RuntimeError(
            '%s is missing or on the same file-system as %s; is the archive '
            'server mounted?' % (config.archive_dir, config.output_path))
    master_simple = config.output_path / 'simple'
    archive_simple = config.archive_dir / 'simple'
    if config.unarchive:
        src_simple, dst_simple = archive_simple, master_simple
    else:
        src_simple, dst_simple = master_simple, archive_simple
    min_free = config.min_free * 2**30
    files = config.files_file.read_text().splitlines()
    for index, f in enumerate(files):
        package, filename = f.split('/', 1)
        src_file = src_simple / package / filename
        try:
            size = src_file.lstat().st_size
        except FileNotFoundError:
            size = 0
        _, free = info.get_disk_stats(dst_simple.parent)
        if free - size < min_free:
            raise RuntimeError(
                'Stopping before %s: only %.1f GB free at %s (minimum %s GB); '
                '%d of %d files not copied' % (
                    f, free / 2**30, dst_simple.parent, config.min_free,
                    len(files) - index, len(files)))
        try:
            copied = copy_file(src_simple, dst_simple, package, filename)
        except OSError as exc:
            raise RuntimeError(
                'Failed to copy %s: %s; %d of %d files not copied' % (
                    f, exc, len(files) - index, len(files)))
        if copied:
            logging.info("%s %s", "Unarchiving" if config.unarchive else
                         "Archiving", f)
        else:
            logging.warning(
                "File %s not found in %s", f,
                "archive" if config.unarchive else "on master")


def archive_mounted(archive_dir, output_path):
    """
    Returns :data:`True` if *archive_dir* exists and is on a different
    file-system to *output_path*.

    *archive_dir* is normally a directory within the archive server's mount
    point rather than the mount point itself, so this can't simply use
    :func:`os.path.ismount`. If the archive isn't mounted, *archive_dir*
    either doesn't exist or (if something created it under the empty mount
    point) is on the master's own disk. If sshfs has died, :func:`os.stat`
    fails with "Transport endpoint is not connected". Either way, nothing
    should be copied there.
    """
    try:
        return os.stat(archive_dir).st_dev != os.stat(output_path).st_dev
    except OSError:
        return False


def ensure_package_dir(simple_path, package):
    """
    Ensure the ``simple/<package>`` directory exists under *simple_path*,
    creating it (and any parents) if necessary.
    """
    (simple_path / package).mkdir(parents=True, exist_ok=True)


def copy_file(src_simple, dst_simple, package, filename):
    """
    Copy *package*/*filename*, along with its accompanying ``.metadata``
    file (if present), from *src_simple* to *dst_simple*, creating the
    destination package directory as required. Symlinks (e.g. the armv6l
    links to armv7l wheels) are preserved as symlinks rather than being
    dereferenced; their timestamps aren't copied.

    Each file is copied to a temporary name and renamed into place once
    both copies are complete, so a copy already in *dst_simple* (e.g. a
    duplicate left by an interrupted run) is replaced rather than causing
    an error, and is never removed if the copy fails.

    Returns ``True`` if the file was copied, or ``False`` if it was missing
    from *src_simple*. Any other :exc:`OSError` (e.g. the destination
    running out of space) is re-raised after removing any temporary copies
    from *dst_simple*.
    """
    src_file = src_simple / package / filename
    dst_file = dst_simple / package / filename
    src_metadata = src_file.with_name(src_file.name + '.metadata')
    dst_metadata = dst_file.with_name(dst_file.name + '.metadata')
    try:
        src_file.lstat()
    except FileNotFoundError:
        return False
    try:
        src_metadata.lstat()
    except FileNotFoundError:
        src_metadata = None
    copies = [(src_file, dst_file)]
    if src_metadata is not None:
        copies.append((src_metadata, dst_metadata))
    temps = []
    try:
        ensure_package_dir(dst_simple, package)
        for src, dst in copies:
            tmp = dst.with_name('.' + dst.name + '.tmp')
            temps.append(tmp)
            tmp.unlink(missing_ok=True)
            if src.is_symlink():
                # Not shutil.copy2(follow_symlinks=False): it then sets the
                # link's timestamps, which sshfs applies to the link's
                # target instead, failing if that hasn't been copied yet
                os.symlink(os.readlink(src), tmp)
            else:
                shutil.copy2(src, tmp)
        # Metadata first, so the wheel never appears without it
        for (src, dst), tmp in reversed(list(zip(copies, temps))):
            os.replace(tmp, dst)
    except OSError:
        for tmp in temps:
            tmp.unlink(missing_ok=True)
        raise
    return True


def delete_file(simple_path, package, filename):
    """
    Delete *package*/*filename*, along with its accompanying ``.metadata``
    file (if present), from under *simple_path*.
    """
    file_path = simple_path / package / filename
    file_path.unlink(missing_ok=True)
    file_path.with_name(file_path.name + '.metadata').unlink(missing_ok=True)