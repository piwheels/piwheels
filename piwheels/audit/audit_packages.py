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
Contains the functions that implement the :program:`piw-audit` script.

.. autofunction:: main
"""

import os
import sys
import hashlib
import logging
import argparse
from pathlib import Path
from html.parser import HTMLParser

from .report import report_extra, report_missing, report_broken
from .. import __version__, terminal, const, protocols, transport
from ..master.db import Database
from ..archive import archive_mounted, copy_file
from ..format import canonicalize_name
from ..states import create_wheel_metadata_file


def main(args=None):
    """
    This is the main function for the :program:`piw-audit-packages` script. It
    relies on nothing from the master application (other than to request
    page rewrites with ``--rewrite-pages``) as this is intended to be used
    offline or on backups of the master.
    """
    sys.excepthook = terminal.error_handler
    terminal.error_handler[OSError] = (
        terminal.error_handler.exc_message, 1)
    terminal.error_handler[RuntimeError] = (
        terminal.error_handler.exc_message, 1)
    logging.getLogger().name = 'audit'
    parser = terminal.configure_parser("""\
The piw-audit-packages script is intended to verify that the index generated
for a package's "simple" index are valid, i.e. that the files in the index file
all exist; optionally that the hashes recorded in the sub-indexes match the
files on disk. Note that the script is intended to be run offline; i.e. the
master should preferably be shut down during operation of this script. If the
master is active, deletions may cause false negatives. Can be used to audit a
number of given packages, or all packages in the index.
""")
    parser.add_argument(
        'packages',
        metavar='PACKAGES',
        nargs='*',
        help="The names of the packages to audit")
    parser.add_argument(
        '-d', '--dsn', default=const.DSN,
        help="The database to use; this database must be configured with "
        "piw-initdb and the user should *not* be a PostgreSQL superuser "
        "(default: %(default)s)")
    parser.add_argument(
        '-o', '--output-path', metavar='PATH', default=const.OUTPUT_PATH,
        help="The path under which the website has been written; must be "
        "readable by the current user")
    parser.add_argument(
        '--hashes', action='store_true',
        help="If specified, the script will verify that wheel hashes are as "
        "expected")
    parser.add_argument(
        '--extra-file', metavar='FILE', type=argparse.FileType('w'),
        help="If specified, the path of a file to which all extraneous "
        "filenames (files which shouldn't exist, but do) will be written")
    parser.add_argument(
        '--missing-file', metavar='FILE', type=argparse.FileType('w'),
        help="If specified, the path of a file to which all missing "
        "filenames (files which should exist, but don't) will be written")
    parser.add_argument(
        '--broken-file', metavar='FILE', type=argparse.FileType('w'),
        help="If specified, the path of a file to which all filenames of "
        "corrupted wheels will be written; warning: this is an extremely "
        "slow operation on a full index which is avoided if this option is "
        "not specified")
    parser.add_argument(
        '--ensure-project-symlinks', action='store_true',
        help="If specified, the script will ensure that all alias symlinks "
        "exist")
    parser.add_argument(
        '--delete-extras', action='store_true',
        help="If specified, the script will delete all extraneous files")
    parser.add_argument(
        '--create-missing-metadata', action='store_true',
        help="If specified, the script will create missing .whl.metadata files")
    parser.add_argument(
        '--archive-dir',
        help="The archive's web root (the directory containing its "
        "\"simple\" directory) on the archive server's mount")
    parser.add_argument(
        '--rewrite-pages', action='store_true',
        help="If specified, ask the master to rewrite the pages of every "
        "package whose simple index, project page, or project JSON is "
        "missing, or whose simple index links to a missing file (the master "
        "must be running)")
    parser.add_argument(
        '--copy-missing', action='store_true',
        help="If specified with --archive-dir, copy files the simple index "
        "links to that are missing from the master but present on the "
        "archive (or vice versa), if the database agrees with the index on "
        "where they belong")
    parser.add_argument(
        '--import-queue', metavar='ADDR', default=const.IMPORT_QUEUE,
        help="The address of the queue used to request page rewrites "
        "(default: %(default)s); this should always be an ipc address")
    parser.add_argument(
        '--timeout', metavar='SECS', type=float, default=300,
        help="The number of seconds to wait for the master to reply to each "
        "rewrite request; it can be slow to reply while busy writing other "
        "pages (default: %(default)s)")
    config = parser.parse_args(args)
    terminal.configure_logging(config.log_level, config.log_file)

    logging.info("PiWheels Audit package version %s", __version__)
    config.output_path = Path(os.path.expanduser(config.output_path))
    if config.archive_dir:
        config.archive_dir = Path(os.path.expanduser(config.archive_dir))
        if not archive_mounted(config.archive_dir, config.output_path):
            logging.warning(
                "archive dir %s is not mounted; files on the archive will "
                "be reported missing", config.archive_dir)
    config.packages = [canonicalize_name(pkg) for pkg in config.packages]
    db = Database(config.dsn)
    if not config.packages:
        config.packages = db.get_all_packages()

    logging.info(f"Checking {len(config.packages):,} packages")

    rewrite = []
    for package in config.packages:
        stale = check_package_index(config, package, db)
        stale = check_project_pages(config, package) or stale
        if stale:
            rewrite.append(package)

    if rewrite:
        if config.rewrite_pages:
            request_rewrites(config, rewrite)
        else:
            logging.warning(
                "%d packages' pages need rewriting; use --rewrite-pages to "
                "request this", len(rewrite))

def check_package_index(config, package, db):
    """
    Audit the given package's simple and project directories according to the
    configuration provided. Returns :data:`True` if the package's pages need
    rewriting: its simple index is missing, or links to a file in a
    different place to the database (e.g. an index that wasn't rewritten
    after its files moved to or from the archive).

    If a file the index links to is missing, but the database agrees with
    the index on where it belongs, the index is right and the file is in the
    wrong place; with ``--copy-missing``, it's copied from the other side
    (the master or the archive) if it's there.
    """
    logging.info('checking %s', package)

    simple_pkg_dir = config.output_path / 'simple' / package
    if config.archive_dir:
        archive_simple_pkg_dir = config.archive_dir / 'simple' / package
    index_file = simple_pkg_dir / 'index.html'

    try:
        all_files = set(simple_pkg_dir.iterdir())
    except OSError:
        report_missing(config, 'package dir', simple_pkg_dir)
        return True

    try:
        if config.archive_dir:
            all_files.update(archive_simple_pkg_dir.iterdir())
    except FileNotFoundError:
        # None of the package's files have been archived; any the index
        # links to on the archive are reported missing below
        pass
    except OSError as exc:
        logging.warning("could not access archive dir %s: %s",
                        archive_simple_pkg_dir, exc)

    try:
        all_files.remove(index_file)
    except KeyError:
        report_missing(config, 'package index', index_file)
        return True
    html = index_file.read_text(encoding='utf-8')

    # check for broken symlinks
    for f in all_files:
        if f.is_symlink() and not f.exists():
            report_broken(config, 'symlink', f)

    master_simple = config.output_path / 'simple'
    archive_simple = config.archive_dir / 'simple' if config.archive_dir else None
    locations = None

    # check all files in the index html are present
    stale = False
    missing_links = False
    for href in parse_links(html):
        file_url, filehash = href.rsplit('#', 1)
        filename = file_url.split('/')[-1]
        if file_url.startswith('http'):
            if config.archive_dir:
                file_path = archive_simple_pkg_dir / filename
            else:
                logging.warning("cannot check external file %s without "
                    "--archive-dir", file_url)
                continue
        else:
            file_path = simple_pkg_dir / filename
        try:
            all_files.remove(file_path)
        except KeyError:
            if locations is None:
                locations = get_file_locations(db, package)
            if file_url.startswith('http'):
                linked, src_simple, dst_simple = (
                    const.ARCHIVE_LOCATION, master_simple, archive_simple)
            else:
                linked, src_simple, dst_simple = (
                    const.MASTER_LOCATION, archive_simple, master_simple)
            if locations.get(filename) != linked:
                # The database puts the file somewhere else (or nowhere): the
                # index is out of date
                report_missing(config, 'wheel', file_path)
                stale = True
                missing_links = True
            elif src_simple is not None and (
                    src_simple / package / filename).exists():
                if config.copy_missing and archive_mounted(
                        config.archive_dir, config.output_path):
                    logging.warning('copying %s from %s', file_path,
                                    src_simple / package)
                    copy_file(src_simple, dst_simple, package, filename)
                else:
                    report_missing(config, 'wheel', file_path)
                    logging.warning(
                        '%s is in %s; use --copy-missing to copy it',
                        filename, src_simple / package)
                    missing_links = True
            else:
                report_missing(config, 'wheel', file_path)
                missing_links = True
        else:
            package_tag = get_package_tag(filename)
            if package_tag != package:
                report_broken(config, 'package tag', file_path)
            if config.hashes:
                check_wheel_hash(config, file_path, filehash)

            metadata_file = check_wheel_metadata_file(config, file_path)
            try:
                all_files.remove(metadata_file)
            except KeyError:
                pass

    # all_files now contains only files that are not in the index
    # so we can report them as extraneous, or delete them. But if the index
    # links to missing files it may be out of date (e.g. not rewritten
    # after files moved to or from the archive), and the "extraneous" files
    # may be the only copies of those it should link to, so don't delete them
    if missing_links and config.delete_extras:
        logging.warning(
            'not deleting extraneous files for %s as its index links to '
            'missing files', package)
        for filename in all_files:
            report_extra(config, 'file', filename)
    else:
        handle_extraneous_files(config, all_files, simple_pkg_dir)

    aliases = db.get_package_aliases(package)
    check_project_symlinks(config, package, aliases)
    return stale


def get_file_locations(db, package):
    """
    Returns a dict mapping each of *package*'s files to its location
    according to the database.
    """
    return {
        filename: file_data['location']
        for release in db.get_project_data(package)['releases'].values()
        for filename, file_data in release['files'].items()
    }


def check_project_pages(config, package):
    """
    Check the given package's project page and project JSON exist. Returns
    :data:`True` if either is missing.
    """
    project_dir = config.output_path / 'project' / package
    missing = False
    for path in (project_dir / 'index.html',
                 project_dir / 'json' / 'index.json'):
        if not path.exists():
            report_missing(config, 'project page', path)
            missing = True
    return missing


#: The number of rewrite requests in a row with no reply from the master
#: after which :func:`request_rewrites` assumes it's down and gives up
MAX_TIMEOUTS = 3


def request_rewrites(config, packages):
    """
    Ask the master (via :class:`~piwheels.master.mr_chase.MrChase`, as
    :program:`piw-rebuild` does) to rewrite the simple index and project
    pages of each of *packages*.

    The master can be slow to reply while it's busy writing other pages (a
    request waits for :class:`~piwheels.master.the_secretary.TheSecretary`,
    which waits for each page it passes on to be written), so a request
    with no reply within ``--timeout`` is skipped and the rest are still
    requested. After :data:`MAX_TIMEOUTS` in a row the master is assumed to
    be down and the rest aren't attempted. Either way, the packages whose
    rewrites may not have been requested are listed at the end.
    """
    logging.info('requesting rewrites of pages for %d packages', len(packages))
    ctx = transport.Context()
    queue = None
    unrequested = []
    timeouts = 0
    try:
        for index, package in enumerate(packages):
            if timeouts >= MAX_TIMEOUTS:
                unrequested.extend(packages[index:])
                break
            if queue is None:
                queue = ctx.socket(
                    transport.REQ, protocol=reversed(protocols.mr_chase))
                queue.hwm = 10
                queue.connect(config.import_queue)
            queue.send_msg('REBUILD', ['BOTH', package])
            if not queue.poll(config.timeout):
                logging.error(
                    'no reply from the master at %s within %s seconds to the '
                    'rewrite request for %s', config.import_queue,
                    config.timeout, package)
                unrequested.append(package)
                timeouts += 1
                # A REQ socket can't send another request until it has had
                # a reply, so start again with a new one; don't wait to
                # deliver a request the master never received
                queue.close(linger=0)
                queue = None
                continue
            timeouts = 0
            msg, data = queue.recv_msg()
            if msg == 'DONE':
                logging.info('requested rewrite of pages for %s', package)
            else:
                logging.error('failed to request rewrite of pages for %s: %s',
                              package, data)
    finally:
        if queue is not None:
            queue.close(linger=0)
        ctx.close()
    if unrequested:
        for package in unrequested:
            logging.warning('rewrite of pages for %s may not have been '
                            'requested', package)
        raise RuntimeError(
            'rewrites of %d of %d packages may not have been requested (no '
            'reply from the master at %s; is it running?); request them with '
            '"piw-rebuild index PACKAGE"' % (
                len(unrequested), len(packages), config.import_queue))


def check_project_symlinks(config, package, aliases):
    """
    Check that all project symlinks exist and are valid. If configured so,
    ensure they point to the correct target.
    """
    project_dir = config.output_path / 'project'
    canon_project_dir = project_dir / package
    for alias in aliases:
        alias_path = project_dir / alias
        target = alias_path.resolve()
        if target != canon_project_dir:
            if config.ensure_project_symlinks:
                logging.info(
                    'creating symlink %s to %s', alias, canon_project_dir)
                alias_path.unlink()
                alias_path.symlink_to(canon_project_dir)
            else:
                report_broken(config, 'project symlink', alias_path)

def check_wheel_hash(config, file_path, filehash):
    """
    Verify the hash of a wheel file against the expected hash
    """
    logging.info('checking %s', file_path)
    algorithm, filehash = filehash.rsplit('=', 1)
    try:
        state = {
            'md5': hashlib.md5,
            'sha256': hashlib.sha256,
        }[algorithm]()
    except KeyError:
        report_broken(config, 'wheel hash algo', file_path)
    else:
        with file_path.open('rb') as f:
            while True:
                buf = f.read(4096)
                if not buf:
                    break
                state.update(buf)
        if state.hexdigest().lower() != filehash.lower():
            report_broken(config, 'wheel', file_path)

def handle_extraneous_files(config, extra_files, simple_pkg_dir):
    """
    Handle files that are not in the index but exist in the package directory
    """
    for filename in extra_files:
        if config.delete_extras:
            logging.warning(f"Deleting extraneous file {filename}")
            filename.unlink()
        else:
            report_extra(config, 'file', simple_pkg_dir / filename)

def get_package_tag(filename):
    package_tag = filename.split("-")[0]
    return canonicalize_name(package_tag)


def check_wheel_metadata_file(config, file_path):
    whl_metadata_file = file_path.with_suffix('.whl.metadata')
    if not whl_metadata_file.exists():
        if config.create_missing_metadata:
            create_wheel_metadata_file(file_path)
        else:
            report_missing(config, 'wheel metadata file', file_path)
    return whl_metadata_file


class LinkExtractor(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = set()

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            for attr, value in attrs:
                if attr == "href":
                    self.links.add(value)


def parse_links(html):
    parser = LinkExtractor()
    parser.feed(html)
    return parser.links