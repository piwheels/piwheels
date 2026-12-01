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
Contains the functions that implement the :program:`piw-retag` script.

.. autofunction:: main

.. autofunction:: classify

.. autofunction:: find_problems

.. autofunction:: do_retag

.. autofunction:: do_remove
"""

import os
import sys
import shutil
import logging
import tempfile
from pathlib import Path
from itertools import groupby
from collections import namedtuple, Counter

from .. import __version__, terminal, const
from ..states import BuildState, FileState
from ..slave.builder import (
    Wheel, BadWheel, retag_wheel, tag_problem, is_retaggable_platform)
from ..master.db import Database
from ..importer import do_import
from ..rebuild import do_rebuild


RETAG = 'retag'
REMOVE = 'remove'

Problem = namedtuple('Problem', (
    'action', 'reason', 'build_id', 'package', 'version', 'build_abi_tag',
    'duration', 'filename', 'location'))


def main(args=None):
    """
    This is the main function for the :program:`piw-retag` script. It finds
    files that pip would ignore or misread because of their filename tags, and
    either retags them (manylinux armv7l wheels) or marks them deleted.
    """
    sys.excepthook = terminal.error_handler
    terminal.error_handler[RuntimeError] = (
        terminal.error_handler.exc_message, 1)
    logging.getLogger().name = 'retag'
    parser = terminal.configure_parser("""\
