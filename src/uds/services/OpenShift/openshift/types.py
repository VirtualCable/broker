#
# Copyright (c) 2025-2026 Virtual Cable S.L.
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
Author: Janier Rodríguez, jrodriguez at virtualcable dot es
Author: Andres Schumann, aschumann at virtualcable dot es
Author: Adolfo Gómez, dkmaster at dkmon dot com
"""

import collections.abc
import dataclasses
import enum
import logging
import typing

from . import exceptions

logger: logging.Logger = logging.getLogger(__name__)

_MAX_LOGGED_STATE_LENGTH: typing.Final[int] = 32


class State(enum.StrEnum):
    """
    Represents the state of a Openshift vm.
    """

    # Phases
    PENDING = "Pending"
    SCHEDULING = "Scheduling"
    SCHEDULED = "Scheduled"
    RUNNING = "Running"
    SUCCEEDED = "Succeeded"
    FAILED = "Failed"
    UNKNOWN = "Unknown"

    # Statuses (printableStatus)
    STARTING = "Starting"
    STOPPED = "Stopped"
    STOPPING = "Stopping"
    MIGRATING = "Migrating"
    PAUSED = "Paused"
    SUSPENDED = "Suspended"
    RESTORING = "Restoring"
    CLONING = "Cloning"
    ERROR = "Error"
    CRASH_LOOP_BACK_OFF = "CrashLoopBackOff"
    WAITING_FOR_VMI = "WaitingForVMI"
    WAITING_FOR_VOLUME_BIND = "WaitingForVolumeBind"
    WAITING_FOR_NETWORK = "WaitingForNetwork"
    WAITING_FOR_LAUNCHER_POD = "WaitingForLauncherPod"
    WAITING_FOR_IMAGE = "WaitingForImage"
    WAITING_FOR_DATA_VOLUME = "WaitingForDataVolume"
    WAITING_FOR_USER_DATA = "WaitingForUserData"
    WAITING_FOR_CLOUD_INIT = "WaitingForCloudInit"
    WAITING_FOR_GUEST_AGENT = "WaitingForGuestAgent"
    DELETING = "Deleting"
    TERMINATING = "Terminating"
    # printableStatus of KubeVirt VMs (VirtualMachinePrintableStatus in kubevirt.io/api core/v1)
    PROVISIONING = "Provisioning"
    ERROR_UNSCHEDULABLE = "ErrorUnschedulable"
    ERR_IMAGE_PULL = "ErrImagePull"
    IMAGE_PULL_BACK_OFF = "ImagePullBackOff"
    ERROR_PVC_NOT_FOUND = "ErrorPvcNotFound"
    DATA_VOLUME_ERROR = "DataVolumeError"
    ERROR_VM_STATE_IN_USE = "ErrorVMStateInUse"
    WAITING_FOR_VOLUME_BINDING = "WaitingForVolumeBinding"
    WAITING_FOR_RECEIVER = "WaitingForReceiver"
    # Custom/legacy
    NOT_USABLE = "notUsable"
    DENIED = "Denied"
    WARNING = "Warning"

    # Not usable, own state
    # We do not support multinode instances, and will not support them because it's a nonsense for UDS
    # but we will find for sure. We also do not support emtpy instances, so we will not use them

    def is_succeeded(self) -> bool:
        """
        Check if the instance is in a successful state.
        """
        return self == State.SUCCEEDED

    def is_cloneable(self) -> bool:
        """
        Check if the instance is in a state that allows cloning.
        """
        return self in {
            State.RUNNING,
            State.STOPPED,
            State.SUSPENDED,
        }

    def is_cloning(self) -> bool:
        """
        Check if the instance is currently being cloned.
        """
        return self == State.CLONING

    def is_running(self) -> bool:
        """
        Check if the instance is running.
        """
        return self == State.RUNNING

    def is_provisioning(self) -> bool:
        """
        Check if the instance is currently being provisioned.
        """
        # OpenShift does not have a 'PROVISIONING' status; adjust as needed
        return self in {
            State.PENDING,
            State.SCHEDULING,
            State.SCHEDULED,
            State.STARTING,
            State.WAITING_FOR_VMI,
            State.WAITING_FOR_VOLUME_BIND,
            State.WAITING_FOR_NETWORK,
            State.WAITING_FOR_LAUNCHER_POD,
            State.WAITING_FOR_IMAGE,
            State.WAITING_FOR_DATA_VOLUME,
            State.WAITING_FOR_USER_DATA,
            State.WAITING_FOR_CLOUD_INIT,
            State.WAITING_FOR_GUEST_AGENT,
            State.RESTORING,
            State.CLONING,
            State.MIGRATING,
        }

    def is_stopped(self) -> bool:
        """
        Check if the instance is stopped.
        """
        return self == State.STOPPED

    def is_off(self) -> bool:
        """
        Check if the instance is off (stopped or suspended).
        """
        return self in {State.STOPPED, State.SUSPENDED}

    def is_error(self) -> bool:
        """
        Check if the instance is in an error state.
        """
        return self in {
            State.FAILED,
            State.DENIED,
        }

    def is_usable(self) -> bool:
        """
        Check if the instance is usable.
        """
        return self not in (State.NOT_USABLE, State.UNKNOWN)

    def is_selectable(self) -> bool:
        """
        Check if a fixed pool can assign a VM in this state: one that runs, is off, or is moving to one of those.
        Error, paused, provisioning and terminating states are left out: a start would wait for them, and some of
        them never end by themselves.
        """
        return self in {
            State.STOPPED,
            State.SUSPENDED,
            State.RUNNING,
            State.STARTING,
            State.STOPPING,
            State.MIGRATING,
        }

    @staticmethod
    def from_string(state: str) -> "State":
        """
        Convert a string to a OpenshiftState.
        """
        try:
            return State(state)
        except ValueError:
            # Only a plain word is named in the log: any other text could come from the API
            if (
                isinstance(state, str)
                and state.isascii()
                and state.isalpha()
                and len(state) <= _MAX_LOGGED_STATE_LENGTH
            ):
                logger.warning("Unknown instance state reported by the API: %s", state)
            else:
                logger.warning("Unknown instance state reported by the API")
            return State.UNKNOWN


@dataclasses.dataclass
class Interface:
    name: str
    mac_address: str
    ip_address: str

    @staticmethod
    def from_dict(dictionary: collections.abc.MutableMapping[str, typing.Any]) -> "Interface":
        try:
            return Interface(
                name=dictionary.get("interfaceName", ""),
                mac_address=dictionary.get("mac", ""),
                ip_address=dictionary.get("ipAddress", ""),
            )
        except Exception as e:
            logger.error("Error creating Interface from dict (%s)", type(e).__name__)
            raise exceptions.OpenshiftError("Invalid Interface data") from e


@dataclasses.dataclass
class VolumeTemplate:
    name: str
    storage: str

    @staticmethod
    def from_dict(dictionary: collections.abc.MutableMapping[str, typing.Any]) -> "VolumeTemplate":
        try:
            meta = dictionary.get("metadata", {})
            spec = dictionary.get("spec", {})
            storage = spec.get("storage", {})
            resources = storage.get("resources", {})
            requests = resources.get("requests", {})
            return VolumeTemplate(name=meta.get("name", ""), storage=requests.get("storage", ""))
        except Exception as e:
            logger.error("Error creating VolumeTemplate from dict (%s)", type(e).__name__)
            raise exceptions.OpenshiftError("Invalid VolumeTemplate data") from e

    @staticmethod
    def none() -> "VolumeTemplate":
        return VolumeTemplate(name="", storage="")


@dataclasses.dataclass
class DeviceDisk:
    name: str
    boot_order: int

    @staticmethod
    def from_dict(dictionary: collections.abc.MutableMapping[str, typing.Any]) -> "DeviceDisk":
        try:
            return DeviceDisk(
                name=dictionary.get("name", ""),
                boot_order=dictionary.get("bootOrder", 0),
            )
        except Exception as e:
            logger.error("Error creating DeviceDisk from dict (%s)", type(e).__name__)
            raise exceptions.OpenshiftError("Invalid DeviceDisk data") from e


@dataclasses.dataclass
class Volume:
    name: str
    data_volume: str

    @staticmethod
    def from_dict(dictionary: collections.abc.MutableMapping[str, typing.Any]) -> "Volume":
        try:
            dv = dictionary.get("dataVolume", {})
            return Volume(
                name=dictionary.get("name", ""),
                data_volume=dv.get("name", ""),
            )
        except Exception as e:
            logger.error("Error creating Volume from dict (%s)", type(e).__name__)
            raise exceptions.OpenshiftError("Invalid Volume data") from e


@dataclasses.dataclass
class VM:
    name: str
    namespace: str
    uid: str
    status: State
    volume_template: VolumeTemplate
    disks: list[DeviceDisk]
    volumes: list[Volume]
    run_strategy: str = ""
    has_instance: bool = False
    # phase: State = State.UNKNOWN  # Use InstanceStatus for phase

    def validate(self) -> "VM":
        if not self.is_usable():
            raise exceptions.OpenshiftError(f"VM {self.name} is not usable (status: {self.status})")

        return self

    def is_usable(self) -> bool:
        return self.status.is_usable()

    def is_selectable(self) -> bool:
        return self.status.is_selectable()

    def is_running(self) -> bool:
        return self.status.is_running()

    def is_uds_managed(self) -> bool:
        # Clones are named with the basename (UDS and three letters by default, no dash); publications are uds-pub-*.
        # The basename keeps its case, so the prefix is compared ignoring it.
        return self.name[:3].lower() == "uds"

    @staticmethod
    def from_dict(dictionary: collections.abc.MutableMapping[str, typing.Any]) -> "VM":
        try:
            metadata = dictionary.get("metadata", {})
            name, uid = metadata.get("name"), metadata.get("uid")
            if not (isinstance(name, str) and name and isinstance(uid, str) and uid):
                raise exceptions.OpenshiftError("VM without a name or a UID")
            # A missing status is no name the API reported, so the log names no value for it
            status = dictionary.get("status", {}).get("printableStatus", "")
            spec: dict[str, typing.Any] = dictionary.get("spec", {})
            template = spec.get("template", {}).get("spec", {})
            data_volume_templates = spec.get("dataVolumeTemplates") or []
            return VM(
                name=name,
                namespace=metadata.get("namespace", ""),
                uid=uid,
                status=State.from_string(status),
                volume_template=(
                    VolumeTemplate.from_dict(data_volume_templates[0])
                    if data_volume_templates
                    else VolumeTemplate.none()
                ),
                disks=[DeviceDisk.from_dict(disk) for disk in template.get("devices", {}).get("disks", [])],
                volumes=[Volume.from_dict(vol) for vol in template.get("volumes", [])],
                run_strategy=spec.get("runStrategy") or "",
                has_instance="instance" in dictionary,
                # phase=State.from_string(phase_str) if phase_str else State.UNKNOWN,
            )
        except Exception as e:
            logger.error("Error creating Definition from dict (%s)", type(e).__name__)
            raise exceptions.OpenshiftError("Invalid Definition data") from e


POD_NETWORK: typing.Final[str] = "pod"


@dataclasses.dataclass(frozen=True)
class StorageClass:
    name: str
    is_default: bool


@dataclasses.dataclass(frozen=True)
class InstanceType:
    name: str
    cpus: int
    memory: str


@dataclasses.dataclass(frozen=True)
class MachineOptions:
    """
    Per-service overrides for the VMs cloned from the template.
    Empty or zero values keep what the source VM has.
    """

    storage_class: str = ""
    instance_type: str = ""
    cores: int = 0
    memory_mb: int = 0
    network: str = ""  # POD_NETWORK, "namespace/name" of a NetworkAttachmentDefinition, or "" to keep

    def apply_to_vm(self, vm_obj: dict[str, typing.Any]) -> None:
        template_spec = vm_obj["spec"]["template"]["spec"]
        domain = template_spec.setdefault("domain", {})

        if self.instance_type:
            # KubeVirt rejects VMs that set guest cpu/memory together with an instance type
            vm_obj["spec"]["instancetype"] = {
                "kind": "VirtualMachineClusterInstancetype",
                "name": self.instance_type,
            }
            domain.pop("cpu", None)
            domain.pop("memory", None)
            resources = domain.get("resources", {})
            for bound in ("requests", "limits"):
                for resource in ("cpu", "memory"):
                    resources.get(bound, {}).pop(resource, None)
        else:
            if (self.cores or self.memory_mb) and vm_obj["spec"].get("instancetype"):
                raise exceptions.OpenshiftError(
                    f"VM {vm_obj['metadata'].get('name', '')} uses an instance type: "
                    "choose an instance type in the service instead of cores or memory"
                )
            if self.cores:
                domain.setdefault("cpu", {})["cores"] = self.cores
            if self.memory_mb:
                memory = f"{self.memory_mb}Mi"
                domain.setdefault("memory", {})["guest"] = memory
                resources = domain.get("resources", {})
                for bound in ("requests", "limits"):
                    if "memory" in resources.get(bound, {}):
                        resources[bound]["memory"] = memory

        if self.network:
            self._apply_network(template_spec, domain)

    def _apply_network(self, template_spec: dict[str, typing.Any], domain: dict[str, typing.Any]) -> None:
        interfaces = domain.setdefault("devices", {}).setdefault("interfaces", [])
        networks = template_spec.setdefault("networks", [])
        name = interfaces[0]["name"] if interfaces else (networks[0]["name"] if networks else "default")

        if self.network == POD_NETWORK:
            network: dict[str, typing.Any] = {"name": name, "pod": {}}
            interface: dict[str, typing.Any] = {"name": name, "masquerade": {}}
        else:
            # Secondary (multus) networks use bridge binding; masquerade only works on the pod network
            network = {"name": name, "multus": {"networkName": self.network}}
            interface = {"name": name, "bridge": {}}

        if interfaces:
            for binding in ("masquerade", "bridge", "sriov", "passt", "binding"):
                interfaces[0].pop(binding, None)
            interfaces[0].update(interface)
        else:
            interfaces.append(interface)

        replaced = False
        for index, current in enumerate(networks):
            if current.get("name") == name:
                networks[index] = network
                replaced = True
        if not replaced:
            networks.insert(0, network)


# CSI drivers whose clones and snapshots share blocks with the source (copy-on-write).
# Others, like AWS EBS or hostpath, make a full copy for every clone.
COPY_ON_WRITE_PROVISIONERS: typing.Final[tuple[str, ...]] = (
    "rbd.csi.ceph.com",  # Ceph RBD, also OpenShift Data Foundation (openshift-storage.rbd.csi.ceph.com)
    "csi.trident.netapp.io",
    "pxd.portworx.com",
    "csi.vsphere.vmware.com",
    "powerstore.dellemc.com",
    "csi-powermax.dellemc.com",
    "csi.hpe.com",
    "pure-csi",
)


def is_copy_on_write_provisioner(provisioner: str) -> bool:
    return bool(provisioner) and any(
        provisioner == known or provisioner.endswith("." + known) for known in COPY_ON_WRITE_PROVISIONERS
    )


@dataclasses.dataclass(frozen=True)
class StorageInfo:
    storage_class: str
    provisioner: str  # Empty if the storage class cannot be read
    shared: bool  # ReadWriteMany or ReadOnlyMany, so VMs can run on any node

    @property
    def copy_on_write(self) -> bool:
        return is_copy_on_write_provisioner(self.provisioner)


class LinkedCloneMode(enum.StrEnum):
    PERSISTENT = "persistent"
    NON_PERSISTENT = "non_persistent"
