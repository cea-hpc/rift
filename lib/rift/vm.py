#
# Copyright (C) 2014-2016 CEA
#
# This file is part of Rift project.
#
# This software is governed by the CeCILL license under French law and
# abiding by the rules of distribution of free software.  You can  use,
# modify and/ or redistribute the software under the terms of the CeCILL
# license as circulated by CEA, CNRS and INRIA at the following URL
# "http://www.cecill.info".
#
# As a counterpart to the access to the source code and  rights to copy,
# modify and redistribute granted by the license, users are provided only
# with a limited warranty  and the software's author,  the holder of the
# economic rights,  and the successive licensors  have only  limited
# liability.
#
# In this respect, the user's attention is drawn to the risks associated
# with loading,  using,  modifying and/or developing or reproducing the
# software by the user in light of its specific status of free software,
# that may mean  that it is complicated to manipulate,  and  that  also
# therefore means  that it is reserved for developers  and  experienced
# professionals having in-depth computer knowledge. Users are therefore
# encouraged to load and test the software's suitability as regards their
# requirements in conditions enabling the security of their systems and/or
# data to be ensured and,  more generally, to use and operate it in the
# same conditions as regards security.
#
# The fact that you are presently reading this means that you have had
# knowledge of the CeCILL license and that you accept its terms.
#

"""
Class to start, stop and manipulate VM used mostly for testing.
"""

import atexit
import datetime
import errno
import grp
import hashlib
import logging
import os
import platform
import pwd
import select
import shlex
import shutil
import socket
import struct
import sys
import tempfile
import termios
import textwrap
import threading
import time
import urllib
import uuid
from subprocess import PIPE, STDOUT, CalledProcessError, Popen, check_output, run

from jinja2 import Template

from rift import RiftError
from rift.auth import Auth
from rift.config import _DEFAULT_VARIANT, _DEFAULT_VIRTIOFSD
from rift.proxy import AuthenticatedRepositoryProxyRuntime
from rift.repository import ProjectArchRepositories
from rift.run import run_command
from rift.temp_dir import TempDir
from rift.utils import download_file, last_modified, message, setup_dl_opener

__all__ = ["VM"]

ARCH_EFI_BIOS = "./usr/share/edk2/aarch64/QEMU_EFI.silent.fd"
CLOUD_INIT_SEED_ISO = "seed.iso"

# Serialize refresh of VM image local copies shared by concurrent VMs.
_DOWNLOAD_LOCK = threading.Lock()
# Local copies of VM images already refreshed in this run.
_REFRESHED_IMAGES = set()


def is_virtiofs_qemu(virtiofsd=_DEFAULT_VIRTIOFSD):
    """
    This function checks if virtiofsd is from qemu package or a standalone rust
    version
    """
    output = b""
    try:
        output = check_output(f"{virtiofsd} --version", stderr=STDOUT, shell=True)
    except CalledProcessError:
        try:
            # virtiofsd from qemu need to be lauched as 'root'...
            output = check_output(
                f"sudo {virtiofsd} --version", stderr=STDOUT, shell=True
            )
        except CalledProcessError:
            logging.error("Cannot get %s version", virtiofsd)

    if "qemu" in output.decode() or "FUSE" in output.decode():
        logging.debug("%s: Qemu version detected", virtiofsd)
        return True

    logging.debug("%s: Qemu version not detected", virtiofsd)
    return False


def gen_virtiofs_args(socket_path, directory, qemu=False, virtiofsd=_DEFAULT_VIRTIOFSD):
    """
    Handle virtiofsd args.
    Both version don't have the same argument handling, this function provide
    the correct arguments for the two versions.
    """
    if qemu:
        return [
            "sudo",
            virtiofsd,
            f"--socket-path={socket_path}",
            "-o",
            f"source={directory}",
            "-o",
            "cache=auto",
            "--syslog",
            "--daemonize",
        ]
    return [
        virtiofsd,
        "--socket-path",
        socket_path,
        "--sandbox=none",
        "--shared-dir",
        directory,
        "--cache",
        "auto",
    ]


