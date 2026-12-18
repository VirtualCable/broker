#
# Copyright (c) 2025 Virtual Cable S.L.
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
"""

import collections.abc
import logging
import typing
import urllib.parse

import requests

from uds.core.util import security
from uds.core.util.cache import Cache
from uds.core.util.decorators import cached

from . import consts
from . import exceptions
from . import types

logger: logging.Logger = logging.getLogger(__name__)


def _status_message(response: requests.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return ""
    message = data.get("message") if isinstance(data, dict) else None
    return message[: consts.MAX_STATUS_MESSAGE_LENGTH] if isinstance(message, str) else ""


def cache_key_helper(obj: "OpenshiftClient") -> str:
    return obj.cache_key()


# The API answered and refused the request. Any other OpenshiftError means the API gave no answer
_REFUSALS: typing.Final[tuple[type[exceptions.OpenshiftError], ...]] = (
    exceptions.OpenshiftRefusedError,
    exceptions.OpenshiftAuthError,
    exceptions.OpenshiftPermissionError,
    exceptions.OpenshiftNotFoundError,
)


def _is_refusal(error: Exception) -> bool:
    # An OAuth server that fails has not answered the request
    return isinstance(error, _REFUSALS) and not isinstance(error, exceptions.OpenshiftOAuthUnavailableError)


def _raise_if_unanswered(error: Exception, retry_when_unanswered: bool) -> None:
    """
    With retry_when_unanswered, a request the API gave no answer to raises a retryable connection error,
    so the caller waits for the API instead of taking the silence for a refusal.
    """
    if retry_when_unanswered and isinstance(error, exceptions.OpenshiftError) and not _is_refusal(error):
        raise exceptions.OpenshiftConnectionError(f"The API gave no answer: {error}") from error


def _has_run_strategy(vm_obj: dict[str, typing.Any], uid: str | None, run_strategy: str) -> bool:
    same_vm = (vm_obj.get("metadata") or {}).get("uid") == uid
    return same_vm and vm_obj["spec"].get("runStrategy") == run_strategy


def _controlled_by(instance: dict[str, typing.Any], vm_name: str, uid: str) -> bool:
    """
    KubeVirt sets the VM as the controller of the instances it starts.
    """
    if not vm_name or not uid:
        return False
    references: list[dict[str, typing.Any]] = instance.get("metadata", {}).get("ownerReferences", [])
    return any(
        ref.get("controller") is True
        and ref.get("apiVersion", "").partition("/")[0] == "kubevirt.io"
        and ref.get("kind") == "VirtualMachine"
        and ref.get("name") == vm_name
        and ref.get("uid") == uid
        for ref in references
    )


class OpenshiftClient:
    _cluster_url: str
    _api_url: str
    _username: str
    _password: str
    _namespace: str
    _verify_ssl: bool
    _timeout: int

    _session: requests.Session | None = None

    cache: "Cache | None"

    def __init__(
        self,
        cluster_url: str,
        api_url: str,
        username: str,
        password: str,
        namespace: str = "default",
        timeout: int = 5,
        verify_ssl: bool = False,
        cache: "Cache | None" = None,
    ) -> None:
        self._cluster_url = cluster_url
        self._api_url = api_url
        self._username: str = username
        self._password: str = password
        self._namespace: str = namespace

        self._verify_ssl: bool = verify_ssl
        self._timeout: int = timeout

        self.cache = cache

        self._access_token = ""

    @property
    def session(self) -> requests.Session:
        return self.connect()

    def cache_key(self) -> str:
        """
        Identity of the connection parameters. Any change here must invalidate both the cached
        client on the provider and any data cached through the `cached` decorator.
        Password is deliberately excluded, it does not change what data we see.
        """
        return f"{self._cluster_url}|{self._api_url}|{self._username}|{self._namespace}"

    def get_token(self) -> str | None:
        try:
            url = f"{self._cluster_url}/oauth/authorize?client_id=openshift-challenging-client&response_type=token"
            r = security.secure_requests_session(verify=self._verify_ssl).get(
                url,
                auth=(self._username, self._password),
                timeout=15,
                allow_redirects=False,
            )
            if r.status_code not in (301, 302, 303, 307, 308):
                message = f"Unexpected response status while fetching token: {r.status_code}"
                # A 401 or 403 rejects the credentials; any other status means the OAuth server did not serve a token
                if r.status_code in (401, 403):
                    raise exceptions.OpenshiftAuthError(message)
                raise exceptions.OpenshiftOAuthUnavailableError(message)
            location = r.headers.get("Location", "")
            parsed = urllib.parse.urlparse(location)
            params = urllib.parse.parse_qs(parsed.fragment) or urllib.parse.parse_qs(parsed.query)
            token = params.get("access_token", [None])[0]
            if not token:
                raise exceptions.OpenshiftOAuthUnavailableError("access_token not found in redirect Location")
            return token
        except exceptions.OpenshiftError:
            raise
        except Exception as ex:
            logger.error("Could not obtain token (%s)", type(ex).__name__)
            raise exceptions.OpenshiftConnectionError(f"Cannot get the token from the API: {ex}") from ex

    def connect(self, force: bool = False) -> requests.Session:
        # Note: Every access to a Openshit isntantiates this class again
        # So no need to keep the "validity" in class, as it will be ALWAY
        # cleaned soon
        self._access_token = self.get_token() or ""
        session = self._session = security.secure_requests_session(verify=self._verify_ssl)
        session.headers.update(
            {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._access_token}",
            }
        )
        return session

    def get_api_url(self, path: str, *parameters: tuple[str, str]) -> str:
        url = self._api_url + path
        if parameters:
            url += "?" + urllib.parse.urlencode(parameters, doseq=True, safe="[]")
        return url

    def do_request(
        self,
        method: typing.Literal["GET", "POST", "PUT", "DELETE"],
        path: str,
        *parameters: tuple[str, str],
        data: typing.Any = None,
        check_for_success: bool = False,
    ) -> typing.Any:
        # The body is not logged: VM manifests can carry cloud-init secrets
        logger.debug(
            "Requesting %s %s with parameters %s",
            method.upper(),
            path,
            parameters,
        )
        try:
            match method:
                case "GET":
                    response = self.session.get(
                        self.get_api_url(path, *parameters),
                        timeout=self._timeout,
                    )
                case "POST":
                    response = self.session.post(
                        self.get_api_url(path, *parameters),
                        json=data,
                        timeout=self._timeout,
                    )
                case "PUT":
                    response = self.session.put(
                        self.get_api_url(path, *parameters),
                        json=data,
                        timeout=self._timeout,
                    )
                case "DELETE":
                    response = self.session.delete(
                        self.get_api_url(path, *parameters),
                        json=data,
                        timeout=self._timeout,
                    )
                case _:
                    raise ValueError(f"Unsupported HTTP method: {method}")
        except requests.ConnectionError as e:
            raise exceptions.OpenshiftConnectionError(f"Cannot connect to the API: {e}") from e
        except requests.RequestException as e:
            raise exceptions.OpenshiftError(f"Error during request: {e}") from e
        logger.debug("Request result to %s: %s", path, response.status_code)

        if not response.ok:
            if response.status_code == 401:
                # Unauthorized, try to refresh the token
                logger.debug("Unauthorized request, refreshing token")
                self._session = None
                raise exceptions.OpenshiftAuthError(
                    "Unauthorized request, please check your credentials or token expiry"
                )
            elif response.status_code == 403:
                # Forbidden, user does not have permissions
                logger.debug("Forbidden request, check your permissions")
                raise exceptions.OpenshiftPermissionError("Forbidden request, please check your permissions")
            elif response.status_code == 404:
                # Not found, resource does not exist
                logger.debug("Resource not found: %s", path)
                raise exceptions.OpenshiftNotFoundError(f"Resource not found: {path}")

            # Only the Status message goes on: the rest of an error body can echo a manifest with cloud-init secrets
            error_message = f"Error on request {method.upper()} {path}: {response.status_code}"
            logger.debug(error_message)
            status_message = _status_message(response)
            if status_message:
                error_message += f": {status_message}"
            if response.status_code == 409:
                raise exceptions.OpenshiftConflictError(error_message)
            # Timeouts and throttling are transient: the API did not refuse the request
            if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
                raise exceptions.OpenshiftRefusedError(error_message)
            raise exceptions.OpenshiftError(error_message)

        try:
            data = response.json()
        except Exception as e:
            error_message = f"Error parsing JSON response from {method.upper()} {path} ({type(e).__name__})"
            logger.debug(error_message)
            raise exceptions.OpenshiftError(error_message) from None

        if check_for_success and not data.get("success", False):
            error_message = f"Error on request {method.upper()} {path}: {data.get('error', 'Unknown error')}"
            logger.debug(error_message)
            raise exceptions.OpenshiftError(error_message)

        return data

    def do_paginated_request(
        self,
        method: typing.Literal["GET", "POST", "PUT", "DELETE"],
        path: str,
        key: str,
        *parameters: tuple[str, str],
        data: typing.Any = None,
    ) -> collections.abc.Iterator[typing.Any]:
        """
        Make a paginated request to the Openshift API.
        Args:
            method (str): HTTP method to use (GET, POST, PUT, DELETE)
            path (str): API endpoint path
            *parameters: Additional parameters to include in the request
            data (Any): Data to send with the request (for POST/PUT)
        Yields:
            typing.Any: The JSON response from each page of the request

        Note:
            The responses has also the "meta" key, which contains pagination information:
            offset: int64
            max: int64
            size: int64
            total: int64

            This information is used to determine if there are more pages to fetch.
            If not present, we try our best by counting the number of items returned
            and comparing it with the items requested per page (consts.MAX_ITEMS_PER_REQUEST).
        """
        offset = 0
        while True:
            params: list[tuple[str, str]] = [i for i in parameters] + [
                ("max", str(consts.MAX_ITEMS_PER_REQUEST)),
                ("offset", str(offset)),
            ]
            response = self.do_request(method, path, *params, data=data)
            data = response.get(key, [])
            yield from data

            # Checke meta information to see if we have more pages
            meta = response.get("meta", {})
            if not meta:  # Do our best to avoid errors if meta is not present
                # Check if we have more pages
                if len(data) < consts.MAX_ITEMS_PER_REQUEST:
                    break
            elif meta.get("offset", 0) + meta.get("size", 0) >= meta.get("total", 0):
                # No more pages, as offset is greater than or equal to total
                break

            offset += consts.MAX_ITEMS_PER_REQUEST

    # * --- OpenShift resource Methods ---*

    def get_vm_info(self, vm_name: str) -> types.VM:
        """
        Get VM information by name.
        Returns the VM object if found, else None.
        """
        response: dict[str, typing.Any] = self.do_request(
            "GET", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{vm_name}"
        )
        if not isinstance(response, dict):
            raise exceptions.OpenshiftError(f"The API answered VM {vm_name} without an object")

        try:
            response["instance"] = self.do_request(
                "GET", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachineinstances/{vm_name}"
            )
        except exceptions.OpenshiftNotFoundError:
            pass  # If the VMInstance is not found, we can still return the VM info

        # logger.debug(f"VM info for '{vm_name}': {response}")
        return types.VM.from_dict(response)

    def get_vm_interfaces(self, vm_name: str, uid: str | None = None) -> list[types.Interface]:
        """
        Get the interfaces of a VM by name.
        With uid, the instance must be controlled by the VM with that UID: names can be reused by new VMs.
        Returns a list of Interface objects.
        """
        try:
            instance = self.do_request(
                "GET",
                f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachineinstances/{vm_name}",
            )
        except exceptions.OpenshiftNotFoundError:
            return []  # If the VMInstance is not found, return an empty list

        if uid is not None and not _controlled_by(instance, vm_name, uid):
            raise exceptions.OpenshiftNotFoundError(f"The instance of VM {vm_name} is not from {uid}")

        interfaces = instance.get("status", {}).get("interfaces", [])
        return [types.Interface.from_dict(iface) for iface in interfaces]

    def get_vm_pvc_or_dv_name(self, vm_name: str) -> tuple[str, str]:
        """
        Returns the name of the PVC or DataVolume used by the VM.
        """
        path = f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{vm_name}"
        response = self.do_request("GET", path)
        volumes = response.get("spec", {}).get("template", {}).get("spec", {}).get("volumes", [])
        for vol in volumes:
            pvc = vol.get("persistentVolumeClaim")
            if pvc:
                return pvc.get("claimName"), "pvc"
            dv = vol.get("dataVolume")
            if dv:
                return dv.get("name"), "dv"
        raise Exception(f"No PVC or DataVolume found in VM {vm_name}")

    def get_datavolume_phase(self, datavolume_name: str) -> types.State:
        """
        Get the phase of a DataVolume.
        Returns the phase as a VMStatus.
        """
        path = f"/apis/cdi.kubevirt.io/v1beta1/namespaces/{self._namespace}/datavolumes/{datavolume_name}"
        try:
            response = self.do_request("GET", path)
            return types.State.from_string(response.get("status", {}).get("phase", ""))
        except exceptions.OpenshiftNotFoundError:
            return types.State.ERROR

    def get_datavolume_size(self, datavolume_name: str) -> str:
        """
        Get the size of a DataVolume.
        Returns the size as a string.
        """
        path = f"/apis/cdi.kubevirt.io/v1beta1/namespaces/{self._namespace}/datavolumes/{datavolume_name}"
        response = self.do_request("GET", path)
        size = response.get("status", {}).get("amount", None)
        if size:
            return size
        return (
            response.get("spec", {}).get("pvc", {}).get("resources", {}).get("requests", {}).get("storage")
            or ""
        )

    def get_pvc_size(self, pvc_name: str) -> str:
        """
        Get the size of a PVC.
        Returns the size as a string.
        """
        path = f"/api/v1/namespaces/{self._namespace}/persistentvolumeclaims/{pvc_name}"
        response = self.do_request("GET", path)
        requested = response.get("spec", {}).get("resources", {}).get("requests", {}).get("storage")
        if requested:
            return requested
        capacity = response.get("status", {}).get("capacity", {}).get("storage")
        if capacity:
            return capacity
        raise Exception(f"Could not get the size of PVC {pvc_name}")

    def get_pvc_storage_class_and_volume_mode(self, source_pvc_name: str) -> tuple[str | None, str | None]:
        # Get the storageClassName and volumeMode of the source PVC
        path = f"/api/v1/namespaces/{self._namespace}/persistentvolumeclaims/{source_pvc_name}"
        response = self.do_request("GET", path)
        source_storage_class = response.get("spec", {}).get("storageClassName", None)
        source_volume_mode = response.get("spec", {}).get("volumeMode", None)
        return source_storage_class, source_volume_mode

    def clone_pvc_with_datavolume(
        self,
        source_pvc_name: str,
        cloned_pvc_name: str,
        storage_class: str,
        storage_size: str,
        access_modes: list[str] | None = None,
    ) -> None:
        """
        Clone a PVC using a DataVolume.
        Returns True if the DataVolume was created successfully, else False.
        """
        path = f"/apis/cdi.kubevirt.io/v1beta1/namespaces/{self._namespace}/datavolumes"
        body: dict[str, typing.Any] = {
            "apiVersion": "cdi.kubevirt.io/v1beta1",
            "kind": "DataVolume",
            "metadata": {"name": cloned_pvc_name, "namespace": self._namespace},
            "spec": {
                "source": {"pvc": {"name": source_pvc_name, "namespace": self._namespace}},
                "pvc": {
                    "accessModes": access_modes or ["ReadWriteOnce"],
                    "resources": {"requests": {"storage": storage_size}},
                    "storageClassName": storage_class,
                },
            },
        }
        try:
            self.do_request("POST", path, data=body)
            logger.info(f"DataVolume '{cloned_pvc_name}' created successfully")
        except Exception as e:
            logger.error("Failed to create DataVolume: %s", e)
            raise exceptions.OpenshiftError(f"Failed to create DataVolume: {e}")

    def create_vm_from_pvc(
        self,
        source_vm_name: str,
        new_vm_name: str,
        new_dv_name: str,
        source_pvc_name: str,
        options: types.MachineOptions | None = None,
    ) -> None:
        """
        Create a new VM from a cloned PVC using DataVolumeTemplates.
        Returns True if the VM was created successfully, else False.
        """
        options = options or types.MachineOptions()
        path = f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{source_vm_name}"
        vm_obj = self.do_request("GET", path)

        vm_obj["metadata"]["name"] = new_vm_name

        for k in ["resourceVersion", "uid", "selfLink"]:
            vm_obj["metadata"].pop(k, None)
        vm_obj.pop("status", None)

        vm_obj["spec"].pop("running", None)
        vm_obj["spec"]["runStrategy"] = "Always"

        for vol in vm_obj["spec"]["template"]["spec"]["volumes"]:
            if "dataVolume" in vol:
                vol["dataVolume"]["name"] = new_dv_name
            elif "persistentVolumeClaim" in vol:
                vol["persistentVolumeClaim"]["claimName"] = new_dv_name

        # Use the source PVC size and volumeMode for the new DataVolumeTemplate
        pvc_size = self.get_pvc_size(source_pvc_name)

        source_storage_class, source_volume_mode = self.get_pvc_storage_class_and_volume_mode(source_pvc_name)

        access_modes = self._access_modes_for_vm(source_vm_name, vm_obj)

        pvc_spec = {
            "accessModes": access_modes,
            "resources": {"requests": {"storage": pvc_size}},
            "storageClassName": options.storage_class or source_storage_class,
        }
        # The source volumeMode may not be valid on another class. With the "storage" API
        # (instead of "pvc") CDI fills the missing volumeMode from the class StorageProfile.
        volume_key = "storage" if options.storage_class else "pvc"
        if source_volume_mode and not options.storage_class:
            pvc_spec["volumeMode"] = source_volume_mode
        vm_obj["spec"]["dataVolumeTemplates"] = [
            {
                "metadata": {"name": new_dv_name},
                "spec": {
                    "source": {"pvc": {"name": source_pvc_name}},
                    volume_key: pvc_spec,
                },
            }
        ]

        options.apply_to_vm(vm_obj)

        interfaces = (
            vm_obj.get("spec", {})
            .get("template", {})
            .get("spec", {})
            .get("domain", {})
            .get("devices", {})
            .get("interfaces", [])
        )
        for iface in interfaces:
            iface.pop("macAddress", None)

        logger.info(f"Creating VM '{new_vm_name}' from cloned PVC '{new_dv_name}'.")
        # logger.info(f"VM Object: {vm_obj}")

        create_path = f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines"
        self.do_request("POST", create_path, data=vm_obj)

    def get_vm_storage_info(self, vm_name: str) -> types.StorageInfo:
        """Storage class, provisioner and sharing of the first disk of a VM."""
        pvc_name, _vol_type = self.get_vm_pvc_or_dv_name(vm_name)
        pvc = self.do_request("GET", f"/api/v1/namespaces/{self._namespace}/persistentvolumeclaims/{pvc_name}")
        storage_class = pvc.get("spec", {}).get("storageClassName") or ""
        access_modes = pvc.get("spec", {}).get("accessModes", [])
        provisioner = ""
        if storage_class:
            try:
                provisioner = self.do_request(
                    "GET", f"/apis/storage.k8s.io/v1/storageclasses/{storage_class}"
                ).get("provisioner", "")
            except (exceptions.OpenshiftPermissionError, exceptions.OpenshiftNotFoundError) as e:
                logger.debug("Could not read storage class %s: %s", storage_class, e)
        return types.StorageInfo(
            storage_class=storage_class,
            provisioner=provisioner,
            shared=any(mode in ("ReadWriteMany", "ReadOnlyMany") for mode in access_modes),
        )

    def create_ephemeral_vm(
        self,
        source_vm_name: str,
        new_vm_name: str,
        source_pvc_name: str,
        options: types.MachineOptions | None = None,
    ) -> None:
        """
        Create a VM whose disk is an ephemeral copy-on-write layer over ``source_pvc_name``.
        KubeVirt keeps the layer in the virt-launcher pod: it survives a reboot from the guest,
        but is discarded when the VM is stopped.
        """
        options = options or types.MachineOptions()
        vm_obj = self.do_request(
            "GET", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{source_vm_name}"
        )

        vm_obj["metadata"] = {
            "name": new_vm_name,
            "namespace": self._namespace,
            "labels": vm_obj["metadata"].get("labels", {}),
        }
        vm_obj.pop("status", None)
        vm_obj["spec"].pop("running", None)
        vm_obj["spec"].pop("dataVolumeTemplates", None)
        vm_obj["spec"]["runStrategy"] = "Always"

        template_spec: dict[str, typing.Any] = vm_obj["spec"]["template"]["spec"]
        volumes: list[dict[str, typing.Any]] = template_spec.get("volumes", [])
        persistent_disks = [
            vol["name"] for vol in volumes if "dataVolume" in vol or "persistentVolumeClaim" in vol
        ]
        if len(persistent_disks) > 1:
            raise exceptions.OpenshiftError(
                f"VM {source_vm_name} has {len(persistent_disks)} persistent disks ({', '.join(persistent_disks)}): "
                "non persistent linked clones only support templates with one disk"
            )
        for vol in volumes:
            data_volume: dict[str, typing.Any] = vol.get("dataVolume") or {}
            pvc: dict[str, typing.Any] = vol.get("persistentVolumeClaim") or {}
            if source_pvc_name in (data_volume.get("name"), pvc.get("claimName")):
                vol.pop("dataVolume", None)
                vol.pop("persistentVolumeClaim", None)
                vol["ephemeral"] = {"persistentVolumeClaim": {"claimName": source_pvc_name, "readOnly": True}}

        for iface in template_spec.get("domain", {}).get("devices", {}).get("interfaces", []):
            iface.pop("macAddress", None)

        options.apply_to_vm(vm_obj)

        logger.info("Creating ephemeral VM '%s' over PVC '%s'.", new_vm_name, source_pvc_name)
        self.do_request(
            "POST", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines", data=vm_obj
        )

    def list_ephemeral_vms_using_pvc(self, pvc_name: str) -> list[str]:
        """Names of the VMs whose ephemeral disk is backed by ``pvc_name``."""
        response = self.do_request("GET", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines")
        users: list[str] = []
        for vm in response.get("items", []):
            volumes: list[dict[str, typing.Any]] = (
                vm.get("spec", {}).get("template", {}).get("spec", {}).get("volumes", [])
            )
            for vol in volumes:
                ephemeral: dict[str, typing.Any] = vol.get("ephemeral") or {}
                claim: dict[str, typing.Any] = ephemeral.get("persistentVolumeClaim") or {}
                if claim.get("claimName") == pvc_name:
                    users.append(vm["metadata"]["name"])
                    break
        return users

    def delete_vm(self, vm_name: str) -> bool:
        """
        Delete a VM by name.
        Returns True if the VM was deleted successfully, else False.
        Treats 404 (not found) as success (idempotent delete).
        """
        from . import exceptions as oshift_exceptions

        try:
            path = f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{vm_name}"
            self.do_request("DELETE", path)
        except oshift_exceptions.OpenshiftNotFoundError:
            logger.info(f"VM {vm_name} not found when deleting, treating as already deleted.")
            return True
        except Exception as e:
            logger.error(f"Error deleting VM: {e}")
            return False

        # Delete persistent volume
        pv_path = "/api/v1/persistentvolumes"
        try:
            pvs_resp = self.do_request("GET", pv_path)
            if pvs_resp.get("items", []):
                for pv in pvs_resp.get("items", []):
                    claim_ref = pv.get("spec", {}).get("claimRef", {})
                    # Retain volumes keep their data on purpose, so only Delete-policy volumes are removed here
                    if (
                        claim_ref.get("name") == f"{vm_name}-disk"
                        and claim_ref.get("namespace") == self._namespace
                        and pv.get("status", {}).get("phase") == "Released"
                        and pv.get("spec", {}).get("persistentVolumeReclaimPolicy") == "Delete"
                    ):
                        metadata = pv.get("metadata", {})
                        pv_name = metadata.get("name")
                        uid, version = metadata.get("uid"), metadata.get("resourceVersion")
                        if not pv_name or not uid or not version:
                            logger.warning(f"PV {pv_name} has no name, uid or resourceVersion, not deleting it")
                            continue
                        # Only the listed version is deleted: the API refuses it if the volume changed
                        delete_options = {
                            "apiVersion": "v1",
                            "kind": "DeleteOptions",
                            "preconditions": {"uid": uid, "resourceVersion": version},
                        }
                        try:
                            self.do_request(
                                "DELETE", f"/api/v1/persistentvolumes/{pv_name}", data=delete_options
                            )
                        except oshift_exceptions.OpenshiftNotFoundError:
                            logger.info(f"PV {pv_name} not found when deleting, treating as already deleted.")
                        except oshift_exceptions.OpenshiftError as e:
                            logger.warning(f"PV {pv_name} was not deleted: {e}")
        except Exception as e:
            logger.warning(f"Could not delete associated PV for VM {vm_name}: {e}")

        return True

    def _set_run_strategy(
        self, vm_name: str, run_strategy: str, uid: str | None, *, retry_when_unanswered: bool = False
    ) -> bool:
        """
        Sets runStrategy of a VM. With uid, only the VM that still has that UID is changed.
        A refused write means the VM changed after it was read: it is read again, and the write is skipped
        if the strategy is already set, or sent again otherwise.
        Returns True if the VM has the requested strategy, else False.
        """
        path = f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{vm_name}"
        pinned_uid = uid
        for _ in range(consts.MAX_UPDATE_ATTEMPTS):
            try:
                vm_obj = self._read_vm(path)
                current_uid = (vm_obj.get("metadata") or {}).get("uid")
                current_strategy = vm_obj["spec"].get("runStrategy")
            except Exception as e:
                _raise_if_unanswered(e, retry_when_unanswered)
                logger.error(f"Could not get source VM: {e}")
                return False
            # Without a UID from the caller, the first read decides which VM is changed
            if not current_uid or (pinned_uid is not None and current_uid != pinned_uid):
                logger.error(f"VM {vm_name} has no UID or is not the VM that was read, not changing it")
                return False
            pinned_uid = current_uid
            if current_strategy == run_strategy:
                return True

            # The legacy spec.running cannot be sent together with runStrategy
            vm_obj["spec"].pop("running", None)
            vm_obj["spec"]["runStrategy"] = run_strategy
            try:
                self._request_vm("PUT", path, data=vm_obj)
                logger.info(f"VM {vm_name} runStrategy set to {run_strategy}")
                return True
            except exceptions.OpenshiftConflictError:
                continue
            except Exception as e:
                _raise_if_unanswered(e, retry_when_unanswered)
                logger.info(f"Error setting runStrategy {run_strategy} on VM {vm_name}: {e}")
                if retry_when_unanswered and _is_refusal(e):
                    # A refused write did not land, so there is nothing to read back
                    return False
                return self._write_landed(path, pinned_uid, run_strategy, retry_when_unanswered)

        try:
            vm_obj = self._read_vm(path)
        except Exception as e:
            # A refused read is a refusal, as in the loop: only the same VM read without the strategy is contention
            logger.error("Could not read VM %s after the conflicts (%s)", vm_name, type(e).__name__)
            _raise_if_unanswered(e, retry_when_unanswered)
            return False
        if _has_run_strategy(vm_obj, pinned_uid, run_strategy):
            return True
        if (vm_obj.get("metadata") or {}).get("uid") != pinned_uid:
            logger.error(f"VM {vm_name} is not the VM that was read, not changing it")
            return False
        logger.error(f"VM {vm_name} kept changing, runStrategy {run_strategy} not set")
        if retry_when_unanswered:
            raise exceptions.OpenshiftConnectionError(f"VM {vm_name} kept changing")
        return False

    def _request_vm(
        self, method: typing.Literal["GET", "PUT"], path: str, data: dict[str, typing.Any] | None = None
    ) -> typing.Any:
        """
        A failure outside requests gives no readable answer: it is an OpenshiftError that only names the
        exception type, so a fixed start does not take it for a refusal.
        """
        try:
            return self.do_request(method, path, data=data)
        except exceptions.OpenshiftError:
            raise
        except Exception as e:
            raise exceptions.OpenshiftError(f"Error during request ({type(e).__name__})") from None

    def _read_vm(self, path: str) -> dict[str, typing.Any]:
        """
        Reads a VM. An answer without a spec or a uid is an error of the answer, not a VM with no runStrategy.
        """
        vm_obj = self._request_vm("GET", path)
        if not isinstance(vm_obj, dict) or not isinstance(vm_obj.get("spec"), dict):
            raise exceptions.OpenshiftError(f"The answer for {path} is not a VM")
        metadata = vm_obj.get("metadata") or {}
        uid = metadata.get("uid") if isinstance(metadata, dict) else None
        if not isinstance(uid, str) or not uid:
            raise exceptions.OpenshiftError(f"The answer for {path} has no VM uid")
        return vm_obj

    def _write_landed(self, path: str, uid: str | None, run_strategy: str, retry_when_unanswered: bool) -> bool:
        """
        A write can lose its answer, or be refused by a conflict that another writer resolved to the same
        strategy: the VM is read again to check whether it has the requested strategy.
        """
        try:
            return _has_run_strategy(self._read_vm(path), uid, run_strategy)
        except Exception as e:
            _raise_if_unanswered(e, retry_when_unanswered)
            return False

    def start_vm(self, vm_name: str, uid: str | None = None, *, retry_when_unanswered: bool = False) -> bool:
        """
        Start a VM by name.
        With uid, only a VM that still has that UID is started (names can be reused by new VMs).
        With retry_when_unanswered, an API that gives no answer raises OpenshiftConnectionError instead of
        returning False, which is left for refusals.
        Returns True if the VM was started successfully, else False.
        """
        return self._set_run_strategy(vm_name, "Always", uid, retry_when_unanswered=retry_when_unanswered)

    def stop_vm(self, vm_name: str, uid: str | None = None, *, retry_when_unanswered: bool = False) -> bool:
        """
        Stop a VM by name.
        With uid, only a VM that still has that UID is stopped (names can be reused by new VMs).
        With retry_when_unanswered, an API that gives no answer raises OpenshiftConnectionError instead of
        returning False, which is left for refusals.
        Returns True if the VM was stopped successfully, else False.
        """
        return self._set_run_strategy(vm_name, "Halted", uid, retry_when_unanswered=retry_when_unanswered)

    def copy_vm_same_size(self, source_vm_name: str, new_vm_name: str, storage_class: str) -> None:
        """
        Copy a VM by name, creating a new VM with the same size.
        """
        source_pvc_name, _vol_type = self.get_vm_pvc_or_dv_name(source_vm_name)
        size = self.get_pvc_size(source_pvc_name)
        new_pvc_name = f"{new_vm_name}-disk"
        access_modes = self._access_modes_for_live_migration(source_vm_name)
        self.clone_pvc_with_datavolume(
            source_pvc_name, new_pvc_name, storage_class, size, access_modes=access_modes
        )
        self.create_vm_from_pvc(source_vm_name, new_vm_name, new_pvc_name, source_pvc_name)

    def _access_modes_for_live_migration(self, source_vm_name: str) -> list[str]:
        """
        Return the access modes the cloned volume of `source_vm_name` must use.
        LiveMigration needs the volume attachable from the destination node, so the
        cloned DataVolume must be ReadWriteMany; otherwise we keep ReadWriteOnce so
        RWO-only storage classes still work.
        """
        path = f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines/{source_vm_name}"
        return self._access_modes_for_vm(source_vm_name, self.do_request("GET", path))

    def _access_modes_for_vm(self, vm_name: str, vm_obj: dict[str, typing.Any]) -> list[str]:
        if self._effective_eviction_strategy(vm_name, vm_obj) == "LiveMigrate":
            return ["ReadWriteMany"]
        return ["ReadWriteOnce"]

    def _effective_eviction_strategy(self, vm_name: str, vm_obj: dict[str, typing.Any]) -> str | None:
        """
        KubeVirt applies the cluster-wide evictionStrategy (KubeVirt CR, managed by the
        HyperConverged operator on OpenShift) to VMs that do not set their own, so a
        template without the field can still be LiveMigrate once it runs.
        Precedence: VM template spec, then the running VMI, then the cluster default.
        """
        vm_strategy = vm_obj.get("spec", {}).get("template", {}).get("spec", {}).get("evictionStrategy")
        if vm_strategy:
            return vm_strategy

        try:
            vmi = self.do_request(
                "GET", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachineinstances/{vm_name}"
            )
            vmi_strategy = vmi.get("spec", {}).get("evictionStrategy")
            if vmi_strategy:
                return vmi_strategy
        except exceptions.OpenshiftError as e:
            logger.debug("Could not read VMI %s to get its evictionStrategy: %s", vm_name, e)

        # Reading the KubeVirt CR needs cluster-scope permissions; without them we
        # keep the previous behaviour (ReadWriteOnce) instead of failing the creation
        try:
            kubevirts = self.do_request("GET", "/apis/kubevirt.io/v1/kubevirts")
            for kubevirt in kubevirts.get("items", []):
                cluster_strategy = kubevirt.get("spec", {}).get("configuration", {}).get("evictionStrategy")
                if cluster_strategy:
                    return cluster_strategy
        except exceptions.OpenshiftError as e:
            logger.debug("Could not read the cluster-wide evictionStrategy: %s", e)

        return None

    def test(self) -> bool:
        # Simple test: try to enumerate VMs to check connectivity and authentication
        try:
            vm_url = f"{self._api_url}/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines"
            headers = {"Authorization": f"Bearer {self.get_token()}", "Accept": "application/json"}
            response = requests.get(vm_url, headers=headers, verify=self._verify_ssl, timeout=self._timeout)
            response.raise_for_status()
            logger.debug("Successfully enumerated VMs for test")
            return True
        except Exception as e:
            logger.error(f"Error testing Openshift by enumerating VMs: {e}")
            raise exceptions.OpenshiftConnectionError(str(e)) from e

    @cached("vms", consts.CACHE_INFO_DURATION, key_helper=cache_key_helper)
    def list_vms(self) -> list[types.VM]:
        """
        Fetch all VMs from KubeVirt API in the current namespace as VMDefinition objects using do_request.
        """
        response = self.do_request("GET", f"/apis/kubevirt.io/v1/namespaces/{self._namespace}/virtualmachines")
        items = response.get("items") if isinstance(response, dict) else None
        if not isinstance(items, list):
            raise exceptions.OpenshiftError("The API answered the VM list without items")
        return [types.VM.from_dict(vm) for vm in items]

    # Listings for the machine options of the service. Cluster-scoped reads need permissions a
    # namespaced user may not have (403) and multus may not be installed (404): then the list is
    # empty and the template value is kept. Other errors propagate, so they are not cached.
    @cached("storageclasses", consts.CACHE_INFO_DURATION, key_helper=cache_key_helper)
    def list_storage_classes(self) -> list[types.StorageClass]:
        try:
            response = self.do_request("GET", "/apis/storage.k8s.io/v1/storageclasses")
        except (exceptions.OpenshiftPermissionError, exceptions.OpenshiftNotFoundError) as e:
            logger.debug("Could not list storage classes: %s", e)
            return []
        return [
            types.StorageClass(
                name=item["metadata"]["name"],
                is_default=item["metadata"]
                .get("annotations", {})
                .get("storageclass.kubernetes.io/is-default-class")
                == "true",
            )
            for item in response.get("items", [])
        ]

    @cached("instancetypes", consts.CACHE_INFO_DURATION, key_helper=cache_key_helper)
    def list_instance_types(self) -> list[types.InstanceType]:
        try:
            response = self.do_request(
                "GET", "/apis/instancetype.kubevirt.io/v1beta1/virtualmachineclusterinstancetypes"
            )
        except (exceptions.OpenshiftPermissionError, exceptions.OpenshiftNotFoundError) as e:
            logger.debug("Could not list instance types: %s", e)
            return []
        return [
            types.InstanceType(
                name=item["metadata"]["name"],
                cpus=int(item.get("spec", {}).get("cpu", {}).get("guest", 0)),
                memory=item.get("spec", {}).get("memory", {}).get("guest", ""),
            )
            for item in response.get("items", [])
        ]

    @cached("networks", consts.CACHE_INFO_DURATION, key_helper=cache_key_helper)
    def list_networks(self) -> list[str]:
        """NetworkAttachmentDefinitions of the namespace, as "namespace/name" (multus networkName)."""
        try:
            response = self.do_request(
                "GET", f"/apis/k8s.cni.cncf.io/v1/namespaces/{self._namespace}/network-attachment-definitions"
            )
        except (exceptions.OpenshiftPermissionError, exceptions.OpenshiftNotFoundError) as e:
            logger.debug("Could not list network attachment definitions: %s", e)
            return []
        return [
            f"{item['metadata']['namespace']}/{item['metadata']['name']}" for item in response.get("items", [])
        ]
