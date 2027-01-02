#!/usr/bin/env python3
"""
SKETCH: propose a cp311/cp313 slave split from the piwheels status JSON.

Usage:
    autoscale.py [--write] [--creds FILE] [--quota N]

This is decision logic only — it prints (and, with --write, updates
balance.yml with) a *proposed* split. It never calls slave_balance.py or
touches hostedpi itself. Re-provisioning is slow, so this is meant to be
run on a cron every 12-24h, with a human reviewing the diff (or the
--write result) before applying it via the usual slave_balance.py /
rebalance.yml tooling.

Decision approach: allocate slaves in proportion to each ABI's estimated
*time* to drain its queue at its own observed build rate, not raw queue
length — an ABI whose builds take longer per package (or is currently
starved of slaves) needs more slave-hours to clear the same queue size.
See the "time-weighted slave-days" lesson in project memory.
"""

import argparse
import base64
import json
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import yaml

SCRIPT_DIR = Path(__file__).parent.resolve()
ANSIBLE_DIR = SCRIPT_DIR.parent
BALANCE_CONFIG = ANSIBLE_DIR / 'inventory' / 'balance.yml'
DEFAULT_CREDS = Path('~/piwheels/status-creds.txt').expanduser()

STATUS_URL = 'https://www.piwheels.org/status/status.json'
ABIS = ('cp311', 'cp313')  # cp39 is retired — never allocate it slaves
DEFAULT_QUOTA = 21         # current hostedpi on-demand credit ceiling
MIN_SLAVES_PER_ABI = 2     # never starve an ABI to 0/1 slaves
MAX_STEP_FRACTION = 0.35   # cap how much of the quota moves in one run


def load_creds(path):
    user = password = None
    for line in path.read_text().splitlines():
        key, _, value = line.partition(':')
        if key.strip() == 'user':
            user = value.strip()
        elif key.strip() == 'pass':
            password = value.strip()
    if not user or not password:
        raise ValueError(f'could not parse user/pass from {path}')
    return user, password


def fetch_status(url, user, password):
    req = Request(url)
    token = base64.b64encode(f'{user}:{password}'.encode()).decode()
    req.add_header('Authorization', f'Basic {token}')
    with urlopen(req, timeout=10) as resp:
        return json.load(resp)


def load_balance_config():
    data = yaml.safe_load(BALANCE_CONFIG.read_text()) or {}
    return {abi: int(data.get(abi, 0)) for abi in ABIS}


def estimate_workload(status, current):
    """
    Slave-hours needed to drain each ABI's queue, using its *observed*
    per-slave build rate (builds_last_hour / current slave count) to
    normalise — rather than assuming all ABIs build at the same speed.
    Falls back to raw queue length if an ABI has no throughput signal
    (e.g. it currently has 0 slaves, or nothing built in the last hour).
    """
    workload = {}
    for abi in current:
        stats = status['abis'].get(abi, {})
        queue = stats.get('queue', 0)
        builds_last_hour = stats.get('builds_last_hour', 0)
        if builds_last_hour > 0 and current[abi] > 0:
            rate_per_slave = builds_last_hour / current[abi]
            workload[abi] = queue / rate_per_slave
        else:
            workload[abi] = float(queue)
    return workload


def proportional_targets(workload, quota, min_per_abi):
    """
    Largest-remainder allocation of `quota` slaves across ABIs,
    proportional to `workload`, with a floor of `min_per_abi` each.
    """
    abis = list(workload)
    total = sum(workload.values())
    if total <= 0:
        base, extra = divmod(quota, len(abis))
        targets = {abi: base for abi in abis}
        for abi in abis[:extra]:
            targets[abi] += 1
        return targets

    raw = {abi: quota * workload[abi] / total for abi in abis}
    targets = {abi: int(raw[abi]) for abi in abis}
    remainder = quota - sum(targets.values())
    for abi in sorted(abis, key=lambda a: raw[a] - targets[a], reverse=True)[:remainder]:
        targets[abi] += 1

    # Enforce the floor by taking the shortfall from whichever ABI has
    # the most slaves (keeps the total pinned at `quota`).
    for abi in abis:
        if targets[abi] < min_per_abi:
            deficit = min_per_abi - targets[abi]
            targets[abi] = min_per_abi
            donor = max((a for a in abis if a != abi), key=targets.get)
            targets[donor] -= deficit
    return targets


