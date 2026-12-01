=========
piw-slave
=========

The piw-slave script is intended to be run on a standalone machine to build
packages on behalf of the :doc:`piw-master <master>` service. It is intended to
be run as an unprivileged user with a clean home-directory. Any build
dependencies you wish to use must already be installed. The script will run
until it is explicitly terminated, either by :kbd:`Ctrl+C`, SIGTERM (see
:manpage:`signal(7)`), or by the remote :doc:`piw-master <master>` script.


Synopsis
========

.. code-block:: text

    piw-slave [-h] [--version] [-c FILE] [-q] [-v] [-l FILE] [--debug]
              [-m HOST] [-t DURATION] [-d DIR] [-L STR] [--low-disk GB]
              [--low-disk-resume GB]


Description
===========

.. program:: piw-slave

.. option:: -h, --help

    Show this help message and exit

.. option:: --version

    Show program's version number and exit

.. option:: -c FILE, --configuration FILE

    Specify a configuration file to load

.. option:: -q, --quiet

    Produce less console output

.. option:: -v, --verbose

    Produce more console output

.. option:: -l FILE, --log-file FILE

    Log messages to the specified file

.. option:: --debug

    Set logging to debug level

.. option:: -m HOST, --master HOST

    The IP address or hostname of the master server (default: localhost)

.. option:: -t DURATION, --timeout DURATION

    The time to wait before assuming a build has failed (default: 3h)

.. option:: -d DIR, --dir DIR

    The temporary directory to use when building wheels (default: /tmp)

.. option:: -L STR, --label STR

    The label to transmit to the master identifying this build slave (default:
    the local hostname)

.. option:: --low-disk GB

    Stop requesting builds, and disconnect from the master, when the build
    directory (:option:`--dir`) or home directory has this many GB free or
    less (default: 1); see :ref:`slave-low-disk`

.. option:: --low-disk-resume GB

    After disconnecting due to low disk space, reconnect to the master once
    at least this many GB are free (default: 2). This must not be less than
    :option:`--low-disk`


.. _slave-low-disk:

Low disk space
==============

Before asking the master for a build, the slave checks the free space on its
build directory and its home directory (where build tools such as cargo keep
their caches). The check happens after the previous build's files have been
cleaned up, so a single build that fills the disk simply fails as usual; it's
space used *outside* builds that stops the slave.

If either has :option:`--low-disk` GB free or less, the slave logs an error,
says goodbye to the master (so it disappears from :doc:`piw-monitor
<monitor>` rather than lingering as a stale entry), and waits. While waiting
it keeps the systemd watchdog happy, and ``systemctl status piwheels-slave``
shows the current free space. Once at least :option:`--low-disk-resume` GB
are free, it reconnects to the master and carries on. The same check is made
when the slave starts.

The machine itself stays up, so you can log in to find out what's using the
space.


.. _slave-wheel-validation:

Wheel validation
================

After a successful build, the slave checks each wheel's filename tags. pip
silently ignores a listed file whose tags don't fit, so the site would show a
wheel that nobody can install. A version tag that doesn't match is also
rejected: pip would treat the wheel as a release of a different (usually
nonexistent) version.

Wheels tagged manylinux armv7l (for example ``manylinux_2_36_armv7l``) are
retagged as ``linux_armv7l`` first. Some build backends, notably poetry-core
with a build script, pick the most specific tag the build machine supports
without running auditwheel, so these are really ordinary ``linux_armv7l``
wheels. Retagging renames the file and rewrites the ``Tag:`` lines in its
:file:`WHEEL` file (and that file's entry in :file:`RECORD`), and means the
master generates the usual ``linux_armv6l`` equivalent. The build output notes
each retag.

The build then fails, with the reason appended to its output, if any wheel:

* has a malformed python, ABI or platform tag, i.e. anything other than
  letters, digits and underscores, with dots between compressed tags. This
  usually comes from a bad ``python_tag`` in :file:`setup.cfg`, like
  ``py3  #universal=1`` or ``py35, py36``

* has an ABI tag other than ``none``, ``abi3`` or a CPython ABI (such as
  ``cp311`` or ``cp37m``). For example, a python tag of ``py3-py3`` gives
  ``reliq-0.0.43-py3-py3-manylinux2014_armv7l.whl``, whose ABI tag is
  ``py3``. This is checked after retagging, so such wheels are rejected
  rather than retagged

* has a package tag that doesn't match the package being built (once both
  are canonicalized; for example ``opengles-0.0.1-py3-none-any.whl`` built
  for ``opengl``)

* has a version tag that doesn't match the version being built (compared as
  :pep:`440` versions; non-PEP 440 versions aren't checked)

* has a platform tag other than ``any``, ``linux_armv7l`` or ``linux_armv6l``

For wheels built before these checks existed, see :doc:`retag`.


Deployment
==========

Our typical method of deployment is to spin up a new Pi as a build slave
(through Mythic Beasts' control panel) then execute a script to install the
piwheels code, and all the build dependencies that we feel are reasonable to
support under various Raspbian versions. The deployment script can be found
in the root of the piwheels repository:

.. literalinclude:: ../deploy_slave.sh
    :language: bash
    :caption: deploy_slave.sh

.. code-block:: console

    # chmod +x deploy_slave.sh
    # ./deploy_slave.sh myname 1234:abcd::1

However, you will very likely wish to customize this script for your own
purposes, e.g. to support a different set of dependencies, or to customize the
typical build environment.

Once the script is complete, the machine should reboot, automatically connect
to the master node and start building packages as and when the build queue
becomes populated. If you need to manually execute the application (assuming
the master's IP address is ``1234:abcd::1``:

.. code-block:: console

    # su - piwheels
    $ piw-slave -m 1234:abcd::1


Automatic start
===============

If you wish to ensure that the build slave starts on every boot-up, you may
wish to define a systemd unit for it. Example units can be also be found in
the root of the piwheels repository:

.. code-block:: ini
    :caption: /etc/systemd/system/piwheels-slave.service

    [Unit]
    Description=The piwheels slave service
    After=local-fs.target network.target

    [Service]
    Type=notify
    WatchdogSec=2min
    StartLimitInterval=5min
    StartLimitBurst=4
    StartLimitAction=reboot-force
    Restart=on-failure
    User=piwheels
    PrivateTmp=true
    NoNewPrivileges=true
    ExecStart=/usr/local/bin/piw-slave -v

    [Install]
    WantedBy=multi-user.target

.. code-block:: console

    # systemctl daemon-reload
    # systemctl enable piwheels-slave
    # systemctl start piwheels-slave

.. warning::

    Be aware that this example unit forces a reboot in the case that the build
    slave fails (as occasionally happens with excessively complex packages).

    Because of this you *must* ensure that the slave executes successfully
    prior to installing the unit, otherwise you're liable to leave your build
    slave in permanent reboot cycle. This isn't a huge issue for a build slave
    that's physically in front of you (from which you can detach and tweak the
    storage), but it may be an issue if you're dealing with a cloud builder.
