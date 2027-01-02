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
Defines the :class:`TheScribe` task; see class for more details.

.. autoclass:: TheScribe
    :members:
"""

import os
import gzip
import shutil
import tempfile
from pathlib import Path
from datetime import datetime, timezone
from itertools import zip_longest
from operator import itemgetter
from collections import namedtuple
from types import SimpleNamespace
from importlib.resources import files, as_file

from chameleon import PageTemplateLoader
import simplejson as json
import requests

from .. import const, protocols, tasks, transport
from ..archive import archive_mounted
from ..format import format_size
from ..states import mkdir_override_symlink, MasterStats
from .charts import time_chart, nice_ceiling, SERIES_COLORS
from ..build_logs import get_log_file_path, get_log_url
from .the_oracle import DbClient
from .version import parse_version

UTC = timezone.utc


ProjectRelease = namedtuple('ProjectRelease', (
    'version', 'yanked', 'released', 'skip', 'abis', 'files',
    'builds_succeeded', 'builds_failed'))


class PackageDeleted(ValueError):
    "Error raised when a package is deleted and doesn't need updating"


class TheScribe(tasks.PauseableTask):
    """
    This task is responsible for writing web-page ``index.html`` files. It
    reads the names of packages off the internal "indexes" queue and rebuilds
    the ``index.html`` for that package and, optionally, the overall
    ``index.html`` if the package is one that wasn't previously present.

    .. note::

        It is important to note that package names are never pushed into the
        internal "indexes" queue until all file-transfers associated with the
        build are complete. Furthermore, while the entire index for a package
        is re-built, hashes are *never* re-calculated from the disk files (they
        are always read from the database).
    """
    name = 'master.the_scribe'

    def __init__(self, config):
        super().__init__(config)
        self.output_path = Path(config.output_path)
        if config.archive_dir is None:
            self.archive_dir = None
        else:
            self.archive_dir = Path(config.archive_dir)
        scribe_queue = self.socket(
            transport.REP, protocol=protocols.the_scribe)
        scribe_queue.hwm = 100
        scribe_queue.bind(const.SCRIBE_QUEUE)
        self.register(scribe_queue, self.handle_index)
        self.db = DbClient(config, self.logger)
        self.package_cache = None
        # (abi_tag, debian, minor, skip) for each ABI, in Python version
        # order; refreshed with the homepage
        self.abi_info = []
        self.statistics = {}
        self.templates = PageTemplateLoader(
            search_path=[files(__package__).joinpath('templates')],
            default_extension='.pt')

    def close(self):
        self.db.close()
        super().close()

    def once(self):
        self.setup_output_path()
        self.logger.info('building package cache')
        self.package_cache = self.db.get_all_packages()
        self.abi_info = self.db.get_build_abi_info()
        # Perform a one-time write of the root index if it doesn't exist; this
        # is primarily for limited setups which don't expect to see "new"
        # packages show up (the usual trigger for re-writing the root index)
        if not (self.output_path / 'simple' / 'index.html').exists():
            self.write_simple_index()

    def setup_output_path(self):
        """
        Called on task startup to copy all static resources into the output
        path (and to make sure the output path exists as a directory).
        """
        self.logger.info('setting up output path')
        required_paths = (
            self.output_path,
            self.output_path / 'simple',
            self.output_path / 'project',
            self.output_path / 'status',
        )
        for path in required_paths:
            try:
                path.mkdir()
            except FileExistsError:
                pass

        # Copy static files
        static_dir = files(__package__).joinpath('static')
        for entry in static_dir.iterdir():
            if entry.is_file():
                with as_file(entry) as source_path:
                    with open(source_path, 'rb') as source:
                        with AtomicReplaceFile(self.output_path / entry.name) as f:
                            shutil.copyfileobj(source, f)

        # Render template HTML files
        startup_templates = {
            'faq.pt': ('FAQ', 'frequently asked questions about the piwheels project'),
            'packages.pt': ('Package search', 'search for packages in the piwheels repository'),
            'stats.pt': ('Stats', 'piwheels usage statistics'),
            'json.pt': ('JSON API', 'information about the piwheels JSON API'),
            '404.pt': ('404 - file not found', 'file not found'),
        }

        templates_dir = files(__package__).joinpath('templates')
        for entry in templates_dir.iterdir():
            if entry.name in startup_templates and entry.is_file():
                title, description = startup_templates[entry.name]
                source = self.templates[entry.name](
                    layout=self.templates['layout']['layout'],
                    page=entry.name.replace('.pt', ''),
                    title=title,
                    description=description,
                )
                with AtomicReplaceFile(
                    (self.output_path / entry.name).with_suffix('.html'),
                    encoding='utf-8'
                ) as f:
                    f.write(source)

    def handle_index(self, queue):
        """
        Handle incoming requests to (re)build index files. These will be in the
        form of:

        * "HOME", a request to write the homepage with some associated
          statistics

        * "STATUS", a request to write the status page from the statistics
          history

        * "BOTH", a request to write the index and project page for the
          specified package

        * "BOTHNOW", the same as "BOTH", but passed straight through by
          :class:`TheSecretary` rather than buffered, for callers which must
          wait until the pages have been written

        * "PROJECT", a request to write just the project page for the specified
          package

        * "LOG", a request to write a build log

        * "DELVER", a request to delete a version's files and remove it from
          the package's pages

        * "DELPKG", a request to delete a package's files and pages

        * "DELFILES", a request to delete the specified files of a package
          (whose builds have been removed) and re-write its pages

        .. note::

            In all handlers below, care is taken to ensure clients never see a
            partially written file and that temporary files are cleaned up in
            the event of any exceptions.
        """
        try:
            msg, data = queue.recv_msg()
        except IOError as e:
            self.logger.error(str(e))
        else:
            if msg in ('BOTH', 'BOTHNOW', 'PROJECT'):
                package = data
                if msg in ('BOTH', 'BOTHNOW'):
                    self.write_pages(package, both=True)
                else:
                    self.write_pages(package)
            elif msg == 'HOME':
                self.write_homepage(MasterStats.from_message(data))
                self.write_sitemap()
            elif msg == 'STATUS':
                self.write_status_page(
                    [MasterStats.from_message(stats) for stats in data])
            elif msg == 'SEARCH':
                search_index = data
                self.write_search_index(search_index)
            elif msg == 'LOG':
                build_id, log = data
                self.write_log(build_id, log)
            elif msg == 'DELVER':
                package, version = data
                self.delete_version(package, version)
                self.write_pages(package, both=True, exclude={version})
            elif msg == 'DELPKG':
                package = data
                self.package_cache.discard(package)
                self.write_simple_index()
                self.delete_package(package)
            elif msg == 'DELFILES':
                package, filenames = data
                self.delete_files(package, filenames)
                self.write_pages(package, both=True)
            queue.send_msg('DONE')

    def write_homepage(self, statistics):
        """
        Re-writes the site homepage using the provided statistics in the
        homepage template (which is effectively a simple Python format string).

        :param dict statistics:
            A dict containing statistics obtained by :class:`BigBrother`.
        """
        self.logger.info('writing homepage')
        dt = datetime.now(tz=UTC)
        # The homepage is written every minute, so this keeps the ABI details
        # up to date for project pages too
        self.abi_info = self.db.get_build_abi_info()
        with AtomicReplaceFile(self.output_path / 'index.html',
                               encoding='utf-8') as index:
            index.file.write(self.templates['index'](
                layout=self.templates['layout']['layout'],
                timestamp=dt.strftime('%Y-%m-%d %H:%M %Z'),
                page='home',
                title='Home',
                description='Python package repository providing wheels for Raspberry Pi',
                stats=statistics,
                abis=[
                    (debian, python_label(abi, minor), skip)
                    for abi, debian, minor, skip in self.abi_info
                    if debian
                ],
                posts=self.get_latest_blog_posts(10),
            ))

    def write_status_page(self, history):
        """
        Writes the status page (status/index.html), with graphs of the
        statistics *history* (a list of :class:`MasterStats`, oldest first)
        that :class:`BigBrother` sends every hour.
        """
        self.logger.info('writing status page')
        latest = history[-1]
        first = history[0]
        times = [stats.timestamp for stats in history]
        # Python version order, so each ABI keeps its colour; ABIs that only
        # appear in the stats (not expected) go last
        abi_order = [abi for abi, debian, minor, skip in self.abi_info]
        skipped = {abi for abi, debian, minor, skip in self.abi_info if skip}
        seen = set()
        active = set()
        for stats in history:
            for counts in (stats.builds_pending, stats.builds_last_hour):
                seen.update(counts)
                active.update(abi for abi, count in counts.items() if count)
        # Leave out skipped (e.g. end-of-life) ABIs with nothing to show
        seen -= skipped - active
        abis = [abi for abi in abi_order if abi in seen]
        abis += sorted(seen - set(abis))
        slots = {
            abi: index % len(SERIES_COLORS) for index, abi in enumerate(abis)}
        platforms = {
            abi: '{}, {}'.format(debian, python_label(abi, minor))
            if debian else python_label(abi, minor)
            for abi, debian, minor, skip in self.abi_info
        }

        def per_abi(attr):
            return [
                (abi, [getattr(stats, attr).get(abi, 0) for stats in history],
                 slots[abi])
                for abi in abis
            ]

        def single(label, attr):
            return [(label, [getattr(stats, attr) for stats in history], 0)]

        def abi_state(queue, builds):
            if builds:
                return 'ok'
            elif queue:
                return 'stalled'
            else:
                return 'idle'

        def chart(title, series, **kwargs):
            return SimpleNamespace(
                title=title,
                legend=[(label, SERIES_COLORS[slot])
                        for label, values, slot in series],
                svg=time_chart(times, series, **kwargs))

        load_peak = max(stats.load_average for stats in history)
        temp_peak = max(stats.cpu_temp for stats in history)
        charts = [
            chart('Build queue', per_abi('builds_pending'), stacked=True),
            chart('Builds per hour', per_abi('builds_last_hour')),
            chart('Downloads per hour',
                  single('downloads', 'downloads_last_hour')),
            chart('New releases per hour', single('releases', 'new_last_hour')),
            chart('Master load average', single('load', 'load_average'),
                  maximum=max(4, nice_ceiling(load_peak)[0])),
            chart('Master CPU temperature (\N{DEGREE SIGN}C)',
                  single('temp', 'cpu_temp'), minimum=40,
                  maximum=max(80, nice_ceiling(temp_peak - 40)[0] + 40),
                  unit='\N{DEGREE SIGN}C'),
        ]

        def resource(name, size, free):
            used = size - free
            return SimpleNamespace(
                name=name, percent=round(used * 100 / size),
                detail='{} free / {}'.format(short_size(free), short_size(size)))

        resources = [
            resource('Disk', latest.disk_size, latest.disk_free)
            if latest.disk_size else None,
            resource('Archive', latest.archive_size, latest.archive_free)
            if latest.archive_size else None,
            resource('Memory', latest.mem_size, latest.mem_free)
            if latest.mem_size else None,
            resource('Swap', latest.swap_size, latest.swap_free)
            if latest.swap_size else None,
        ]
        queue = sum(latest.builds_pending.values())
        summary = SimpleNamespace(
            queue=queue,
            queue_change=queue - sum(first.builds_pending.values()),
            builds=sum(latest.builds_last_hour.values()),
            packages_built=latest.packages_built,
            files=latest.files_count,
            builds_size=short_size(latest.builds_size),
            downloads=latest.downloads_last_hour,
            downloads_month=latest.downloads_last_month,
            releases=latest.new_last_hour,
        )
        abi_rows = [
            SimpleNamespace(
                abi=abi,
                platform=platforms.get(abi, ''),
                color=SERIES_COLORS[slots[abi]],
                queue=latest.builds_pending.get(abi, 0),
                queue_change=(
                    latest.builds_pending.get(abi, 0) -
                    first.builds_pending.get(abi, 0)),
                builds=latest.builds_last_hour.get(abi, 0),
                state=abi_state(
                    latest.builds_pending.get(abi, 0),
                    latest.builds_last_hour.get(abi, 0)),
            )
            for abi in abis
        ]
        with AtomicReplaceFile(self.output_path / 'status' / 'index.html',
                               encoding='utf-8') as index:
            index.file.write(self.templates['status'](
                layout=self.templates['layout']['layout'],
                page='status',
                title='Status',
                description='piwheels build and server status',
                generated=latest.timestamp.strftime('%Y-%m-%d %H:%M %Z'),
                period='{:%H:%M} to {:%H:%M %Z}'.format(
                    first.timestamp, latest.timestamp),
                summary=summary,
                abis=abi_rows,
                charts=charts,
                resources=[res for res in resources if res is not None],
            ))
        self.write_status_json(latest.timestamp, summary, abi_rows)

    def write_status_json(self, generated, summary, abi_rows):
        """
        Writes status/status.json, a machine-readable equivalent of the
        summary tiles and per-ABI table on the status page (e.g. for
        external tooling like slave autoscaling, which can poll this
        instead of scraping HTML). Lives alongside index.html so it's
        covered by the same HTTP basic auth.
        """
        self.logger.info('writing status json')
        with AtomicReplaceFile(self.output_path / 'status' / 'status.json',
                               encoding='utf-8') as f:
            json.dump({
                'generated': generated.isoformat(),
                'queue': summary.queue,
                'queue_change': summary.queue_change,
                'builds_last_hour': summary.builds,
                'abis': {
                    row.abi: {
                        'queue': row.queue,
                        'queue_change': row.queue_change,
                        'builds_last_hour': row.builds,
                        'state': row.state,
                    }
                    for row in abi_rows
                },
            }, f.file, check_circular=False, separators=(',', ':'))

    def write_search_index(self, search_index):
        """
        Re-writes the JSON search index using the provided statistics.

        :param dict search_index:
            A dict mapping package names to their download count obtained by
            :class:`BigBrother`.
        """
        self.logger.info('writing search index')
        with AtomicReplaceFile(self.output_path / 'packages.json',
                               encoding='utf-8') as index:
            # Re-organize into a list of package, count tuples as this is
            # what the JS actually wants
            search_index = [
                (package, count_recent, count_all)
                for package, (count_recent, count_all) in search_index.items()
            ]
            json.dump(search_index, index.file,
                      check_circular=False, separators=(',', ':'))

    def write_sitemap(self):
        """
        (Re)writes the XML sitemap pages and index.
        """
        self.logger.info('writing sitemap')

        pages = ['index.html', 'packages.html', 'faq.html', 'json.html', 'stats.html']
        with AtomicReplaceFile(self.output_path / 'sitemap0.xml',
                               encoding='utf-8') as page:
            page.file.write(self.templates['sitemap_static'](pages=pages))
        links_per_page = 50000  # google sitemap limit
        n = 0
        pages = grouper(self.package_cache, links_per_page)
        for n, packages in enumerate(pages, start=1):
            with AtomicReplaceFile(self.output_path / 'sitemap{}.xml'.format(n),
                                   encoding='utf-8') as page:
                page.file.write(self.templates['sitemap_page'](
                    packages=packages)
                )
        dt = datetime.now(UTC)
        with AtomicReplaceFile(self.output_path / 'sitemap.xml',
                             encoding='utf-8') as sitemap:
          sitemap.file.write(self.templates['sitemap_index'](
              pages=range(n),
              timestamp=dt.strftime('%Y-%m-%d'))
          )

    def write_simple_index(self):
        """
        (Re)writes the index of all packages. This is implicitly called when a
        request to write a package index is received for a package not present
        in the task's cache.
        """
        self.logger.info('writing package index')
        with AtomicReplaceFile(self.output_path / 'simple' / 'index.html',
                               encoding='utf-8') as index:
            index.file.write(self.templates['simple_index'](
                packages=self.package_cache,
                now=datetime.now(UTC),
            ))

    def write_pages(self, package, *, both=False, exclude=None):
        """
        (Re)writes the project page and project JSON file (and simple index if
        *both* is True) for the specified *package*.

        :param str package:
            The name of the package to write the pages for

        :param bool both:
            Write both the project page and the simple page if True, otherwise
            only write the project page. Note project page also includes
            project JSON.

        :type exclude: set or None
        :param exclude:
            The set of (deleted) versions to exclude from pages. Defaults to
            ``None``.
        """
        if exclude is None:
            exclude = set()

        data = self.db.get_project_data(package)
        # Rewrite versions as version objects, exclude deleted versions, and
        # sort the releases dict by the parsed version
        data['releases'] = {
            parse_version(version): vers_data
            for version, vers_data in data['releases'].items()
            if version not in exclude
        }
        data['releases'] = {
            version: vers_data
            for version, vers_data in sorted(
                data['releases'].items(), key=itemgetter(0), reverse=True)
        }
        # Flag a project, or individual releases, quarantined by PyPI (see
        # CloudGazer) so the pages can say so. A release's skip falls back to
        # its package's, but a version with its own skip (e.g. "binary only")
        # still counts as quarantined if the whole project is
        data['quarantined'] = (
            self.db.get_package_skip(package) == const.QUARANTINE_REASON)
        for vers_data in data['releases'].values():
            vers_data['quarantined'] = data['quarantined'] or (
                vers_data['skip'] == const.QUARANTINE_REASON)

        if both:
            self.write_package_index(package, data)
        self.write_project_page(package, data)
        self.write_project_json(package, data)

    def write_package_index(self, package, data):
        """
        (Re)writes the index of the specified *package*. The file meta-data
        (including the hash) is retrieved from the database, *never* from the
        file-system.

        The *data* parameter is expected to be the dictionary of
        package data returned by :meth:`.db.Database.get_project_data`. This
        is expected to have at least the following content in the example case
        of a package named "foo" with version "1.0" containing a validly built
        wheel::

            {
                'releases': {
                    '1.0': {
                        'files': {
                            'foo-1.0-py3-none-any.whl': {
                                'hash': 'abcdef1234567890...',
                                'requires_python': '>= 3.6',
                            },
                        },
                        'yanked': False,
                    },
                },
            }

        :param str package:
            The name of the package to write the index page for.

        :param dict data:
            The dictionary of data returned by
            :meth:`.db.Database.get_project_data` which is expected to have
            at least the structure documented above.
        """
        self.logger.info('writing index for %s', package)

        files = [
            {
                'filename': filename,
                'file_url': _make_file_url(package, filename, file_data['location']),
                'filehash': file_data['hash'],
                'requires_python': file_data['requires_python'],
                'yanked': vers_data['yanked'],
            }
            for vers_data in data['releases'].values()
            for filename, file_data in vers_data['files'].items()
        ]

        pkg_dir = self.output_path / 'simple' / package
        mkdir_override_symlink(pkg_dir)
        with AtomicReplaceFile(pkg_dir / 'index.html',
                               encoding='utf-8') as index:
            index.file.write(
                self.templates['simple_package'](
                    package=package,
                    files=files,
                    now=datetime.now(UTC),
                ))
        if package not in self.package_cache:
            self.package_cache.add(package)
            self.write_simple_index()

    def write_project_page(self, package, data):
        """
        (Re)writes the project page of the specified package.

        The *data* parameter is expected to be the dictionary of
        package data returned by :meth:`.db.Database.get_project_data`. This
        is expected to have at least the following content in the example case
        of a package named "foo" with version "1.0" containing a validly built
        wheel::

            {
                'name': 'foo',
                'description': 'A foomatic package',
                'releases': {
                    '1.0': {
                        'abis': {
                            'cp35m': {
                                'build_id': 1,
                                'status': 'success',
                                'skip': '',
                            }
                        }
                        'files': {
                            'foo-1.0-py3-none-any.whl': {
                                'hash': 'abcdef1234567890...',
                                'size': 123456,
                                'apt_dependencies': {'libc6'},
                            },
                        },
                        'released': datetime(2000, 1, 1, 12, 34, 56),
                        'yanked': False,
                        'skip': '',
                    },
                },
            }

        :param str package:
            The name of the package to write the project page for.

        :param dict data:
            The dictionary of data returned by
            :meth:`.db.Database.get_project_data` which is expected to have
            at least the structure documented above.
        """
        self.logger.info('writing project page for %s', package)

        # Add the file url for each file based on the location
        for vers_data in data['releases'].values():
            for filename, file_data in vers_data['files'].items():
                file_data['file_url'] = _make_file_url(package, filename, file_data['location'])

        # This horribly confusing loop simply serves to efficiently extract
        # the apt_dependencies from the latest successful build, which is
        # reported (by default) as the dependencies at the top of the project
        # page. Ideally this would be done in the template, but the logic is
        # just too horrid to do nicely there. We *could* resort to javascript
        # picking the dependencies from the first row of the table, but that
        # then denies non-JS browsers (or search engines) any dependency info
        apt_dependencies = set()
        pip_dependencies = set()
        for version, release in data['releases'].items():
            if not (version.is_prerelease or release['yanked']):
                for filename, filedata in release['files'].items():
                    apt_dependencies = filedata['apt_dependencies']
                    pip_dependencies = filedata['pip_dependencies']
                    break
                else:
                    continue
                break

        # Add some more useful context to the template; a map of ABIs to
        # Debian and Python versions (from the build_abis table), and a list
        # of all ABIs involved in the package, in Python version order.
        known_abis = {
            abi: (debian or 'Unknown', python_label(abi, minor))
            for abi, debian, minor, skip in self.abi_info
        }
        abi_order = list(known_abis) + list(
            abi
            for vers_data in data['releases'].values()
            for abi in vers_data['abis']
            if abi not in known_abis
        )
        all_abis = sorted({
            abi
            for vers_data in data['releases'].values()
            for abi in vers_data['abis']}, key=abi_order.index
        )

        project_dir = self.output_path / 'project' / package
        mkdir_override_symlink(project_dir)
        with AtomicReplaceFile(project_dir / 'index.html', encoding='utf-8') as index:
            index.file.write(
                self.templates['project'](
                    layout=self.templates['layout']['layout'],
                    title=data['name'],
                    description=data['description'],
                    timestamp=datetime.now(tz=UTC),
                    page='project',
                    package=package,
                    releases=data['releases'],
                    quarantined=data['quarantined'],
                    apt_dependencies=apt_dependencies,
                    pip_dependencies=pip_dependencies,
                    format_size=format_size,
                    known_abis=known_abis,
                    all_abis=all_abis,
                    get_log_url=get_log_url,
                )
            )

        project_aliases = self.db.get_package_aliases(package)
        if project_aliases:
            self.logger.info('creating %s symlinks for project %s',
                             len(project_aliases), package)
        for project_alias in project_aliases:
            project_symlink = self.output_path / 'project' / project_alias
            try:
                project_symlink.symlink_to(project_dir.name)
            except FileExistsError:
                pass

    def write_project_json(self, package, data):
        """
        (Re)writes the project JSON data of the specified package.

        The *data* parameter is expected to be the dictionary of
        package data returned by :meth:`.db.Database.get_project_data`. This
        is expected to have at least the following content in the example case
        of a package named "foo" with version "1.0" containing a validly built
        wheel::

            {
                'name': 'foo',
                'description': 'A foomatic package',
                'releases': {
                    '1.0': {
                        'abis': {
                            'cp35m': {
                                'build_id': 1,
                                'status': 'success',
                                'skip': '',
                            }
                        }
                        'files': {
                            'foo-1.0-py3-none-any.whl': {
                                'hash': 'abcdef1234567890...',
                                'size': 123456,
                                'apt_dependencies': {'libc6'},
                            },
                        },
                        'released': datetime(2000, 1, 1, 12, 34, 56),
                        'yanked': False,
                        'skip': '',
                    },
                },
            }

        :param str package:
            The name of the package to write the project data for.

        :param dict data:
            The dictionary of data returned by
            :meth:`.db.Database.get_project_data` which is expected to have
            at least the structure documented above.
        """
        self.logger.info('writing project json for %s', package)

        project_data = {
            'package': package,
            'summary': data['description'],
            'pypi_url': 'https://pypi.org/project/{}'.format(package),
            'piwheels_url': 'https://www.piwheels.org/project/{}'.format(package),
            'quarantined': data['quarantined'],
            'releases': {
                version.original: {
                    'released': vers_data['released'].strftime('%Y-%m-%d %H:%M:%S'),
                    'prerelease': version.is_prerelease,
                    'yanked': vers_data['yanked'],
                    'skip_reason': vers_data['skip'],
                    'quarantined': vers_data['quarantined'],
                    'files': {
                        filename: {
                            'file_url': _make_file_url(package, filename, file_data['location']),
                            'filehash': file_data['hash'],
                            'filesize': file_data['size'],
                            'builder_abi': file_data['abi_builder'],
                            'file_abi_tag': file_data['abi_file'],
                            'platform': file_data['platform'],
                            'requires_python': file_data['requires_python'],
                            'apt_dependencies': sorted(file_data['apt_dependencies']),
                            'pip_dependencies': sorted(file_data['pip_dependencies']),
                        }
                        for filename, file_data in vers_data['files'].items()
                    },
                }
                for version, vers_data in data['releases'].items()
            },
        }

        pkg_dir = self.output_path / 'project' / package / 'json'
        mkdir_override_symlink(pkg_dir)
        with AtomicReplaceFile(pkg_dir / 'index.json', encoding='utf-8') as index:
            json.dump(project_data, index)

    def write_log(self, build_id, log):
        """
        Attempts to write the *log* of build *build_id* to the log output
        directories, splitting the numeric build id into three parts to flatten
        the output hierarchy. Log data is also gzip compressed.
        """
        self.logger.info('writing log for build %d', build_id)

        log_file = get_log_file_path(build_id, self.output_path)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        # No need for AtomicReplaceFile here. The log we're writing should
        # *never* exist. In fact, it should be an error if it does hence the
        # use of the "x" mode
        with (log_file).open('xb') as f:
            with gzip.open(f, 'wt', encoding='utf-8', errors='replace') as arc:
                arc.write(log)

    def delete_package(self, package):
        """
        Attempts to remove the index and project page directories (including all
        known wheel files) of the specified *package*.

        :param str package:
            The name of the package to delete.
        """
        self.logger.info('deleting package %s', package)
        if len(package) == 0:
            # refuse to delete /simple/ and /project/ by accident
            raise RuntimeError('Attempted to delete everything')

        # remove any symlinks for project aliases
        for project_alias in self.db.get_package_aliases(package):
            project_symlink = self.output_path / 'project' / project_alias
            try:
                project_symlink.unlink()
            except FileNotFoundError:
                self.logger.error('symlink not found: %s', project_symlink)

        pkg_dir = self.output_path / 'simple' / package
        proj_dir = self.output_path / 'project' / package
        proj_json_dir = proj_dir / 'json'

        # delete every known wheel file (wherever it lives), then the HTML
        # files and JSON file
        archive_pkg_dir = self.delete_files(
            package, self.db.get_package_files(package))
        for file_path in (
            pkg_dir / 'index.html',
            proj_dir / 'index.html',
            proj_json_dir / 'index.json',
        ):
            try:
                file_path.unlink()
                self.logger.debug('file deleted: %s', file_path)
            except FileNotFoundError:
                self.logger.error('file not found: %s', file_path)

        for dir_path in (pkg_dir, proj_json_dir, proj_dir):
            try:
                dir_path.rmdir()
            except OSError as e:
                self.logger.error('failed to remove directory %s: %s',
                                  dir_path, repr(e))
        if archive_pkg_dir is not None:
            # The archive only holds the package's directory if some of its
            # files were archived
            try:
                archive_pkg_dir.rmdir()
            except FileNotFoundError:
                pass
            except OSError as e:
                self.logger.error('failed to remove directory %s: %s',
                                  archive_pkg_dir, repr(e))

    def delete_files(self, package, filenames):
        """
        Attempts to remove the specified wheel *filenames* of *package*, along
        with their ``.metadata`` files, from the master and (if
        ``--archive-dir`` is configured) the archive.

        This is also used when builds are removed but the package (or
        version) remains; the database then no longer knows which files
        belonged to them, so the caller must gather the *filenames* before
        removing the builds.

        The database records where each file lives, but a file may also have
        been left in both places (e.g. by an interrupted archive run), so
        both are checked. If the archive is configured but not mounted, files
        not found on the master can't be deleted; these are logged as an
        error so they can be removed manually later.

        :param str package:
            The name of the package to delete files for.

        :param filenames:
            The names of the files to delete.

        :return:
            The package's directory on the archive, if the archive is
            configured and mounted, or :data:`None` otherwise.
        """
        self.logger.info('deleting %d files for package %s',
                         len(filenames), package)
        pkg_dirs = [self.output_path / 'simple' / package]
        archive_pkg_dir = None
        archive_unavailable = False
        if self.archive_dir is not None:
            if archive_mounted(self.archive_dir, self.output_path):
                archive_pkg_dir = self.archive_dir / 'simple' / package
                pkg_dirs.append(archive_pkg_dir)
            else:
                archive_unavailable = True
        not_found = []
        for filename in sorted(filenames):
            found = False
            for pkg_dir in pkg_dirs:
                file_path = pkg_dir / filename
                try:
                    file_path.unlink()
                except FileNotFoundError:
                    pass
                else:
                    found = True
                    self.logger.info('File deleted: %s', file_path)
                file_path.with_name(filename + '.metadata').unlink(
                    missing_ok=True)
            if not found:
                not_found.append(filename)
        if not_found:
            if archive_unavailable:
                self.logger.error(
                    'archive %s is not mounted; %d files for %s not found on '
                    'the master may remain on the archive: %s',
                    self.archive_dir, len(not_found), package,
                    ', '.join(not_found))
            else:
                for filename in not_found:
                    self.logger.error('File not found: %s', filename)
        return archive_pkg_dir

    def delete_version(self, package, version):
        """
        Attempts to remove any known wheel files corresponding with deleted
        *versions* of the specified *package*.

        :param str package:
            The name of the package to delete files for.

        :param str version:
            The version of *package* to delete files for.
        """
        self.logger.info('deleting package %s version %s', package, version)
        self.delete_files(package, self.db.get_version_files(package, version))

    def get_latest_blog_posts(self, limit):
        """
        Fetch the latest posts from the blog's JSON endpoint.

        :param int limit:
            The maximum number of blog posts to retrieve

        :return: A list of blog post metadata.
        :rtype: list[dict]
        """
        blog_url = "https://blog.piwheels.org"
        blog_json_url = f"{blog_url}/posts.json"
        try:
            response = requests.get(blog_json_url, timeout=10)
            response.raise_for_status()
        except requests.RequestException as exc:
            self.logger.error('Failed to fetch blog posts: %s', exc)
            return []
        data = response.json()
        posts = data["posts"][:limit]
        for post in posts:
            post["link"] = f"{blog_url}/{post['link']}"
            post["published"] = datetime.fromisoformat(post["published"])
        return posts


# https://docs.python.org/3/library/itertools.html
def grouper(iterable, n, fillvalue=None):
    "Collect data into fixed-length chunks or blocks"
    # grouper('ABCDEFG', 3, 'x') --> ABC DEF Gxx"
    args = [iter(iterable)] * n
    return zip_longest(*args, fillvalue=fillvalue)


def short_size(size):
    """
    Format *size* (in bytes) compactly, with a decimal place for values under
    10 (in whatever unit is chosen), e.g. "1.5 TB" rather than "2 TB".
    """
    label = format_size(size, template='{size:.1f} {suffix}')
    number, suffix = label.split(' ')
    if float(number) >= 10:
        return format_size(size)
    return label


def python_label(abi, minor):
    """
    Return the Python version of *abi* with Python 3 minor version *minor*
    (:data:`None` if not Python 3) for display, e.g. "Python 3.11".
    """
    if minor is None:
        return abi
    return 'Python 3.{}'.format(minor)


def _make_file_url(package, filename, location):
    return f"{location}/{package}/{filename}"


class AtomicReplaceFile:
    """
    A context manager for atomically replacing a target file.

    Uses :class:`tempfile.NamedTemporaryFile` to construct a temporary file in
    the same directory as the target file. The associated file-like object is
    returned as the context manager's variable; you should write the content
    you wish to this object.

    When the context manager exits, if no exception has occurred, the temporary
    file will be renamed over the target file atomically (and sensible
    permissions will be set, i.e. 0644 & umask).  If an exception occurs during
    the context manager's block, the temporary file will be deleted leaving the
    original target file unaffected and the exception will be re-raised.

    :param pathlib.Path path:
        The full path and filename of the target file. This is expected to be
        an absolute path.

    :param str encoding:
        If ``None`` (the default), the temporary file will be opened in binary
        mode. Otherwise, this specifies the encoding to use with text mode.
    """
    def __init__(self, path, encoding=None):
        if isinstance(path, str):
            path = Path(path)
        self._path = path
        self._tempfile = tempfile.NamedTemporaryFile(
            mode='wb' if encoding is None else 'w',
            dir=str(self._path.parent), encoding=encoding, delete=False)
        self._withfile = None

    def __enter__(self):
        self._withfile = self._tempfile.__enter__()
        return self._withfile

    def __exit__(self, exc_type, exc_value, exc_tb):
        os.fchmod(self._withfile.file.fileno(), 0o644)
        result = self._tempfile.__exit__(exc_type, exc_value, exc_tb)
        if exc_type is None:
            os.rename(self._withfile.name, str(self._path))
        else:
            os.unlink(self._withfile.name)
        return result
