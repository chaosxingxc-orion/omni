"""Give the configured next role read access before exposing a closed file."""
import os
import stat
from ctypes import CDLL, c_char_p, c_int, c_void_p, get_errno

from reward_kernel import check


def configured_archive_reader(experiment):
    archive = experiment['roles']['archive']
    if 'closed_pull' not in archive:
        return None
    uid = experiment['consumer']['deployment'].get('reader_uid')
    check(type(uid) is int and 0 < uid < 2**32-1 and archive.get('reader_uid') == uid,
          'cross-host archive reader UID must match the configured trainer UID')
    return uid


def reader_access(uid, *, reconcile=False):
    if uid is None:  # Existing same-user deployments keep owner-only files.
        return None
    check(type(uid) is int and 0 < uid < 2**32 - 1, 'invalid package reader UID')
    # The production image provides libacl but not the setfacl executable.
    acl = CDLL('libacl.so.1', use_errno=True)
    acl.acl_from_text.argtypes = (c_char_p,)
    acl.acl_from_text.restype = c_void_p
    acl.acl_set_fd.argtypes = (c_int, c_void_p)
    acl.acl_set_fd.restype = c_int
    acl.acl_free.argtypes = (c_void_p,)
    acl.acl_free.restype = c_int
    access = f'u::rw-,u:{uid}:r--,g::---,m::r--,o::---'.encode('ascii')

    def authorize(path):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            mode = os.fstat(fd)
            if mode.st_uid == uid:
                return
            check(stat.S_ISREG(mode.st_mode) and mode.st_nlink == 1,
                  'reader ACL requires a single regular file')
            if reconcile and stat.S_IMODE(mode.st_mode) == 0o640:
                # A previous reconciliation (or normal publishing) may already
                # have set the ACL. Never replace an existing different ACL.
                import subprocess
                actual = subprocess.check_output(['getfacl','-cn','--',path], text=True).split()
                check(actual == ['user::rw-', f'user:{uid}:r--','group::---','mask::r--','other::---'],
                      'existing package ACL differs from requested reader')
                return
            check(stat.S_IMODE(mode.st_mode) == 0o600, 'reader ACL requires an owner-only file')
            entry = acl.acl_from_text(access)
            if not entry:
                error = get_errno()
                raise OSError(error, os.strerror(error), path)
            try:
                if acl.acl_set_fd(fd, entry) != 0:
                    error = get_errno()
                    raise OSError(error, os.strerror(error), path)
                os.fsync(fd)
            finally:
                acl.acl_free(entry)
        finally:
            os.close(fd)
    return authorize