The piw-retag script finds wheels that pip would ignore or misread because of
their filename tags. Wheels tagged manylinux armv7l (which were never put
through auditwheel) can be retagged as linux_armv7l and re-imported, which
also generates their armv6l equivalents. Wheels with a package or version tag
that doesn't match their build, or a platform tag pip on a Raspberry Pi won't
accept, can be marked deleted. With neither --retag nor --remove-invalid, the
script just reports what it would do, one tab-separated line per file. This
script must be run on the same node as the piw-master script. It never
removes files from disk; run piw-audit-packages --delete-extras afterwards to
do that.
""")
    parser.add_argument(
        '--retag', action='store_true',
        help="Retag manylinux armv7l wheels as linux_armv7l and re-import "
        "them, marking the originals deleted")
    parser.add_argument(
        '--remove-invalid', action='store_true',
        help="Mark wheels that can't be retagged deleted")
    parser.add_argument(
        '-p', '--package', default=None,
        help="Only consider files belonging to the specified package")
    parser.add_argument(
        '-n', '--limit', type=int, default=None, metavar='N',
        help="Process at most N builds (for --retag) or files (for "
        "--remove-invalid)")
    parser.add_argument(
        '-y', '--yes', action='store_true',
        help="Run non-interactively; never prompt during operation")
    parser.add_argument(
        '-d', '--dsn', default=const.DSN,
        help="The database to connect to (default: %(default)s)")
    parser.add_argument(
        '-o', '--output-path', metavar='PATH', default=const.OUTPUT_PATH,
        help="The path under which the website was written (default: "
        "%(default)s)")
    parser.add_argument(
        '--archive-dir', metavar='PATH', default=None,
        help="The archive server's mount point (the directory containing "
        "its \"simple\" directory); if omitted, archived files are skipped "
        "when retagging")
    parser.add_argument(
        '--import-queue', metavar='ADDR', default=const.IMPORT_QUEUE,
        help="The address of the queue used by piw-retag (default: "
        "%(default)s); this should always be an ipc address")
    config = parser.parse_args(args)
    terminal.configure_logging(config.log_level, config.log_file)

    logging.info("PiWheels Retagger version %s", __version__)
    config.output_path = Path(os.path.expanduser(config.output_path))
    if config.archive_dir is not None:
        config.archive_dir = Path(os.path.expanduser(config.archive_dir))

    db = Database(config.dsn)
    try:
        problems = find_problems(db, config.package)
        report(problems)
        if not (config.retag or config.remove_invalid):
            return 0
        if not config.yes:
            if not terminal.yes_no_prompt('Proceed?'):
                logging.warning('User aborted retag')
                return 2
        logging.info('Connecting to master at %s', config.import_queue)
        if config.retag:
            do_retag(config, db, [p for p in problems if p.action == RETAG])
        if config.remove_invalid:
            do_remove(config, db, [p for p in problems if p.action == REMOVE])
    finally:
        db.close()
    return 0


def classify(row):
    """
    Given a *row* from :meth:`~.db.Database.get_mistagged_files`, return a
    tuple of (action, reason) where action is :data:`RETAG` or
    :data:`REMOVE`, or :data:`None` if the file is fine (the database query
    is only a pre-filter for version mismatches).
    """
    if is_retaggable_platform(row.platform_tag):
        # Check the file would be fine once retagged
        problem = tag_problem(
            row.filename, row.package_tag, row.package_version_tag,
            row.py_version_tag, row.abi_tag, 'linux_armv7l', row.package,
            row.version)
        if problem is None:
            return RETAG, 'Wheel %s has platform tag %r' % (
                row.filename, row.platform_tag)
        return REMOVE, problem
    problem = tag_problem(
        row.filename, row.package_tag, row.package_version_tag,
        row.py_version_tag, row.abi_tag, row.platform_tag, row.package,
        row.version)
    if problem is None:
        return None
    return REMOVE, problem


def find_problems(db, package=None):
    """
    Return a list of :class:`Problem` tuples for all live files in *db* (or
    just those of *package*) that pip would ignore or misread.
    """
    result = []
    for row in db.get_mistagged_files(package):
        classification = classify(row)
        if classification is not None:
            action, reason = classification
            result.append(Problem(
                action, reason, row.build_id, row.package, row.version,
                row.build_abi_tag, row.duration, row.filename, row.location))
    return result


def report(problems):
    """
    Print a tab-separated line for each of *problems* to stdout, then log a
    summary.
    """
    for p in problems:
        print('\t'.join((p.action, p.package, p.version, p.filename,
                         p.reason)))
    counts = Counter(p.action for p in problems)
    logging.warning(
        '%s files to retag in %s builds', format(counts[RETAG], ','),
        format(len({p.build_id for p in problems if p.action == RETAG}), ','))
    logging.warning('%s files to remove', format(counts[REMOVE], ','))


def source_path(config, problem):
    """
    Return the path of *problem*'s file on disk, or :data:`None` if it
    can't be reached.
    """
    if problem.location == '/simple':
        simple = config.output_path / 'simple'
    elif config.archive_dir is not None:
        simple = config.archive_dir / 'simple'
    else:
        return None
    path = simple / problem.package / problem.filename
    return path if path.is_file() else None


def armv6_name(filename):
    return filename[:-len('linux_armv7l.whl')] + 'linux_armv6l.whl'


def rebuild_pages(config, package):
    """
    Ask the master to rewrite the simple index and project page of
    *package*.
    """
    rebuild_config = type('Config', (), {
        'part': 'BOTH', 'package': package,
        'import_queue': config.import_queue})
    do_rebuild(rebuild_config)


def retag_build(config, db, problems, tmpdir):
    """
    Retag the files in *problems* (all belonging to a single build) and
    import them as a new build, then mark the originals deleted. If a live
    file already has a retagged name, the original is a duplicate (e.g. an
    abi3 wheel built by two build slaves with different manylinux tags) and
    is just marked deleted. Returns a tuple of the number of files retagged
    and the number of duplicates marked deleted.
    """
    first = problems[0]
    wheels = []
    originals = []
    duplicates = 0
    for problem in problems:
        src = source_path(config, problem)
        if src is None:
            logging.warning('Skipping %s; file not found (archived files '
                            'need --archive-dir)', problem.filename)
            continue
        path = Path(tmpdir) / problem.filename
        shutil.copyfile(str(src), str(path))
        try:
            new_path = retag_wheel(path)
        except BadWheel as exc:
            logging.error('Skipping %s; %s', problem.filename, exc)
            continue
        if db.test_file_live(new_path.name):
            logging.warning('Marking %s deleted; %s already exists',
                            problem.filename, new_path.name)
            db.mark_file_deleted(problem.filename)
            duplicates += 1
            continue
        if (db.test_file_exists(new_path.name) or
                db.test_file_exists(armv6_name(new_path.name))):
            logging.warning('Skipping %s; %s already exists',
                            problem.filename, new_path.name)
            continue
        deps = db.get_file_dependencies(problem.filename)
        try:
            wheel = Wheel(new_path, apt_dependencies=deps.get('apt', []))
        except BadWheel as exc:
            logging.error('Skipping %s; %s', problem.filename, exc)
            continue
        wheel._dependencies[''] = deps.get('', [])
        wheels.append(wheel)
        originals.append(problem.filename)
    if not wheels:
        return 0, duplicates
    state = BuildState(
        slave_id=0,  # ignored
        package=first.package,
        version=first.version,
        abi_tag=first.build_abi_tag,
        status=True,
        duration=first.duration,
        output='Retagged by piw-retag from build %d:\n%s' % (
            first.build_id, '\n'.join(
                '%s -> %s' % (old, wheel.filename)
                for old, wheel in zip(originals, wheels))),
        files={wheel.filename: FileState(*wheel.as_message())
               for wheel in wheels},
    )
    do_import(config, wheels, state)
    for filename in originals:
        db.mark_file_deleted(filename)
    logging.info('Retagged %s files for %s %s', format(len(wheels), ','),
                 first.package, first.version)
    return len(wheels), duplicates


def do_retag(config, db, problems):
    """
    Retag all *problems* (which must all have the :data:`RETAG` action),
    importing each build's retagged files as a new build. Failures are
    logged, and processing moves on to the next build.
    """
    retagged = duplicates = failed = builds = 0
    for package, pkg_problems in groupby(problems, key=lambda p: p.package):
        changed = False
        for build_id, build_problems in groupby(
                pkg_problems, key=lambda p: p.build_id):
            if config.limit is not None and builds >= config.limit:
                break
            builds += 1
            build_problems = list(build_problems)
            with tempfile.TemporaryDirectory() as tmpdir:
                try:
                    count, dups = retag_build(
                        config, db, build_problems, tmpdir)
                except RuntimeError as exc:
                    logging.error('Failed to import retagged build %d of '
                                  '%s: %s', build_id, package, exc)
                    failed += len(build_problems)
                    continue
            retagged += count
            duplicates += dups
            failed += len(build_problems) - count - dups
            changed = changed or count > 0 or dups > 0
        if changed:
            # The import rewrote the pages before the originals were marked
            # deleted; rewrite them again so they're no longer listed
            rebuild_pages(config, package)
        if config.limit is not None and builds >= config.limit:
            break
    logging.warning(
        'Retagged %s files; %s duplicates marked deleted; %s skipped or '
        'failed', format(retagged, ','), format(duplicates, ','),
        format(failed, ','))


def do_remove(config, db, problems):
    """
    Mark all files in *problems* (which must all have the :data:`REMOVE`
    action) deleted, and rewrite the affected packages' pages.
    """
    if config.limit is not None:
        problems = problems[:config.limit]
    for package, pkg_problems in groupby(problems, key=lambda p: p.package):
        for problem in pkg_problems:
            logging.info('Marking %s deleted', problem.filename)
            db.mark_file_deleted(problem.filename)
        rebuild_pages(config, package)
    logging.warning('Marked %s files deleted', format(len(problems), ','))
