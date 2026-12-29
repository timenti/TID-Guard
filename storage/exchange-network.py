#!/usr/bin/python3
"""Atomic per-family USB forwarding isolation; never change interfaces or NAT.

Only the dedicated chain and its exact FORWARD jumps are managed. No table or
foreign chain is flushed. All checks precede mutation; a failure leaves any
already-installed family restrictive, and a repeated start can reconcile it.
"""
import fcntl
import json
import os
import re
import shlex
import stat
import subprocess
import sys

CHAIN = 'TIMENTI_KVM_USB'
DECLARATION = '-N ' + CHAIN
RULES = ('-A ' + CHAIN + ' -i usb0 -j DROP', '-A ' + CHAIN + ' -o usb0 -j DROP')
JUMP = '-A FORWARD -j ' + CHAIN
PAIRS = (('/usr/sbin/iptables', '/usr/sbin/iptables-restore'),
         # This device's default IPv6 nft wrapper parses the batch but its
         # commit fails (ENOENT). The existing IPv6 legacy filter is readable.
         # Pin only this service's pair; do not alter global alternatives.
         ('/usr/sbin/ip6tables-legacy', '/usr/sbin/ip6tables-legacy-restore'))
LOCK = '/run/lock/timenti-exchange-network.lock'


def run(argv, *, data=None):
    args = dict(capture_output=True, text=True, timeout=15)
    if data is None: args['stdin'] = subprocess.DEVNULL
    else: args['input'] = data
    result = subprocess.run(argv, **args)
    if result.returncode:
        raise RuntimeError('firewall_command_failed')
    return result.stdout


def version(command, execute):
    found = re.search(r'v([0-9]+\.[0-9]+\.[0-9]+)(?:\s+\((nf_tables|legacy)\))?',
                      execute([command, '--version']))
    if not found: raise RuntimeError('unknown_firewall_backend')
    return found.group(1), found.group(2) or 'legacy'


def inspect(command, execute):
    lines = execute([command, '-w', '3', '-t', 'filter', '-S']).strip().splitlines()
    tokens = [shlex.split(line) for line in lines]
    declarations = [line for line, parts in zip(lines, tokens) if parts[:2] == ['-N', CHAIN]]
    rules = [line for line, parts in zip(lines, tokens) if parts[:2] == ['-A', CHAIN]]
    references = []
    for line, parts in zip(lines, tokens):
        if any(parts[i] in ('-j', '--jump', '-g', '--goto') and parts[i+1] == CHAIN
               for i in range(len(parts)-1)):
            references.append(line)
    present = bool(declarations)
    if present and (declarations != [DECLARATION] or rules != list(RULES)):
        raise RuntimeError('foreign_firewall_chain_preserved')
    if not present and (rules or references):
        raise RuntimeError('inconsistent_firewall_chain')
    if any(line != JUMP for line in references):
        raise RuntimeError('foreign_firewall_reference_preserved')
    forwarding = [line for line, parts in zip(lines, tokens) if parts[:2] == ['-A', 'FORWARD']]
    own = {DECLARATION, *RULES, JUMP}
    unrelated = [line for line in lines if line not in own]
    return {'present': present, 'jumps': len(references),
            'first': bool(forwarding and forwarding[0] == JUMP), 'unrelated': unrelated}


def transaction(action, state):
    commands = []
    if action == 'start':
        if not state['present']:
            # -N fails if someone creates this chain after inspection. A
            # ':CHAIN' declaration would silently flush an existing chain.
            commands += [DECLARATION, *RULES]
        if not state['first'] or state['jumps'] != 1:
            commands += ['-D FORWARD -j ' + CHAIN] * state['jumps']
            commands += ['-I FORWARD 1 -j ' + CHAIN]
    elif action == 'stop' and state['present']:
        commands += ['-D FORWARD -j ' + CHAIN] * state['jumps']
        # Delete only the two known rules, then the empty chain. A new foreign
        # rule/reference makes this atomic transaction fail; never use -F.
        commands += [line.replace('-A ', '-D ', 1) for line in RULES]
        commands += ['-X ' + CHAIN]
    if not commands: return None
    return '*filter\n' + '\n'.join(commands) + '\nCOMMIT\n'


def apply(action, execute=run):
    if action not in ('start', 'stop'): raise RuntimeError('invalid_action')
    plans = []
    # Validate both families and parse both atomic batches before any mutation.
    for command, restore in PAIRS:
        if version(command, execute) != version(restore, execute):
            raise RuntimeError('firewall_restore_backend_mismatch')
        before = inspect(command, execute)
        batch = transaction(action, before)
        if batch:
            execute([restore, '--wait', '3', '--noflush', '--test'], data=batch)
        plans.append((command, restore, before, batch))
    results = []
    for command, restore, before, batch in plans:
        # Re-read after the other family's preflight; never overwrite a change.
        if inspect(command, execute) != before:
            raise RuntimeError('firewall_changed_before_commit')
        if batch:
            execute([restore, '--wait', '3', '--noflush'], data=batch)
        after = inspect(command, execute)
        if after['unrelated'] != before['unrelated']:
            raise RuntimeError('foreign_firewall_change_detected')
        if action == 'start':
            if not (after['present'] and after['first'] and after['jumps'] == 1):
                raise RuntimeError('usb_isolation_readback_failed')
        elif after['present'] or after['jumps']:
            raise RuntimeError('usb_isolation_removal_failed')
        results.append({'family': 'ipv6' if 'ip6' in command else 'ipv4',
                        'changed': bool(batch), 'first_forward_rule': after['first']})
    return {'ok': True, 'action': action, 'families': results,
            'interfaces_changed': False, 'foreign_rules_flushed': False}


def main():
    if os.geteuid() != 0 or sys.argv[1:] not in (['start'], ['stop']):
        raise SystemExit('root_and_start_or_stop_required')
    fd = os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600):
            raise RuntimeError('unsafe_network_update_lock')
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError: raise RuntimeError('network_update_busy') from None
        print(json.dumps(apply(sys.argv[1]), sort_keys=True))
    finally:
        os.close(fd)


if __name__ == '__main__':
    try: main()
    except Exception:
        # Rule values, network identities and raw subprocess output stay out
        # of service logs. Installer readback resolves any partial family result.
        print('{"ok":false,"error":"network_isolation_failed"}', file=sys.stderr)
        raise SystemExit(1)
