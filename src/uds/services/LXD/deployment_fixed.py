#
# Copyright (c) 2026 AuroraIQ Cloud Solutions
# All rights reserved.
#
# Redistribution and use in source and binary forms, with or without modification,
# are permitted provided that the following conditions are met:
#
#    * Redistributions of source code must retain the above copyright notice,
#      this list of conditions and the following disclaimer.
#    * Redistributions in binary form must reproduce the above copyright notice,
#      this list of conditions and the following disclaimer in the documentation
#      and/or other materials provided with the distribution.
#    * Neither the name of the copyright holder nor the names of its contributors
#      may be used to endorse or promote products derived from this software
#      without specific prior written permission.
#
# THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
# AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
# IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
# DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
# FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
# DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
# SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
# CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
# OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
# OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
"""
Author: Aymen Frikha, aymen.frikha at auroraiq dot cloud
Author: Selim Masmoudi, selim.masmoudi at auroraiq dot cloud
"""

import collections.abc
import logging
import typing

from uds.core import exceptions
from uds.core import types
from uds.core.services.generics.fixed.userservice import FixedUserService
from uds.core.util import autoserializable

from .lxd import exceptions as lxd_exceptions
from .lxd import types as lxd_types
from . import submission

# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from .service_fixed import LXDServiceFixed

logger: logging.Logger = logging.getLogger(__name__)

_T = typing.TypeVar("_T")

# Operations of an assignment. An error() while one of them is still queued means the user never
# had the machine
_ASSIGNING: typing.Final[frozenset[types.services.Operation]] = frozenset(
    {
        types.services.Operation.CREATE,
        types.services.Operation.SNAPSHOT_CREATE,
        types.services.Operation.PROCESS_TOKEN,
    }
)


