# SPDX-License-Identifier: GPL-2.0-or-later
"""Mounted disks, as reported by the desktop."""
import os
from collections import namedtuple

from gi.repository import Gio, GLib

Volume = namedtuple("Volume", "name path uuid media icon mount")


def mounted():
    volumes = []
    for mount in Gio.VolumeMonitor.get().get_mounts():
        root = mount.get_root()
        path = root.get_path()
        if not path or mount.is_shadowed():
            continue
        volume = mount.get_volume()
        device = (volume.get_identifier("unix-device") or "") if volume else ""
        if device.startswith("/dev/sr"):
            media = "optical"
        elif not root.is_native():
            media = "network"
        else:
            media = "drive"
        uuid = mount.get_uuid() or (volume.get_uuid() if volume else None)
        volumes.append(Volume(mount.get_name(), path, uuid, media, mount.get_icon(), mount))
    return volumes


def current_path(disk):
    """Where a cataloged disk is mounted now, or None if it is not connected."""
    if disk.uuid:
        return next((v.path for v in mounted() if v.uuid == disk.uuid), None)
    return disk.source if disk.source and os.path.isdir(disk.source) else None


def eject(mount, done):
    """done(error message or None)"""
    operation = Gio.MountOperation()
    if mount.can_eject():
        call, finish = mount.eject_with_operation, mount.eject_with_operation_finish
    else:
        call, finish = mount.unmount_with_operation, mount.unmount_with_operation_finish

    def finished(_mount, result):
        try:
            finish(result)
            done(None)
        except GLib.Error as error:
            done(error.message)
    call(Gio.MountUnmountFlags.NONE, operation, None, finished)
