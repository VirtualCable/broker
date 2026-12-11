#
# Copyright (c) 2024 Virtual Cable S.L.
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
#    * Neither the name of Virtual Cable S.L. nor the names of its contributors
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
Author: Adolfo Gómez, dkmaster at dkmon dot com
Author: Andres Schumann, aschumann at virtualcable dot es
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
"""

import logging
import typing

from uds.core import exceptions
from uds.core import types
from uds.core.services.generics.fixed.userservice import FixedUserService
from uds.core.util import autoserializable

from .openshift import consts as opensh_consts
from .openshift import exceptions as opensh_exceptions
from .openshift import types as opensh_types

# Not imported at runtime, just for type checking
if typing.TYPE_CHECKING:
    from . import service_fixed

logger: logging.Logger = logging.getLogger(__name__)


class OpenshiftUserServiceFixed(FixedUserService, autoserializable.AutoSerializable):
    # : Recheck every ten seconds by default (for task methods)
    suggested_delay = 4

    @typing.override
    def service(self) -> "service_fixed.OpenshiftServiceFixed":
        """
        Get the Openshift service.
        """
        return typing.cast("service_fixed.OpenshiftServiceFixed", super().service())

    def _vm(self) -> opensh_types.VM:
        """
        The VM of this assignment. Its name can be taken by another VM after a deletion, so the UID decides.
        """
        if not self._name or not self._vmid:
            raise opensh_exceptions.OpenshiftNotFoundError("No VM assigned")
        try:
            vm = self.service().api.get_vm_info(self._name)
        except opensh_exceptions.OpenshiftError:
            raise
        except Exception as e:
            raise opensh_exceptions.OpenshiftUnreadableError(f"Error reading VM ({type(e).__name__})") from None
        if vm.uid != self._vmid:
            raise opensh_exceptions.OpenshiftNotFoundError(f"VM {self._name} is not {self._vmid} any more")
        return vm

    def _start_if_off(self, vm: opensh_types.VM) -> bool:
        """
        Starts the VM if it is off. Returns False when the start was sent and not confirmed.
        """
        # A VM that is still stopping is left alone: op_start_checker starts it once it is off.
        # A refused start is not an error: the checker reads the state and starts the VM again while it is off.
        if not vm.status.is_off():
            return True
        # An API that gives no answer raises, and the executor retries it: only a refusal returns False
        if self.service().api.start_vm(self._name, uid=self._vmid, retry_when_unanswered=True):
            return True
        logger.warning("Start of VM %s not confirmed, the start checker will read its state", self._name)
        return False

    def _record_refused_start(self) -> int:
        with self.storage.as_dict() as data:
            refused = data.get("refused_starts", 0) + 1
            data["refused_starts"] = refused
        return refused

    def _clear_refused_starts(self) -> None:
        with self.storage.as_dict() as data:
            data.delete("refused_starts")

    @typing.override
    def op_start(self) -> None:
        """
        Start the VM of this assignment, if it is off. A start the API gives no answer to, or that fails on a
        transient error, is left to the start checker. A failure that does not clear fails the start.
        """
        self._clear_refused_starts()
        try:
            self._start_if_off(self._vm())
        except exceptions.services.generics.RetryableError:
            logger.warning("Start of VM %s not confirmed, the start checker will try again", self._name)
        except opensh_exceptions.OpenshiftError as e:
            if not opensh_exceptions.is_transient(e):
                raise
            logger.warning(
                "Could not read VM %s to start it (%s), the start checker will try again", self._name, e
            )

    @typing.override
    def op_stop(self) -> None:
        """
        Stop the VM of this assignment, if it is running. Whatever the API answers, the stop checker reads the
        state and decides: an executor that raises would fail the removal.
        """
        if self._is_stop_left_after_release():
            self._forget_released_vm()
            return
        self._clear_stop_checks()
        try:
            self._stop_if_running()
        except opensh_exceptions.OpenshiftError as e:
            logger.warning("Could not stop VM %s (%s), the stop checker will read its state", self._name, e)

    def _stop_if_running(self) -> None:
        vm = self._vm()
        if vm.status.is_off():
            logger.debug("Machine %s is already stopped", self._name)
            return

        # If vm is running, stop it. A refused stop is not an error: the stop checker reads the state
        logger.debug("Machine %s is running, stopping it", self._name)
        if not self.service().api.stop_vm(self._name, uid=self._vmid):
            logger.warning("Stop of VM %s not confirmed, the stop checker will read its state", self._name)

    # Check methods
    def _check_status(
        self,
        vm: opensh_types.VM,
        *target: opensh_types.State,
        failures: frozenset[opensh_types.State] = frozenset(),
    ) -> types.states.TaskState:
        """
        Checks the status of the vm and returns the appropriate TaskState.
        """
        if vm.status in target:
            return types.states.TaskState.FINISHED
        if vm.status.is_error() or vm.status in failures:
            return self.error(f"VM {self._name} is in error state: {vm.status}")

        return types.states.TaskState.RUNNING

    @typing.override
    def op_start_checker(self) -> types.states.TaskState:
        """
        Checks if machine has started. A start refused for too many checks in a row fails the assignment.
        """
        try:
            return self._check_start()
        except exceptions.services.generics.RetryableError:
            # An answer the API never gave is not a refusal, so it breaks the run of refusals
            self._clear_refused_starts()
            raise
        except opensh_exceptions.OpenshiftError as e:
            if not opensh_exceptions.is_transient(e):
                raise
            # A failure that clears by itself is not a refusal either, and breaks the run the same way
            self._clear_refused_starts()
            return types.states.TaskState.RUNNING

    def _check_start(self) -> types.states.TaskState:
        vm = self._vm()
        # A VM already set to Always is starting, even while its status lags: nothing is sent to it
        if vm.run_strategy == "Always" or self._start_if_off(vm):
            self._clear_refused_starts()
        elif self._record_refused_start() >= opensh_consts.MAX_REFUSED_STARTS:
            # The refused start may have landed while its answer was lost. The status lags the runStrategy,
            # so a VM still shown as stopped with runStrategy Always is starting, not refusing
            vm = self._vm()
            if vm.status.is_off() and vm.run_strategy != "Always":
                return self.error(
                    f"VM {self._name} refused to start {opensh_consts.MAX_REFUSED_STARTS} times in a row"
                )
            # Starting, running or still stopping is no refusal: the run starts again
            self._clear_refused_starts()
        # Running with runStrategy Halted is still stopping, not started, also when read again after a refusal
        if vm.run_strategy == "Halted" and vm.status == opensh_types.State.RUNNING:
            return types.states.TaskState.RUNNING
        return self._check_status(vm, opensh_types.State.RUNNING, failures=opensh_consts.START_FAILURE_STATES)

    @typing.override
    def op_stop_checker(self) -> types.states.TaskState:
        """
        Checks if machine has stoped
        """
        if self._is_stop_left_after_release():
            self._forget_released_vm()
            return types.states.TaskState.FINISHED
        if self._is_held_for_removal():
            return self._check_stop_before_release()
        return self._check_stop(self._vm())

    def _check_stop(self, vm: opensh_types.VM) -> types.states.TaskState:
        # KubeVirt reports a DataVolume error before Stopped, even for a halted VM without instance
        halted = vm.run_strategy == "Halted" and not vm.has_instance
        if vm.status == opensh_types.State.DATA_VOLUME_ERROR and halted:
            return types.states.TaskState.FINISHED
        return self._check_status(vm, opensh_types.State.STOPPED, opensh_types.State.SUSPENDED)

    def _check_stop_before_release(self) -> types.states.TaskState:
        """
        The stop before the release never fails the removal: an error would keep the VM assigned, also with
        keep on error, so a VM that does not stop in time, fails or cannot be read for good is released as it is.
        """
        if self._record_stop_check() >= self.max_state_checks:
            logger.warning("VM %s did not stop in time, releasing it", self._name)
            return types.states.TaskState.FINISHED
        try:
            vm = self._vm()
            if vm.status.is_error():
                logger.warning("VM %s is in error state %s, releasing it", self._name, vm.status)
                return types.states.TaskState.FINISHED
            # Still this assignment's VM, so a stop that is not answered is safe to send again. With the flag an
            # unanswered stop raises, so False is a refusal, and a VM refused for too long is released anyway
            if vm.run_strategy != "Halted" and not vm.status.is_off():
                if self.service().api.stop_vm(self._name, uid=self._vmid, retry_when_unanswered=True):
                    self._clear_refused_stops()
                elif self._record_refused_stop() >= opensh_consts.MAX_REFUSED_STOPS:
                    logger.warning("VM %s keeps refusing the stop, releasing it", self._name)
                    return types.states.TaskState.FINISHED
            else:
                self._clear_refused_stops()
        except exceptions.services.generics.RetryableError:
            self._clear_refused_stops()
            raise
        except opensh_exceptions.OpenshiftError as e:
            if not opensh_exceptions.is_transient(e):
                logger.warning("Could not stop VM %s (%s), releasing it", self._name, e)
                return types.states.TaskState.FINISHED
            # The VM may still run, so the stop keeps waiting. An answer that never came breaks the run of refusals
            self._clear_refused_stops()
            return types.states.TaskState.RUNNING
        return self._check_stop(vm)

    def _is_held_for_removal(self) -> bool:
        return types.services.Operation.DELETE in self._queue

    def _is_stop_left_after_release(self) -> bool:
        # Queues saved by the previous version stop the VM after its DELETE, when it may be another user's
        stopping = self._current_op() in (types.services.Operation.STOP, types.services.Operation.SHUTDOWN)
        queued_by_snapshot = types.services.Operation.SNAPSHOT_RECOVER in self._queue
        return stopping and queued_by_snapshot and not self._is_held_for_removal()

    def _forget_released_vm(self) -> None:
        self._vmid = ""

    def _record_stop_check(self) -> int:
        with self.storage.as_dict() as data:
            checks = data.get("stop_checks", 0) + 1
            data["stop_checks"] = checks
        return checks

    def _clear_stop_checks(self) -> None:
        with self.storage.as_dict() as data:
            data.delete("stop_checks")
            data.delete("refused_stops")

    def _record_refused_stop(self) -> int:
        with self.storage.as_dict() as data:
            refused = data.get("refused_stops", 0) + 1
            data["refused_stops"] = refused
        return refused

    def _clear_refused_stops(self) -> None:
        with self.storage.as_dict() as data:
            data.delete("refused_stops")

    @typing.override
    def destroy(self) -> types.states.TaskState:
        # A removal begins again from its first operation, also when a cancel repeats it. A flag left by a stop
        # that did not finish would release the VM while it still runs
        self._clear_stop_before_release()
        return super().destroy()

    @typing.override
    def op_delete(self) -> None:
        """
        Releases the VM. With on_logout set to stop, a running VM is stopped before it is released: the stop
        is queued in front of this operation, so the VM stays assigned to this assignment while it stops. The
        release goes on once the VM is off, or once the stop gives up.
        """
        if not self._stop_before_release_queued():
            self._queue_stop_before_release()
        # The stop is queued in front of this operation, which runs again once the stop is over
        if self._current_op() != types.services.Operation.DELETE:
            return
        self._clear_stop_before_release()
        super().op_delete()
        # Released, the VM is no longer this assignment's: the snapshot step that follows must not stop it
        self._vmid = ""

    def _queue_stop_before_release(self) -> None:
        try:
            self.service().snapshot_recovery(userservice_instance=self)
        except (exceptions.services.generics.RetryableError, opensh_exceptions.OpenshiftError) as e:
            # Unread, the VM may be running: the stop checker reads it again and releases it when that cannot be done
            logger.warning("Could not read VM %s before releasing it (%s)", self._name, e)
            self._queue[0:0] = [types.services.Operation.NOP, types.services.Operation.SHUTDOWN]
        if self._current_op() != types.services.Operation.DELETE:
            with self.storage.as_dict() as data:
                data["stop_before_release"] = True

    def _stop_before_release_queued(self) -> bool:
        with self.storage.as_dict() as data:
            return bool(data.get("stop_before_release", False))

    def _clear_stop_before_release(self) -> None:
        with self.storage.as_dict() as data:
            data.delete("stop_before_release")

    @typing.override
    def op_deleted_checker(self) -> types.states.TaskState:
        """
        The VM was released by the delete operation. Clearing its UID also covers an operation saved before
        the release, so the snapshot step that follows does not read the released VM again.
        """
        self._vmid = ""
        return types.states.TaskState.FINISHED