class LXDUserServiceFixed(FixedUserService, autoserializable.AutoSerializable):
    """
    A fixed LXD instance assigned to a user. _vmid is the instance name.

    With "Use snapshots", the snapshot is taken on assignment if missing, and an assignment whose
    snapshot cannot be taken fails, so no user gets a machine that cannot be restored. On release
    the core runs SNAPSHOT_RECOVER before DELETE frees the machine: the instance is stopped and
    restored, and op_snapshot_recover_checker waits for both. If the restore is not confirmed,
    recover_snapshot() raises from the core's error() and the core parks the machine. A machine
    with no snapshot to restore is freed unrestored, with a warning.

    LXD refuses to restore a running container to a restricted certificate, hence the stop. The
    instance stays stopped and the next assignment starts it (an administrator assignment has no
    START, so the first connection starts it). A machine prepared with its actor registered but
    not initialized keeps the registration token in the snapshot, so the actor is initialized
    again for each new user service (an actor holding its own token only reports to its first
    user service).
    """

    _operation = autoserializable.StringField(default="")  # LXD operation in progress, if any
    _restore = autoserializable.StringField(default="")  # Snapshot to restore once stopped
    _recovering = autoserializable.BoolField(default=False)  # Release restore submitted
    _pending = autoserializable.StringField(default="")  # Operation not submitted yet, see submission.py

    @typing.override
    def service(self) -> "LXDServiceFixed":
        return typing.cast("LXDServiceFixed", super().service())

    def _start(self) -> None:
        api = self.service().provider().api
        if not api.get_state(self._vmid).status.is_running():
            api.start(self._vmid)

    def _stop(self) -> None:
        api = self.service().provider().api
        if not api.get_state(self._vmid).status.is_stopped():
            api.stop(self._vmid, force=False)

    @typing.override
    def op_start(self) -> None:
        self._pending = submission.submit(types.services.Operation.START, self._start)

    @typing.override
    def op_start_checker(self) -> types.states.TaskState:
        if submission.resubmit(self._pending, types.services.Operation.START, self._start):
            self._pending = ""
            return types.states.TaskState.RUNNING
        return super().op_start_checker()

    @typing.override
    def op_stop(self) -> None:  # Also SHUTDOWN, the core's op_shutdown is op_stop
        self._pending = submission.submit(types.services.Operation.STOP, self._stop)

    @typing.override
    def op_stop_checker(self) -> types.states.TaskState:
        if submission.resubmit(self._pending, types.services.Operation.STOP, self._stop):
            self._pending = ""
            return types.states.TaskState.RUNNING
        return super().op_stop_checker()

    def _warn(self, message: str) -> None:
        logger.warning("%s: %s", self._vmid, message)
        self.do_log(types.log.LogLevel.WARNING, message)

    # Snapshot creation, on assignment
    def create_snapshot(self, snapshot: str) -> None:
        """
        Called from the service's snapshot_creation() (SNAPSHOT_CREATE, before START). Takes the
        snapshot unless the instance already has it. A transient error is retried by the checker
        (see submission.py), and a refusal fails the assignment.
        """
        self._pending = submission.submit(
            types.services.Operation.SNAPSHOT_CREATE,
            lambda: self._take_snapshot(snapshot),
        )

    def _snapshot_error(self, detail: str) -> lxd_exceptions.LXDError:
        snapshot = self.service().SNAPSHOT_NAME
        return lxd_exceptions.LXDError(f"Snapshot {snapshot} of {self._vmid} not taken: {detail}")

    def _take_snapshot(self, snapshot: str) -> None:
        api = self.service().provider().api
        if snapshot in self._lxd(lambda: api.snapshot_names(self._vmid), self._snapshot_error):
            return
        operation = self._lxd(
            lambda: api.create_snapshot(self._vmid, snapshot),
            self._snapshot_error,
        )
        self._operation = operation.id if operation.is_running() else ""
        # LXD can answer with an already failed operation
        if operation.status is lxd_types.OperationStatus.FAILURE:
            raise self._snapshot_error(operation.err)

    @typing.override
    def op_snapshot_create_checker(self) -> types.states.TaskState:
        """
        Waits for the snapshot operation, then checks that the snapshot exists, because LXD may
        have forgotten the operation.
        """
        api = self.service().provider().api
        if not self._mac:  # LXD did not answer during op_create (see LXDServiceFixed.get_mac)
            self._mac = api.get_instance(self._vmid).mac()
        if not self.service().use_snapshots.as_bool():
            return types.states.TaskState.FINISHED
        snapshot = self.service().SNAPSHOT_NAME
        if submission.resubmit(
            self._pending,
            types.services.Operation.SNAPSHOT_CREATE,
            lambda: self._take_snapshot(snapshot),
        ):
            self._pending = ""
            return types.states.TaskState.RUNNING
        if self._operation:
            try:
                followed = self._lxd(
                    lambda: api.get_operation(self._operation),
                    self._snapshot_error,
                )
            except lxd_exceptions.LXDNotFoundError:
                followed = lxd_types.Operation(id=self._operation)  # Forgotten by LXD, checked below
            if followed.is_running():
                return types.states.TaskState.RUNNING
            self._operation = ""
            if followed.status is lxd_types.OperationStatus.FAILURE:
                raise self._snapshot_error(followed.err)
        if snapshot not in self._lxd(lambda: api.snapshot_names(self._vmid), self._snapshot_error):
            raise self._snapshot_error("not found once taken")
        return types.states.TaskState.FINISHED

    # Release
    def _restore_error(self, detail: str) -> lxd_exceptions.LXDError:
        snapshot = self.service().SNAPSHOT_NAME
        message = f"{self._vmid} not restored to its snapshot {snapshot}: {detail}"
        return lxd_exceptions.LXDError(message)

    def _track_release(self, operation: lxd_types.Operation, what: str) -> None:
        self._operation = operation.id if operation.is_running() else ""
        # LXD can answer with an already failed operation
        if operation.status is lxd_types.OperationStatus.FAILURE:
            raise self._restore_error(f"the {what} failed: {operation.err}")

    def _lxd(
        self,
        request: collections.abc.Callable[[], _T],
        failure: collections.abc.Callable[[str], lxd_exceptions.LXDError] | None = None,
    ) -> _T:
        """
        Runs an LXD request of the release, or of the snapshot creation when "failure" is given. A
        refusal raises that error. Transient errors (the core checks again, see submission.py) and
        LXDNotFoundError propagate.
        """
        try:
            return request()
        except (exceptions.services.generics.RetryableError, lxd_exceptions.LXDNotFoundError):
            raise
        except lxd_exceptions.LXDError as e:
            raise (failure or self._restore_error)(str(e)) from None

    def _begin_restore(self) -> None:
        """
        Submits the restore of the snapshot, or the forced stop it needs first, since the disk is
        about to be reverted. If the instance has no snapshot there is nothing to restore and the
        machine is freed.
        """
        api = self.service().provider().api
        snapshot = self.service().SNAPSHOT_NAME
        if snapshot not in self._lxd(lambda: api.snapshot_names(self._vmid)):
            self._warn(f"no snapshot {snapshot}: freed without restore")
            return
        self._restore = snapshot
        if self._lxd(lambda: api.get_state(self._vmid)).status.is_stopped():
            self._submit_restore()
        else:
            self._track_release(self._lxd(lambda: api.stop(self._vmid, force=True)), "stop")

    def _submit_restore(self) -> None:
        api = self.service().provider().api
        operation = self._lxd(lambda: api.restore_snapshot(self._vmid, self._restore))
        logger.debug("Restoring %s to its snapshot %s", self._vmid, self._restore)
        self._restore = ""
        self._track_release(operation, "restore")

    def _release_operation_done(self) -> bool:
        """
        Returns False while the tracked stop or restore runs. A failed one fails the release. One
        that LXD no longer knows (expired, or LXD restarted) is taken as done.
        """
        if not self._operation:
            return True
        api = self.service().provider().api
        try:
            operation = self._lxd(lambda: api.get_operation(self._operation))
        except lxd_exceptions.LXDNotFoundError:
            operation = lxd_types.Operation(id=self._operation)
        if operation.is_running():
            return False
        self._operation = ""
        if operation.status is lxd_types.OperationStatus.FAILURE:
            # While a restore waits, the tracked operation is the stop before it
            what = "stop" if self._restore else "restore"
            raise self._restore_error(f"the {what} failed: {operation.err}")
        return True

    @typing.override
    def op_snapshot_recover_checker(self) -> types.states.TaskState:
        """
        Waits for the stop and the restore submitted by recover_snapshot(). DELETE then frees the
        machine.
        """
        if not self._recovering:  # Snapshots are off, nothing was submitted
            return types.states.TaskState.FINISHED
        recover = types.services.Operation.SNAPSHOT_RECOVER
        if submission.resubmit(self._pending, recover, self._begin_restore):
            self._pending = ""
            return types.states.TaskState.RUNNING
        if not self._release_operation_done():
            return types.states.TaskState.RUNNING
        if self._restore:  # Stopped, so the restore can be submitted
            self._submit_restore()
            return types.states.TaskState.RUNNING
        self._recovering = False
        return types.states.TaskState.FINISHED

    def recover_snapshot(self, snapshot: str) -> None:
        """
        Called from the service's snapshot_recovery() in two cases:

        - SNAPSHOT_RECOVER of a release: submits the stop and the restore, which
          op_snapshot_recover_checker waits for.
        - The core's error(): returning lets the core free the machine, raising keeps it out of
          the pool. It returns only when the machine is clean: in DELETE (already restored by
          SNAPSHOT_RECOVER) or while still being assigned (a stopped instance is restored, without
          waiting for it). Otherwise the user had the machine, maybe with a live session, and it raises
          (see _park), as it does for a release whose restore is not confirmed.
        """
        if not self._vmid:  # Already freed by error(), nothing to do in LXD
            return
        op = self._current_op()
        if op == types.services.Operation.SNAPSHOT_RECOVER:
            if self._recovering:  # From error(), the release failed before the restore was confirmed
                self._recovering = False
                raise self._restore_error("the release failed before the restore was confirmed")
            self._recovering = True
            self._pending = submission.submit(types.services.Operation.SNAPSHOT_RECOVER, self._begin_restore)
            return
        if op == types.services.Operation.DELETE:
            return
        if not _ASSIGNING.intersection(self._queue):
            self._park(snapshot)
        api = self.service().provider().api
        try:
            if snapshot not in api.snapshot_names(self._vmid):
                return
            if api.get_state(self._vmid).status.is_stopped():
                api.restore_snapshot(self._vmid, snapshot)
                logger.debug("Restoring %s to its snapshot %s after an error", self._vmid, snapshot)
            else:
                self._warn(f"running after an error: not restored to {snapshot}")
        except lxd_exceptions.LXDError as e:
            self._warn(f"could not restore the snapshot {snapshot} after an error: {e}")

    def _park(self, snapshot: str) -> typing.NoReturn:
        """
        Marks the machine broken after an error while the user has it, and raises. Freed
        unrestored, the next user would get this user's disk or live session. The core only marks
        a failed release as broken, so it is done here. The machine stays out of the pool until
        the service's machines are saved again.
        """
        message = (
            f"{self._vmid} kept out of the pool after an error while in use: restore its snapshot "
            f"{snapshot} in LXD, then save the service's machines to bring it back"
        )
        self.service().mark_machine_broken(self._vmid)
        self.service().do_log(types.log.LogLevel.ERROR, message)
        raise self._restore_error("an error while in use")