class VM:
    """Manipulate VM process and related temporary files."""

    _PROJ_MOUNTPOINT = "/rift.project"
    NAME = "rift1.domain"
    # Host IP address for QEMU user-mode networking available inside the guest.
    QEMU_USERNET_HOST = "10.0.2.2"
    SUPPORTED_FS = ("9p", "virtiofs")

    def __init__(self, config, arch, tmpmode=True, extra_repos=None, slot=0):
        self.version = config.get("version", "0")
        self.arch = arch
        self.slot = slot

        vm_config = config.get("vm", arch=arch)
        image = vm_config.get("image")
        if image:
            self._image_src = urllib.parse.urlparse(image)
        else:
            self._image_src = None
        self._image_auth = vm_config.get("auth")
        if self._image_auth:
            self._auth = Auth(config)
        else:
            self._auth = None

        self._project_dir = config.project_dir

        if extra_repos is None:
            extra_repos = []

        self._repos = (
            ProjectArchRepositories(config, arch).for_format("rpm").all + extra_repos
        )
        self._auth_proxy = AuthenticatedRepositoryProxyRuntime(config, self._repos)

        self.address = vm_config.get("address")
        self.port, self.proxy_port = self.default_ports(vm_config.get("port_range"))
        self.cpus = vm_config.get("cpus", 1)
        self.memory = vm_config.get("memory")
        self.qemu = config.get("qemu", arch=arch)

        self.enable_kvm = vm_config.get("enable_kvm")
        # Maximum time in seconds to wait for the VM to be ready after its
        # start. Emulated VMs are much slower to boot.
        self.start_timeout = vm_config.get(
            "start_timeout_emulated" if self._emulated else "start_timeout"
        )

        # default emulated cpu architecture
        if self.arch == "aarch64":
            self.cpu_type = vm_config.get("cpu", "cortex-a72")
        elif not self.enable_kvm:
            self.cpu_type = vm_config.get("cpu", "qemu64")
        else:
            self.cpu_type = vm_config.get("cpu", "host")

        # Specific aarch64 options
        self.arch_efi_bios = config.get("arch_efi_bios", ARCH_EFI_BIOS)
        ##

        # Get guest shared fstype
        self.virtiofsd = config.get("virtiofsd", _DEFAULT_VIRTIOFSD)
        self.shared_fs_type = config.get("shared_fs_type", "9p")
        if self.shared_fs_type not in self.SUPPORTED_FS:
            raise RiftError(f"{self.shared_fs_type} not supported to share filesystems")
        ##

        self.tmpmode = tmpmode
        self.copymode = vm_config.get("image_copy")
        self._vm = None
        self._helpers = []
        self._tmpimg = None
        self.consolesock = f"/tmp/rift-vm-console-{self.vmid}.sock"
        self.proxy = config.get("proxy")
        self.no_proxy = config.get("no_proxy")
        self.additional_rpms = vm_config.get("additional_rpms")
        self.cloud_init_tpl = config.project_path(vm_config.get("cloud_init_tpl"))
        self.build_post_script = config.project_path(vm_config.get("build_post_script"))
        self.images_cache = vm_config.get("images_cache")
        self.kernel = vm_config.get("kernel")

    @property
    def _emulated(self):
        """
        True if the VM is emulated by QEMU, False if it is accelerated by KVM.
        KVM acceleration is only possible on the same architecture as the host.
        Use platform.machine() instead of platform.processor() to be container
        compatible.
        """
        return not (self.arch == platform.machine() and self.enable_kvm)

    @property
    def imageid(self):
        """
        Generate a checksum for user, architecture and version, shared by all
        VM slots of this combination. It identifies what slots have in common,
        such as the local copy of the VM image.
        """
        return hashlib.sha1(
            f"{os.getuid()}-{self.arch}-{self.version}".encode()
        ).hexdigest()

    @property
    def vmid(self):
        """
        Generate a checksum for user, architecture, version, and variant slot
        that can be used to uniquely identify a VM for this combination.
        """
        return hashlib.sha1(
            f"{os.getuid()}-{self.arch}-{self.version}-{self.slot}".encode()
        ).hexdigest()

    def _virtiofs_socket_path(self, share):
        """Return virtiofsd socket path unique to this VM instance."""
        return f"/tmp/.virtio_fs_{share}-{self.vmid}"

    @property
    def image_local(self) -> str:
        """
        Return local path of VM image. If the VM image URL in configuration is already a
        local path, use it as is. Otherwise, return a deterministic local path in
        temporary directory that can be re-used in successive rift runs.
        """
        if not self.image_is_remote():
            return self._image_src.path
        return os.path.join(
            tempfile.gettempdir(),
            f"rift-vm-local-image-{self.imageid}_{os.path.basename(self._image_src.path)}",
        )

    def image_is_remote(self) -> bool:
        """
        Return True if VM image URL is an HTTP(S) URL, False if local file or raise
        RiftError is URL scheme is not supported.
        """
        if self._image_src.scheme in ["", "file"]:
            return False
        if self._image_src.scheme in ["http", "https"]:
            return True
        raise RiftError(f"Unsupported VM image URL scheme {self._image_src.scheme}")

    def default_ports(self, port_range):
        """
        Return (ssh_port, proxy_port) in the given range for this VM.

        SSH port is derived from the identifier shared by all slots, then
        spaced by slot so that concurrent slots never collide. Proxy port is the
        next port in the range (wrapping) so it never matches this VM's SSH
        port.
        """
        try:
            assert port_range["max"] > port_range["min"]
        except AssertionError as exc:
            raise RiftError(
                "VM port range maximum must be greater than the minimum"
            ) from exc
        span = port_range["max"] - port_range["min"]
        # Base offset is derived from the identifier shared by all slots, then
        # each slot is shifted by 2 ports to reserve room for its SSH port and
        # its proxy port (SSH + 1), so consecutive slots never overlap.
        ssh = ((int(self.imageid, 16) + 2 * self.slot) % span) + port_range["min"]
        # Proxy port is the next port after SSH, wrapping back to the range
        # minimum when SSH is the last port of the range.
        proxy = port_range["min"] + ((ssh - port_range["min"] + 1) % span)
        return ssh, proxy

    def _start_auth_proxy(self, reuse=False):
        """
        Start the IDP repository proxy on this VM's proxy port.

        Return True if this call started the server and the caller must stop
        it. If reuse is True and the port is already bound, log and return
        False so an existing listener can be used.
        """
        if not self._auth_proxy.required:
            return False
        try:
            self._auth_proxy.start(port=self.proxy_port)
        except OSError as err:
            if reuse and err.errno == errno.EADDRINUSE:
                logging.info(
                    "Repository proxy port %s already in use, "
                    "reusing existing listener",
                    self.proxy_port,
                )
                return False
            raise
        return True

    def _vm_image_bearer_token(self):
        """Return bearer token for remote VM image HTTP(S) requests, or None."""
        if self._image_auth != "idp_token" or self._auth is None:
            return None
        return self._auth.get_idp_token_noninteractive()

    def _mk_tmp_img(self, image):
        """Create a temp VM image to avoid modifying the real image disk."""

        # Create a temporary file for VM image
        # XXX: Maybe a mkstemp() is better here to avoid removing file
        # when VM process is not stopped in purpose
        self._tmpimg = tempfile.NamedTemporaryFile(prefix="rift-vm-img-")

        if self.copymode:
            # Copy qcow image for VM, based on temp file
            cmd = ["dd", "status=progress", "conv=sparse", "bs=1M"]
            cmd += [f"if={os.path.realpath(image)}"]
            cmd += [f"of={self._tmpimg.name}"]
        else:
            # Create qcow image for VM, based on temp file
            cmd = ["qemu-img", "create", "-f", "qcow2", "-F", "qcow2"]
            cmd += ["-o", f"backing_file={os.path.realpath(image)}"]
            cmd += [self._tmpimg.name]

        logging.debug("Creating VM image file: %s", " ".join(cmd))
        with Popen(cmd, stdout=PIPE, stderr=STDOUT, universal_newlines=True) as popen:
            stdout = popen.communicate()[0]
            if popen.returncode != 0:
                raise RiftError(stdout)

    def _make_drive_cmd(self):
        cmd = []
        helper_cmd = []
        if self.shared_fs_type == "9p":
            cmd += [
                "-virtfs",
                f"local,id=project,path={self._project_dir},"
                "mount_tag=project,security_model=none",
            ]
            for repo in self._repos:
                if repo.is_file():
                    if not repo.exists():
                        raise RiftError(
                            f"Repository {repo.path} does not exist, unable to start VM"
                        )
                    cmd += [
                        "-virtfs",
                        f"local,id={repo.name},path={repo.path},"
                        f"mount_tag={repo.name},security_model=none",
                    ]
        elif self.shared_fs_type == "virtiofs":
            # Add a shared memory object to allow virtiofsd shares
            cmd += [
                "-object",
                f"memory-backend-file,id=mem,size={str(self.memory)}M,mem-path=/tmp,share=on",
            ]
            if not self._emulated:
                cmd += ["-machine", "memory-backend=mem,accel=kvm"]
            else:
                cmd += ["-machine", "memory-backend=mem"]
            cmd += [
                "-chardev",
                f"socket,id=project,path={self._virtiofs_socket_path('project')}",
                "-device",
                "vhost-user-fs-pci,queue-size=1024,chardev=project,tag=project",
            ]

            qemu_version = is_virtiofs_qemu(self.virtiofsd)
            helper_cmd.append(
                gen_virtiofs_args(
                    socket_path=self._virtiofs_socket_path("project"),
                    directory=self._project_dir,
                    qemu=qemu_version,
                    virtiofsd=self.virtiofsd,
                )
            )
            for repo in self._repos:
                if repo.is_file():
                    if not repo.exists():
                        raise RiftError(
                            f"Repository {repo.path} does not exist, unable to start VM"
                        )
                    cmd += [
                        "-chardev",
                        f"socket,id={repo.name},path={self._virtiofs_socket_path(repo.name)}",
                        "-device",
                        "vhost-user-fs-pci,queue-size=1024,"
                        f"chardev={repo.name},tag={repo.name}",
                    ]
                    helper_cmd.append(
                        gen_virtiofs_args(
                            socket_path=self._virtiofs_socket_path(repo.name),
                            directory=repo.path,
                            qemu=qemu_version,
                            virtiofsd=self.virtiofsd,
                        )
                    )
        return cmd, helper_cmd

    def _fix_socket_rights(self):
        """
        Ugly hack to have root accessible sockets for virtiofsd...
        """
        sockets = []
        if self.shared_fs_type == "virtiofs":
            sockets = [self._virtiofs_socket_path("project")]
            for repo in self._repos:
                if repo.is_file():
                    sockets.append(self._virtiofs_socket_path(repo.name))
            with Popen(["sudo", "/bin/chmod", "777"] + sockets) as popen:
                popen.wait()

    def _gen_qemu_args(self, image_file, seed):
        """Generate qemu command line arguments"""
        # Start VM process
        cmd = shlex.split(self.qemu)

        # If we are on the same architecture we should be able to use kvm
        # acceleration
        if not self._emulated:
            cmd += ["-enable-kvm"]
        elif self.arch != platform.machine():
            cmd += ["-machine", "virt"]

        cmd += ["-cpu", self.cpu_type]

        cmd += ["-name", "rift", "-display", "none"]
        cmd += ["-m", str(self.memory), "-smp", str(self.cpus)]

        # UEFI for aarch64
        if self.arch == "aarch64":
            cmd += ["-bios", self.arch_efi_bios]

        # Drive
        # TODO: switch to --device syntax
        cmd += ["-drive", f"file={image_file},if=virtio,format=qcow2,cache=unsafe"]

        # Console
        cmd += [
            "-chardev",
            f"socket,id=charserial0,path={self.consolesock},server=on,wait=off",
        ]
        # aarch64 platform need specific serial configuration
        if self.arch == "aarch64":
            cmd += ["-device", "virtio-serial,id=ser0,max_ports=8"]
            cmd += ["-serial", "chardev:charserial0"]
        else:
            cmd += ["-device", "isa-serial,chardev=charserial0,id=serial0"]

        # NIC
        cmd += [
            "-netdev",
            f"user,id=hostnet0,hostname={self.NAME},hostfwd=tcp::{self.port}-:22",
        ]
        # aarch64 platform don't support PCI
        if self.arch == "aarch64":
            cmd += ["-device", "virtio-net-device,netdev=hostnet0"]
        else:
            cmd += ["-device", "virtio-net-pci,netdev=hostnet0,bus=pci.0,addr=0x3"]

        if seed is not None:
            cmd += ["-drive", f"driver=raw,file={seed},if=virtio"]

        return cmd

    def _repo_url_for_guest(self, repo, host):
        """Return effective URL for a repository consumed inside the VM."""
        if repo.is_file():
            return f"file:///rift.{repo.name}/"
        # If repository is authenticated, use URL to authenticated repository proxy
        # instead of the repository URL.
        if repo.authenticated():
            return self._auth_proxy.repo_url(repo, host)
        return repo.url

    def _guest_no_proxy(self):
        """
        Value for no_proxy inside the guest (libcurl / dnf).

        Always include the QEMU user-net host so requests to the host-side Rift
        repository proxy are not sent through http_proxy. Always include
        localhost addresses so that local services are not reached through
        http_proxy.
        """
        always = f"localhost,127.0.0.1,{self.QEMU_USERNET_HOST}"
        if not self.no_proxy:
            return always
        return f"{self.no_proxy},{always}"

    def _download(self, force: bool):
        """
        Download local copy of VM image if it is remote URL. Download is skipped if
        local copy already exists, unless force is True.
        """
        # Skip download if VM image URL in configuration is not remote.
        if not self.image_is_remote():
            return

        # Concurrent VMs share the local copy. Use a lock to manage concurrent checks
        # and downloads. Make sure it is refreshed at most once per run.
        with _DOWNLOAD_LOCK:
            if self.image_local in _REFRESHED_IMAGES:
                logging.debug(
                    "VM image local copy %s already refreshed in this run, "
                    "skipping download",
                    self.image_local,
                )
                return
            self._download_locked(force)
            _REFRESHED_IMAGES.add(self.image_local)

    def _download_locked(self, force: bool):
        """Refresh local copy of remote VM image, with download lock held."""
        # Setup proxy if defined
        setup_dl_opener(self.proxy, self.no_proxy)

        # Get optional bearer token for remote VM image HTTP(S) requests.
        bearer = self._vm_image_bearer_token()

        # Check presence of the local copy. If present and force is True, remove it
        # to force re-download. Otherwise skip download.
        if os.path.exists(self.image_local):
            if force:
                logging.info(
                    "Remove VM image local copy and force re-download for remote image"
                )
                os.unlink(self.image_local)
            else:
                try:
                    last_remote_modification = last_modified(
                        self._image_src.geturl(),
                        bearer_token=bearer,
                    )
                except RiftError as err:
                    logging.debug(
                        "Local copy of VM image is present, unable to get remote image "
                        "modification date because of error (%s), skipping download of "
                        "remote image",
                        err,
                    )
                    return
                # Compare local copy mtime with remote image Last-Modified header.
                local_copy_mtime = int(os.path.getmtime(self.image_local))
                if local_copy_mtime > last_remote_modification:
                    logging.debug(
                        "Local copy of VM image is already updated (%d > %d), "
                        "skipping download of remote image",
                        int(local_copy_mtime),
                        int(last_remote_modification),
                    )
                    return
                logging.info("Remote VM image has been updated, removing local copy")
                os.unlink(self.image_local)

        message(f"Download remote VM image {self._image_src.geturl()}")
        # Download VM image
        download_file(
            self._image_src.geturl(),
            self.image_local,
            bearer_token=bearer,
        )

    def spawn(self, image=None, seed=None):
        """
        Start VM process in background. Path to a specific image file can be provided or
        the default local image is used. The path to a seed ISO file can be provided as
        well.
        """

        # Use default local image path unless specific image path is provided
        if not image:
            image = self.image_local

        # TODO: use -snapshot from qemu cmdline instead of creating temporary VM image
        if self.tmpmode:
            self._mk_tmp_img(image)
            imgfile = self._tmpimg.name
        else:
            imgfile = image

        cmd = self._gen_qemu_args(imgfile, seed)
        fs_cmds, helper_cmds = self._make_drive_cmd()
        cmd += fs_cmds

        logging.info("Qemu shared fs type: %s", self.shared_fs_type)
        for helper_cmd in helper_cmds:
            logging.info("Starting helper process (%s)", helper_cmd)
            self._helpers.append(Popen(helper_cmd, stderr=PIPE))

        logging.info("Waiting 5s for helper processes VM")
        time.sleep(5)
        logging.debug("Fix sockets right...")
        self._fix_socket_rights()

        logging.info("Starting VM process")
        logging.debug("Running VM command: %s", " ".join(cmd))
        self._vm = Popen(cmd, stderr=PIPE)

    def prepare(self):
        """
        Post-boot VM configuration.

        This configure user, group, hosts, yum repos and mount points.
        """
        # Be sure current user/group exists in VM
        userline = ":".join([str(item) for item in pwd.getpwuid(os.getuid())])
        (g_name, g_passwd, g_gid, g_mem) = grp.getgrgid(os.getgid())
        groupline = f"{g_name}:{g_passwd}:{g_gid}:{','.join(g_mem)}"

        if self.shared_fs_type == "9p":
            options = "trans=virtio,version=9p2000.L,msize=131096"
        else:
            options = "defaults"
            # For guest kernel > 5.6
            # options = 'defaults'
        # Build shared mount point info.
        mkdirs = [self._PROJ_MOUNTPOINT]
        fstab = [
            f"project {self._PROJ_MOUNTPOINT} {self.shared_fs_type} {options},ro 0 0"
        ]
        repos = []
        prio = 1000
        for repo in self._repos:
            if repo.is_file():
                mkdirs.append(f"/rift.{repo.name}")
                fstab.append(
                    f"{repo.name} /rift.{repo.name} {self.shared_fs_type} {options} 0 0"
                )
            url = self._repo_url_for_guest(repo, self.QEMU_USERNET_HOST)
            prio = repo.priority or (prio - 1)
            repos.append(
                textwrap.dedent(f"""\
                [{repo.name}]
                name={repo.name}
                baseurl={url}
                gpgcheck=0
                priority={prio}
                enabled={1 if _DEFAULT_VARIANT in repo.variants else 0}
                """)
            )
            if repo.excludepkgs:
                repos.append(f"excludepkgs={repo.excludepkgs}\n")
            if repo.module_hotfixes:
                repos.append(f"module_hotfixes={repo.module_hotfixes}\n")
            # Set proxy for this repo if set in configuration and is not
            # authenticated.
            if repo.proxy and not repo.authenticated():
                repos.append(f"proxy={repo.proxy}\n")

        # Build the full command line
        def joinl(items):
            """
            Join list of strings with new line character. This inner function is
            used as a workaround for f-string limitation which lack support of
            new line character.
            """
            return "\n".join(items)

        # Construct the command to write fstab entries
        fstab_cmd = joinl([f'echo "{line}" >> /etc/fstab' for line in fstab])

        # Setup proxy environment in root shell when a proxy is defined in
        # configuration. A marked block keeps the operation idempotent.
        if self.proxy:
            proxy_bashrc = joinl(
                [
                    "#RIFT-PROXY-BEGIN",
                    f"export https_proxy={shlex.quote(self.proxy)}",
                    f"export http_proxy={shlex.quote(self.proxy)}",
                    f"export ftp_proxy={shlex.quote(self.proxy)}",
                    f"export no_proxy={shlex.quote(self._guest_no_proxy())}",
                    "#RIFT-PROXY-END",
                ]
            )
            proxy_setup = (
                "sed -i '/^#RIFT-PROXY-BEGIN$/,/^#RIFT-PROXY-END$/d' /root/.bashrc; "
                f"printf '%s\\n' {shlex.quote(proxy_bashrc)} >> /root/.bashrc"
            )
        else:
            proxy_setup = ""

        cmd = textwrap.dedent(f"""
            # Static host resolution
            echo '{self.address} {self.NAME}'  >> /etc/hosts

            echo '{userline}' >> /etc/passwd
            echo '{groupline}' >> /etc/group

            # Mount shared fs (9p, virtiofs,...)
            mkdir {" ".join(mkdirs)}
            {fstab_cmd}
            mount -t {self.shared_fs_type} -a

            # Uses repos from the Rift configuration
            /bin/rm -f /etc/yum.repos.d/*.repo
            echo "{joinl(repos)}" > /etc/yum.repos.d/rift.repo

            {proxy_setup}

            export no_proxy={shlex.quote(self._guest_no_proxy())}

            if [ -x /usr/bin/dnf ] ; then
                dnf -d1 makecache
            else
                yum -d1 makecache fast
            fi
        """)
        self.cmd(cmd)

    def cmd(self, command=None, options=("-T",), **kwargs):
        """Run specified command inside this VM"""
        cmd = [
            "ssh",
            "-oStrictHostKeyChecking=no",
            "-oLogLevel=ERROR",
            "-oUserKnownHostsFile=/dev/null",
            "-oBatchMode=yes",
            "-p",
            str(self.port),
            "root@127.0.0.1",
        ]
        if options:
            cmd += options
        if command:
            cmd.append(command)
        logging.debug("Running command in VM: %s", " ".join(cmd))
        return run_command(cmd, **kwargs)

    def connect(self, proxy=True):
        """Open an interactive SSH session to the running VM."""
        started = False
        try:
            if proxy:
                started = self._start_auth_proxy(reuse=True)
            return self.cmd(options=None, manage_output=False).returncode
        finally:
            if started:
                self._auth_proxy.stop()

    def copy(self, source, dest, stderr=None):
        """Copy files from or to VM"""
        cmd = [
            "scp",
            "-oStrictHostKeyChecking=no",
            "-oLogLevel=ERROR",
            "-oUserKnownHostsFile=/dev/null",
            "-r",
            "-P",
            str(self.port),
        ]
        cmd.append(source.replace("rift:", "root@127.0.0.1:"))
        cmd.append(dest.replace("rift:", "root@127.0.0.1:"))
        logging.debug("Copy files with VM: %s", " ".join(cmd))
        with Popen(cmd, stderr=stderr) as popen:
            popen.wait()
            return popen.returncode

    def console(self):
        """Console of VM Hit Ctrl-C 3 times to exit"""
        retcode = 0
        output = memoryview(bytearray(32))

        # We use SOCK_STREAM as it comes the qemu UNIX socket confiuration
        console_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        console_socket.connect(self.consolesock)
        console_socket.setblocking(0)

        self_stdin = sys.stdin.fileno()
        old = termios.tcgetattr(self_stdin)
        new = list(old)
        new[3] = new[3] & ~termios.ECHO & ~termios.ISIG & ~termios.ICANON
        termios.tcsetattr(self_stdin, termios.TCSANOW, new)

        last_int = datetime.datetime.now()
        int_count = 0
        while 1:
            rdy = select.select([sys.stdin, console_socket], [], [console_socket])
            if console_socket in rdy[2]:
                sys.stderr.write("Connection closed\n")
                retcode = 1
                break
            # Exit if Ctrl-C is pressed repeatedly
            if sys.stdin in rdy[0]:
                buf = os.read(self_stdin, 4)
                # Here 3 == ^C
                if len(buf) > 0 and struct.unpack("b", buf[0:1])[0] == 3:
                    if (datetime.datetime.now() - last_int).total_seconds() > 2:
                        last_int = datetime.datetime.now()
                        int_count = 1
                    else:
                        int_count += 1

                    if int_count == 3:
                        print("\nDetaching ...")
                        break
                console_socket.sendall(buf)

            ## Get distant output (recv_into metod)
            if console_socket in rdy[0]:
                msg_len = console_socket.recv_into(output, 32)
                # Write to bytes array converted into strings
                sys.stdout.write("".join([f"{m:c}" for m in output[:msg_len]]))
                sys.stdout.flush()

        # Restore terminal now to let user interrupt the wait if needed
        termios.tcsetattr(self_stdin, termios.TCSANOW, old)
        return retcode

    def local_test_funcs(self):
        """
        Return dict of shell functions that could be useful for local tests
        running on hosts for handling this VM.
        """
        return {
            "vm_cmd": (
                "ssh -oUserKnownHostsFile=/dev/null -oStrictHostKeyChecking=no "
                f'-oLogLevel=ERROR -T -p {self.port} root@127.0.0.1 "$@"'
            ),
            "vm_wait": textwrap.dedent("""\
                rc=1
                for i in {1..7}
                do
                sleep 5
                echo -n .
                vm_cmd echo -e '\\\\nConnection is OK' && rc=0 && break
                done
                return $rc\
                """),
            "vm_reboot": textwrap.dedent("""\
                echo -n 'Restarting VM...'
                vm_cmd 'reboot' || true; sleep 5 && vm_wait || return 1\
                """),
        }

    def run_test(self, test, variant):
        """
        Run specified test inside the VM.
        """
        # Set environment variable for package variant to allow conditionals
        # in test scripts.
        cmd = f"export RIFT_VARIANT={variant}; "
        if test.command.startswith(self._project_dir):
            testcmd = test.command[len(self._project_dir) + 1 :]
        else:
            testcmd = test.command
        cmd += f"cd {self._PROJ_MOUNTPOINT}; {testcmd}"
        return self.cmd(cmd, capture_output=True)

    def running(self):
        """Check if VM is already running."""
        return self.cmd("/bin/true", live_output=False).returncode == 0

    def ready(self):
        """
        Wait until VM is ready to accept commands.

        Return False if it is not ready after start_timeout seconds.
        """
        sleeping_time = 5
        deadline = time.monotonic() + self.start_timeout
        while True:
            # Check if Qemu process is really running
            if self._vm.poll() is not None:
                raise RiftError(
                    f"Unable to get VM running {self._vm.stderr.read().decode()}"
                )
            time.sleep(sleeping_time)
            if self.running():
                return True
            if time.monotonic() >= deadline:
                return False
            sys.stdout.write(".")
            sys.stdout.flush()

    def stop(self, unlink=True):
        """
        Shutdown the VM and remove temporary files if unlink argument is True.

        First try to terminate it cleanly for 5 sec. It fails, kill it.
        """
        # VM process is missing if startup failed before it has been spawned.
        if self._vm is not None:
            # Sending TERM signal
            if self._vm.poll() is None:
                pid = self._vm.pid
                logging.debug("Sending TERM signal to VM process (%d)", pid)
                self._vm.terminate()

            # Delay for VM to cleanly shutdown before killing it
            for _ in range(1, 5):
                if self._vm.poll() is not None:
                    break
                time.sleep(1)
            else:
                pid = self._vm.pid
                logging.debug("Sending KILL signal to VM process (%d)", pid)
                self._vm.kill()

        # Stop helper processes
        for helper in self._helpers:
            if helper.poll() is None:
                pid = helper.pid
                logging.debug("Sending TERM signal to helper process (%d)", pid)
                helper.terminate()

        # Stop authenticated repositories proxy
        self._auth_proxy.stop()

        # Unlink temp VM image
        if unlink:
            self.unlink()

    def unlink(self):
        """
        Remove temporary image if used.
        """
        if self._tmpimg and not self._tmpimg.closed:
            logging.debug("Unlink VM temporary image file '%s'", self._tmpimg.name)
            self._tmpimg.close()
            self._tmpimg = None

    def start(self, force: bool):
        """
        Start VM if not already running. Return True if VM is actually started,
        False if already running.
        """
        if self.running():
            message("VM is already running")
            return False

        # Download VM image if necessary
        self._download(force)

        message("Launching VM ...")
        # Start authenticated repositories proxy
        self._start_auth_proxy()
        self.spawn()
        if not self.ready():
            raise RiftError(
                f"VM did not become ready within {self.start_timeout} seconds"
            )
        self.prepare()
        return True

    def restart(self):
        """
        Restart a running VM.
        """
        logging.info("Restarting VM")
        if not self.running():
            raise RiftError("Unable to restart unreachable VM")
        self.cmd("reboot")
        time.sleep(5)  # let 5 seconds for the VM to stop properly
        # wait for the VM to restart or fail after timeout
        if not self.ready():
            raise RiftError(
                f"VM did not become ready within {self.start_timeout} seconds "
                "after restart"
            )

    def _dl_base_image(self, url, force):
        """
        Download in cache the base cloud image whose URL is provided in
        argument. The download is skipped if the image is already present in
        cache. Return the path to the downloaded file on the filesystem.
        """
        # If images cache directory is not defined, create a temporary
        # directory and register its deletion at exit. If it is defined in
        # configuration, check it exists or fail with RiftError.
        if not self.images_cache:
            tmp_cache_dir = TempDir("cache")
            tmp_cache_dir.create()
            self.images_cache = tmp_cache_dir.path
            atexit.register(tmp_cache_dir.delete)
        elif not os.path.exists(self.images_cache) or not os.path.isdir(
            self.images_cache
        ):
            raise RiftError(
                f"Cloud images cache directory {self.images_cache} does not exist"
            )

        base_image_path = os.path.join(self.images_cache, os.path.basename(url))

        # File is already present in cache, just return its path and skip
        # download.
        if os.path.exists(base_image_path):
            if force:
                logging.info(
                    "Download is forced, removing cached file %s", base_image_path
                )
                os.remove(base_image_path)
            else:
                logging.info("Using cached file %s, skipping download", base_image_path)
                return base_image_path

        logging.info("Downloading file %s", url)

        # Setup proxy if defined
        setup_dl_opener(self.proxy, self.no_proxy)

        # Download file
        download_file(url, base_image_path)

        return base_image_path

    def _build_seed_iso(self):
        """
        Generate cloud-init meta-data file and user-data file based on the
        template in project directory. An ISO image is then generated in
        conformity with cloud-init expectations for nocloud datasource.
        """
        # Create temporary directory and register its deletion on program exit.
        tmp_seed_dir = TempDir("seed")
        tmp_seed_dir.create()
        atexit.register(tmp_seed_dir.delete)

        seed_iso_file = os.path.join(tmp_seed_dir.path, CLOUD_INIT_SEED_ISO)
        # Generate cloud-init meta_data file
        meta_data_file = os.path.join(tmp_seed_dir.path, "meta-data")
        with open(meta_data_file, "w", encoding="utf-8") as fh_meta:
            fh_meta.write(f"instance-id: {uuid.uuid4()}\nlocal-hostname: rift\n")

        # Generate cloud-init user_data file
        user_data_file = os.path.join(tmp_seed_dir.path, "user-data")

        try:
            with open(self.cloud_init_tpl, encoding="utf-8") as fh:
                tpl = Template(fh.read())
        except FileNotFoundError as err:
            raise RiftError(
                f"Unable to find cloud-init template file {self.cloud_init_tpl}"
            ) from err
        with open(user_data_file, "w", encoding="utf-8") as fh_user:
            fh_user.write(
                tpl.render(
                    proxy=self.proxy,
                    no_proxy=self._guest_no_proxy(),
                )
            )

        # Generate seed iso
        logging.info("Generating cloud-init seed ISO %s", seed_iso_file)
        try:
            run(
                [
                    "genisoimage",
                    "-output",
                    seed_iso_file,
                    "-input-charset",
                    "utf-8",
                    "-volid",
                    "cidata",
                    "-joliet",
                    "-rock",
                    user_data_file,
                    meta_data_file,
                ],
                cwd=tmp_seed_dir.path,
                check=True,
            )
        except CalledProcessError as error:
            raise RiftError(f"Error while generating seed iso: {str(error)}") from error

        return seed_iso_file

    def _build_run_post_script(self, rpm_basenames):
        """
        Run VM build post script if it exists. The list of RPM packages
        basenames in argument are provided as an environment variable to the
        script.
        """
        if not os.path.exists(self.build_post_script):
            logging.info(
                "Build post script %s not found, skipping its execution…",
                self.build_post_script,
            )
            return

        # Run build post script in the VM with some parameters bundled in
        # environment variables.
        env_str = (
            f"RIFT_SHARED_FS_TYPE={self.shared_fs_type} "
            f"RIFT_ADDITIONAL_RPMS={':'.join(rpm_basenames)} "
            f"RIFT_REPOS={':'.join([repo.name for repo in self._repos])} "
            f"RIFT_KERNEL={self.kernel or ''}"
        )
        with open(self.build_post_script, encoding="utf-8") as fh:
            if self.cmd(f"{env_str} bash -", stdin=fh).returncode:
                self.stop()
                raise RiftError("Error while running build post script")

    def _build_write_output(self, output):
        """
        Write built VM image in output.
        """
        if self.copymode:
            # In copymode, just copy the image file to its resulting name
            shutil.copy(self._tmpimg.name, output)
        else:
            # If an overlay over the cloud image was used, convert it to a full
            # image with qemu-img.
            try:
                run(
                    [
                        "qemu-img",
                        "convert",
                        "-c",
                        "-O",
                        "qcow2",
                        self._tmpimg.name,
                        output,
                    ],
                    check=True,
                )
            except CalledProcessError as error:
                raise RiftError(
                    f"Error while converting resulting image: {str(error)}"
                ) from error

    def build(self, url, force, keep, output):
        """
        Build VM image.
        """

        # Check the VM is not already running or fail.
        if self.running():
            raise RiftError(
                "VM is already running then unable to build image, stop the VM first."
            )

        # Download image if necessary
        base_image_path = self._dl_base_image(url, force)

        # Start authenticated repositories proxy
        self._start_auth_proxy()

        # Build cloud-init seed iso
        seed_iso_file = self._build_seed_iso()

        # Start VM with base cloud base image with seed iso
        self.spawn(image=base_image_path, seed=seed_iso_file)

        if not self.ready():
            # Unless keep is true, stop virtual machin and unlink temporary
            # image.
            if not keep:
                self.stop()
            raise RiftError(
                f"VM did not become ready within {self.start_timeout} seconds "
                "when booting base cloud image"
            )

        # Copy additional RPM and fill a list with all basenames
        rpm_basenames = []
        for additional_rpm in self.additional_rpms:
            rpm_abs_path = os.path.expanduser(additional_rpm)
            rpm_basename = os.path.basename(rpm_abs_path)
            self.copy(rpm_abs_path, f"rift:/tmp/{rpm_basename}")
            rpm_basenames.append(rpm_basename)

        # Run post script
        self._build_run_post_script(rpm_basenames)

        # Restart the VM to check everything is OK.
        self.restart()

        # Export the final image
        logging.info("Exporting image %s", output)

        # Stop VM without removing temporary image
        self.stop(unlink=False)

        # Check if output already exists
        if os.path.exists(output):
            # Ask user interactively if image can be overwritten.
            user_input = input(
                f"Image {output} already exist, overwrite this file? (yes/NO): "
            )
            if user_input.lower() == "yes":
                logging.debug("Removing image %s", output)
                os.remove(output)
            else:
                self.unlink()  # remove temporary image
                logging.info("Exiting")
                return

        # Write output image
        self._build_write_output(output)

        # Remove temporary image
        self.unlink()
