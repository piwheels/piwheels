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

from piwheels.master.version import parse_version


def test_parse_version():
    # check that no exception is raised for valid and legacy versions
    parse_version('1.0.0')
    parse_version('1.0.0-rc1')
    parse_version('1.0.0+build123')
    parse_version('1.0.0-rc1+build123')
    parse_version('1.0.0-rc1+build123+extra')
    parse_version('1.0beta5prerelease')
    parse_version('Kenneth Reitz')


def test_original():
    assert parse_version('0.1a').original == '0.1a'
    assert str(parse_version('0.1a')) == '0.1a'
    assert parse_version('Kenneth Reitz').original == 'Kenneth Reitz'


def test_prerelease():
    assert parse_version('1.0rc1').is_prerelease
    assert not parse_version('1.0').is_prerelease
    assert not parse_version('Kenneth Reitz').is_prerelease


def test_sort_mixed():
    # https://github.com/piwheels/piwheels/issues/384: legacy versions sort
    # below valid ones, rather than raising TypeError
    versions = ['1.0', 'Kenneth Reitz', '0.9', '1.0rc1', '1.0 beta', '2.0']
    assert [v.original for v in sorted(map(parse_version, versions))] == [
        '1.0 beta', 'Kenneth Reitz', '0.9', '1.0rc1', '1.0', '2.0']


def test_equivalent_versions_distinct():
    # "1.0" and "1.0.0" are equal versions, but distinct releases
    releases = {parse_version(v): v for v in ('1.0', '1.0.0')}
    assert len(releases) == 2
    assert parse_version('1.0') == parse_version('1.0')
    assert parse_version('1.0') != parse_version('1.0.0')
