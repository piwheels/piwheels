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
Defines the :class:`CloudGazer` task; see class for more details.

.. autoclass:: CloudGazer
    :members:
"""

from time import monotonic
from datetime import timedelta

from .. import protocols, transport, tasks, const
from ..format import canonicalize_name, is_valid_version
from ..pypi import PyPIEvents, pypi_package_description
from .the_oracle import DbClient


class CloudGazer(tasks.PauseableTask):
    """
    This task scrapes PyPI for the list of available packages, and the versions
    of those packages. This information is written into the backend database
    for :class:`~.the_architect.TheArchitect` to use.

    PyPI's events are read in batches of up to 50,000, which can take hours
    to process when catching up (e.g. after an outage). So that stopping the
    master isn't held up for that long, and so that progress isn't lost if
    the master is stopped (or dies) part way through a batch, the task stops
    between events when asked to quit, and records the serial it has reached
    every :attr:`save_interval` seconds as well as at the end of each batch.
    Project descriptions are only looked up when a package or version is new
    to the database, rather than for every event.

    When PyPI's admins quarantine a project or a release (usually because
    it's malicious) the package or version is marked skipped with
    :attr:`quarantine_reason`, any queued or running builds of it are
    cancelled, and its builds and files are deleted. If it's already skipped
    its reason is kept. When PyPI clears the quarantine, the skip is lifted
    (so it's rebuilt), but only if its reason is still
    :attr:`quarantine_reason`, so a skip set by the maintainers is never
    undone.
    """
    name = 'master.cloud_gazer'
    quarantine_reason = const.QUARANTINE_REASON

    def __init__(self, config):
        super().__init__(config)
        self.db = DbClient(config, self.logger)
        self.pypi_json = config.pypi_json
        self.pypi = PyPIEvents(
            pypi_xmlrpc=config.pypi_xmlrpc,
            pypi_json=config.pypi_json,
            descriptions=False)
        self.quitting = False
        # Seconds between saves of the serial reached part way through a
        # batch of events
        self.save_interval = 60
        self.web_queue = self.socket(
            transport.REQ, protocol=reversed(protocols.the_scribe))
        self.web_queue.connect(config.web_queue)
        self.skip_queue = self.socket(
            transport.REQ, protocol=protocols.cloud_gazer)
        self.skip_queue.connect(const.SKIP_QUEUE)
        self.serial = -1
        self.packages = None
        if config.dev_mode:
            self.skip_default = 'development mode'
        else:
            self.skip_default = ''
        self.every(timedelta(seconds=10), self.read_pypi)

    def quit(self):
        """
        Overridden to stop reading PyPI events after the current one, rather
        than at the end of the batch.
        """
        self.quitting = True
        super().quit()

    def once(self):
        self.logger.info('retrieving current state')
        self.packages = self.db.get_all_packages()
        self.pypi.serial = self.serial = self.db.get_pypi_serial()
        self.logger.info('querying upstream')

    def add_package_name(self, package, package_alias, timestamp):
        if package_alias != package:
            # add the canonical form as an alias, with no timestamp
            # (gets logged as 1970) so it can't become the display name
            self.db.add_package_name(package, package)
        # add the used alias with the event timestamp
        self.db.add_package_name(package, package_alias, timestamp)

    def read_pypi(self):
        """
        Process the next batch of PyPI events, if any.
        """
        last_save = monotonic()
        for event in self.pypi:
            self.handle_event(*event)
            if self.quitting:
                self.logger.warning(
                    'stopped reading PyPI events during shutdown')
                self.save_serial(self.pypi.last_serial + 1)
                return
            if monotonic() - last_save >= self.save_interval:
                self.save_serial(self.pypi.last_serial + 1)
                last_save = monotonic()
        self.save_serial(self.pypi.serial)

    def save_serial(self, serial):
        """
        Record that PyPI events have been processed up to (but not including)
        *serial*, so reading resumes from there when the master next starts.
        """
        if self.serial < serial:
            self.serial = serial
            self.db.set_pypi_serial(serial)

    def get_description(self, package, description):
        """
        Return *description* if it's known, otherwise look up *package*'s
        description on PyPI.
        """
        if description is None:
            description = pypi_package_description(
                package, pypi_url=self.pypi_json)
        return description

    def handle_event(self, package_alias, version, timestamp, action,
                     description):
        """
        Process a single PyPI event.
        """
        package = canonicalize_name(package_alias)
        if package is not None and len(package) > 200:
            self.logger.warning(
                'ignoring package with silly length: %s', package)
            return
        if version is not None and len(version) > 200:
            self.logger.warning(
                'ignoring version with silly length: %s %s', package, version)
            return
        if action == 'quarantine':
            if version is None:
                self.quarantine_package(package)
            else:
                self.quarantine_version(package, version)
        elif action == 'unquarantine':
            if version is None:
                self.unquarantine_package(package)
            else:
                self.unquarantine_version(package, version)
        elif action == 'remove':
            if version is None:
                self.logger.info('marking package %s for deletion', package)
                self.db.skip_package(package, 'deleted')
                self.packages.discard(package)
                self.web_queue.send_msg('DELPKG', package)
                self.skip_queue.send_msg('DELPKG', package)
                self.web_queue.recv_msg()
                self.skip_queue.recv_msg()
                self.db.delete_package(package)
            else:
                self.logger.info('marking package %s version %s for deletion',
                                 package, version)
                self.db.skip_package_version(package, version, 'deleted')
                self.web_queue.send_msg('DELVER', (package, version))
                self.skip_queue.send_msg('DELVER', (package, version))
                self.web_queue.recv_msg()
                self.skip_queue.recv_msg()
                self.db.delete_version(package, version)
        else:
            if package not in self.packages:
                self.packages.add(package)
                description = self.get_description(package, description)
                if self.db.add_new_package(package, skip=self.skip_default,
                                           description=description or ''):
                    self.logger.info('added package %s', package)
                    self.add_package_name(package, package_alias, timestamp)
                    self.web_queue.send_msg('BOTH', package)
                    self.web_queue.recv_msg()
                elif description is not None:
                    self.db.set_package_description(package, description)
            self.add_package_name(package, package_alias, timestamp)
            if (version is not None and action not in ('yank', 'unyank')
                    and not is_valid_version(version)):
                self.logger.warning(
                    'ignoring invalid version: %s %s', package, version)
                version = None
            if version is not None:
                skip = '' if action == 'source' else 'binary only'
                update = 'BOTH'
                if action == 'yank':
                    self.db.yank_version(package, version)
                    self.logger.info(
                        'yanked package %s version %s', package, version)
                elif action == 'unyank':
                    self.db.unyank_version(package, version)
                    self.logger.info(
                        'unyanked package %s version %s', package, version)
                elif self.db.add_new_package_version(package, version,
                                                     timestamp, skip):
                    self.logger.info(
                        'added package %s version %s', package, version)
                    if action != 'source':
                        self.logger.info(
                            'disabled package %s version %s (binary only)',
                            package, version)
                    description = self.get_description(
                        package, description)
                    if description is not None:
                        self.db.set_package_description(
                            package, description)
                elif action == 'source' and self.db.get_version_skip(
                        package, version) == 'binary only':
                    self.db.skip_package_version(package, version, '')
                    self.logger.info(
                        'enabled package %s version %s', package, version)
                    update = 'PROJECT'
                self.web_queue.send_msg(update, package)
                self.web_queue.recv_msg()

    def quarantine_package(self, package):
        """
        Mark *package*, which PyPI has quarantined, as skipped, cancel any
        queued or running builds of it, and delete its builds and files.
        """
        if package not in self.packages:
            self.logger.info(
                'ignoring quarantine of unknown package %s', package)
            return
        skip = self.db.get_package_skip(package)
        if skip:
            self.logger.warning(
                'package %s quarantined on PyPI; deleting its builds '
                '(already skipped: %s)', package, skip)
        else:
            self.logger.warning(
                'package %s quarantined on PyPI; skipping it and deleting '
                'its builds', package)
            self.db.skip_package(package, self.quarantine_reason)
        # The files' records go with their builds, so gather their names
        # first for TheScribe to delete
        filenames = sorted(self.db.get_package_files(package))
        for version in self.db.get_project_data(package)['releases']:
            self.db.delete_build(package, version)
        self.web_queue.send_msg('DELFILES', [package, filenames])
        self.skip_queue.send_msg('DELPKG', package)
        self.web_queue.recv_msg()
        self.skip_queue.recv_msg()

    def unquarantine_package(self, package):
        """
        Lift the skip on *package*, whose quarantine PyPI has cleared, if it
        was skipped because of the quarantine. It'll then be rebuilt.
        """
        if package not in self.packages:
            self.logger.info(
                'ignoring cleared quarantine of unknown package %s', package)
            return
        skip = self.db.get_package_skip(package)
        if skip != self.quarantine_reason:
            self.logger.warning(
                'quarantine of package %s cleared on PyPI; leaving it '
                'skipped (%s)', package, skip or 'not skipped')
            return
        self.logger.warning(
            'quarantine of package %s cleared on PyPI; unskipping it', package)
        self.db.skip_package(package, '')
        self.web_queue.send_msg('BOTH', package)
        self.web_queue.recv_msg()

    def quarantine_version(self, package, version):
        """
        Mark *version* of *package*, which PyPI has quarantined, as skipped,
        cancel any queued or running builds of it, and delete its builds and
        files.
        """
        skip = self.db.get_version_skip(package, version)
        if skip is None:
            self.logger.info(
                'ignoring quarantine of unknown package %s version %s',
                package, version)
            return
        if skip:
            self.logger.warning(
                'package %s version %s quarantined on PyPI; deleting its '
                'builds (already skipped: %s)', package, version, skip)
        else:
            self.logger.warning(
                'package %s version %s quarantined on PyPI; skipping it and '
                'deleting its builds', package, version)
            self.db.skip_package_version(
                package, version, self.quarantine_reason)
        filenames = sorted(self.db.get_version_files(package, version))
        self.db.delete_build(package, version)
        self.web_queue.send_msg('DELFILES', [package, filenames])
        self.skip_queue.send_msg('DELVER', [package, version])
        self.web_queue.recv_msg()
        self.skip_queue.recv_msg()

    def unquarantine_version(self, package, version):
        """
        Lift the skip on *version* of *package*, whose quarantine PyPI has
        cleared, if it was skipped because of the quarantine. It'll then be
        rebuilt.
        """
        skip = self.db.get_version_skip(package, version)
        if skip is None:
            self.logger.info(
                'ignoring cleared quarantine of unknown package %s version %s',
                package, version)
            return
        if skip != self.quarantine_reason:
            self.logger.warning(
                'quarantine of package %s version %s cleared on PyPI; leaving '
                'it skipped (%s)', package, version, skip or 'not skipped')
            return
        self.logger.warning(
            'quarantine of package %s version %s cleared on PyPI; unskipping '
            'it', package, version)
        self.db.skip_package_version(package, version, '')
        self.web_queue.send_msg('BOTH', package)
        self.web_queue.recv_msg()