def apply_damping(current, proposed, quota, max_step_fraction):
    """
    Moves at most `quota * max_step_fraction` slaves per run, so one
    noisy hourly reading can't swing the fleet wildly, and small drifts
    (a slave or two) don't bother triggering a rebalance at all.
    """
    max_step = max(1, round(quota * max_step_fraction))
    deltas = {abi: proposed[abi] - current[abi] for abi in current}
    grow = max(deltas, key=deltas.get)
    shrink = min(deltas, key=deltas.get)
    if deltas[grow] <= 0:
        return dict(current)
    step = min(max_step, deltas[grow], -deltas[shrink])
    damped = dict(current)
    damped[grow] += step
    damped[shrink] -= step
    return damped


def main():
    parser = argparse.ArgumentParser(
        description='Propose a cp311/cp313 slave split from queue stats (sketch — does not apply anything)')
    parser.add_argument('--creds', type=Path, default=DEFAULT_CREDS,
                         help=f'status page credentials file (default: {DEFAULT_CREDS})')
    parser.add_argument('--quota', type=int, default=DEFAULT_QUOTA,
                         help=f'total slave quota to split (default: {DEFAULT_QUOTA})')
    parser.add_argument('--write', action='store_true',
                         help='write the (damped) proposal into balance.yml instead of just printing it')
    args = parser.parse_args()

    user, password = load_creds(args.creds)
    try:
        status = fetch_status(STATUS_URL, user, password)
    except URLError as e:
        print(f'Failed to fetch {STATUS_URL}: {e}', file=sys.stderr)
        return 1

    current = load_balance_config()
    workload = estimate_workload(status, current)
    proposed = proportional_targets(workload, args.quota, MIN_SLAVES_PER_ABI)
    damped = apply_damping(current, proposed, args.quota, MAX_STEP_FRACTION)

    print(f"Queue snapshot ({status['generated']}):")
    for abi in current:
        stats = status['abis'].get(abi, {})
        print(f"  {abi}: queue={stats.get('queue', 0):>4}  "
              f"builds/hr={stats.get('builds_last_hour', 0):>3}  "
              f"slaves now={current[abi]:>2}")
    print('\nEstimated workload (slave-hours to drain):',
          {abi: round(hours, 1) for abi, hours in workload.items()})
    print('Undamped proportional target:', proposed)
    print(f'Damped target (max {max(1, round(args.quota * MAX_STEP_FRACTION))} slaves moved this run):',
          damped)

    if damped == current:
        print('\nNo rebalance needed.')
        return 0

    print('\nProposed balance.yml change:', {
        abi: f'{current[abi]} -> {damped[abi]}' for abi in current if current[abi] != damped[abi]
    })

    if args.write:
        BALANCE_CONFIG.write_text(
            '# Desired number of build slaves per ABI.\n'
            '# Used by slave_balance.py as default target counts.\n'
            '# CLI arguments (--cp39, --cp311, --cp313) override these values.\n'
            '\n'
            f"cp39: 0\ncp311: {damped['cp311']}\ncp313: {damped['cp313']}\n")
        print(f'\nWrote {BALANCE_CONFIG}. Review, then apply with:')
    else:
        print('\nNot written. To apply, edit balance.yml by hand (or rerun with --write), then run:')
    print('  python3 scripts/slave_balance.py --dry-run   # verify')
    print('  python3 scripts/slave_balance.py             # apply')
    print('(remember the two-pass rule if this grows the earlier-ordered ABI '
          "while shrinking the later one — see project memory 'ansible_slave_tooling')")
    return 0


if __name__ == '__main__':
    sys.exit(main())
