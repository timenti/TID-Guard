#!/usr/bin/env python3
"""Manually launched NanoKVM Pro Guard UserApp; never a network approval API."""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import signal
import stat
import time

from approval import (APPROVAL_SOCKET, ARM_DELAY, EXIT, ApprovalClient, ApprovalError,
                      DecisionModel, inside)
from hardware import (FRAMEBUFFER_PATH, Framebuffer, Renderer, TouchDevice,
                      framebuffer_metadata)


def lock_app():
    fd = os.open('/run/lock/timenti-session-guard-approval-ui.lock',
                 os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or
                info.st_nlink != 1 or info.st_mode & 0o077):
            raise ApprovalError('unsafe_lock')
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd
    except BaseException:
        os.close(fd)
        raise


def check_only(*, check_socket=True):
    """No framebuffer writes, event-stream reads, requests, or decisions."""
    touch = None
    fd = None
    try:
        Screen()  # Validate the installed font/Pillow before offering approval.
        touch = TouchDevice(probe_only=True)
        fd = os.open(FRAMEBUFFER_PATH, os.O_RDONLY | os.O_NOFOLLOW)
        info = os.fstat(fd)
        if not stat.S_ISCHR(info.st_mode) or os.major(info.st_rdev) != 29:
            raise ApprovalError('unexpected_framebuffer_device')
        display = framebuffer_metadata(fd)
        if check_socket:
            parent, endpoint = APPROVAL_SOCKET.parent.lstat(), APPROVAL_SOCKET.lstat()
            if (not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077 or
                    not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_mode & 0o077 or
                    parent.st_uid != endpoint.st_uid):
                raise ApprovalError('unsafe_socket')
        return {'result': 'PASS_METADATA_ONLY' if check_socket else 'PASS_HARDWARE_METADATA_ONLY',
                'touch': touch.metadata, 'framebuffer': display,
                'approval_socket_checked': check_socket,
                'approval_socket_private': True if check_socket else None,
                'framebuffer_writes': False, 'input_event_stream_read': False,
                'approval_request_read': False, 'physical_decision_sent': False,
                'hardware_user_flow_tested': False}
    finally:
        if touch is not None:
            touch.close()
        if fd is not None:
            os.close(fd)


from panel import Screen
from loop import sessions, review


def run_app(sessions_only=False):
    client = ApprovalClient()
    display = touch = renderer = lock_fd = request = None
    try:
        lock_fd = lock_app()
        renderer = Screen()
        display = Framebuffer()
        touch = TouchDevice()
        request = sessions(client, display, touch, renderer, guard=not sessions_only)
        if request is None:
            return 'EXITED'
        return review(request, client, display, touch, renderer)
    except KeyboardInterrupt:
        return 'EXITED'
    except (ApprovalError, OSError, ValueError, UnicodeError) as err:
        # A lost decision ACK is UNKNOWN, never "approved" and never retried.
        result = 'UNKNOWN' if client.decision_attempted else 'ERROR'
        if display is not None and renderer is not None:
            try:
                if str(err)=='expired':
                    display.show(renderer.notice('Время истекло',('Подтверждение не получено.', 'Повторите запрос на сайте.')))
                else:
                    display.show(renderer.notice('Проверьте сенсор' if touch is None else 'Проверка прервана',
                        ('Результат не подтверждён.', 'Проверьте страницу браузера.', 'Возврат к экрану устройства.')))
                time.sleep(3)
            except Exception:
                pass
        return result
    finally:
        if request is not None and not client.decision_attempted:
            try:
                client.decide(request, 'reject')
            except Exception:
                pass  # Server expiry/disconnect still denies; never approve here.
        if touch is not None:
            touch.close()
        if display is not None:
            # The stock UserApp launcher regains the framebuffer after process exit.
            display.close()
        if lock_fd is not None:
            os.close(lock_fd)


def main(argv=None, *, sessions_only=False):
    parser = argparse.ArgumentParser(description=__doc__)
    checks = parser.add_mutually_exclusive_group()
    checks.add_argument('--check-only', action='store_true')
    checks.add_argument('--check-hardware-only', action='store_true')
    args = parser.parse_args(argv)
    if os.geteuid() != 0:
        print(json.dumps({'result': 'REFUSED_ROOT_REQUIRED'}))
        return 1
    def stop(_signal, _frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    if args.check_only or args.check_hardware_only:
        try:
            report = check_only(check_socket=not args.check_hardware_only)
        except Exception as error:
            # ApprovalError messages are fixed diagnostic codes. Do not expose
            # arbitrary exception arguments or turn refusal into a silent pass.
            report = {'result': 'REFUSED_METADATA', 'physical_decision_sent': False,
                      'reason': str(error) if isinstance(error, ApprovalError) else type(error).__name__}
        print(json.dumps(report))
        expected = 'PASS_HARDWARE_METADATA_ONLY' if args.check_hardware_only else 'PASS_METADATA_ONLY'
        return 0 if report['result'] == expected else 1
    result = run_app(sessions_only)
    print(json.dumps({'result': result}))
    return 0 if result in {'APPROVED', 'REJECTED', 'EXITED'} else 1


if __name__ == '__main__':
    raise SystemExit(main())
